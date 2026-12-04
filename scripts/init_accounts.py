"""Generate local-only initial passwords without overwriting an existing file."""
import os
from pathlib import Path
import secrets

path = Path(__file__).resolve().parents[1] / ".env"
if path.exists():
    raise SystemExit(".env 已存在。可直接启动；已有自定义配置时请补齐 STUDENT_DEMO_PASSWORD 和 TEACHER_DEMO_PASSWORD。")
with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as stream:
    for role in ("STUDENT", "TEACHER"):
        stream.write(f"{role}_DEMO_PASSWORD={secrets.token_urlsafe(18)}\n")
print("初始密码已写入项目根目录 .env")
