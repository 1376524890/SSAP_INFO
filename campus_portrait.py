"""Teacher growth portraits. Identifiers and verbatim records stay in the authorized response."""
from collections import Counter, defaultdict
from decimal import Decimal
import os
import re

from fastapi import HTTPException

import campus_intake
import campus_progress

FIELDS = {
    "grades": "课程成绩", "credits": "学分", "courses": "选课", "research": "科研",
    "competitions": "竞赛", "awards": "荣誉", "student_work": "学生工作", "practice": "实践",
}
INTENT = re.compile(r"成长画像|个人画像|学生画像|发展画像|成长轨迹|成长历程|成长分析|综合画像|成长情况|发展轨迹|成长变化")
# Only these descriptors can cross the workflow boundary. No free text from uploaded files.
TAGS = {
    "awards": ("全面发展奖学金", "德育优秀奖学金", "国家奖学金", "一等奖学金", "二等奖学金", "三等奖学金", "优秀学生干部"),
    "research": ("论文", "课题", "专利", "立项", "结题", "初稿", "发表"),
    "competitions": ("报名", "初赛", "决赛", "一等奖", "二等奖", "三等奖", "团队"),
    "student_work": ("班长", "班委", "社团", "学生会"),
    "practice": ("实习", "社会实践", "志愿服务"),
}
DESCRIPTORS = {
    "角色": ("队长", "队员", "负责人", "成员", "项目负责人", "团队成员"),
    "类型": ("论文", "期刊论文", "会议论文", "课题", "专利", "发明专利", "软件著作权"),
    "课程性质": ("必修", "选修", "专业必修", "专业选修", "公共必修"),
    "级别": ("国家级", "省级", "市级", "校级", "院级"),
    "获奖等级": ("一等奖", "二等奖", "三等奖", "特等奖", "优秀奖"),
    "评价": ("优秀", "良好", "合格", "通过"),
}
TERM = re.compile(r"20\d{2}-[12]")


def plan(question):
    match = INTENT.search(question)
    if not match:
        return None
    focus = []
    for pattern, topic in (("成绩|学分|学业|课程", "学业进展"), ("科研|论文|课题", "科研经历"),
                           ("竞赛|比赛", "竞赛经历"), ("获奖|奖学金|荣誉", "荣誉表彰"),
                           ("实践|实习", "实践经历"), ("学生工作|班委", "学生工作"),
                           ("最近|近期|最新", "最近一个有记录的学期")):
        if re.search(pattern, question):
            focus.append(topic)
    login = re.search(r"学号[为是：:\s]*([A-Za-z0-9_.-]{1,64})", question)
    if login:
        target = {"login": login[1]}
    else:
        before, after = question[:match.start()], question[match.end():]
        text = re.sub(r"\s+", "", before)
        text = re.sub(r"(?:最近|近期|最新|历年|在校期间|大学期间|近几年)的?$", "", text)
        text = re.sub(r"^(?:请|帮我|为|给|生成|看看|查看|查询|分析一下|分析|展示|整理|总结|一下|学生|同学|关于|做一份|一份|[：:])+", "", text)
        if not text:
            text = re.split(r"[，,。？！?!]", after.lstrip("：: "))[0].strip()
        text = re.sub(r"(?:同学)?的?[，,。？！?!]*$", "", text)
        if not re.fullmatch(r"[一-鿿·]{2,12}", text) or re.search(r"全班|全院|哪些|所有|如何|怎么|我的|学生|班级", text):
            raise HTTPException(422, "请指定一名学生的姓名或学号，例如“查询学号 20230001 的成长画像”。")
        target = {"name": text}
    return {"target": target, "fields": ["roster", *FIELDS], "term": "", "portrait": True, "focus": focus}


