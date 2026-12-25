"""Review payload shared by the Dify Code nodes and the platform timeout path."""
from datetime import date
import re

CATEGORIES = {
    "政策": "政策", "规章制度": "政策", "办法": "政策", "办事指引": "办事指引",
    "办事指南": "办事指引", "办理指南": "办事指引", "活动": "活动",
    "就业实习": "就业实习", "就业": "就业实习", "实习": "就业实习",
    "新闻": "新闻", "学工数据": "学工数据", "学生信息": "学生信息",
    "工作资料": "工作资料", "教师工作": "工作资料", "官方入口": "官方入口",
    "通用知识": "通用知识", "学校概况": "通用知识", "学院概况": "通用知识", "师资": "通用知识", "书目": "通用知识",
}

def parse_date(value):
    match = re.search(r"(\d{4})(?:年|[-/.])(\d{1,2})(?:月|[-/.])(\d{1,2})日?", str(value or ""))
    if match:
        try:
            return date(*(int(part) for part in match.groups())).isoformat()
        except ValueError:
            return ""
    return ""


# The publishing date and the collection date are different facts. A page that carries no date
# (department introductions, staff pages, evergreen notices) is in effect for as long as it is
# published, so it takes this date rather than the day the crawler happened to read it.
LONG_EFFECTIVE = "0001-01-01"

# The school's own operations: what it buys, builds and hires, and how it reports on itself. None
# of it bears on a student's development, so it is work information for teachers whatever the
# information Agent called it. The Agent had no shelf for it and said so (2026-12-15, the main
# site's pages: 「采购结果公示不属于学工数据/通用知识/学生信息口径…请教师核对是否应另设类别」),
# and filed most of it as 学工数据, which students search.
OPERATIONS = re.compile(
    r"采购|招标|中标|成交公告|成交结果|比选|磋商|询价|废标|流标|单一来源|单一性|自采|项目结果公示"
    r"|遴选结果|遴选公告|人才招聘拟录用|拟录用人选|编制外用工|事业编制外|人才引进计划"
    r"|信息公开工作.{0,6}报告|职工子女")
WORK_INFORMATION = "采购、招标、人事等学校行政运转信息，与学生发展无关，归入工作资料"
# A post the school is hiring for is employment information like any other, whoever the department
# is: its 行政管理岗招聘启事 is not a procurement notice.
VACANCY = re.compile(r"岗位招聘|招聘启事|招收")


def work_information(title):
    """Whether a page with this title is the school's operational business, which is 工作资料."""
    return bool(OPERATIONS.search(title or "")) and not VACANCY.search(title or "")


