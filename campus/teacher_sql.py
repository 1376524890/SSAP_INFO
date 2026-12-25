"""Request-local SQL tool. Only fixed statements touch the signed PostgreSQL connection."""
from collections import Counter
from contextlib import closing
from html import escape
import json
import os
import sqlite3
from time import monotonic

from fastapi import HTTPException

import campus.cohort as campus_cohort
import campus.analysis as campus_analysis
import campus.intake as campus_intake
import campus.profiles as campus_profiles
import campus.progress as campus_progress
import campus.records as campus_records
import campus.security as campus_security
import campus.store as campus_store


def snapshot(db, local):
    scope = campus_security.current_principal(db)
    if not scope or scope["role"] != "teacher" or not scope["department"]:
        raise HTTPException(403, "无法核实教师所属学院")
    columns = (*campus_profiles.PROFILE_FIELDS, *campus_profiles.ROSTER_FIELDS)
    local.execute("PRAGMA temp_store=MEMORY")
    local.execute("CREATE TABLE students(person_id INTEGER PRIMARY KEY, login TEXT UNIQUE, name TEXT, "
                  + ", ".join(key + " TEXT" for key in columns) + ")")
    people = db.execute("SELECT * FROM ssap_college_roster()").fetchall()
    local.executemany("INSERT INTO students VALUES (" + ",".join("?" for _ in range(3 + len(columns))) + ")",
                      ((uid, login, name, *((info | details).get(k) for k in columns))
                       for uid, login, name, info, details in people))
    ids = [row[0] for row in people]
    local.execute("CREATE TABLE records(person_id INTEGER,field TEXT,term TEXT,item TEXT,value TEXT,attrs TEXT,data_date TEXT)")
    local.executemany("INSERT INTO records VALUES (?,?,?,?,?,?,?)", db.execute("""
        SELECT person_id,field,term,item,value,attrs::text,data_date::text FROM campus_student_records
        WHERE person_id=ANY(%s)""", (ids,)))
    local.execute("CREATE INDEX record_owner ON records(person_id,field)")
    local.execute("CREATE TABLE contacts(person_id INTEGER,channel TEXT,value TEXT)")
    local.executemany("INSERT INTO contacts VALUES (?,?,?)", db.execute(
        "SELECT person_id,channel,value FROM ssap_contacts_of(%s::bigint[])", (ids,)))
    for kind, fields in campus_analysis.FIELDS.items():
        keys = (*fields, *campus_analysis.OPTIONAL_FIELDS.get(kind, ()))
        local.execute(f"CREATE TABLE {kind}(period TEXT, version INTEGER, "
                      + ", ".join(key + (" REAL" if key == "amount" else " TEXT") for key in keys) + ")")
    versions = db.execute("""SELECT DISTINCT ON (kind,period) kind, to_char(period,'YYYY-MM'), id, entries
        FROM campus_data_versions WHERE department=%s AND NOT revoked ORDER BY kind,period,id DESC""",
        (scope["department"],))
    for kind, period, version, entries in versions:
        keys = (*campus_analysis.FIELDS[kind], *campus_analysis.OPTIONAL_FIELDS.get(kind, ()))
        values = []
        for key, entry in entries.items():
            if kind == "scholarships":
                row = [entry.get(k) for k in keys]
            elif kind == "roster":
                row = [key, *(entry.get(k) for k in keys[1:])]
            elif kind == "activities":
                row = [key, entry]
            else:
                row = key.split("/", 1)
            values.append((period, version, *row))
        local.executemany(f"INSERT INTO {kind} VALUES (" + ",".join("?" for _ in range(2 + len(keys))) + ")", values)
    local.commit()
    local.execute("PRAGMA query_only=ON")
    local.setconfig(sqlite3.SQLITE_DBCONFIG_DQS_DML, False)
    return scope["department"]


# How the college's data is laid out, for the agent that queries it (2026-12-19). Shown table definitions
# with English column names alone, the model guessed: 「23届获得奖项和荣誉称号情况」 came back as a request
# for clarification. On every query the database says what it holds: each table, what a row is, how the
# tables join, each field's Chinese name, and the values categorical fields actually hold, with counts.
DICTIONARY_LIMIT = 16000     # characters of the schema the workflow's input carries
OWN_LABELS = {"person_id": "学生编号", "login": "学号", "period": "统计月份", "version": "版本"}
OWN_NOTES = {"person_id": "成长记录和联系方式用它关联学生", "login": "业务表的 student_id 就是它",
             "grade": "入学年份，2023 即 2023 级", "expected_graduation_date": "只是预计，不能证明实际毕业",
             "amount": "数值（元）"}
