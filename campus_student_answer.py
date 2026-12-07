"""Conservative outcome selection over evidence already authorized by the platform."""
import re

import campus_store

REVIEW_FIELDS = {
    "所需材料": ("材料", "交什么", "带什么", "提交什么"),
    "办理时限": ("时限", "多久", "几天", "截止", "什么时候办完"),
}
GUIDE_CATEGORIES = {"政策", "办事指引"}


def complete_clarification(previous, current, limit=600):
    """Only combine an immediately preceding clarification with a short subject."""
    if not previous or not 2 <= len(current) <= 30 or re.search(r"[?？。！!；;]", current):
        return current
    if any(word in current for word in ("怎么", "什么", "如何", "要不要", "请问", "能否", "哪里", "是否", "帮我")):
        return current
    if campus_store.student_route(current, "") == "clarify":
        return current
    combined = current + "：" + previous
    return combined if len(combined) <= limit else current


def clarify():
    prompt = "你想问哪件事？说一下事项、政策或活动名称，我就能帮你查。"
    return {"mode": "unanswered", "status": "clarify", "answer": prompt, "clarification": prompt, "sources": []}


def editorial_metadata(body):
    """Only machine-readable, one-line fields published with the reviewed text."""
    meta = {}
    for match in re.finditer(r"(?m)^#{1,6}[ \t]+(事项标识|适用条件键|适用条件说明|材料清单性质)[ \t]*\r?\n([^\r\n#]+)", body):
        key, value = match[1], match[2].strip()
        meta[key] = value if key not in meta else ""
    return meta


def field_value(items):
    return tuple(sorted({
        re.sub(r"\s+", "", campus_store.normalized(value)).strip("。.;；") for value in items if value.strip()
    }))


def evidence_source(row):
    return dict(campus_store.source_metadata(row), excerpt=row.get("excerpt", row["body"][:2400]))


def structured_answer(question, rows):
    requested = [name for name, terms in REVIEW_FIELDS.items() if any(x in question for x in terms)]
    if not requested:
        return None
    candidates = []
    for row in rows:
        if row["category"] not in GUIDE_CATEGORIES:
            continue
        meta = editorial_metadata(row["body"])
        topic, condition = meta.get("事项标识"), meta.get("适用条件键")
        if not topic or not condition or not all(re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,63}", x) for x in (topic, condition)):
            continue
        query = campus_store.normalized(question)
        if not any(len(key) >= 2 and campus_store.normalized(key) in query for key in row["keywords"]):
            continue
        scope = (topic, condition, row["department"], row["position"],
                 tuple(sorted(row["audience_roles"])), campus_store.normalized(row["audience"]).strip())
        fields = {field["label"]: field["items"] for field in campus_store.service_fields(row)}
        candidates.append((row, meta, scope, fields))
    if not candidates:
        return None

    # Do not use the newest date or retrieval score to resolve an authoritative conflict.
    conflicts = []
    conflict_ids = set()
    for i, left in enumerate(candidates):
        for right in candidates[i + 1:]:
            lrow, lmeta, lscope, lfields = left
            rrow, rmeta, rscope, rfields = right
            if lrow["document"] == rrow["document"] or lscope != rscope:
                continue
            for name in requested:
                if name == "所需材料" and (lmeta.get("材料清单性质") != "完整" or rmeta.get("材料清单性质") != "完整"):
                    continue
                first, second = lfields.get(name, []), rfields.get(name, [])
                # A multi-line time description may concern different steps; don't guess.
                if name == "办理时限" and (len(first) != 1 or len(second) != 1):
                    continue
                if first and second and field_value(first) != field_value(second):
                    conflicts.append({"field": name, "options": [
                        {"title": lrow["title"], "publisher": lrow["publisher"], "items": first},
                        {"title": rrow["title"], "publisher": rrow["publisher"], "items": second},
                    ]})
                    conflict_ids.update((lrow["id"], rrow["id"]))
    if conflicts:
        sources = [dict(evidence_source(row), official_entry_url=None) for row, *_ in candidates if row["id"] in conflict_ids]
        return {"mode": "evidence", "status": "conflict", "answer": "现行资料对同一适用范围的要求不一致，请核对下列出处并向发布单位确认。",
                "conflicts": conflicts, "pending_fields": list(dict.fromkeys(c["field"] for c in conflicts)), "sources": sources}

    pending = []
    sections = []
    total_known = 0
    for row, meta, _, fields in candidates:
        known = [name + "：" + "、".join(fields[name]) for name in requested if fields.get(name)]
        total_known += len(known)
        missing = [name for name in requested if not fields.get(name)]
        pending.extend(missing)
        if not known and not missing:
            continue
        # If different conditions matched, preserve the source/condition instead of merging them.
        if missing:
            known.append("现行指引未说明：" + "、".join(missing))
        context = row["audience"]
        if meta.get("适用条件说明"):
            context += "／" + meta["适用条件说明"]
        sections.append("《" + row["title"] + "》适用于" + context + "：" + "；".join(known))
    if not total_known:
        return {"mode": "evidence", "status": "no_evidence", "answer": "相关现行指引未说明你问的要求，请向负责部门核实。",
                "pending_fields": list(dict.fromkeys(pending)), "sources": [evidence_source(row) for row, *_ in candidates]}
    return {"mode": "evidence", "status": "partial" if pending else "answered", "answer": "\n".join(sections),
            "pending_fields": list(dict.fromkeys(pending)), "sources": [evidence_source(row) for row, *_ in candidates]}


def outcome(result, rows, *, retrieval_failed=False):
    """Expose the student-facing state without breaking older mode clients."""
    if result.get("status"):
        return result
    mode = result["mode"]
    if mode in ("generated", "evidence"):
        return dict(result, status="answered")
    if mode == "unavailable" and rows and not retrieval_failed:
        return {"mode": "evidence", "status": "partial",
                "answer": "生成答复暂不可用。以下是查到的已审核依据，请核对原文。",
                "sources": [evidence_source(row) for row in rows]}
    return dict(result, status="unavailable" if mode == "unavailable" else "no_evidence")
