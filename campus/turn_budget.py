"""Per-turn budget for one Dify chat turn.

Why this exists: Dify 1.20.0 lets an Agent node run for 500 model requests or one
hour, and the patched runtime lowers that only for the information and campus-wall
Agents. On 2026-12-17 two teacher questions about scholarships made the Q&A Agent
call the authorized-data tool with an invented ``metric`` over and over: 202 and
446 calls, 5.6 and 19.0 million tokens, ten and 23 minutes, and no answer either
time. Normal turns are far smaller: of the 414 real turns since 12-01 the heaviest
made 10 tool calls (13 callbacks, 5 of them refused), 92K tokens and took 113
seconds; 377 made three tool calls or fewer.

The Agent node streams no per-call events, so the platform counts what it can see
itself: every callback that carries the turn's ``request_context_id`` under
``/api/dify/`` (``ToolCallbackTally``), accepted or refused. When a rule trips,
``DifyChat.ask`` stops the run through Dify's stop endpoint. The caps on model
requests and tokens themselves are in the runtime patch
(``dify/deploy/agent-runtime``); this module is what works without it, and what
ends the loop early when the Agent repeats one refused call.
"""
from contextlib import contextmanager
import hashlib
import json
import logging
import os
import threading
import time
from urllib.parse import parse_qsl

import campus.context as campus_context

logger = logging.getLogger(__name__)

# Calibrated on the numbers in the module docstring; each is at least twice the
# heaviest normal turn. Override with the same-named variable when a deployment
# has measured different traffic (compose.yaml passes them into the app).
DEFAULT_CALLBACKS = 40     # last resort: a retrieval call costs two callbacks (resolve + authorize)
DEFAULT_REJECTED = 12      # consecutive callbacks the platform refused
IDENTICAL_REFUSED = 3      # the same refused call again and again: the loop of 2026-12-17
DEFAULT_SECONDS = 180      # the platform's own read timeout for a Dify turn
CALLBACK_PREFIX = "/api/dify/"
# POST callbacks whose handle is in the JSON body rather than in the query string.
BODY_PATHS = frozenset(("/api/dify/retrieval/authorize", "/api/dify/insights/drafts"))
# Fields of a callback that differ from one call to the next without changing what is asked.
VOLATILE_FIELDS = ("sys", "request_context_id")

_active = {}
_registry = threading.Lock()


def _limit(name, default):
    try:
        value = int(os.getenv(name, "").strip() or default)
    except ValueError:
        value = default
    return value if value >= 1 else default


def limits():
    return {"max_callbacks": _limit("SSAP_CHAT_MAX_CALLBACKS", DEFAULT_CALLBACKS),
            "max_rejected": _limit("SSAP_CHAT_MAX_REJECTED", DEFAULT_REJECTED),
            "max_identical": IDENTICAL_REFUSED,
            "max_seconds": _limit("SSAP_CHAT_MAX_SECONDS", DEFAULT_SECONDS)}


class Budget:
    """What one turn has spent so far, and the rule that stopped it (``trip``, '' while it runs)."""

    def __init__(self, key, rules):
        self.key, self.rules = key, rules
        self.lock = threading.Lock()
        self.started = time.monotonic()
        self.done = threading.Event()
        self.task_id = ""       # Dify's id of the run, taken from the first stream event that has it
        self.callbacks = self.rejected = self.streak = self.same = 0
        self.last = ""
        self.trip = ""
        self.stopped = False    # Dify confirmed the stop request
        self.closed = False     # the reader is gone: late callbacks no longer change the verdict
        self.wake = None        # set by the reader: ends a read that waits on a stopped run

    def note(self, signature, refused):
        """Record one callback and return the rule that tripped, or ''."""
        with self.lock:
            if self.closed:
                return self.trip
            self.callbacks += 1
            if refused:
                self.rejected += 1
                self.streak += 1
                self.same = self.same + 1 if signature == self.last else 1
            else:
                self.streak = self.same = 0
            self.last = signature
            if not self.trip:
                if self.same >= self.rules["max_identical"]:
                    self.trip = "identical_refused"
                elif self.streak >= self.rules["max_rejected"]:
                    self.trip = "refused_streak"
                elif self.callbacks >= self.rules["max_callbacks"]:
                    self.trip = "callbacks"
            return self.trip

    def elapsed(self):
        return time.monotonic() - self.started

    def expire(self):
        """Apply the time limit; returns the rule that has tripped, or ''. No effect once the reader is gone."""
        with self.lock:
            if not self.closed and not self.trip and self.elapsed() >= self.rules["max_seconds"]:
                self.trip = "elapsed"
            return self.trip

    def abandon(self):
        """The platform stopped reading this run: nothing can use its result, so it must not keep running."""
        with self.lock:
            if not self.closed:
                self.trip = self.trip or "abandoned"

    def close(self):
        """The reader is gone. Wakes the guard and freezes the counts; safe to call more than once."""
        with self.lock:
            self.closed = True
            self.done.set()

    def pending_stop(self):
        """True while a tripped turn still has a run to stop."""
        return bool(self.trip and self.task_id and not self.stopped)

    def summary(self, seconds=None):
        with self.lock:
            return {"rule": self.trip, "callbacks": self.callbacks, "rejected": self.rejected,
                    "elapsed": round(self.elapsed(), 3), "stopped": self.stopped,
                    "seconds": seconds or self.rules["max_seconds"]}


