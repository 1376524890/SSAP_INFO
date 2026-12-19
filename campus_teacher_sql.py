"""Request-local SQL tool. Only fixed statements touch the signed PostgreSQL connection."""
from contextlib import closing
from html import escape
import json
import os
import sqlite3
from time import monotonic

from fastapi import HTTPException

import campus_analysis
import campus_intake
import campus_profiles
import campus_progress
import campus_security
import campus_store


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


def catalog(local):
    tables = {}
    for name, ddl in local.execute("SELECT name,sql FROM sqlite_master WHERE type='table'"):
        tables[ddl] = local.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
    return {
        "tables_with_counts": tables,
        "records": dict(local.execute("SELECT field,count(*) FROM records GROUP BY field")),
        "periods": {name: local.execute(f"SELECT DISTINCT period FROM {name} ORDER BY period DESC LIMIT 36").fetchall()
                    for name in campus_analysis.FIELDS},
        "terms": [r[0] for r in local.execute("SELECT DISTINCT term FROM records ORDER BY term DESC LIMIT 30")],
        "cohorts": local.execute("""SELECT DISTINCT grade,admission_year,substr(expected_graduation_date,1,4)
                                   FROM students LIMIT 40""").fetchall(),
        "record_labels": {k: v for k, v in campus_profiles.ALL_KINDS.items() if k not in ("contact", "roster", "activities")},
        "student_labels": campus_profiles.ROSTER_FIELDS,
        "sheets": campus_analysis.KIND_LABELS,
        "attributes": [r[0] for r in local.execute(
            "SELECT DISTINCT j.key FROM records,json_each(records.attrs) j LIMIT 60")],
    }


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


def cell(value):
    text = str(value if value is not None else "—")
    return escape(" ".join(text.splitlines())).replace("|", "&#124;").replace("[", "&#91;").replace("!", "&#33;")


def render(department, basis, columns, rows):
    def line(row):
        return "| " + " | ".join(map(cell, row)) + " |"
    lines = [f"**{cell(department)}**　{cell(basis)}", ""]
    status = "answered" if rows else "no_evidence"
    if not rows:
        lines.append("本院已入库数据中没有匹配记录，无法据此认定实际发生次数为零。")
    else:
        lines.extend([line(columns), line(["---"] * len(columns))])
        size = 0
        for index, row in enumerate(rows):
            content = line(row)
            size += len(content)
            if index == 300 or size > 30000:
                status = "partial"
                lines.append(f"\n结果较长，仅展示前 {index} 行。")
                break
            lines.append(content)
    return {"mode": "statistics", "status": status,
            "sources": [], "answer": "\n".join(lines)}


def answer(request, user, question, check_session):
    campus_progress.report("正在读取本学院名册、成长记录和统计表")
    with closing(sqlite3.connect(":memory:")) as local:
        with campus_security.connect_as(user) as db:
            check_session(db, request, user)
            department = snapshot(db, local)
        payload = {"task": "college_sql", "question": question[:2000], "today": str(campus_store.today()),
                   "schema": catalog(local)}
        for attempt in range(3):
            campus_progress.report("正在根据实际字段编写查询" if not attempt else "正在核对筛选条件并重新查询")
            try:
                plan, _ = campus_intake.run_workflow(
                    payload, api_key=os.environ["DIFY_QUESTION_ROUTER_KEY"], schema_only=True)
            except (campus_intake.IntakeUnavailable, campus_intake.IntakeRejected, campus_intake.IntakeTimedOut) as error:
                raise HTTPException(502, "本院查询工作流未完成，无法确认统计结果。") from error
            if plan.get("clarify"):
                return {"mode": "statistics", "status": "clarify", "answer": cell(plan["clarify"]), "sources": []}
            sql = plan.get("sql", "").strip()
            if not sql:
                raise HTTPException(502, "工作流没有生成查询，请检查问题分流工作流版本。")
            try:
                columns, rows = query(local, sql)
            except sqlite3.Error as error:
                payload["feedback"] = {"sql": sql, "error": str(error)[:180]}
                continue
            # COUNT over an empty join still returns one row.
            if not attempt and (not rows or (len(rows) == 1 and all(v in (None, 0) for v in rows[0]))):
                payload["feedback"] = {"sql": sql, "empty": True}
                continue
            with campus_security.connect_as(user) as db:
                check_session(db, request, user)
            return render(department, plan.get("basis", ""), columns, rows)
        raise HTTPException(502, "未能执行有效的本院查询，无法确认统计结果。")
