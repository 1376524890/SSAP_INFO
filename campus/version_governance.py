"""Deterministic material evidence used by the platform and the Dify Code node."""
from datetime import date
from difflib import SequenceMatcher
from hashlib import sha256
import json
import re
import unicodedata

from campus.version_payload import CATEGORIES, parse_date, document_deadline, event_window

FIELDS = {
    "适用对象": ("适用对象", "适用范围", "办理对象", "报名对象"),
    "办理条件": ("办理条件", "申请条件", "报名条件", "申报条件", "资格条件"),
    "所需材料": ("所需材料", "提交材料", "申请材料", "办理材料", "材料清单"),
    "办理时限": ("办理时限", "办理时间", "处理时限", "申请时限", "截止时间"),
    "办理地点": ("办理地点", "办理地址", "办理窗口", "受理地点", "办公地点", "活动地点", "地点"),
    "生效日期": ("生效日期", "施行日期", "生效时间", "施行时间"),
    "失效日期": ("失效日期", "废止日期", "有效期至", "失效时间"),
}
AUDIENCES = {
    "学生": "student", "全体同学": "student", "在校学生": "student", "本科生": "student",
    "研究生": "student", "教师": "teacher", "辅导员": "teacher", "学工教师": "teacher",
    "在校师生": "all", "全体师生": "all", "师生": "all",
}
LABELS = {alias: field for field, aliases in FIELDS.items() for alias in aliases}
LABELS.update({name: name for name in ("资料类别", "类别", "文号", "资料编号", "发布单位", "发文日期")})
LABEL = re.compile(
    r"^(" + "|".join(sorted(LABELS, key=len, reverse=True))
    + r")(?:\s*[:：]\s*(.*)|\s*)$"
)
NUMBERING = re.compile(r"^\s*(?:#{1,6}\s+|第[一二三四五六七八九十百\d]+[条章节]\s*|"
                       r"[（(]?[一二三四五六七八九十\d]+[.、．)）]\s*)")
SENSITIVE = {
    "身份证号码": re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"),
    "个人手机号码": re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    "个人学号": re.compile(r"(?:学生学号|学号)\s*[:：]\s*[A-Za-z0-9-]{5,}"),
    "个人姓名": re.compile(r"(?:学生姓名|个人姓名|姓名)\s*[:：]\s*[\u4e00-\u9fff]{2,6}"),
    "宿舍房间号": re.compile(r"(?:宿舍号|寝室号)\s*[:：]\s*[\w-]{2,12}"),
    "个人邮箱": re.compile(r"(?:个人邮箱|学生邮箱)\s*[:：]\s*[\w.+-]+@[\w.-]+\.\w+"),
    "个人聊天记录": re.compile(r"(?:私聊记录|个人对话内容)\s*[:：]"),
}
LINK_ONLY = re.compile(r"(?:\[!?[^\]\n]*\]\(https?://[^\s)]+\)|!?\[[^\]\n]+\]\([^)\n]+\)|"
                       r"https?://[^\s<>]+|(?:[\w\u4e00-\u9fff .-]+\.)"
                       r"(?:pdf|docx?|xlsx?|pptx?|zip))", re.I)


def normalize(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value or "")).casefold()


def parse_document(body):
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    title = NUMBERING.sub("", lines[0]).strip("* ") if lines else ""
    fields, paragraphs, current = {}, [], ""
    for line in lines:
        value = NUMBERING.sub("", line).strip("* ")
        value = re.sub(r"\*\*\s*[:：]\s*|[:：]\s*\*\*", "：", value)
        match = LABEL.fullmatch(value)
        if match:
            current = LABELS[match[1]]
            fields.setdefault(current, [])
            if match[2]:
                fields[current].append((match[2].strip("* "), line))
        elif current and not line.startswith("#"):
            fields[current].append((value, line))
        else:
            current = ""
        paragraphs.append((current or None, line))
    return title[:180], fields, paragraphs


