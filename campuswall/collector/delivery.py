"""Hand what the collector read to the platform, in the platform's own batch contract.

The platform takes one batch per department and statistics week (Monday to the cut-off day), and
a batch is a full snapshot of that week: every post the collector has seen whose publication day
falls in the week, from all the week's runs so far. The posts of a week therefore accumulate
here, and every run delivers what the week looks like now.

A changed week is a new batch with a higher revision, and the platform keeps the highest. So a
run that fails after its week already has a delivered batch sends nothing: a transient failure
must not replace good data with an empty one. ``failed`` is delivered only for a week that has
delivered nothing yet, which shows the trend a broken delivery rather than silence.
"""
import json
import os
import re
import uuid
from datetime import date, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from collector.client import PlatformError
from collector.posts import CAMPUS_TIME

SCHEMA_VERSION = 1
MAX_TEXT = 2000
REDACTION = "（联系方式已移除）"
# Phone numbers, mail boxes, and the way a post names a messaging account. The wall already
# shows every author as 某同学; these remove what a post itself says about how to reach somebody.
CONTACT = re.compile(
    r"(?<![0-9])(?:\+?86[- ]?)?1[3-9][0-9]{9}(?![0-9])"                            # mobile number
    r"|(?<![0-9])0[0-9]{2,3}[- ]?[0-9]{7,8}(?![0-9])"                               # landline number
    r"|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"                              # mail box
    r"|(?:微信|vx|wx|weixin|v信|威信|公?众号)\s*[:：号是]?\s*[A-Za-z][A-Za-z0-9_-]{5,19}"  # account name
    r"|qq\s*[:：号是]?\s*[1-9][0-9]{4,11}",                                          # QQ account
    re.I)


def redact(text):
    """The post text without contact details; everything else stays as the page shows it."""
    return CONTACT.sub(REDACTION, text)


def week_start(day):
    """The Monday of the statistics week ``day`` belongs to."""
    return day - timedelta(days=day.weekday())


def today():
    return datetime.now(CAMPUS_TIME).date()