def collect(db, uid, allowed, focus):
    if "roster" not in allowed:
        raise HTTPException(403, "没有该学生的画像查阅权限")
    profile = db.execute("SELECT ssap_roster_of(%s)", (uid,)).fetchone()[0]
    if not profile:
        raise HTTPException(403, "无法核实学生档案权限")
    basic = profile["basic"]
    info = basic.get("info") or {}
    fields = [f for f in FIELDS if f in allowed]
    records = db.execute("""
        SELECT r.term,r.field,r.item,r.value,r.attrs,b.source,b.id
        FROM campus_student_records r JOIN campus_profile_batches b ON b.id=r.batch
        WHERE r.person_id=%s AND r.field=ANY(%s)
        ORDER BY r.term,r.field,r.item""", (uid, fields)).fetchall()
    groups = defaultdict(list)
    for term, field, item, value, attrs, source, batch in records:
        attributes = {key: attrs[key] for key, allowed_values in DESCRIPTORS.items()
                      if (attrs or {}).get(key) in allowed_values}
        groups[term, field].append({"item": item, "value": value, "source": source,
                                    "batch": str(batch)[:8], "attributes": attributes, "payment": (attrs or {}).get("是否发放奖学金", "")})
    evidence, facts = [], []
    # Match repeated titles locally without sharing the actual course or project names.
    occurrences = defaultdict(set)
    for (term, field), rows in groups.items():
        for row in rows:
            if field in ("grades", "research", "competitions", "practice", "student_work") and TERM.fullmatch(term):
                occurrences[field, row["item"]].add(term)
    repeated = {key: i for i, key in enumerate((k for k, v in occurrences.items() if len(v) > 1), 1)}
    for index, ((term, field), rows) in enumerate(groups.items(), 1):
        evidence.append({"id": index, "term": term, "category": FIELDS[field], "rows": rows})
        fact = {"id": index, "学期": term if TERM.fullmatch(term) else "学期待核实",
                "类别": FIELDS[field], "记录数": len(rows)}
        admission = str((profile.get("roster") or {}).get("admission_year") or info.get("grade") or "").removesuffix("级")
        if TERM.fullmatch(term) and re.fullmatch(r"20\d{2}", admission):
            year = int(term[:4]) - int(admission) + 1
            if 1 <= year <= 8:
                fact["按入学年推算的在校学年"] = year
        descriptors = Counter(f"{k}·{v}" for row in rows for k,v in row["attributes"].items())
        if descriptors:
            fact["登记属性及条数"] = dict(descriptors)
        links = [repeated[field, r["item"]] for r in rows if (field, r["item"]) in repeated]
        if links:
            fact["跨学期同名条目编号"] = links[:30]
        tags = [tag for tag in TAGS.get(field, ()) if any(
            tag in row["item"] or tag == row["value"] for row in rows)]
        if tags:
            fact["材料关键词"] = tags
        if field == "credits":
            fact["登记学分合计"] = str(sum(Decimal(r["value"]) for r in rows))
            evidence[-1]["credits"] = float(fact["登记学分合计"])
        if field == "grades":
            scores = [Decimal(r["value"]) for r in rows if re.fullmatch(r"\d{1,3}(?:\.\d+)?", r["value"])]
            if len(scores) == len(rows) and max(scores) <= 100:
                fact["已登记数字成绩算术平均"] = str(round(sum(scores) / len(scores), 1))
                evidence[-1]["mean"] = float(fact["已登记数字成绩算术平均"])
                if len(scores) >= 3:
                    fact["数字成绩区间"] = {"低于60": sum(x < 60 for x in scores),
                                           "60至不足80": sum(60 <= x < 80 for x in scores),
                                           "80及以上": sum(x >= 80 for x in scores)}
        if field == "awards":
            fact["荣誉明细"] = [
                {"名称": row["item"], "等级": row["value"] if row["value"] in TAGS[field] else "获奖",
                 "发放说明": "明确不发放" if row["payment"] == "不发放奖学金" else "未确认"}
                for row in rows if row["item"] in TAGS[field]]
        if field == "awards" and any(r["payment"] == "不发放奖学金" for r in rows):
            fact["含明确不发放的荣誉"] = True
        facts.append(fact)
    missing = [FIELDS[f] for f in fields if not any(key[1] == f for key in groups)]
    return {"uid": uid, "focus": focus, "name": basic.get("name") or "该学生",
            "context": " · ".join(str(info[k]) for k in ("grade", "major") if info.get(k)),
            "evidence": evidence, "facts": facts, "missing": missing}


def analyse(snapshot):
    if not snapshot["facts"]:
        return None
    key = os.getenv("DIFY_GROWTH_PORTRAIT_KEY")
    if not key or not os.getenv("DIFY_CHAT_BASE_URL"):
        raise HTTPException(503, "成长画像工作流尚未部署，请检查启动配置。")
    campus_progress.report("正在结合各学期记录分析成长经历")
    try:
        proposal, _ = campus_intake.run_workflow(
            {"分组记录": snapshot["facts"], "档案暂缺": snapshot["missing"], "关注方向": snapshot["focus"]}, api_key=key, schema_only=True)
    except (campus_intake.IntakeRejected, campus_intake.IntakeTimedOut, campus_intake.IntakeUnavailable) as exc:
        raise HTTPException(502, "成长画像分析未完成，请稍后重试。") from exc
    return proposal


def render(snapshot, proposal):
    facts = snapshot["facts"]
    portrait = {k: snapshot[k] for k in ("name", "context", "evidence")}
    result = {"mode": "statistics", "sources": [], "portrait": portrait, "status": "answered"}
    if not facts:
        return dict(result, status="no_evidence", answer="目前只有基础档案，尚无可用于分析的成长记录。建议先补充近期课程成绩和学生本人参与的项目或实践经历。")
    valid = {f["id"] for f in facts}
    terms = sorted({f["学期"] for f in facts if TERM.fullmatch(f["学期"])})
    sections = []
    invalid = HTTPException(502, "成长画像缺少可核对的依据，请重新生成。")
    if not isinstance(proposal, dict):
        raise invalid
    observations = proposal.get("observations")
    if not isinstance(observations, list) or not 1 <= len(observations) <= 4:
        raise invalid
    for observation in observations:
        if not isinstance(observation, dict):
            raise invalid
        refs, text = observation.get("refs"), observation.get("text")
        if (not isinstance(refs, list) or not refs or any(type(i) is not int or i not in valid for i in refs)
                or not isinstance(text, str) or not text.strip() or len(text) > 350):
            raise invalid
        cited_terms = {fact["学期"] for fact in facts if fact["id"] in refs}
        if not set(TERM.findall(text)) <= cited_terms:
            raise invalid
        sections.append(text.strip() + " " + "".join(f"〔{i}〕" for i in dict.fromkeys(refs)))
    if len(terms) < 2:
        sections.append("目前只有一个学期的明确记录，尚无法判断跨学期变化。" if terms else "现有记录的学期待核实，暂时无法比较先后变化。")
    action = proposal.get("action")
    if not isinstance(action, str) or not action.strip() or len(action) > 180:
        raise invalid
    question = proposal.get("question")
    if not isinstance(question, str) or not question.strip() or len(question) > 180:
        raise invalid
    if re.search(r"https?://|\d{7,}|[<>\[\]]", "\n".join([*sections, action, question])):
        raise invalid
    sections.extend(["### 教师跟进建议", action.strip(), "### 可以和学生聊聊", question.strip()])
    return dict(result, answer="\n\n".join(sections))
