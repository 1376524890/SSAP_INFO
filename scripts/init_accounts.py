"""Provision secrets once for both fresh installations and existing .env files."""

import base64
import os
import secrets
from pathlib import Path

path = Path(__file__).resolve().parents[1] / ".env"
existing = path.read_text(encoding="utf-8") if path.exists() else ""
keys = {line.partition("=")[0].strip() for line in existing.splitlines()}
values = {
    "SSAP_ADMIN_PASSWORD": secrets.token_urlsafe(24),
    "SSAP_AI_KEY": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
}
if not path.exists():
    values["SSAP_MIGRATION_PASSWORD"] = secrets.token_hex(32)
    values["SSAP_APP_PASSWORD"] = secrets.token_hex(32)
    values["SSAP_DB_SIGNING_KEY"] = secrets.token_hex(32)
    for role in ("STUDENT", "TEACHER"):
        values[f"{role}_DEMO_PASSWORD"] = secrets.token_urlsafe(18)
missing = [f"{k}={v}\n" for k, v in values.items() if k not in keys]
if missing:
    with os.fdopen(
        os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600),
        "a",
        encoding="utf-8",
    ) as stream:
        if existing and not existing.endswith("\n"):
            stream.write("\n")
        stream.writelines(missing)
    print("已补充 .env 中缺少的管理配置，请妥善保管")