@contextmanager
def track(key):
    """Track the turn identified by ``key`` (the hash of its handle) while the stream is read."""
    budget = Budget(key, limits())
    with _registry:
        _active[key] = budget
    try:
        yield budget
    finally:
        budget.close()
        with _registry:
            _active.pop(key, None)


def current(key):
    with _registry:
        return _active.get(key)


def callback_identity(scope, body):
    """The handle a callback carries and a signature of what it asks for; (None, '') when there is no handle."""
    path = scope.get("path") or ""
    if not path.startswith(CALLBACK_PREFIX):
        return None, ""
    query = scope.get("query_string") or b""
    if isinstance(query, str):
        query = query.encode("utf-8", "replace")
    items = sorted(parse_qsl(query.decode("latin-1"), keep_blank_values=True))
    handle = next((value for name, value in items if name == "request_context_id"), "")
    asked = repr(items).encode("utf-8", "replace")
    if path in BODY_PATHS and scope.get("method") == "POST":
        try:
            document = json.loads(body or b"{}")
        except ValueError:
            document = None
        if isinstance(document, dict):
            carried = document.get("request_context_id")
            handle = handle or (carried if isinstance(carried, str) else "")
            asked += json.dumps({name: value for name, value in sorted(document.items())
                                 if name not in VOLATILE_FIELDS}, sort_keys=True, ensure_ascii=False).encode("utf-8")
    if not isinstance(handle, str) or not 16 <= len(handle) <= 64:
        return None, ""
    signature = hashlib.sha256(f"{scope.get('method')} {path}\n".encode() + asked).hexdigest()[:16]
    return campus_context.hash_of(handle), signature


def tally(scope, body, status):
    """Count one finished callback against the open turn that issued its handle. Untracked handles cost nothing."""
    key, signature = callback_identity(scope, body)
    budget = current(key) if key else None
    if budget is None:
        return ""
    rule = budget.note(signature, status >= 400)
    if rule:
        logger.warning("chat turn stopped rule=%s callbacks=%d refused=%d elapsed=%.1f",
                       rule, budget.callbacks, budget.rejected, budget.elapsed())
    return rule


class ToolCallbackTally:
    """Pure ASGI middleware: every ``/api/dify/`` callback is counted once its response starts.

    It reads nothing a tracked turn did not ask for: the body is only parsed for
    the two POST callbacks that carry their handle in it, and a handle that belongs
    to no open chat turn (acceptance checks, scripts, runs that outlived the app)
    is dropped after the lookup.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not str(scope.get("path") or "").startswith(CALLBACK_PREFIX):
            return await self.app(scope, receive, send)
        chunks, counted = [], False

        async def tee():
            message = await receive()
            if message["type"] == "http.request":
                chunks.append(message.get("body", b""))
            return message

        def count(status):
            nonlocal counted
            if not counted:
                counted = True
                tally(scope, b"".join(chunks), status)

        async def wrapped(message):
            if message["type"] == "http.response.start":
                count(message["status"])
            await send(message)

        try:
            await self.app(scope, tee, wrapped)
        except BaseException:
            # An unhandled error never reaches ``send``; it is still a callback the platform refused.
            count(500)
            raise


def answer(summary):
    """What the teacher or student is told about a turn the budget stopped."""
    if summary.get("rule") == "elapsed":
        return (f"本轮问答用时超过 {summary.get('seconds') or DEFAULT_SECONDS} 秒，已自动停止。"
                "请缩小问题范围后再试。")
    return (f"本轮问答的工具调用超出上限，已自动停止（共 {summary.get('callbacks', 0)} 次，"
            f"其中 {summary.get('rejected', 0)} 次未被接受）。请写明统计期间、专业等条件，或缩小问题范围后再试。")