RECORD_LABELS = {"person_id": "学生编号", "field": "记录类别", "term": "学期", "item": "项目、奖项或事项的名称",
                 "value": "结果、等级或级别", "attrs": "补充属性", "data_date": "数据日期"}
RECORD_NOTES = {"person_id": "关联 students 的学生编号", "field": "英文键，含义见「记录类别」",
                "term": "YYYY-N；1 为该年 9 月至次年 1 月，2 为当年 2 月至 8 月",
                "item": "含义见「记录类别」的「记录」", "value": "含义见「记录类别」的「结果」",
                "attrs": "JSON 文本，用 json_extract(attrs,'$.键') 取值；键见「记录类别」的「属性」",
                "data_date": "记录所依据资料的日期"}
MONTHLY = "按月上传的业务表：period 是月份，同一月份只保留最新有效版本；student_id 即 students 的学号"
# Columns whose values point at one person get their label but are never listed; nor do codes and keys.
UNLISTED = ("person_id", "login", "name", "phone", "email", "qq", "birth_date", "high_school",
            "student_id", "activity_id", "version", "major_code", "class_code")


def held(local, statement, parameters=(), limit=30):
    """``{value: count}`` of what a query returns, most frequent first; past ``limit`` only counted."""
    rows = local.execute(statement, parameters).fetchall()
    values = {}
    for value, count in rows[:limit]:
        key = " ".join(str(value).split())[:80]
        values[key] = values.get(key, 0) + count
    if len(rows) > limit:
        values[f"另有 {len(rows) - limit} 种"] = sum(count for _, count in rows[limit:])
    return values


def column(local, table, name, label, note="", limit=30):
    entry = {"名称": label or name}
    if note:
        entry["说明"] = note
    if name not in UNLISTED:
        values = held(local, f"SELECT {name},count(*) FROM {table} WHERE {name} IS NOT NULL AND {name}<>'' "
                             "GROUP BY 1 ORDER BY 2 DESC,1", (), limit)
        if values:
            entry["取值"] = values
    return entry


def record_kinds(local, limit):
    """What each record kind keeps; for the kinds with rows, the items, results and attributes held."""
    known = {key: index for index, key in enumerate(campus_profiles.ALL_KINDS)}
    counts = dict(local.execute("SELECT field,count(*) FROM records GROUP BY 1").fetchall())
    out = {}
    for field in sorted(counts, key=lambda key: (-counts[key], known.get(key, 99))):
        _, item, result, when, attributes = campus_records.TYPE_WORDS.get(field, ("", "", "", "", {}))
        entry = {"名称": campus_profiles.ALL_KINDS.get(field, field), "记录": item, "结果": result,
                 "时间": when, "行数": counts[field]}
        for name, key in (("item", "项目"), ("value", "结果取值")):
            entry[key] = held(local, f"SELECT {name},count(*) FROM records WHERE field=? AND {name} IS NOT NULL "
                                     f"AND {name}<>'' GROUP BY 1 ORDER BY 2 DESC,1", (field,), limit)
        props = {}
        for (key,) in local.execute("SELECT j.key FROM records,json_each(records.attrs) j WHERE field=? "
                                    "GROUP BY 1 ORDER BY count(*) DESC", (field,)).fetchall():
            props[key] = {"取值": held(local, "SELECT j.value,count(*) FROM records,json_each(records.attrs) j "
                                             "WHERE field=? AND j.key=? GROUP BY 1 ORDER BY 2 DESC,1",
                                       (field, key), 12)}
            if attributes.get(key):
                props[key]["说明"] = attributes[key]
        entry["属性"] = props
        out[field] = entry
    for field, label in campus_profiles.ALL_KINDS.items():
        if field not in counts and field in campus_records.TYPE_WORDS and field != "contact":
            _, item, result, _, _ = campus_records.TYPE_WORDS[field]
            out[field] = {"名称": label, "记录": item, "结果": result, "行数": 0}
    return out


def grades(local):
    """Each grade with its students and the year most of them expect to graduate."""
    out = []
    for (grade,) in local.execute("SELECT grade FROM students WHERE grade IS NOT NULL AND grade<>'' "
                                  "GROUP BY 1 ORDER BY 1").fetchall():
        years = Counter(year for (year,) in local.execute(
            "SELECT substr(expected_graduation_date,1,4) FROM students WHERE grade=? "
            "AND expected_graduation_date<>''", (grade,)))
        entry = {"年级": grade, "人数": local.execute("SELECT count(*) FROM students WHERE grade=?", (grade,)).fetchone()[0]}
        if years:
            entry["预计毕业年份"] = sorted(years.items(), key=lambda pair: (-pair[1], pair[0]))[0][0]
        out.append(entry)
    return out


