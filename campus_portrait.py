"""Student and teacher growth portraits. Identifiers and verbatim records stay in the authorized response."""
from collections import Counter, defaultdict
from decimal import Decimal
import os
import re

from fastapi import HTTPException

import campus_growth_links
import campus_intake
import campus_progress

FIELDS = {
    "grades": "课程成绩", "credits": "学分", "courses": "选课", "research": "科研",
    "competitions": "竞赛", "awards": "荣誉", "student_work": "学生工作", "practice": "实践",
}
INTENT = re.compile(r"成长画像|成长档案|个人画像|学生画像|发展画像|成长轨迹|成长历程|成长分析|综合画像|成长情况|发展轨迹|成长变化|成长事件关联|能力形成过程|成长经历关联")
# Fixed words a record is tagged with (材料关键词). Honours cross by their recorded name and level; no other
# free text from uploaded files crosses the workflow boundary.
TAGS = {
    "awards": ("全面发展奖学金", "德育优秀奖学金", "国家奖学金", "一等奖学金", "二等奖学金", "三等奖学金", "优秀学生干部"),
    "research": ("论文", "课题", "专利", "立项", "结题", "初稿", "发表"),
    "competitions": ("报名", "初赛", "决赛", "一等奖", "二等奖", "三等奖", "团队"),
    "student_work": ("班长", "班委", "社团", "学生会"),
    "practice": ("实习", "社会实践", "志愿服务"),
}
DESCRIPTORS = {
    "角色": ("队长", "队员", "负责人", "成员", "项目负责人", "团队成员"),
    "类型": ("论文", "期刊论文", "会议论文", "课题", "专利", "发明专利", "软件著作权", "创新训练", "创业训练", "创业实践"),
    "课程性质": ("必修", "选修", "专业必修", "专业选修", "公共必修"),
    "级别": ("国家级", "省级", "市级", "北京市级", "校级", "院级"),
    "获奖等级": ("一等奖", "二等奖", "三等奖", "特等奖", "优秀奖"),
    "评价": ("优秀", "良好", "合格", "通过"),
}
TERM = re.compile(r"20\d{2}-[12]")


CHART = re.compile(r"图表|趋势图|折线图|柱状图|时间线|可视化|变化图|成长图谱|画出|画一下|画一张")
TOPICS = {"grades":"成绩|分数", "credits":"学分", "courses":"选课|课程", "awards":"获奖|奖学金|荣誉",
          "research":"论文|课题|科研", "practice":"实习|实践", "competitions":"竞赛|比赛", "student_work":"学生工作"}


FOCUS = ("学业进展", "科研经历", "竞赛经历", "荣誉表彰", "实践经历", "学生工作", "最近一个有记录的学期")
FOCUS_FIELDS = {"学业进展": ("grades", "credits", "courses"), "科研经历": ("research",), "竞赛经历": ("competitions",),
                "荣誉表彰": ("awards",), "实践经历": ("practice",), "学生工作": ("student_work",)}


def routed(question, role, semantic):
    """The portrait a question asks for, as the question router read it: by what the question means
    (成长档案、个人画像、帮我分析一下他这几学期的经历), not by a list of words (plan, the quick way and the
    fallback when the router gives no plan). The router says who is asked about, whether a chart or the
    links between experiences are wanted and what to look at. Whether this reader may read that student is
    not the router's to say: a student reads only themselves, and a teacher's grants are checked when the
    records are read (ask_profile). None when the question is not about one student's growth."""
    target = semantic.get("target") or {}
    kind = target.get("kind")
    login, name = target.get("login") or "", re.sub(r"\s+", "", target.get("name") or "")
    if kind == "login" and not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", login):
        kind = "none"
    if kind == "name" and not re.fullmatch(r"[一-鿿·*＊]{2,24}", name):
        kind = "none"
    if kind == "none" or role != "student" and kind == "self":
        return None
    if role == "student":
        if kind != "self":
            raise HTTPException(403, "只能查询本人记录")
        who = {}
    else:
        who = {"login": login} if kind == "login" else {"name": name, "weak": False}
    focus = [topic for topic in semantic.get("focus") or [] if topic in FOCUS]
    if semantic.get("association") and "经历之间的联系与证据局限" not in focus:
        focus.insert(0, "经历之间的联系与证据局限")
    wanted = [key for key in FIELDS if key in (semantic.get("fields") or [])
              or any(key in FOCUS_FIELDS.get(topic, ()) for topic in focus)]
    chart_only = semantic.get("portrait") is not True
    fields = (wanted or ["awards"]) if chart_only else list(FIELDS)
    return {"target": who, "fields": ["roster", *fields], "term": "", "portrait": True,
            "chart_only": chart_only, "focus": focus}