def values(fields, key):
    entries = fields.get(key, ())
    return "\n".join(value for value, _ in entries)


def scan(body):
    hits = []
    for line_number, line in enumerate(body.splitlines(), 1):
        for label, pattern in SENSITIVE.items():
            for match in pattern.finditer(line):
                hits.append({"label": label, "line": line_number, "column": match.start() + 1})
    unreadable = sum(char == "\ufffd" or unicodedata.category(char) == "Cc" and not char.isspace()
                     for char in body)
    rest = LINK_ONLY.sub("", body)
    rest = re.sub(r"附件|下载|链接|点击|查看|原文|[\W_]", "", rest)
    return hits, ("正文为空" if not body.strip() else
                  "正文乱码" if unreadable >= 3 and unreadable * 20 >= len(body) else
                  "正文仅含附件链接" if LINK_ONLY.search(body) and not rest else "")


def shingles(text):
    """Character trigrams of a long text: what similarity() compares."""
    return {text[i:i + 3] for i in range(max(1, len(text) - 2))}


def similarity(left, right, *, known=None):
    """Dice over character trigrams for long texts, SequenceMatcher for short ones.

    ``known`` is ``shingles(left)`` when the same left text is compared against many others: the
    set is not rebuilt per candidate (2026-12-22: a 290,000-character volume of the whole-campus
    timetable rebuilt its 257,000 trigrams for each of 1,756 published versions — two minutes per
    duplicate check, past the information workflow's 110-second deadline, which filed every volume
    as a timed-out ticket)."""
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    if max(len(left), len(right)) <= 256:
        return round(SequenceMatcher(None, left, right, autojunk=False).ratio(), 6)
    # Character trigrams keep the cost bounded for long, repetitive documents.
    a = known if known is not None else shingles(left)
    b = shingles(right)
    return round(2 * len(a & b) / (len(a) + len(b)), 6)


def field_changes(old_fields, fields, old, metadata):
    changes = []
    for field in FIELDS:
        before, after = values(old_fields, field), values(fields, field)
        if field in ("生效日期", "失效日期"):
            key = "effective_on" if field == "生效日期" else "expires_on"
            if before or after:
                before, after = str(old.get(key) or before), metadata[key] or after
        if field == "办理地点":
            if before or after:
                before, after = before or old.get("location") or "", after or metadata["location"]
        if normalize(before) != normalize(after):
            changes.append({"field": field, "before": before, "after": after, "impact": "high",
                            "old_evidence": "\n".join(line for _, line in old_fields.get(field, ())) or before,
                            "new_evidence": "\n".join(line for _, line in fields.get(field, ())) or after})
    return changes


def paragraph_changes(old, new):
    entries = []
    matcher = SequenceMatcher(None, [normalize(line) for _, line in old],
                              [normalize(line) for _, line in new])
    labels = {"equal": "unchanged", "insert": "added", "delete": "removed", "replace": "modified"}
    for operation, i, j, k, n in matcher.get_opcodes():
        entries.append({"kind": labels[operation], "old_start": i + 1 if i < j else None,
                        "new_start": k + 1 if k < n else None,
                        "old": [line for _, line in old[i:j]],
                        "new": [] if operation == "equal" else [line for _, line in new[k:n]]})
    return entries