def dictionary(local, limit):
    tables = {}
    for (table,) in local.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        names = [row[1] for row in local.execute(f"PRAGMA table_info({table})")]
        rows = local.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        if table == "students":
            labels = {**campus_profiles.LABELS, **campus_profiles.ROSTER_FIELDS, **OWN_LABELS}
            tables[table] = {"名称": "学生名册", "编排": "一名学生一行，只含本院在读学生", "行数": rows, "字段": {
                name: column(local, table, name, labels.get(name, name), OWN_NOTES.get(name, ""), limit)
                for name in names}}
        elif table == "records":
            tables[table] = {"名称": "学生成长记录", "编排": "一条记录一行，按 person_id 关联学生", "行数": rows,
                             "字段": {name: column(local, table, name, RECORD_LABELS[name], RECORD_NOTES[name], limit)
                                      for name in names}}
        elif table == "contacts":
            tables[table] = {"名称": "联系方式", "编排": "一条一行，按 person_id 关联学生", "行数": rows, "字段": {
                "person_id": column(local, table, "person_id", OWN_LABELS["person_id"], OWN_NOTES["person_id"]),
                "channel": column(local, table, "channel", "类别（手机、邮箱、QQ）", "", limit),
                "value": {"名称": "联系方式", "说明": "电话、邮箱或 QQ 的具体内容"}}}
        else:
            labels = {**OWN_LABELS, **campus_analysis.FIELD_LABELS}
            tables[table] = {"名称": campus_analysis.KIND_LABELS.get(table, table), "编排": MONTHLY, "行数": rows,
                             "字段": {name: column(local, table, name, labels.get(name, name), OWN_NOTES.get(name, ""), limit)
                                      for name in names}}
    return {
        "说明": "这是本院数据库里可查询的全部数据，没有别的表。students 是名册，records 是成长记录，contacts 是联系方式，"
                "其余是按月上传的业务表。字段带「取值」的是类别字段：取值后的数字是它在库里的条数。"
                "除 amount 外各列都是文本，比较要加引号（grade='2023'），计算前先 CAST。",
        "tables": tables, "记录类别": record_kinds(local, limit), "年级概况": grades(local)}


def catalog(local):
    """The whole dictionary, narrowed until it fits what the workflow's input carries."""
    for limit in (30, 12, 5):
        schema = dictionary(local, limit)
        if len(json.dumps(schema, ensure_ascii=False)) <= DICTIONARY_LIMIT:
            break
    return schema


def terms(day):
    """This term and the previous one, as the records write them (campus_records.term_by_month)."""
    current = campus_records.term_by_month(day.year, day.month)
    year, part = int(current[:4]), current[-1]
    return {"本学期": current, "上一学期": f"{year - 1}-2" if part == "1" else f"{year}-1"}


def authorize(action, arg, function, database, trigger):
    if action == sqlite3.SQLITE_FUNCTION and function in ("load_extension", "writefile", "readfile"):
        return sqlite3.SQLITE_DENY
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def query(local, sql):
    local.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
    local.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 262144)
    local.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 80)
    sources = set()

    def track(action, arg, function, database, trigger):
        if action == sqlite3.SQLITE_READ and arg and not arg.startswith("sqlite_"):
            sources.add(arg)
        return authorize(action, arg, function, database, trigger)

    local.set_authorizer(track)
    deadline = monotonic() + 3
    local.set_progress_handler(lambda: monotonic() > deadline, 3000)
    cursor = local.execute(sql)
    if not cursor.description or not sources:
        raise sqlite3.OperationalError("需要使用实际数据表的 SELECT 查询")
    return [c[0] for c in cursor.description], cursor.fetchmany(301)


def short(value, width):
    """A value on one line, cut with an ellipsis: what the model reads and what a table cell shows."""
    text = " ".join(str(value).splitlines())
    return text[:width] + "…" if len(text) > width else text


def cell(value, width=None):
    text = short(value if value is not None else "—", width) if width else " ".join(
        str(value if value is not None else "—").splitlines())
    return escape(text).replace("|", "&#124;").replace("[", "&#91;").replace("!", "&#33;")


SHOWN = 25       # rows of each result the model reads; it is told how many the query returned
CALLS = 10       # model calls at most per question
QUERIES = 6      # of which at most so many run a query