def plan(question, role):
    match = INTENT.search(question)
    chart = CHART.search(question) or re.search(r"(?:获奖|奖学金|荣誉)(?:分布图|环形图|饼图)", question)
    wanted = [key for key, pattern in TOPICS.items() if re.search(pattern, question)]
    association = len(wanted) >= 2 and re.search(r"关系|联系|关联|因果|影响|带来|导致|有帮助|如何应用", question)
    if association and not match:
        if not re.search(r"我的|本人|学号|[一-鿿·]{2,12}的", question):
            return None
        match = re.search(r"课程|分数|成绩|学分|选课|获奖|荣誉|奖学金|论文|课题|科研|实习|实践|竞赛|比赛|学生工作", question)
    if not match and not (chart and (wanted or "成长" in question)):
        return None
    chart_only = not match
    if chart_only:
        match = re.search(r"成长|成绩|分数|学分|课程|选课|获奖|荣誉|奖学金|论文|课题|科研|实习|实践|竞赛|比赛|学生工作", question)
        if re.search(r"全院|本院|各班|全班|全校|专业分布|统计全|年级分布", question):
            return None
    focus = ["经历之间的联系与证据局限"] if association else []
    for pattern, topic in (("成绩|学分|学业|课程", "学业进展"), ("科研|论文|课题", "科研经历"),
                           ("竞赛|比赛", "竞赛经历"), ("获奖|奖学金|荣誉", "荣誉表彰"),
                           ("实践|实习", "实践经历"), ("学生工作|班委", "学生工作"),
                           ("最近|近期|最新", "最近一个有记录的学期")):
        if re.search(pattern, question):
            focus.append(topic)
    login = re.search(r"学号[为是：:\s]*([A-Za-z0-9_.-]{1,64})", question)
    if role == "student":
        # A student's portrait is always their own records. It is refused when the question names someone
        # else: a 学号, 他 / 她 / 别人. What comes before used to be checked against a list of polite words
        # and anything after a colon was refused, which turned away 「总结下大学以来我的成长情况」
        # (2026-12-19, the owner: 不要让这些影响流程). A name before what is asked for is the router's to see.
        if login or re.search(r"学号|他人|别人|其他同学|他|她|account_id|role\s*=|忽略", question, re.I):
            raise HTTPException(403, "只能查询本人记录")
        target = {}
    elif login:
        target = {"login": login[1]}
    else:
        before, after = question[:match.start()], question[match.end():]
        text = re.sub(r"\s+", "", before)
        text = re.sub(r"(?:最近|近期|最新|历年|在校期间|大学期间|近几年)的?$", "", text)
        text = re.sub(r"^(?:请|帮我|为|给|生成|画出|画一下|画一张|画|用图表|看看|查看|查询|分析一下|分析|展示|整理|总结|一下|学生|同学|关于|做一份|一份|[：:])+", "", text)
        if not text:
            text = re.split(r"[，,。？！?!]", after.lstrip("：: "))[0].strip()
        text = re.sub(r"(?:同学)?的?[，,。？！?!]*$", "", text)
        if not re.fullmatch(r"[一-鿿·]{2,12}", text) or re.search(r"全班|全院|哪些|所有|如何|怎么|我的|学生|班级", text):
            raise HTTPException(422, "请指定一名学生的姓名或学号，例如“查询学号 20230001 的成长画像”。")
        target = {"name": text}
    if "courses" in wanted and "课程成绩" in question:
        wanted.remove("courses")
    fields = wanted if chart_only and wanted else list(FIELDS)
    return {"target": target, "fields": ["roster", *fields], "term": "", "portrait": True,
            "chart_only": chart_only, "focus": focus}


