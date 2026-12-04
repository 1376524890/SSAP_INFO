"""Generate local-only initial passwords without overwriting an existing file."""
import os
from pathlib import Path
import secrets

path = Path(__file__).resolve().parents[1] / ".env"
if path.exists():
    print("使用已有的 .env 配置")
    raise SystemExit(0)
with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as stream:
    for role in ("STUDENT", "TEACHER"):
        stream.write(f"{role}_DEMO_PASSWORD={secrets.token_urlsafe(18)}\n")
print("初始密码已写入项目根目录 .env")