def table(columns, rows):
    """A result as the answer shows it; a long one is cut and says so. Also whether it was cut."""
    def line(row):
        return "| " + " | ".join(map(lambda value: cell(value, 500), row)) + " |"
    lines = [line(columns), line(["---"] * len(columns))]
    size = 0
    for index, row in enumerate(rows):
        content = line(row)
        size += len(content)
        if index == 300 or size > 30000:
            lines.append(f"\n结果较长，仅展示前 {index} 行。")
            return "\n".join(lines), True
        lines.append(content)
    return "\n".join(lines), False


def numbers(text):
    """The numbers a text holds, each once, in order of appearance: ``39``, ``29.8``, ``1234``. A number is
    compared as a value, so ``0.50`` in an answer is the ``0.5`` a query returned."""
    found, digits = {}, []
    for index, char in enumerate(text):
        if "0" <= char <= "9" or (char == "." and digits and "." not in digits):
            digits.append(char)
        elif not (char == "," and digits and index + 1 < len(text) and "0" <= text[index + 1] <= "9"):
            if digits:
                number = "".join(digits).rstrip(".")
                found.setdefault(float(number), number)
            digits = []
    if digits:
        number = "".join(digits).rstrip(".")
        found.setdefault(float(number), number)
    return found


def literals(statement):
    """The text between single quotes in a statement, as SQLite reads it."""
    out, current, index = [], None, 0
    while index < len(statement):
        char = statement[index]
        if char != "'":
            if current is not None:
                current += char
        elif current is None:
            current = ""
        elif index + 1 < len(statement) and statement[index + 1] == "'":
            current += "'"
            index += 1
        else:
            out.append(current)
            current = None
        index += 1
    return out


def identified(steps):
    """The student ids and 学号 earlier results showed: a student the agent has already looked up, whom a
    later query may name by id instead of by name."""
    ids = set()
    for step in steps:
        for index, name in enumerate(step.get("columns") or []):
            if name in ("person_id", "login", "学号", "学生编号"):
                ids.update(str(row[index]) for row in step.get("rows") or [] if row[index] is not None)
    return ids


def place(text, results):
    """The answer with every 【表N】 replaced by the table of query N, in full and as the database gave it."""
    out, start, used, shown, cut = [], 0, set(), False, False
    while (at := text.find("【表", start)) >= 0 and (end := text.find("】", at)) >= 0:
        name = text[at + 2:end].strip()
        if not name.isdigit():
            break
        out.append(text[start:at])
        start = end + 1
        number = int(name) - 1
        if number in used:
            continue
        used.add(number)
        result = results[number] if 0 <= number < len(results) else None
        if result is None:
            out.append(f"（第 {name} 次查询没有成功，没有可展示的结果）")
        elif not result[1]:
            out.append(f"（第 {name} 次查询没有返回记录）")
        else:
            shown_table, was_cut = table(*result)
            shown, cut = True, cut or was_cut
            out.append("\n\n" + shown_table + "\n\n")
    out.append(text[start:])
    return "".join(out), shown, cut


