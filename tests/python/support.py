"""Shared setup for the Python tests: a fresh database, scripted Dify and model endpoints, and synthetic materials.

The tests need a PostgreSQL server reachable through DATABASE_URL (the Compose stack provides one) and nothing
else: no real Dify, no real model, no keys. Everything here is fictional.
"""
import os
from pathlib import Path
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import psycopg  # noqa: E402

from fakes import fake_dify, fake_model, score_by_title  # noqa: E402,F401

DATASET = "11111111-1111-1111-1111-111111111111"
SOURCE = "python-test"
STUDENT = {"login": "student01", "role": "student", "home": "/", "department": "信息学院", "position": "", "insights": False}
COUNSELOR = dict(STUDENT, login="teacher01", role="teacher", home="/staff/", position="辅导员")


def fresh_database(name="ssap_python_test"):
    """Drop and recreate a separate database on the same server; point DATABASE_URL at it."""
    base, _, current = os.environ["DATABASE_URL"].rpartition("/")
    assert current, os.environ["DATABASE_URL"]
    with psycopg.connect(base + "/postgres", autocommit=True) as db:
        db.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        db.execute(f'CREATE DATABASE "{name}"')
    os.environ["DATABASE_URL"] = f"{base}/{name}"


def initialize():
    import campus_store
    import identity
    with identity.connect() as db:
        identity.initialize(db)
        campus_store.initialize(db)


def material(document, title, body, *, keywords=("检索词",), roles=("student",), position="", department="信息学院",
             version="v1", category="政策", **extra):
    values = {"document": document, "source": SOURCE, "version": version, "title": title, "category": category,
              "keywords": list(keywords), "publisher": "测试", "audience": "测试", "department": department,
              "audience_roles": list(roles), "position": position, "body": body,
              "effective_on": "2026-01-01", "original_url": f"https://example.invalid/{document}/{version}"}
    values.update(extra)
    return values


def register_source():
    import campus_operations
    import identity
    with identity.connect() as db:
        if not db.execute("SELECT 1 FROM campus_sources WHERE key=%s", (SOURCE,)).fetchone():
            campus_operations.register(db, campus_operations.Source(
                key=SOURCE, name="Python 测试资料", kind="人工补充", owner="测试", homepage="https://example.invalid/",
                department="信息学院", cadence="仅测试"))


def index_state(entries):
    """Index rows of the given materials: document, version, state, ready, pending request, last error."""
    import campus_dify
    import identity
    wanted = {(entry["document"], entry["version"]) for entry in entries}
    with identity.connect() as db:
        return [row for row in db.execute("""
            SELECT v.document, v.version, v.state, i.ready, i.requested_by, i.last_error
            FROM campus_dify_index i JOIN campus_versions v ON v.id = i.version_id WHERE i.dataset_id = %s""",
            (campus_dify.configuration().dataset,)).fetchall() if (row[0], row[1]) in wanted]


def published(entries):
    rows = index_state(entries)
    return len(rows) == len(entries) and all(row[2] == "published" and row[3] and not row[4] for row in rows)


def run_index_loop(done, timeout=30):
    """Drive the index worker in this process until done() holds.

    A running application takes the same advisory lock between jobs, so "no work done" is not "finished".
    """
    import time
    import campus_dify
    import campus_indexing
    knowledge = campus_dify.configuration()
    deadline = time.monotonic() + timeout
    while not done():
        worked = campus_indexing.synchronize_one(knowledge)
        if time.monotonic() > deadline:
            raise AssertionError("the index worker did not settle in time")
        time.sleep(0 if worked else 0.05)


def stage_and_publish(entries, operator="python-test"):
    """Stage every material, publish it, and run the index worker until every version is published and ready."""
    import campus_operations
    import identity
    with identity.connect() as db:
        for entry in entries:
            campus_operations.stage(db, campus_operations.Material.model_validate(entry))
        for entry in entries:
            campus_operations.publish(db, entry["document"], entry["version"], operator)
    run_index_loop(lambda: published(entries))
    return index_state(entries)


def markers(document):
    """The remote markers the platform has recorded for a document."""
    import identity
    with identity.connect() as db:
        return [str(row[0]) for row in db.execute(
            "SELECT i.marker FROM campus_dify_index i JOIN campus_versions v ON v.id = i.version_id "
            "WHERE v.document = %s", (document,)).fetchall()]


def due_now():
    """A failed job waits a minute before its retry; a test does not wait."""
    import identity
    with identity.connect() as db:
        db.execute("UPDATE campus_dify_index SET next_attempt = now()")


def evidence(scope, question, document=""):
    """The platform's retrieval for one question: what the page and the answer model receive as evidence.
    `document` restricts the search to one document, as the page does when a teacher brings a material in."""
    import campus_dify
    import campus_store
    import identity
    with identity.connect() as db:
        return campus_dify.evidence(db, campus_dify.configuration(), campus_store.materials(db, scope, document=document), question)


def configure(dify, model=None, min_score="0.1"):
    """Point the platform at the scripted endpoints. Nothing here talks to a real service."""
    os.environ.update({
        "DIFY_KNOWLEDGE_BASE_URL": dify.url + "/v1", "DIFY_KNOWLEDGE_KEY": "test-key", "DIFY_DATASET_ID": DATASET,
        "DIFY_RERANK_PROVIDER": "fake/provider", "DIFY_RERANK_MODEL": "fake-rerank", "DIFY_MIN_SCORE": min_score,
        "DIFY_BASE_URL": "", "DIFY_WORKFLOW_KEY": "",
        "MODEL_BASE_URL": model.url + "/v1" if model else "", "MODEL_API_KEY": "test-key" if model else "",
        "MODEL_NAME": "fake-chat" if model else ""})


def retrieve_requests(dify):
    return [body for method, path, body in dify.requests if method == "POST" and path.endswith("/retrieve")]


def requested_markers(dify):
    return [{condition["value"] for condition in body["retrieval_model"]["metadata_filtering_conditions"]["conditions"]}
            for body in retrieve_requests(dify)]


def unique(prefix):
    return f"{prefix}-{uuid4().hex[:10]}"
