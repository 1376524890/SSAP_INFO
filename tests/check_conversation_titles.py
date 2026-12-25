"""Run with PYTHONPATH=. against an initialized test DATABASE_URL. No model calls."""
from uuid import UUID, uuid4

from fastapi import HTTPException

import campus.history as history
import campus.store as campus_store
import identity


def check(db, role):
    salt, digest = identity.credential(uuid4().hex)
    account = db.execute("INSERT INTO accounts(login,role,salt,digest) VALUES(%s,%s,%s,%s) RETURNING id",
                         (uuid4().hex, role, salt, digest)).fetchone()[0]
    user = dict(account_id=account, role=role)
    scope = campus_store.profile(db, user)
    conversation = None
    for question in ["国家奖学金申请条件有哪些", "需要哪些材料", "如何提交申请", "截止时间呢"]:
        recent = history.context(db, user, conversation, scope)[0] if conversation else []
        conversation = UUID(history.append(db, user, conversation, question, {}, [], "", scope=scope,
                                           context_ids=[key for key, _, _ in recent]))
    recent, _, _ = history.context(db, user, conversation, scope)
    assert len(recent) == 4
    assert "国家奖学金申请条件" in history.contextual_question("时间呢", recent)
    assert history.contextual_question("时间呢", []) == "时间呢"
    before = history.list_conversations(db, user)[0]
    assert len(history.read(db, user, conversation)["turns"]) == 4
    stamp, questions = history.claim_title(db, user, conversation)
    assert len(questions) == 3 and questions[-1] == "如何提交申请"
    assert history.claim_title(db, user, conversation) is None
    for invalid in ["对话 123", "学号202612345", "<script>", "标题\n内容"]:
        try:
            history.save_title(db, user, conversation, stamp, {"title": invalid})
        except HTTPException as error:
            assert error.status_code == 502
        else:
            raise AssertionError(invalid)
    title = "国家奖学金申请条件与材料"
    assert history.save_title(db, user, conversation, stamp, {"title": title}) == title
    after = history.list_conversations(db, user)[0]
    assert after["title"] == title and before["updated_at"] == after["updated_at"]
    assert history.claim_title(db, user, conversation) is None
    assert not history.list_conversations(db, dict(user, role="teacher" if role == "student" else "student"))
    db.execute("INSERT INTO identity_spaces(account_id, role, department) VALUES(%s,%s,'信息学院')",
               (account, role))
    assert not history.context(db, user, conversation, campus_store.profile(db, user))[0]
    assert history.list_conversations(db, user)[0]["title"] is None
    assert history.read(db, user, conversation)["turns"][0]["question"] == "此轮对话已隐藏"
    history.delete(db, user, conversation)
    assert history.list_conversations(db, user) == []


if __name__ == "__main__":
    with identity.connect() as connection:
        with connection.transaction(force_rollback=True):
            for space in ("student", "teacher"):
                check(connection, space)
                print(space, "OK")