def comparison(intake, lookup):
    body = intake["document_text"]
    title, fields, paragraphs = parse_document(body)
    source = lookup["source"]
    metadata = {
        "title": title, "category": CATEGORIES.get(values(fields, "资料类别") or values(fields, "类别"), ""),
        "audience": AUDIENCES.get(values(fields, "适用对象"), ""),
        "effective_on": parse_date(values(fields, "生效日期")),
        "expires_on": parse_date(values(fields, "失效日期")),
        "location": values(fields, "办理地点"),
    }
    if not metadata["effective_on"]:
        start = re.search(r"自([^\n，。]{5,24}?)(?:起施行|起生效|起执行)", body)
        if start:
            metadata["effective_on"] = parse_date(start[1])
    # A notice or news item is in effect from the day it is published, so the publishing date
    # is the effective one unless the text names another. The directory crawler writes the
    # page's own date under 发文日期; the day the page was read is not a date of the material.
    if not metadata["effective_on"]:
        metadata["effective_on"] = parse_date(values(fields, "发文日期"))
    if not metadata["expires_on"]:
        until = re.search(r"有效期(?:截至|至)([^\n，。]{5,24})", body)
        if until:
            metadata["expires_on"] = parse_date(until[1])
    if not metadata["expires_on"]:
        metadata["expires_on"] = document_deadline(body)
    first, last = event_window(body)
    if last and not metadata["expires_on"]:
        metadata["expires_on"] = last[:10]
    if first and not metadata["location"]:
        place = re.search(r"(?:讲座|报告|活动|会议|论坛|讲坛)地点[：:]([^\n]+)", body)
        if place:
            metadata["location"] = place[1].strip()[:300]
    if not metadata["category"] and "工作资料" in title:
        metadata["category"] = "工作资料"
    hits, readability = scan(body)
    normalized = normalize(body)
    body_hash = sha256(normalized.encode()).hexdigest()
    versions = [row for row in lookup["lineage"] if row.get("position", "") == intake.get("position", "")]
    published = next((row for row in versions if row["state"] == "published"), None)
    pending = next((row for row in versions if row["state"] in ("pending", "scheduled")), None)
    base = published or pending or next((row for row in versions if row["state"] == "superseded"), None)
    threshold = lookup.get("duplicate_similarity", 0.98)
    similar_threshold = lookup.get("related_similarity", 0.7)
    scores, duplicate, suspected = [], None, False
    automatic = re.fullmatch(r"(?:text|web|file)-[a-f0-9]{24}", intake["document"])
    # A one-digit change in a long collected notice can change a deadline or amount.
    collected = re.fullmatch(r"web-[a-f0-9]{48}", intake["document"])
    known = shingles(normalized) if len(normalized) > 256 else None
    for row in versions + lookup.get("candidates", []):
        prior = normalize(row["body"])
        old_title, previous_fields, _ = parse_document(row["body"])
        score = similarity(normalized, prior, known=known)
        same_document = row["document"] == intake["document"]
        incoming_number = values(fields, "文号") or values(fields, "资料编号")
        prior_number = values(previous_fields, "文号") or values(previous_fields, "资料编号")
        number_differs = bool(incoming_number and prior_number and normalize(incoming_number) != normalize(prior_number))
        same_content = score == 1 and body_hash == sha256(prior.encode()).hexdigest()
        changes = field_changes(previous_fields, fields, row, metadata)
        scores.append({"version_id": row["version_id"], "version": row["version"], "document": row["document"],
                       "state": row["state"], "title": similarity(normalize(title), normalize(row.get("title") or old_title)),
                       "number": (float(not number_differs) if incoming_number and prior_number else None),
                       "document_id": float(same_document), "body": score, "hash_equal": same_content,
                       "matched_fields": [field for field in FIELDS if values(fields, field)
                                          and normalize(values(fields, field)) == normalize(values(previous_fields, field))],
                       "changed_fields": [change["field"] for change in changes]})
        # Only auto-assigned keys may coalesce identical originals across documents.
        if automatic and same_content and row["state"] in ("pending", "published", "archived"):
            duplicate = duplicate or row
        if same_document and not number_differs and row["state"] in ("published", "superseded", "pending", "scheduled", "archived") and (
                same_content or not collected and score >= threshold and row["version"] != intake["version"] and not changes):
            duplicate = duplicate or row
        if (not same_document and score >= threshold) or (number_differs and score >= similar_threshold):
            suspected = True
    changes, paragraphs_diff, conflicts = [], [], []
    if base:
        _, old_fields, old_paragraphs = parse_document(base["body"])
        changes = field_changes(old_fields, fields, base, metadata)
        paragraphs_diff = paragraph_changes(old_paragraphs, paragraphs)
        start, old_start, old_end = metadata["effective_on"], base["effective_on"], base["expires_on"]
        if start and old_start:
            if start < old_start:
                conflicts.append("新版本生效日早于比对版本")
            if (not old_end or start <= str(old_end)) and (not metadata["expires_on"] or
                                                          metadata["expires_on"] >= str(old_start)):
                conflicts.append("新旧版本有效期重叠")
    else:
        paragraphs_diff = paragraph_changes([], paragraphs)
    relation = "duplicate" if duplicate else "new_material"
    confidence = "high"
    if base and not duplicate:
        reference = next(score for score in scores if score["version_id"] == base["version_id"])
        confidence = "high" if reference["body"] >= similar_threshold or reference["number"] == 1 else "medium"
        relation = "supersede_pending" if pending or metadata["effective_on"] > lookup["today"] else "new_version"
        if reference["body"] < similar_threshold / 2 and reference["title"] < similar_threshold / 2 and reference["number"] != 1:
            relation, confidence = "new_material", "low"
    chosen = duplicate or base
    flags = []
    if pending:
        flags.append("已有待审或待生效版本 " + pending["version"])
    if suspected:
        flags.append("疑似重复资料，资料编号不同，请核对相似版本")
    if base and confidence == "low":
        flags.append("资料关系待确认，标题和正文相似度较低")
    if readability:
        flags.append(readability)
    return {"relation": relation, "relation_confidence": confidence, "compared_with": chosen["version_id"] if chosen else None,
            "compared_version": chosen["version"] if chosen else None, "changes": changes, "paragraphs": paragraphs_diff,
            "effective_conflict": {"present": bool(conflicts), "reasons": conflicts},
            "scores": scores, "metadata": metadata, "sensitive_hits": hits, "readability": readability,
            "flags": flags, "new_material": not versions, "source": source}


