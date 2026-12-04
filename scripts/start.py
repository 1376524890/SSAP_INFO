"""Start the local student and teacher demo."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
VENV = ROOT / ".venv"
ENV_FILE = ROOT / ".env"


def run(command, failure, *, quiet=False):
    result = subprocess.run(
        command, cwd=ROOT, stdout=subprocess.DEVNULL if quiet else None
    )
    if result.returncode:
        print(failure, file=sys.stderr)
        raise SystemExit(result.returncode)


def main():
    argparse.ArgumentParser(description="构建并启动智汇学工双端体验环境").parse_args()
    if sys.version_info < (3, 10):
        raise SystemExit("请安装 Python 3.10 或更高版本。")

    docker = shutil.which("docker")
    if docker is None:
        raise SystemExit("未找到 Docker。请安装 Docker 和 Docker Compose V2。")

    print("检查 Docker 和 Compose", flush=True)
    run([docker, "compose", "version"], "请安装 Docker Compose V2。", quiet=True)
    run([docker, "info"], "请启动 Docker 并确认当前账号可以访问 Docker。", quiet=True)

    python_path = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not (VENV / "pyvenv.cfg").is_file() or not python_path.is_file():
        print("创建项目 Python 虚拟环境", flush=True)
        run(
            [sys.executable, "-m", "venv", str(VENV)],
            "创建虚拟环境失败。请确认当前 Python 安装包含 venv 和 pip。",
        )
    run(
        [str(python_path), str(ROOT / "scripts" / "init_accounts.py")],
        "初始化账号配置失败。请检查项目目录和 .env 文件权限。",
    )

    compose = [docker, "compose", "--env-file", str(ENV_FILE)]
    run(
        [*compose, "config", "--quiet"],
        "Compose 配置无效。请检查 .env 和 compose.yaml。",
    )
    print("构建镜像并等待应用与数据库就绪", flush=True)
    run(
        [*compose, "up", "--build", "--wait"],
        "启动失败。请在项目根目录运行 docker compose logs 查看日志。",
    )
    print("登录入口    http://localhost:8080/login")
    print("学生端      http://localhost:8080/        账号 student01")
    print("教师端      http://localhost:8080/staff/  账号 teacher01")
    print("初始密码记录在项目根目录 .env。")


if __name__ == "__main__":
    main()