def digest(posts):
    canonical = sorted(posts, key=lambda post: (post["event_day"], post["external_id"]))
    return sha256(json.dumps(canonical, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


class Week:
    """One statistics week: the posts seen in it and what the platform has acknowledged."""

    def __init__(self, directory, department, start):
        self.department = department
        self.start = start
        self.path = Path(directory) / f"{start.isoformat()}.json"
        self.data = {"department": department, "start": start.isoformat(), "posts": {},
                     "delivered": None, "pending": None}
        if self.path.is_file():
            with self.path.open(encoding="utf-8") as handle:
                stored = json.load(handle)
            # A stored week is only this week's record for the same department.
            if stored.get("department") == department and stored.get("start") == start.isoformat():
                self.data = stored

    @classmethod
    def of(cls, directory, department, day):
        return cls(directory, department, week_start(day))

    @classmethod
    def held(cls, directory):
        """The Mondays of the weeks the collector holds a record of."""
        return sorted(date.fromisoformat(path.stem) for path in Path(directory).glob("*.json")) if \
            Path(directory).is_dir() else []

    def add(self, post):
        """Keep a post of this week under the identity it keeps across boards and runs."""
        published = post.get("published_at")
        if not published or post.get("flags"):
            # Without a publication day a post has no place in a weekly batch; one that could not
            # be read with certainty is not handed on as data.
            return False
        day = datetime.fromisoformat(published).astimezone(CAMPUS_TIME).date()
        if not self.start <= day <= self.start + timedelta(days=6):
            return False
        text = redact(post.get("content", "")).strip()[:MAX_TEXT]
        if not text:
            return False
        self.posts[post["post_key"]] = {"event_day": day.isoformat(), "text": text}
        return True

    @property
    def posts(self):
        return self.data["posts"]

    @property
    def delivered(self):
        return self.data["delivered"]

    @property
    def pending(self):
        return self.data["pending"]

    def fingerprint(self):
        return digest([dict(external_id=key, **value) for key, value in self.posts.items()])

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(self.data, handle, ensure_ascii=False)
        os.replace(temporary, self.path)

    def batch(self, status, revision, batch_id=None, end=None):
        """The week as a batch. Only the days up to the cut-off are included."""
        end = end or min(today(), self.start + timedelta(days=6))
        posts = [dict(external_id=key, **value) for key, value in self.posts.items()
                 if self.start.isoformat() <= value["event_day"] <= end.isoformat()]
        return {"schema_version": SCHEMA_VERSION, "batch_id": str(batch_id or uuid.uuid4()),
                "department": self.department, "start": self.start.isoformat(), "end": end.isoformat(),
                "revision": revision, "status": status, "posts": [] if status == "failed" else posts}


class Delivery:
    def __init__(self, config, platform):
        self.config = config
        self.platform = platform
        self.directory = config.storage / "weeks"

    def flush(self, week, batch, attempts=12):
        """Send one batch until the platform takes it.

        The batch is written down before it is sent and cleared after, so an interrupted delivery
        is sent again as it was: same id, same content, which the platform answers as a duplicate.
        """
        for _ in range(attempts):
            week.data["pending"] = batch
            week.save()
            try:
                answer, _ = self.platform.submit_batch(batch)
            except PlatformError as error:
                if error.status != 409:
                    # Left as pending, so it is sent again exactly as it was.
                    week.save()
                    raise
                # The id or the revision is taken by other content (a lost local record): the
                # same posts go out again under the next revision.
                batch = dict(batch, batch_id=str(uuid.uuid4()), revision=batch["revision"] + 1)
                continue
            week.data["pending"] = None
            week.data["delivered"] = {"batch_id": batch["batch_id"], "revision": batch["revision"],
                                      "status": batch["status"], "fingerprint": digest(batch["posts"]),
                                      "posts": len(batch["posts"])}
            week.save()
            return {"sent": batch["status"], "revision": batch["revision"], "batch_id": batch["batch_id"],
                    "batch_posts": len(batch["posts"]), "duplicate": bool(answer.get("duplicate"))}
        raise PlatformError(409, "修订号连续冲突，本周批次未能提交") from None

    def send(self, week, status, revision):
        return self.flush(week, week.batch(status, revision))

    def resend(self, week):
        """Deliver a batch an earlier run prepared but could not get through."""
        return self.flush(week, week.pending)

    def record_run(self, state):
        """Fold a finished run into its week and deliver what changed."""
        week = Week.of(self.directory, self.config.department, today())
        outcome = {"week": week.start.isoformat(), "posts": len(week.posts)}
        if state is not None:
            outcome["kept"] = sum(week.add(post) for entry in state["boards"].values()
                                  for post in entry["posts"])
            outcome["posts"] = len(week.posts)
            week.data["last_run"] = {"run_id": state["run_id"], "status": state["status"],
                                     "at": datetime.now(CAMPUS_TIME).isoformat(timespec="seconds")}
            week.save()
        # A week that still owes a batch is dealt with first, oldest first.
        for start in Week.held(self.directory):
            if start != week.start:
                older = Week(self.directory, self.config.department, start)
                if older.pending:
                    self.resend(older)
        if week.pending:
            return dict(outcome, **self.resend(week))
        if state is None:
            return outcome
        wanted = "complete" if state["status"] == "succeeded" else "partial"
        if state["status"] == "failed":
            if week.delivered and week.delivered["status"] != "failed":
                return dict(outcome, sent="withheld", reason="本周已有有效批次，失败不覆盖")
            return dict(outcome, **self.send(week, "failed", (week.delivered or {"revision": 0})["revision"] + 1))
        delivered = week.delivered
        if (delivered and delivered["status"] == wanted
                and delivered["fingerprint"] == week.fingerprint()):
            return dict(outcome, sent="unchanged", revision=delivered["revision"])
        revision = (delivered["revision"] if delivered else 0) + 1
        return dict(outcome, **self.send(week, wanted, revision))

    def retry_pending(self):
        """Deliver what earlier runs left pending, without collecting anything."""
        sent = []
        for start in Week.held(self.directory):
            week = Week(self.directory, self.config.department, start)
            if week.pending:
                sent.append(dict(week=start.isoformat(), **self.resend(week)))
        return sent

    def status(self):
        """The weeks the collector holds, newest first, and what the platform has of each."""
        rows = []
        for start in reversed(Week.held(self.directory)[-6:]):
            data = Week(self.directory, self.config.department, start).data
            rows.append({"week": data["start"], "posts": len(data["posts"]), "delivered": data["delivered"],
                         "pending": data["pending"] is not None, "last_run": data.get("last_run")})
        return rows