def agent_evidence(evidence, intake):
    """Use findings and a bounded sample of facts. Leave the originals outside the prompt."""
    body = intake["document_text"]
    _, fields, paragraphs = parse_document(body)
    safe = {key: evidence[key] for key in ("relation", "relation_confidence", "compared_with",
            "compared_version", "effective_conflict", "metadata", "sensitive_hits", "readability", "flags", "source")}
    safe["scores"] = sorted(evidence["scores"], key=lambda score: score["body"], reverse=True)[:8]
    safe["changes"] = [{key: change[key][:180] for key in ("field", "before", "after", "impact")}
                       for change in evidence["changes"]]
    safe["field_candidates"] = {field: values(fields, field)[:200] for field in fields}
    safe["section_samples"] = [line[:120] for _, line in paragraphs[1:7]]
    safe["time_evidence"] = [line[:200] for _, line in paragraphs
                              if re.search(r"截止|有效期|延期|时间|报名|长期|施行|废止|年.{1,6}月.{1,4}日", line)][:16]
    safe["source_url"] = intake["source_url"]
    return safe


def main(intake: str, lineage: str, status_code: int = 200) -> dict:
    if status_code != 200:
        raise ValueError("source_unavailable: 平台资料来源校验失败")
    data = json.loads(intake)
    lookup = json.loads(lineage)
    result = comparison(data, lookup)
    decision = ticket_decision(result, lookup["today"])
    return {"agent_evidence": json.dumps(agent_evidence(result, data), ensure_ascii=False),
            "decision": decision, "blocked": "yes" if (result["relation"] == "duplicate"
                                 or result["readability"]) else "no"}


def ticket_decision(result, day):
    return {key: result[key] for key in ("metadata", "relation", "compared_with", "relation_confidence",
                                         "sensitive_hits", "readability", "flags", "compared_version", "changes", "effective_conflict")} | {
        "today": day
    }
