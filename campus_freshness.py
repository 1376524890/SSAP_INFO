"""Apply age only to dated, short-lived web announcements, never to unknown dates."""
from datetime import date
import re
import unicodedata

from campus_version_payload import parse_date

DURABLE = re.compile(r"办法|细则|规定|条例|规则|章程|制度|政策|指南|指引|规程|规范|标准|手册|流程|常见问题|修订|废止|失效|长期有效|现行有效")
TRANSIENT = re.compile(r"讲座|宣讲会|招聘会|公示|活动预告|招标|中标|采购公告|比赛报名|报名通知|考试安排|放假通知|新闻|顺利举行|圆满结束|成功举办")


def historical(title, issued, today):
    if not issued or DURABLE.search(title) or not TRANSIENT.search(title):
        return False
    day = date.fromisoformat(issued) if isinstance(issued, str) else issued
    return day.year > 1 and (today.year - day.year - ((today.month, today.day) < (day.month, day.day))) >= 10


def canonical(text):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", text)).strip()


def issued_on(row):
    # Daily collections move web_pages into history. The original crawler
    # envelope stays with the approved version even after a job is restarted.
    if row["web_issued"]:
        return row["web_issued"]
    if not (row["document"].startswith("web-") and row["version"].startswith("web-")):
        return None
    lines = row["body"].split("\n", 3)
    if (len(lines) == 4 and lines[1].startswith("原文链接：") and lines[2].startswith("发文日期：")
            and not lines[3].lstrip().startswith("来源网页：")):
        return parse_date(lines[2]) or None
    return None


def rank(rows, ids, today):
    # Dify supplies relevance order. Keep it inside each age group.
    positions = {key: i for i, key in enumerate(ids)}
    def priority(row):
        old = row["category"] != "政策" and historical(row["title"], issued_on(row), today)
        return old, positions[row["id"]]
    result, seen = [], set()
    for row in sorted(rows, key=priority):
        body = row["body"]
        if issued_on(row):
            body = re.sub(r"(?m)^原文链接：https?://[^\n]+\n(?=发文日期：)", "", body, count=1)
        signature = (row["publisher"], row["category"], row["audience"], row["effective_on"],
                     row["expires_on"], canonical(row["title"]), canonical(body))
        if signature not in seen:
            seen.add(signature)
            row.pop("web_issued")
            result.append(row)
    return result