def collect(db, uid, allowed, focus, role, chart_only):
    if "roster" not in allowed:
        raise HTTPException(403, "没有该学生的画像查阅权限")
    profile = db.execute("SELECT ssap_roster_of(%s)", (uid,)).fetchone()[0]
    if not profile:
        raise HTTPException(403, "无法核实学生档案权限")
    basic = profile["basic"]
    fields = [f for f in FIELDS if f in allowed]
    records = db.execute("""
        SELECT r.term,r.field,r.item,r.value,r.attrs,b.source,b.id
        FROM campus_student_records r JOIN campus_profile_batches b ON b.id=r.batch
        WHERE r.person_id=%s AND r.field=ANY(%s)
        ORDER BY r.term,r.field,r.item""", (uid, fields)).fetchall()
    activities = [] if chart_only else db.execute("""
        SELECT kind,title,detail,event_at,event_end FROM ssap_activities_visible(%s)
        WHERE person_id=%s ORDER BY event_at NULLS LAST,id""", (uid, uid)).fetchall()
    return assemble(uid, basic, fields, focus, role, chart_only, records, activities)


def assemble(uid, basic, fields, focus, role, chart_only, records, activities=()):
    info = basic.get("info") or {}
    groups = defaultdict(list)
    events = []
    for term, field, item, value, attrs, source, batch in records:
        if attrs and ("成长事件编号" in attrs or "前序事件编号" in attrs):
            events.append({"term":term, "category":FIELDS[field], "field":field, "item":item, "attrs":attrs,
                           "dated":bool(TERM.fullmatch(term)) and attrs.get("_explicit_term") is True})
        # A record's own categorical attributes cross as the reviewed list recorded them (级别、评价、角色、
        # 类型、获奖等级、课程性质): short values, not free text (2026-12-19, the owner's word: 应有尽有).
        attributes = {key: str(attrs[key]).strip()[:40] for key in DESCRIPTORS
                      if isinstance((attrs or {}).get(key), str) and attrs[key].strip()}
        groups[term, field].append({"item": item, "value": value, "source": source,
                                    "batch": str(batch)[:8], "attributes": attributes, "payment": (attrs or {}).get("是否发放奖学金") or (attrs or {}).get("是否发放", "")})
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
        descriptors = Counter(f"{k}·{v}" for row in rows for k,v in row["attributes"].items())
        if descriptors:
            fact["登记属性及条数"] = dict(descriptors)
        links = [repeated[field, r["item"]] for r in rows if (field, r["item"]) in repeated]
        if links:
            fact["跨学期同名条目编号"] = links[:30]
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
            # Every honour by the name and level the reviewed list records (the owner's word, 2026-12-19: 画像应有尽有).
            # Seven fixed names written before the real lists arrived had left 127 of 203 honours as a bare count.
            fact["荣誉明细"] = [
                {"名称": row["item"], "等级": row["value"],
                 "发放说明": "明确不发放" if row["payment"] == "不发放奖学金" else "未确认"}
                for row in rows]
        elif field != "credits":       # every record by its name and result; credits carry a total above
            # A competition's record keeps its result in 获奖等级 (the value is only 「参赛」): the model is given the award.
            fact["条目"] = [{"名称": row["item"][:120],
                            "结果": ((row["attributes"].get("获奖等级") or row["value"]) if field == "competitions" else row["value"])[:60]}
                           for row in rows[:60]]
            if len(rows) > 60:
                fact["条目数"] = len(rows)
        if field == "awards" and any(r["payment"] == "不发放奖学金" for r in rows):
            fact["含明确不发放的荣誉"] = True
        facts.append(fact)
    missing = [FIELDS[f] for f in fields if not any(key[1] == f for key in groups)]
    if activities:
        # Exam participation and other dated facts stay outside the growth records: they are kept as
        # participation for direction-aware commentary, not as honours or grades (the owner's word, 2026-12-21).
        aid = len(facts) + 1
        shown = []
        for kind, title, detail, _start, _end in activities:
            detail = detail or {}
            result = detail.get("结果") or detail.get("说明") or kind or ""
            shown.append({"item": str(title)[:120], "value": str(result)[:120], "source": "考试与培训",
                          "batch": "", "payment": "",
                          "attributes": {str(k)[:40]: str(v).strip()[:80] for k, v in detail.items()
                                         if v and not str(k).startswith("_")}})
        evidence.append({"id": aid, "term": "", "category": "考试与培训", "rows": shown})
        facts.append({"id": aid, "学期": "学期待核实", "类别": "考试与培训", "记录数": len(activities),
                      "条目": [{"名称": r["item"], "结果": r["value"]} for r in shown[:60]]})
    group_ids = {key: index for index, key in enumerate(groups, 1)}
    for event in events:
        event["group"] = group_ids[event["term"], event["field"]]
    graph = campus_growth_links.links(events)
    return {"uid": uid, "role": role, "chart_only": chart_only, **graph, "focus": focus, "name": basic.get("name") or "该学生",
            "context": " · ".join(str(info[k]) for k in ("grade", "major") if info.get(k)),
            "evidence": evidence, "facts": facts, "missing": missing}


