"""Post records as a board publishes them: field parsing, identity and confidence.

The page gives text, not numbers: ``5879次围观``, ``昨天20:53``, ``3天前``. Parsing turns exactly
what the page shows into typed fields and leaves anything it cannot read as null, keeping the
page's own string alongside so a value can always be checked against the page it came from.
Nothing is ever filled in by guesswork: a field the page does not state stays empty.
"""
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from hashlib import sha256
from zoneinfo import ZoneInfo

CAMPUS_TIME = ZoneInfo("Asia/Shanghai")
# How a record was read. ``page_text`` is the mini-program publishing its own text through the
# accessibility bus; ``ocr`` and ``vision`` read a screenshot of the page instead.
PAGE_TEXT, OCR, VISION = "page_text", "ocr", "vision"
BOARD_TYPES = ("today", "week")
SOURCE = "campus-wall-alumni-circle"

VIEW_TEXT = re.compile(r"^(?P<count>\d+(?:\.\d+)?\s*万?)\s*次围观$")
COUNT_TEXT = re.compile(r"^(?P<count>\d+(?:\.\d+)?)\s*(?P<unit>万?)\+?$")
RELATIVE = re.compile(r"^(?P<value>\d+)\s*(?P<unit>秒钟|秒|分钟|分|小时|天|日)(?:以)?前$")
CLOCK = re.compile(r"^(?P<day>今天|昨天|前天)?\s*(?P<hour>\d{1,2}):(?P<minute>\d{2})(?::\d{2})?$")
FULL_DATE = re.compile(r"^(?P<year>\d{4})[-/.年](?P<month>\d{1,2})[-/.月](?P<day>\d{1,2})日?"
                       r"(?:\s*(?P<hour>\d{1,2}):(?P<minute>\d{2}))?")
DAY_MONTH = re.compile(r"^(?P<month>\d{1,2})[-/.月](?P<day>\d{1,2})日?$")
DAY_OFFSET = {"今天": 0, "昨天": 1, "前天": 2}


def start_of_day(moment):
    local = moment.astimezone(CAMPUS_TIME)
    return local.replace(hour=0, minute=0, second=0, microsecond=0)


def parse_count(text):
    """The number a count label shows, or None. ``1.2万`` is the page's own rounding of a count."""
    match = COUNT_TEXT.match((text or "").strip())
    if not match:
        return None
    value = float(match["count"])
    return int(round(value * 10000)) if match["unit"] else int(value)


def parse_time(label, now):
    """(moment, precision) for a page time label; (None, None) when the label is not understood.

    ``minute`` means the page stated a time of day; ``day`` means it only stated a day (``3天前``),
    in which case the moment is that day's midnight and only its date is meaningful. A day given
    without a year (``12-04``) belongs to the year that puts it on or before today.
    """
    label = (label or "").strip()
    if not label:
        return None, None
    if label == "刚刚":
        return now, "minute"
    match = RELATIVE.match(label)
    if match:
        value, unit = int(match["value"]), match["unit"]
        if unit in ("秒钟", "秒"):
            return now - timedelta(seconds=value), "minute"
        if unit in ("分钟", "分"):
            return now - timedelta(minutes=value), "minute"
        if unit == "小时":
            return now - timedelta(hours=value), "minute"
        return start_of_day(now - timedelta(days=value)), "day"
    match = CLOCK.match(label)
    if match:
        day = start_of_day(now - timedelta(days=DAY_OFFSET.get(match["day"], 0)))
        hour, minute = int(match["hour"]), int(match["minute"])
        if hour < 24 and minute < 60:
            return day.replace(hour=hour, minute=minute), "minute"
        return None, None
    match = FULL_DATE.match(label)
    if match:
        try:
            moment = datetime(int(match["year"]), int(match["month"]), int(match["day"]),
                              int(match["hour"] or 0), int(match["minute"] or 0), tzinfo=CAMPUS_TIME)
        except ValueError:
            return None, None
        return moment, "minute" if match["hour"] else "day"
    match = DAY_MONTH.match(label)
    if match:
        month, day = int(match["month"]), int(match["day"])
        try:
            this_year = datetime(now.astimezone(CAMPUS_TIME).year, month, day, tzinfo=CAMPUS_TIME)
        except ValueError:
            return None, None
        year = this_year.year if this_year.date() <= now.astimezone(CAMPUS_TIME).date() else this_year.year - 1
        return datetime(year, month, day, tzinfo=CAMPUS_TIME), "day"
    return None, None


