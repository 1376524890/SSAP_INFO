"""Aggregate anonymous events into comparable, privacy-filtered teaching views."""
from collections import defaultdict
from datetime import timedelta

from campus_store import TOPICS, today

MIN_EVENTS = 10
QA_SOURCE = "自愿纳入的问答"
WORK = {
    "实习证明": "结合有效办事指引，说明实习证明的适用条件与办理渠道。",
    "就业签约": "用现行政策说明就业协议、实习协议和签约手续。",
    "学院活动": "核对官方通知、报名渠道和活动适用对象。",
    "政策与办事": "核对负责部门、办事入口和现行政策，整理常见问题。",
    "其他议题": "结合来源覆盖范围核对共性需求。",
}
DEFINITIONS = [
    [QA_SOURCE, "共性议题、未答情况", "自愿纳入的合格提问事件"],
    ["匿名反馈与问卷", "共性议题", "按获准来源独立编号去重"],
    ["学院正式资料", "政策问答和工作参考", "按有效版本引用，不计入事件数"],
    ["校园墙公开栏目", "审批后的匿名主题参考", "按授权来源单列统计"],
    ["官方数据", "部门授权的汇总分析", "按登记统计口径及周期使用"],
]


def weekly(db, department, *, weeks=0):
    # Use full Monday-to-Sunday windows, with the current week through today.
    now = today()
    start = now - timedelta(days=now.weekday() + weeks * 7)
    end = min(start + timedelta(days=6), now)
    elapsed = (end - start).days
    previous = start - timedelta(days=7)
    rows = db.execute("""
        SELECT e.topic, e.source, e.event_day, count(*), count(*) FILTER (WHERE e.unanswered)
        FROM campus_events e LEFT JOIN campus_sources s ON e.source = s.key
        WHERE e.department = %s AND e.event_day BETWEEN %s AND %s
          AND (e.source = %s OR (s.active AND (s.department = '' OR s.department = e.department)))
        GROUP BY e.topic, e.source, e.event_day
    """, (department, previous, end, QA_SOURCE))
    periods = [{}, {}]
    for topic, source, day, count, unanswered in rows:
        index = int(day >= start)
        offset = (day - (start if index else previous)).days
        if offset > elapsed:
            continue
        sources = periods[index].setdefault(topic, {})
        data = sources.setdefault(source, [0, 0])
        data[0] += count
        data[1] += unanswered

    def publish(topics):
        allowed = {}
        small = defaultdict(lambda: [0, 0])
        for topic, sources in topics.items():
            if topic in TOPICS and sum(item[0] for item in sources.values()) >= MIN_EVENTS:
                allowed[topic] = sources
            else:
                for source, counts in sources.items():
                    small[source][0] += counts[0]
                    small[source][1] += counts[1]
        if sum(item[0] for item in small.values()) >= MIN_EVENTS:
            allowed["其他议题"] = dict(small)
        return allowed

    previous_public, current_public = map(publish, periods)
    previous_coverage = {key for sources in periods[0].values() for key in sources}
    coverage = {key for sources in periods[1].values() for key in sources}
    names = dict(db.execute("SELECT key, name FROM campus_sources").fetchall())
    result = []
    for topic, sources in current_public.items():
        count = sum(item[0] for item in sources.values())
        unresolved = sum(item[1] for item in sources.values())
        prior = previous_public.get(topic)
        comparable = (topic != "其他议题" and prior is not None
                      and coverage == previous_coverage and sources.keys() == prior.keys())
        other = sum(value[0] for value in sources.values() if value[0] < MIN_EVENTS)
        # Hide all source breakdowns if a rare source could be inferred by subtraction.
        breakdown = [] if other else [
            {"name": names.get(source, source), "count": value[0]}
            for source, value in sorted(sources.items())
        ]
        result.append({
            "topic": topic, "count": count,
            "unanswered": unresolved if unresolved in (0, count) or
                          min(unresolved, count - unresolved) >= MIN_EVENTS else None,
            "change": count - sum(item[0] for item in prior.values()) if comparable else None,
            "sources": breakdown, "work": WORK[topic],
        })
    result.sort(key=lambda item: (-item["count"], item["topic"]))
    return {"start": start, "end": end, "topics": result, "total": sum(item["count"] for item in result)}


def monthly(db, department, *, months=0):
    """Calendar-month windows with the current month through today; same small-sample rule."""
    now = today()
    year, month = now.year, now.month - months
    while month <= 0:
        month += 12
        year -= 1
    start = now.replace(year=year, month=month, day=1)
    if months == 0:
        end = now
    else:
        ny, nm = (year, month + 1) if month < 12 else (year + 1, 1)
        end = min(now.replace(year=ny, month=nm, day=1) - timedelta(days=1), now)
    previous = start.replace(day=1) - timedelta(days=1)
    previous = previous.replace(day=1)
    rows = db.execute("""
        SELECT e.topic, e.source, e.event_day, count(*), count(*) FILTER (WHERE e.unanswered)
        FROM campus_events e LEFT JOIN campus_sources s ON e.source = s.key
        WHERE e.department = %s AND e.event_day BETWEEN %s AND %s
          AND (e.source = %s OR (s.active AND (s.department = '' OR s.department = e.department)))
        GROUP BY e.topic, e.source, e.event_day
    """, (department, previous, end, QA_SOURCE))
    periods = [{}, {}]
    for topic, source, day, count, unanswered in rows:
        index = int(day >= start)
        sources = periods[index].setdefault(topic, {})
        data = sources.setdefault(source, [0, 0])
        data[0] += count
        data[1] += unanswered

    def publish(topics):
        allowed = {}
        small = defaultdict(lambda: [0, 0])
        for topic, sources in topics.items():
            if topic in TOPICS and sum(item[0] for item in sources.values()) >= MIN_EVENTS:
                allowed[topic] = sources
            else:
                for source, counts in sources.items():
                    small[source][0] += counts[0]
                    small[source][1] += counts[1]
        if sum(item[0] for item in small.values()) >= MIN_EVENTS:
            allowed["其他议题"] = dict(small)
        return allowed

    previous_public, current_public = map(publish, periods)
    previous_coverage = {key for sources in periods[0].values() for key in sources}
    coverage = {key for sources in periods[1].values() for key in sources}
    names = dict(db.execute("SELECT key, name FROM campus_sources").fetchall())
    result = []
    for topic, sources in current_public.items():
        count = sum(item[0] for item in sources.values())
        unresolved = sum(item[1] for item in sources.values())
        prior = previous_public.get(topic)
        comparable = (topic != "其他议题" and prior is not None
                      and coverage == previous_coverage and sources.keys() == prior.keys())
        other = sum(value[0] for value in sources.values() if value[0] < MIN_EVENTS)
        breakdown = [] if other else [
            {"name": names.get(source, source), "count": value[0]}
            for source, value in sorted(sources.items())
        ]
        result.append({
            "topic": topic, "count": count,
            "unanswered": unresolved if unresolved in (0, count) or
                          min(unresolved, count - unresolved) >= MIN_EVENTS else None,
            "change": count - sum(item[0] for item in prior.values()) if comparable else None,
            "sources": breakdown, "work": WORK[topic],
        })
    result.sort(key=lambda item: (-item["count"], item["topic"]))
    return {"start": start, "end": end, "topics": result, "total": sum(item["count"] for item in result)}


def reports(db, department, *, period="weekly"):
    if period == "monthly":
        return [monthly(db, department, months=offset) for offset in range(3)]
    return [weekly(db, department, weeks=offset) for offset in range(4)]