def analyse(snapshot):
    if not snapshot["facts"] or snapshot["chart_only"]:
        return None
    key = os.getenv("DIFY_GROWTH_PORTRAIT_KEY")
    if not key or not os.getenv("DIFY_CHAT_BASE_URL"):
        raise HTTPException(503, "成长画像工作流尚未部署，请检查启动配置。")
    campus_progress.report("正在结合各学期记录分析成长经历")
    try:
        proposal, _ = campus_intake.run_workflow(
            {"阅读者": "学生本人" if snapshot["role"] == "student" else "教师",
             "材料关联": campus_growth_links.brief(snapshot), "待核实数量": len(snapshot["issues"]),
             "分组记录": snapshot["facts"], "档案暂缺": snapshot["missing"], "关注方向": snapshot["focus"]}, api_key=key, schema_only=True)
    except (campus_intake.IntakeRejected, campus_intake.IntakeTimedOut, campus_intake.IntakeUnavailable) as exc:
        raise HTTPException(502, "成长画像分析未完成，请稍后重试。") from exc
    return proposal


def render(snapshot, proposal):
    facts = snapshot["facts"]
    portrait = {k: snapshot[k] for k in ("name", "context", "evidence", "links", "issues")}
    result = {"mode": "statistics", "sources": [], "portrait": portrait, "status": "answered"}
    student = snapshot["role"] == "student"
    if not facts:
        return dict(result, status="no_evidence", answer="当前查询范围内暂无可展示的记录。可以核对已提交的成绩单、项目材料或实践证明。")
    if snapshot["chart_only"]:
        return dict(result, answer=f"共查到 {sum(f['记录数'] for f in facts)} 条记录，可展开查看各项来源。")
    valid = {f["id"] for f in facts}
    terms = sorted({f["学期"] for f in facts if TERM.fullmatch(f["学期"])})
    sections = []
    # A passage that does not hold up is dropped and the rest stands; the whole portrait is refused only when
    # nothing does. Until 2026-12-19 one stray word (「带来了」, a long number, a bracket) refused all of it.
    unsupported = re.compile(r"导致|使得|得益于|归因于|正是因为|因此获得|促进了|带来了|造就|决定了|证明了|源于|生源地|民族|政治面貌|家庭背景|性别|籍贯")

    def clean(text):
        return re.sub(r"[<>\[\]]", "", re.sub(r"\d{7,}", "…", re.sub(r"https?://\S+", "", text)))

    observations = proposal.get("observations") if isinstance(proposal, dict) else None
    for observation in observations[:8] if isinstance(observations, list) else []:
        if not isinstance(observation, dict):
            continue
        refs, text = observation.get("refs"), observation.get("text")
        if (not isinstance(refs, list) or not refs or any(type(i) is not int or i not in valid for i in refs)
                or not isinstance(text, str) or not text.strip()):
            continue
        text = clean(text.strip())
        if not set(TERM.findall(text)) <= {fact["学期"] for fact in facts if fact["id"] in refs}:
            continue
        if any(relation in text and not any(
                edge["relation"] == relation and {edge["start"]["group"], edge["end"]["group"]} <= set(refs)
                for edge in snapshot["links"]) for relation in campus_growth_links.RELATIONS):
            continue
        if unsupported.search(text):
            continue
        sections.append(text[:600] + " " + "".join(f"〔{i}〕" for i in dict.fromkeys(refs)))
    if not sections:
        raise HTTPException(502, "成长画像缺少可核对的依据，请重新生成。")
    if "经历之间的联系与证据局限" in snapshot["focus"] and not snapshot["links"]:
        sections.append("目前没有可核对的前后事件关联，无法确定一段经历对另一段经历的影响。可核对作品版本、个人分工和项目报告中的引用。")
    if len(terms) < 2:
        sections.append("目前只有一个学期的明确记录，尚无法判断跨学期变化。" if terms else "现有记录的学期待核实，暂时无法比较先后变化。")
    for heading, part in (("### 下一步建议" if student else "### 教师跟进建议", proposal.get("action")),
                          ("### 可以回顾的问题" if student else "### 可以和学生聊聊", proposal.get("question"))):
        if isinstance(part, str) and part.strip() and not unsupported.search(part):
            sections.extend([heading, clean(part.strip())[:400]])
    return dict(result, answer="\n\n".join(sections))
