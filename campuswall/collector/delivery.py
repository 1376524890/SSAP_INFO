"""Report every run to the platform: one report per board, whatever happened.

The platform is told how each run went even when nothing changed and even when the run failed.
A report carries what the platform needs in order to show a board — the scope and the board it
describes, when the board was observed, up to how many posts were read, how the reading went,
and the posts that were read with certainty, each under the identifier it keeps across boards
and runs, at its rank, with contact details taken out. A failed report carries no posts, so a
failed run can never replace what the platform last read.

A report is written down before it is sent and removed once the platform has taken it, so a
report that could not be delivered goes out again exactly as it was: same run, same content.
The fields and the platform's side of the bargain are in CONTRACT.md.
"""
import json
import os
import re
import uuid
from datetime import datetime
from pathlib import Path

from collector.client import PlatformError
from collector.posts import CAMPUS_TIME

SCHEMA_VERSION = 2
MAX_TEXT = 2000
# Reports kept waiting for the platform; older ones are dropped first.
MAX_PENDING = 300
# Answers that mean the report itself will never be taken: sending it again cannot help. A
# refused credential (401, 403) is not among them: that is a configuration to put right, after
# which the same reports can still go out, so they are kept.
REFUSED = (409, 413, 415, 422)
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
REPORT_FIELDS = ("schema_version", "run_id", "scope", "board", "observed_at", "limit", "status", "entries")
ENTRY_FIELDS = ("external_id", "rank", "event_day", "text")


def redact(text):
    """The post text without contact details; everything else stays as the page shows it."""
    return CONTACT.sub(REDACTION, text)


def board_status(entry):
    """complete, partial or failed, for a board of a run that has ended.

    A board that was cut short but read something is partial; one that ended with nothing
    read — not reached, or failed before the first post — is failed.
    """
    status = entry.get("status", "pending")
    if status == "complete":
        return "complete"
    return "partial" if entry.get("posts") else "failed"


def entries_of(entry):
    """The posts of a board as the contract lists them, by rank.

    Only posts read with certainty go in: one without a publication day has no place in a
    report, and one with a field that could not be read is not handed on as data.
    """
    entries = []
    for post in entry.get("posts", []):
        published = post.get("published_at")
        if not published or post.get("flags"):
            continue
        text = redact(post.get("content", "")).strip()[:MAX_TEXT]
        if not text:
            continue
        day = datetime.fromisoformat(published).astimezone(CAMPUS_TIME).date()
        entries.append({"external_id": post["post_key"], "rank": post["rank"],
                        "event_day": day.isoformat(), "text": text})
    return sorted(entries, key=lambda entry: entry["rank"])


def observed_at(state, entry):
    """When the board was observed: the last of its posts, or the end of the run if none."""
    moments = [datetime.fromisoformat(post["collected_at"]) for post in entry.get("posts", [])]
    if moments:
        return max(moments).isoformat(timespec="seconds")
    return state.get("ended_at") or state["started_at"]


def build_report(state, board, scope, limit):
    """One report, as the contract defines it, for one board of an ended run."""
    entry = state["boards"].get(board, {})
    return {"schema_version": SCHEMA_VERSION, "run_id": state["run_id"], "scope": scope, "board": board,
            "observed_at": observed_at(state, entry), "limit": limit, "status": board_status(entry),
            "entries": entries_of(entry)}


class Delivery:
    def __init__(self, config, platform):
        self.config = config
        self.platform = platform
        self.outbox = config.runtime / "outbox.json"

    # ---- what is waiting -----------------------------------------------------------------------
    def load(self):
        try:
            with self.outbox.open(encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, ValueError):
            return []

    def save(self, reports):
        self.outbox.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.outbox.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(reports, handle, ensure_ascii=False)
        os.replace(temporary, self.outbox)

    @property
    def pending(self):
        return self.load()

    # ---- reporting a run -----------------------------------------------------------------------
    def report_run(self, state):
        """Write down one report per board of an ended run. Returns (reports, dropped)."""
        reports = [report for report in self.load()
                   if report["run_id"] != state["run_id"]]
        fresh = [build_report(state, board, self.config.scope, self.config.limit)
                 for board in state["boards"]]
        reports.extend(fresh)
        # A platform that has not taken reports for a long time must not hold them without end.
        # A platform that has not taken reports for a long time must not hold them without end.
        dropped = max(0, len(reports) - MAX_PENDING)
        self.save(reports[len(reports) - MAX_PENDING:] if dropped else reports)
        return fresh, dropped

    def flush(self):
        """Send the waiting reports in order. Returns (sent, error).

        Sending stops at the first report the platform cannot take yet: that one and the rest
        stay as they are. A report the platform refuses for good is taken out and the next ones
        go on, since sending it again cannot help; the refusal is returned to be reported.
        """
        sent, refusal = [], None
        while True:
            reports = self.load()
            if not reports:
                return sent, refusal
            report = reports[0]
            try:
                answer = self.platform.submit(report)
            except PlatformError as error:
                if error.status in REFUSED:
                    self.save(reports[1:])
                    refusal = refusal or error
                    continue
                return sent, error
            self.save(reports[1:])
            sent.append({"run_id": report["run_id"], "board": report["board"], "status": report["status"],
                         "entries": len(report["entries"]), "duplicate": bool(answer.get("duplicate"))})

    def status(self):
        """What is waiting and what was last sent, for the status command."""
        reports = self.load()
        return {"pending": len(reports), "oldest": reports[0]["observed_at"] if reports else None,
                "newest": reports[-1]["observed_at"] if reports else None}