def answer(request, user, question, check_session, *, cohort=None, current_question=None):
    campus_progress.report("正在读取本学院名册、成长记录和统计表")
    with closing(sqlite3.connect(":memory:")) as local:
        with campus_security.connect_as(user) as db:
            check_session(db, request, user)
            if cohort is None:
                department = snapshot(db, local)
            else:
                selected = cohort
                department = selected["department"]
                if not selected["students"]:
                    raise HTTPException(404, "当前范围没有学生")
        schema = catalog(local) if cohort is None else campus_cohort.prepare(local, cohort)
        day = campus_store.today()
        payload = {"task": "college_sql", "question": question[:2000], "today": str(day),
                   "terms": terms(day), "schema": schema, "steps": []}
        # The agent decides what to query and reads each result before the next step; the platform runs
        # every query here, on this request's copy, and is the one that puts a table into the answer.
        results, mismatches = [], 0
        for call in range(CALLS):
            campus_progress.report("正在理解问题并查询本院数据" if not any(r and r[1] for r in results)
                                   else "正在核对查询结果并整理答复")
            try:
                plan, _ = campus_intake.run_workflow(
                    payload, api_key=os.environ["DIFY_QUESTION_ROUTER_KEY"], schema_only=True)
            except (campus_intake.IntakeUnavailable, campus_intake.IntakeRejected, campus_intake.IntakeTimedOut) as error:
                raise HTTPException(502, "本院查询工作流未完成，无法给出答复。") from error
            sql = plan.get("sql", "").strip()
            if sql and len(results) < QUERIES:
                target = plan.get("target", "").strip()
                if target and (target not in question or not (
                        any(target in literal for literal in literals(sql))
                        or any(ident in sql for ident in identified(payload["steps"])))):
                    # Asked about one student by name or 学号, and the query does not use what the question
                    # says (「王小明」 was searched as '王明'): it is not run, and the model is told.
                    payload["feedback"] = {"message": "target 与问题或 SQL 不一致：点名的学生要按问题里的写法原样用在 SQL 条件里。",
                                           "target": target}
                    mismatches += 1
                    if mismatches < 3:
                        continue
                    with campus_security.connect_as(user) as db:
                        check_session(db, request, user)
                    return {"mode": "statistics", "status": "clarify", "sources": [],
                            "answer": f"没能按问题里的「{cell(target)}」完成查询，请确认姓名或学号后再问一次。"}
                step = {"n": len(results) + 1, "purpose": plan.get("purpose", ""), "sql": sql}
                try:
                    columns, rows = query(local, sql)
                except sqlite3.Error as error:
                    step["error"] = str(error)[:180]
                    results.append(None)
                else:
                    results.append((columns, rows))
                    step.update(columns=columns, 行数=len(rows) if len(rows) <= 300 else "超过 300",
                                rows=[[short(value, 80) if value is not None else None for value in row]
                                      for row in rows[:SHOWN]])
                payload["steps"].append(step)
                if len(results) == QUERIES:
                    payload["feedback"] = {"last_call": True}
                elif set(payload.get("feedback", {})) & {"unverified", "message"}:
                    payload.pop("feedback")     # the reminder was acted on: a query ran, the next answer is checked afresh
                continue
            if cohort is not None and not any(r and r[1] for r in results) and not plan.get("clarify"):
                payload["feedback"] = {"message": "先查询当前范围的真实数据，再分析。"}
                continue
            if plan.get("clarify") and not plan.get("answer"):
                with campus_security.connect_as(user) as db:
                    check_session(db, request, user)
                return {"mode": "statistics", "status": "clarify", "answer": cell(plan["clarify"]), "sources": []}
            text = plan.get("answer", "").strip()
            if not text:
                if call == CALLS - 1:
                    break
                payload["feedback"] = {"message": "没有收到查询、答复或追问，请按三种输出之一回答。"}
                continue
            # Every number in the answer has to be one the queries returned (or the schema counts); a
            # ratio or total the model worked out in its head is sent back once to be computed by SQL.
            known = numbers((current_question or payload["question"])[:2000] + " " + payload["today"] + " ".join(payload["terms"].values())
                            + json.dumps(payload["schema"], ensure_ascii=False))
            for result in results:
                if result:
                    known.update(numbers(str(len(result[1])) + "".join(
                        " " + str(value) for row in result[1] for value in row if value is not None)))
            missing = [known_text for value, known_text in numbers(text + plan.get("basis", "")).items()
                       if value not in known]
            if missing and "unverified" not in payload.get("feedback", {}):
                payload["feedback"] = {"unverified": missing[:30]}
                continue
            with campus_security.connect_as(user) as db:
                check_session(db, request, user)
            if cohort is not None and missing:
                raise HTTPException(502, "分析中的数字未通过核对，请重新分析。")
            body, shown, cut = place(text, results)
            if missing:
                body += "\n\n> 注：答复中的 " + "、".join(cell(number) for number in missing[:30]) + " 未能与查询结果核对。"
            status = ("partial" if missing or cut else "answered") if shown or any(
                r and r[1] for r in results) else "no_evidence"
            return {"mode": "statistics", "status": status, "sources": [], "answer": "\n\n".join(filter(None, [
                f"**{cell(department)}**" + (f"　{cell(plan['basis'])}" if plan.get("basis") else ""), body]))}
        # No answer came: what the queries did return is shown as it is, under each query's purpose.
        parts = []
        for step, result in zip(payload["steps"], results):
            if result and result[1]:
                shown, cut = table(*result)
                parts.append((f"**{cell(step['purpose'])}**\n\n" if step["purpose"] else "") + shown)
        if not parts:
            raise HTTPException(502, "未能完成本院数据查询，请换个说法再试。")
        with campus_security.connect_as(user) as db:
            check_session(db, request, user)
        return {"mode": "statistics", "status": "partial", "sources": [], "answer": "\n\n".join(
            [f"**{cell(department)}**　查询结果未经整理", *parts])}
