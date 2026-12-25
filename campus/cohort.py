"""Teacher dashboard and the limited, anonymous tables used by its analyst."""
import sqlite3

from fastapi import HTTPException

import campus.portrait as campus_portrait
import campus.security as campus_security


def read(db, grade="", classroom="", *, statuses=False):
    actor = campus_security.current_principal(db)
    if not actor or actor["role"] != "teacher" or not actor["department"]:
        raise HTTPException(403, "请核实教师所属学院")
    roster = {}
    for uid, login, name, info, details in db.execute("SELECT * FROM ssap_college_roster() ORDER BY login"):
        year = info.get("grade") or "未登记年级"
        group = info.get("class_name") or "未登记班级"
        if (grade and year != grade) or (classroom and group != classroom):
            continue
        roster[uid] = dict(login=login, name=name, grade=year, classroom=group,
                           major=info.get("major") or "", records=[])
    for uid, field, term, count in db.execute("""
        SELECT person_id,field,term,count(*) FROM campus_student_records
        WHERE person_id=ANY(%s::bigint[]) AND field=ANY(%s)
        GROUP BY person_id,field,term ORDER BY term,field
        """, (list(roster), list(campus_portrait.FIELDS))):
        label = term if campus_portrait.TERM.fullmatch(term or "") else "学期待核实"
        roster[uid]["records"].append((field, label, count))
    if statuses:
        for uid, state, changed, generated in db.execute(
                "SELECT person_id,state,data_updated_at,generated_at FROM ssap_portrait_status()"):
            if uid in roster:
                roster[uid].update(state=state, changed=changed.isoformat(),
                                   generated=generated.isoformat() if generated else None)
    return dict(department=actor["department"], fields=campus_portrait.FIELDS, students=list(roster.values()))


def prepare(local, cohort):
    local.execute("PRAGMA temp_store=MEMORY")
    local.execute("CREATE TABLE students(person_id INTEGER PRIMARY KEY,grade TEXT,class_name TEXT,major TEXT)")
    local.execute("CREATE TABLE records(person_id INTEGER,field TEXT,term TEXT,n INTEGER)")
    for index, student in enumerate(cohort["students"], 1):
        local.execute("INSERT INTO students VALUES (?,?,?,?)",
                      (index, student["grade"], student["classroom"], student["major"]))
        local.executemany("INSERT INTO records VALUES (?,?,?,?)",
                          ((index, *row) for row in student["records"]))
    local.commit()
    local.execute("PRAGMA query_only=ON")
    local.setconfig(sqlite3.SQLITE_DBCONFIG_DQS_DML, False)
    return {"skill": "cohort_portrait", "students": "当前范围每人一行，person_id 为临时关联编号，grade 年级，class_name 班级，major 专业",
            "records": "每人每学期每类别一行，person_id 关联编号，field 类别，term 学期，n 记录条数",
            "类别": cohort["fields"], "人数": len(cohort["students"])}