def content_hash(content):
    """Identity of a text: the text as the page shows it, outer whitespace aside.

    The same post reads exactly the same on the today and the weekly board (checked on the real
    boards: every post found on both matched character for character), so nothing has to be
    blurred to recognise it again. Blurring would cost more than it gains: ``stop asian hate``
    and ``Stop asian hate`` are two different posts on the same day, with different counts.
    """
    return sha256(unicodedata.normalize("NFC", content).strip().encode("utf-8")).hexdigest()


def post_key(source, content, published_at):
    """Cross-board identity of a post.

    The page shows no post number and no link, so a post is identified by its normalized text and
    the day it was published: text alone would merge a repost of the same wording on another day.
    """
    day = start_of_day(published_at).date().isoformat() if published_at else ""
    return sha256(f"{source}\n{day}\n{content_hash(content)}".encode("utf-8")).hexdigest()


@dataclass
class Post:
    """One post as read from one board at one moment."""

    source: str
    board_type: str
    rank: int
    collected_at: datetime
    content: str = ""
    published_text: str = ""
    view_text: str = ""
    like_text: str = ""
    comment_text: str = ""
    interaction_text: str = ""
    # The page offers a 全文 link whenever it clamps the text; the full text is read regardless.
    has_more_link: bool = False
    extraction_method: str = PAGE_TEXT
    verified_by: str = ""
    published_at: datetime | None = None
    published_precision: str | None = None
    view_count: int | None = None
    like_count: int | None = None
    comment_count: int | None = None
    interaction_count: int | None = None
    flags: list[str] = field(default_factory=list)

    def __post_init__(self):
        self.published_at, self.published_precision = parse_time(self.published_text, self.collected_at)
        self.view_count = self._count(self.view_text, "view")
        self.like_count = self._count(self.like_text, "like")
        self.comment_count = self._count(self.comment_text, "comment")
        self.interaction_count = self._count(self.interaction_text, "interaction")
        if not self.content.strip():
            self.flags.append("empty_content")
        if self.published_at is None:
            self.flags.append("unreadable_time")
        if self.has_more_link and self.content.rstrip().endswith(("…", "...")):
            # The page clamps the display, not the text; an ellipsis in what was read means the
            # full text was not actually obtained.
            self.flags.append("truncated_content")
        if self.extraction_method != PAGE_TEXT:
            # A screenshot-based reading has no page text to stand on.
            self.flags.append("screenshot_based")

    def _count(self, text, name):
        """A count the page states, or None. A label that is shown but cannot be read is flagged."""
        if not (text or "").strip():
            return None
        value = parse_count(text)
        if value is None:
            self.flags.append(f"unreadable_{name}")
        return value

    @property
    def content_hash(self):
        return content_hash(self.content)

    @property
    def post_key(self):
        return post_key(self.source, self.content, self.published_at)

    @property
    def needs_review(self):
        """True when some field could not be read with certainty; such a record is stored as pending."""
        return bool(self.flags)

    @property
    def confidence(self):
        """How sure the reading is. A page-text reading with every field parsed is exact."""
        if not self.flags:
            return 1.0
        return max(0.2, round(1.0 - 0.2 * len(self.flags), 2))

    def to_dict(self):
        """The record as sent to the platform."""
        return {
            "source": self.source,
            "board_type": self.board_type,
            "rank": self.rank,
            "published_at": self.published_at.astimezone(CAMPUS_TIME).isoformat(timespec="seconds")
            if self.published_at else None,
            "published_precision": self.published_precision,
            "content": self.content,
            "view_count": self.view_count,
            "like_count": self.like_count,
            "comment_count": self.comment_count,
            "interaction_count": self.interaction_count,
            "collected_at": self.collected_at.astimezone(CAMPUS_TIME).isoformat(timespec="seconds"),
            "extraction_method": self.extraction_method,
            "confidence": self.confidence,
            "needs_review": self.needs_review,
            "flags": list(self.flags),
            "post_key": self.post_key,
            "content_hash": self.content_hash,
            # What the page showed, kept so every typed field can be checked against it.
            "page_text": {"published": self.published_text, "views": self.view_text,
                          "like": self.like_text, "comment": self.comment_text,
                          "interaction": self.interaction_text, "has_more_link": self.has_more_link},
            "verified_by": self.verified_by,
        }
