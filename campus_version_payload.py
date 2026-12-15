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


def ticket_payload(intake, decision, result, run_id, *, failure=""):
    """Keep verified fields on an incomplete run. Approval requires teacher confirmation."""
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
    activity = intake.get("activity_at") or result.get("activity_at")
    # Only pages whose value is unclear go to a reviewer by hand. The Agent reads the page and
    # says whether it is worth a student's or a teacher's query (core), does not belong (off_topic)
    # or could not be placed (related). Every page is filed; the ticket says which, and the queue
    # shows the suggestion.
    relevance = result.get("relevance") if result.get("relevance") in ("core", "related", "off_topic") else ""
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
    data.update(run_id=run_id, title=title, category=category, audience=audience,
                effective_on=effective, expires_on=expires or None,
                activity_at=activity if category == "活动" else None,
                activity_end_at=intake.get("activity_end_at") if category == "活动" and activity else None,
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
