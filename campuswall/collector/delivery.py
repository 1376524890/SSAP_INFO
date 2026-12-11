"""Report every run to the platform: one report per board, whatever happened.

The platform is told how each run went even when nothing changed and even when the run failed.
A report carries what the platform needs in order to show a board — the scope and the board it
describes, when the board was observed, up to how many posts were read, how the reading went,
and every captured post, with its rank, quality flags and contact details removed. A failed report carries no posts, so a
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

SCHEMA_VERSION = 3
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
ENTRY_FIELDS = ("external_id", "rank", "source", "content", "published_at", "published_precision",
                "view_count", "like_count", "comment_count", "interaction_count", "collected_at",
                "extraction_method", "confidence", "needs_review", "flags", "content_hash",
                "page_text", "verified_by")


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
    """Preserve each captured rank, including repeated IDs and uncertain fields."""
    entries = []
    for post in entry.get("posts", []):
        fields = dict(post, external_id=post["post_key"], content=redact(post["content"]))
        fields["page_text"] = {key: redact(value) if isinstance(value, str) else value
                               for key, value in post["page_text"].items()}
        entries.append({key: fields[key] for key in ENTRY_FIELDS})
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
        except FileNotFoundError:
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
        """Write down one report per board of an ended run. Returns the reports written."""
        reports = [report for report in self.load()
                   if report["run_id"] != state["run_id"]]
        fresh = [build_report(state, board, self.config.scope, self.config.limit)
                 for board in state["boards"]]
        reports.extend(fresh)
        self.save(reports)
        return fresh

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
                    rejected = self.outbox.parent / "rejected"
                    rejected.mkdir(exist_ok=True)
                    path = rejected / f'{report["run_id"]}-{report["board"]}.json'
                    temporary = path.with_suffix(".tmp")
                    temporary.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
                    os.replace(temporary, path)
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
