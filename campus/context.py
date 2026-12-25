"""Short-lived, opaque request contexts binding one Dify turn to a platform principal.

FastAPI mints a random 128-bit ``request_context_id`` per question turn. The
handle is stored (hashed) bound to the signed-in account, role, department,
position, the Dify app, the per-app user alias, the platform conversation and
an expiry. Workflow tools receive only business parameters plus this handle;
the handle carries no identity and is unguessable. ``resolve()`` validates the
workspace bearer (department-scoped ``DIFY_INSIGHTS_TOKENS``), the handle, the
expiry, single use and the app binding, then returns only the scope a tool may
use. One handle may be resolved by several tool calls of the *same* turn (a
teacher may call three tools), so the use counter is bounded rather than 1.
"""
import hashlib
import campus.security as security
import logging
import secrets

from campus.store import CAMPUS_TIME

logger = logging.getLogger(__name__)
TTL_SECONDS = 600
# One handle serves every tool callback of one turn (a retrieval is two: resolve and authorize). Twelve
# was spent by a turn that called the statistics tool a few times before it gave up (2026-12-22: 17
# callbacks, the last 11 refused as 「exhausted」, the turn stopped as a loop although the teacher had
# every right). The turn budget (campus_turn_budget, 40 callbacks) is the real ceiling; this only
# bounds one handle.
MAX_USES = 40


def initialize(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS request_contexts (
            id text PRIMARY KEY,
            account_id bigint NOT NULL,
            role text NOT NULL,
            department text NOT NULL,
            position text NOT NULL,
            app text NOT NULL,
            alias text NOT NULL,
            conversation_id uuid,
            dify_conversation_id text,
            expires_at timestamptz NOT NULL,
            uses int NOT NULL DEFAULT 0,
            created_at timestamptz NOT NULL DEFAULT now()
        );
        ALTER TABLE request_contexts ADD COLUMN IF NOT EXISTS profile_query jsonb;
        ALTER TABLE request_contexts ADD COLUMN IF NOT EXISTS profile_receipt text;
        CREATE INDEX IF NOT EXISTS request_contexts_expiry ON request_contexts(expires_at);
    """)


def _hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def hash_of(context_id):
    """Stable hash of a handle for audit rows; never stores the handle itself."""
    return _hash(context_id) if isinstance(context_id, str) else ""


def issue(db, *, user, app, conversation_id="", dify_conversation_id="", alias=""):
    """Mint one handle for ``user`` on ``app``. Returns the opaque request_context_id."""
    from datetime import datetime, timedelta
    security.bind_principal(db, user)
    scope = _profile(db, user)
    handle = secrets.token_urlsafe(24)  # 128 bits, URL-safe, no padding
    now = datetime.now(CAMPUS_TIME)
    db.execute("""
        INSERT INTO request_contexts(id, account_id, role, department, position, app, alias,
                                     conversation_id, dify_conversation_id, expires_at, session_hash)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,decode(ssap_claim('session'),'hex'))
    """, (_hash(handle), scope["account_id"], scope["role"], scope["department"], scope["position"],
          app, alias, conversation_id or None, dify_conversation_id or None, now + timedelta(seconds=TTL_SECONDS)))
    return handle


def _profile(db, user):
    import campus.store as campus_store
    return campus_store.profile(db, user)


def resolve(db, *, context_id, app, token_scopes):
    """Validate a handle for ``app`` and return the scope it may be used for.

    ``token_scopes`` are the departments the calling workspace credential may
    read (from ``DIFY_INSIGHTS_TOKENS``); ``None`` means "no department
    restriction". Returns ``{"valid": False, "reason": ...}`` or the scope.
    Never raises on invalid input: the tool treats it as "retrieve nothing".
    """
    from datetime import datetime
    if not isinstance(context_id, str) or not 16 <= len(context_id) <= 64:
        return {"valid": False, "reason": "malformed"}
    security.bind_callback(db, _hash(context_id))
    row = db.execute("SELECT account_id, role, department, position, app, conversation_id, expires_at, uses "
                     "FROM request_contexts WHERE id=%s", (_hash(context_id),)).fetchone()
    if row is None:
        return {"valid": False, "reason": "unknown"}
    account_id, role, department, position, bound_app, conversation_id, expires_at, uses = row
    now = datetime.now(CAMPUS_TIME)
    if now >= expires_at:
        return {"valid": False, "reason": "expired"}
    if uses >= MAX_USES:
        return {"valid": False, "reason": "exhausted"}
    # ``app=None`` means "the handle says": used by endpoints that serve several tools.
    if app is not None and bound_app != app:
        return {"valid": False, "reason": "app_mismatch"}
    # Teacher scope is department-bound: the calling credential must be allowed
    # to read the caller's department, so a teacher cannot resolve a handle
    # scoped to another department. Student retrieval reads only public student
    # libraries, so it is not restricted by the credential's department list.
    if bound_app != "student_chat" and token_scopes is not None and department and department not in token_scopes:
        return {"valid": False, "reason": "department_not_in_token_scope"}
    if not security.current_principal(db):
        return {"valid": False, "reason": "scope_changed"}
    member = db.execute("""
        SELECT 1 FROM accounts WHERE id=%s AND active AND
            (role=%s OR EXISTS (SELECT 1 FROM identity_spaces WHERE account_id=%s AND role=%s))
    """, (account_id, role, account_id, role)).fetchone()
    if member is None:
        return {"valid": False, "reason": "account_inactive"}
    current = _profile(db, {"account_id": account_id, "role": role})
    if department != current["department"] or position != current["position"]:
        return {"valid": False, "reason": "scope_changed"}
    updated = db.execute("UPDATE request_contexts SET uses = uses + 1 WHERE id=%s AND uses < %s",
                         (_hash(context_id), MAX_USES))
    if not updated.rowcount:
        return {"valid": False, "reason": "exhausted"}
    return {"valid": True, "account_id": account_id, "role": role, "department": department,
            "position": position, "app": bound_app, "conversation_id": str(conversation_id) if conversation_id else ""}


def uses(db, context_id):
    """How many workflow tools have resolved ``context_id`` so far (0 once the handle is purged)."""
    security.bind_callback(db, _hash(context_id))
    row = db.execute("SELECT uses FROM request_contexts WHERE id=%s", (_hash(context_id),)).fetchone()
    return row[0] if row else 0


def purge(db):
    db.execute("DELETE FROM request_contexts WHERE expires_at < now() - interval '1 day'")