def ticket_payload(intake, decision, result, run_id, *, failure=""):
    """Keep verified fields on an incomplete run. Approval requires teacher confirmation, or — for
    a collected page the information Agent judged worth filing — the platform's own."""
    metadata = decision["metadata"]
    title = str(result.get("title") or metadata["title"] or intake["document"]).strip()[:180]
    category = metadata["category"] or result.get("category")
    audience = metadata["audience"] or result.get("audience")
    flags = list(result.get("quality_flags") or [])
    summary = str(result.get("summary") or "")
    search_summary = str(result.get("search_summary") or "")
    keywords = [word.strip() for word in result.get("keywords") or [] if 2 <= len(word.strip()) <= 80]
    if result.get("extraction_ok"):
        if len(summary) < 20:
            flags.append("资料摘要不完整")
        if not 60 <= len(search_summary) <= 240:
            flags.append("检索摘要须为 60 至 240 个字符")
        if not 5 <= len(keywords) <= 12:
            flags.append("检索关键词须为 5 至 12 个")
    inadequate_enrichment = bool(result.get("extraction_ok") and (
        len(summary) < 20 or not 60 <= len(search_summary) <= 240 or not 5 <= len(keywords) <= 12))

    location = intake.get("location") or metadata["location"] or result.get("location")
    effective = metadata["effective_on"] or parse_date(intake.get("effective_on")) or parse_date(result.get("effective_on"))
    expires = metadata["expires_on"] or parse_date(intake.get("expires_on")) or parse_date(result.get("expires_on"))
    first, last = event_window(intake["document_text"])
    activity = intake.get("activity_at") or (first if "T" in first else "") or result.get("activity_at")
    activity_end = intake.get("activity_end_at") or (last if "T" in last and last != first else None)
    usefulness = result.get("usefulness")
    if usefulness not in ("temporary", "durable", "uncertain"):
        usefulness = "uncertain"
    # Only pages whose value is unclear go to a reviewer by hand. The Agent reads the page and
    # says whether it is worth a student's or a teacher's query (core), does not belong (off_topic)
    # or could not be placed (related). Every page is filed; the ticket says which, and the queue
    # shows the suggestion.
    relevance = result.get("relevance") if result.get("relevance") in ("core", "related", "off_topic") else ""
    if work_information(title):
        category, audience = "工作资料", "teacher"
        # Worth filing for teachers. Only the Agent's own answer may be corrected: when its run
        # was interrupted the page stays unjudged, for a person to decide.
        if not failure:
            relevance = "core"
        flags.append(WORK_INFORMATION)
    incomplete = bool(failure or inadequate_enrichment or not result.get("extraction_ok") or audience not in ("student", "teacher", "all")
                      or category not in CATEGORIES.values() or category == "活动" and not (activity and location))
    if category == "活动" and not (activity and location):
        flags.append("活动缺少开始时间或地点")
    if incomplete:
        flags.append(failure or "信息 Agent 整理不完整，请核对并补充资料字段")
    if relevance == "off_topic":
        flags.append("与来源职责无关，建议不予收录")
    elif relevance == "related":
        flags.append("未能判断是否值得收录，请教师核对")
    if not effective:
        flags.append("正文未标明发布或生效日期，按长期有效收录")
        effective = LONG_EFFECTIVE
    if expires and effective and expires < effective:
        flags.append("失效日期早于生效日期，请核对")
        expires = None
        incomplete = True
    if category not in CATEGORIES.values() or category == "活动" and not (activity and location):
        # The Agent could not place the page. Default by who it is for, not to the teacher-only shelf:
        # a student's notice filed as 工作资料 is invisible to students, and the queue would show the
        # label as if it were a judgement. The flag tells the reviewer the category is a placeholder.
        category = "学工数据" if audience in ("student", "all") and not intake.get("position") else "工作资料"
        flags.append(f"类别未能识别，暂按适用对象归入{category}，请核对类别")
    if category in ("工作资料", "学生信息") or intake.get("position") or audience not in ("student", "teacher", "all"):
        audience = "teacher"
    confidence = result.get("relation_confidence")
    if confidence not in ("high", "medium", "low"):
        confidence = decision["relation_confidence"]
    relation = result.get("relation") or decision["relation"]
    if relation not in ("new_material", "new_version", "supersede_pending"):
        relation = decision["relation"]
    if confidence == "low":
        relation = "new_material"
    data = {key: intake[key] for key in ("source_id", "document", "version", "source_url", "document_text",
                                         "position", "is_synthetic") if key in intake}
    data.update(run_id=run_id, usefulness=usefulness, title=title, category=category, audience=audience,
                effective_on=effective, expires_on=expires or None,
                activity_at=activity if category == "活动" else None,
                activity_end_at=activity_end if category == "活动" and activity else None,
                location=location[:300] if location else None,
                summary=summary[:400], search_summary=search_summary[:400],
                keywords=keywords[:20] or [title[:80] if len(title) >= 2 else "待补充"],
                aliases=(result.get("aliases") or [])[:20], entities=(result.get("entities") or [])[:40],
                quality_flags=flags[:40], extraction_ok=not incomplete,
                source_verification=str(result.get("source_verification") or "登记来源已核对，发布出处待教师确认")[:400],
                extraction_notes=str(result.get("extraction_notes") or "")[:1000],
                extraction_confidence="low" if incomplete else (result.get("extraction_confidence") if result.get("extraction_confidence") in ("high", "medium", "low") else "medium"),
                relation=relation, compared_with=None if relation == "new_material" else decision["compared_with"],
                comparison_base_id=decision["compared_with"], effective_conflict=decision["effective_conflict"],
                relation_confidence=confidence, relation_reason=str(result.get("relation_reason") or "")[:1000],
                relevance=relevance, changes=decision["changes"])
    return data


