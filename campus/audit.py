"""Per-invocation audit of Dify Workflow Tools.

Three different facts are recorded separately and must never be conflated:

* **started** — the platform received a callback from a tool workflow with a
  valid ``request_context_id``. Proves the tool was invoked this turn.
* **succeeded** — the tool workflow reported completion through the platform's
  authorize endpoint and the platform actually handed back authorized material.
* **used** — the final Agent output cited a version that this turn's tool
  returned and the platform authorized.

``configured_tools`` from the Agent log is none of these: it only lists what
the Agent was given. Likewise a single callback is not a completion.
"""
import json
import secrets
import campus.progress as campus_progress
from datetime import datetime

from campus.store import CAMPUS_TIME

STATUS_STARTED = "started"
STATUS_SUCCEEDED = "succeeded"
STATUS_FAILED = "failed"


def initialize(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS dify_tool_invocations (
            invocation_id text PRIMARY KEY,
            request_context_hash text NOT NULL,
            account_id bigint NOT NULL,
            app text NOT NULL,
            parent_workflow_run_id text NOT NULL DEFAULT '',
            tool_workflow_run_id text NOT NULL DEFAULT '',
            tool_name text NOT NULL DEFAULT '',
            app_id text NOT NULL DEFAULT '',
            workflow_id text NOT NULL DEFAULT '',
            status text NOT NULL CHECK (status IN ('started','succeeded','failed')),
            invoked_at timestamptz NOT NULL DEFAULT now(),
            completed_at timestamptz,
            result_count integer NOT NULL DEFAULT 0,
            result_version_ids bigint[] NOT NULL DEFAULT '{}',
            elapsed_ms integer,
            error_code text NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS dify_tool_invocations_context
            ON dify_tool_invocations(request_context_hash, invoked_at);
        CREATE INDEX IF NOT EXISTS dify_tool_invocations_run
            ON dify_tool_invocations(parent_workflow_run_id);
    """)


def record_start(db, *, context_hash, account_id, app, tool_name, sys=None):
    """Insert a ``started`` row. ``sys`` carries whatever run identifiers the tool
    workflow could actually read from ``sys.*`` (none of them are required)."""
    invocation_id = secrets.token_urlsafe(12)
    sys = sys if isinstance(sys, dict) else {}
    db.execute("""
        INSERT INTO dify_tool_invocations(invocation_id, request_context_hash, account_id, app,
            parent_workflow_run_id, tool_workflow_run_id, tool_name, app_id, workflow_id, status)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
    """, (invocation_id, context_hash, account_id, app,
          str(sys.get("parent_workflow_run_id") or ""), str(sys.get("workflow_run_id") or ""),
          tool_name, str(sys.get("app_id") or ""), str(sys.get("workflow_id") or ""), STATUS_STARTED))
    campus_progress.tool(context_hash, tool_name)
    return invocation_id


def record_completion(db, *, context_hash, tool_name, result_count, version_ids, error_code="", sys=None):
    """Mark the most recent ``started`` row for this context/tool as succeeded or failed.

    Returns the invocation_id that was completed, or None when no matching
    started row exists (the callback was not part of a tracked turn).
    """
    sys = sys if isinstance(sys, dict) else {}
    status = STATUS_FAILED if error_code else STATUS_SUCCEEDED
    row = db.execute("""
        SELECT invocation_id, invoked_at FROM dify_tool_invocations
        WHERE request_context_hash=%s AND tool_name=%s AND status=%s
        ORDER BY invoked_at DESC LIMIT 1 FOR UPDATE
    """, (context_hash, tool_name, STATUS_STARTED)).fetchone()
    if row is None:
        return None
    elapsed = None
    if row[1] is not None:
        # ``invoked_at`` is timestamptz; compare like with like.
        elapsed = int((datetime.now(CAMPUS_TIME) - row[1]).total_seconds() * 1000)
    db.execute("""
        UPDATE dify_tool_invocations
        SET status=%s, completed_at=now(), result_count=%s, result_version_ids=%s,
            elapsed_ms=%s, error_code=%s,
            tool_workflow_run_id = CASE WHEN %s <> '' THEN %s ELSE tool_workflow_run_id END,
            app_id = CASE WHEN %s <> '' THEN %s ELSE app_id END,
            workflow_id = CASE WHEN %s <> '' THEN %s ELSE workflow_id END
        WHERE invocation_id=%s
    """, (status, int(result_count or 0), [int(v) for v in (version_ids or [])][:50], elapsed,
          error_code[:200], str(sys.get("workflow_run_id") or ""), str(sys.get("workflow_run_id") or ""),
          str(sys.get("app_id") or ""), str(sys.get("app_id") or ""),
          str(sys.get("workflow_id") or ""), str(sys.get("workflow_id") or ""), row[0]))
    return row[0]


def mark_used(db, *, context_hash, version_ids):
    """Record which authorized results the final answer actually cited.

    Kept as a separate audit action rather than a column on the invocation row:
    one turn may cite two results of the same tool call, and the citation is a
    property of the turn, not of the call.
    """
    db.execute("INSERT INTO campus_audit(action, target, operator) VALUES ('tool_result_used', %s, %s)",
               (json.dumps({"context": context_hash, "version_ids": sorted(int(v) for v in version_ids)},
                           ensure_ascii=False), "dify-audit"))


def summarize(db, context_hash):
    """Per-turn audit summary used by acceptance tests and the run report."""
    rows = db.execute("""
        SELECT tool_name, status, result_count, result_version_ids, elapsed_ms, error_code,
               tool_workflow_run_id, invoked_at
        FROM dify_tool_invocations WHERE request_context_hash=%s ORDER BY invoked_at
    """, (context_hash,)).fetchall()
    used = db.execute("""
        SELECT target FROM campus_audit
        WHERE action='tool_result_used' AND target::jsonb->>'context'=%s
    """, (context_hash,)).fetchall()
    used_ids = sorted({v for row in used for v in json.loads(row[0]).get("version_ids", [])})
    return {
        "invocations": [{"tool_name": r[0], "status": r[1], "result_count": r[2], "result_version_ids": r[3],
                         "elapsed_ms": r[4], "error_code": r[5], "tool_workflow_run_id": r[6],
                         "invoked_at": r[7]} for r in rows],
        # ``started`` counts every invocation that began (whatever its final state);
        # ``pending`` is the subset still waiting for completion.
        "started": len(rows),
        "pending": sum(1 for r in rows if r[1] == STATUS_STARTED),
        "succeeded": sum(1 for r in rows if r[1] == STATUS_SUCCEEDED),
        "failed": sum(1 for r in rows if r[1] == STATUS_FAILED),
        "authorized_version_ids": sorted({v for r in rows if r[1] == STATUS_SUCCEEDED for v in r[3]}),
        "used_version_ids": used_ids,
    }
