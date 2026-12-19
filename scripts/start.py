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
    argparse.ArgumentParser(description="构建并启动智绘学工双端体验环境").parse_args()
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
    run([*compose, "up", "-d", "--wait", "db"], "数据库未就绪")
    run([*compose, "run", "--rm", "--build", "--no-deps", "-T", "migrate"],
        "数据库迁移或行级权限检查失败，停止启动。")
    variables = subprocess.check_output([*compose, "config", "--environment"], cwd=ROOT, text=True)
    config = next((line.partition("=")[2] for line in variables.splitlines()
                   if line.startswith("DIFY_DEPLOY_CONFIG=")), "")
    if config:
        if subprocess.run([str(python_path), "-c", "import yaml"], cwd=ROOT, capture_output=True).returncode:
            run([str(python_path), "-m", "pip", "install", "-r", str(ROOT / "dify/deploy/requirements.txt")],
                "安装 Dify 部署依赖失败。")
        run([str(python_path), str(ROOT / "scripts/dify_deploy.py"), "--config", config, "--docker", docker],
            "Dify 部署或平台验收未通过，请查看上方失败阶段。")
    else:
        print("未设置 DIFY_DEPLOY_CONFIG，仅构建平台并等待应用与数据库就绪，跳过 Dify 部署与双端验收", flush=True)
        run([*compose, "up", "--build", "--wait"],
            "启动失败。请在项目根目录运行 docker compose logs 查看日志。")
    print("登录入口    http://localhost:8080/login")
    print("学生端      http://localhost:8080/        账号 student01")
    print("教师端      http://localhost:8080/staff/  账号 teacher01")
    print("初始密码记录在项目根目录 .env。")


if __name__ == "__main__":
    main()