def document_deadline(body):
    """Only use full dates attached to a deadline or submission instruction."""
    stamp = r"(\d{4}(?:年|[-./])\d{1,2}(?:月|[-./])\d{1,2}日?)"
    clock = r"(?:\s*(?:上午|下午|晚上)?\d{1,2}(?:[:：]\d{2}|时(?:\d{1,2}分)?))?"
    dates = set()
    for line in body.splitlines():
        line = re.sub(r"[ \t　]", "", line)
        for pattern in (
            r"(?:有效期至|有效期截至|截止(?:日期|时间)?(?:为|至)?|截至日期|延期至|延长至)[：:]?" + stamp,
            stamp + clock + r"(?:截止|到期|失效)",
            r"(?:请于|请在|须于|应于|于|在)?" + stamp + clock +
            r"(?:之)?前[，,]?(?:将|完成|提交|报名|申请|申报|投递|发送|报送|上传|缴费|递交|交至|办理)",
            r"(?:报名|申请|申报|投递|有效)(?:时间|日期|期限|期)?[：:]?(?:自)?"
            r"(?:即日|即日起|\d{4}年\d{1,2}月\d{1,2}日)?(?:至|到|—)" + stamp,
        ):
            for match in re.finditer(pattern, line):
                if value := parse_date(match[1]):
                    dates.add(value)
    return next(iter(dates)) if len(dates) == 1 else ""


def event_window(body):
    """Return documented local start and last participation time, without inventing a duration."""
    windows = []
    for raw in body.splitlines():
        line = re.sub(r"[ \t　]", "", raw)
        # 「会期：2026年9月22日」「举行时间：…」 — the labelled event date, not a deadline.
        label = re.search(r"(?:讲座|讲坛|论坛|报告会?|宣讲会?|会议|研讨会|活动|培训|比赛|考试|开讲|举办|开幕|演出|答辩)时间[：:为]|^(?:会期|考试时间|举行时间|举办时间|活动时间|会议时间|日程)[：:]", line)
        if not label:
            continue
        line = line[label.end():]
        dates = re.findall(r"\d{4}(?:年|[-./])\d{1,2}(?:月|[-./])\d{1,2}日?", line)
        if not dates or not all(parse_date(d) for d in dates):
            continue
        days = [parse_date(d) for d in dates]
        # Do not attribute a later day's end to the first day of an abbreviated range.
        if len(days) == 1 and re.search(r"(?:至|到|[-—~～])(?:\d{1,2}月)?\d{1,2}日", line[len(dates[0]):]):
            continue
        clocks = []
        for period, h, m in re.findall(r"(上午|下午|晚上|中午)?(\d{1,2})(?:[:：](\d{2})|点整|时整)", line):
            hour = int(h)
            if period in ("下午", "晚上", "中午") and hour < 12:
                hour += 12
            if hour < 24 and int(m or 0) < 60:
                clocks.append(f"T{hour:02d}:{m or '00'}:00+08:00")
        if len(days) > 1 and len(clocks) != len(days):
            clocks = []
        start = days[0] + (clocks[0] if clocks else "")
        end = days[-1] + (clocks[-1] if clocks else "")
        if end >= start:
            windows.append((start, end))
    if not windows:
        return "", ""
    return min(w[0] for w in windows), max(w[1] for w in windows)
