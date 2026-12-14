"""Local Dify Compose and read-only collector checks for the platform launcher."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "dify/deploy/agent-runtime"
PATCHED = ("agent_backend", "api", "worker")


class StartupError(RuntimeError):
    pass


def fingerprint():
    return sha256(b"\0".join((RUNTIME / name).read_bytes()
                              for name in ("Dockerfile", "compose.yaml", "patch_runtime.py"))).hexdigest()


def command(argv, *, directory=ROOT, env=None, capture=True, timeout=90):
    try:
        result = subprocess.run(argv, cwd=directory, env=env, text=True, timeout=timeout,
                                stdout=subprocess.PIPE if capture else None)
    except subprocess.TimeoutExpired:
        raise StartupError("Dify 容器操作超时，请检查服务状态和构建日志") from None
    if result.returncode:
        raise StartupError(f"Dify 容器操作失败（退出码 {result.returncode}），请检查上方日志")
    return result.stdout


def local_project(docker, config):
    """Discover only a previously patched project on the configured Dify network."""
    target = config.get("runtime")
    if target is False:
        return None
    if target is not None:
        if not isinstance(target, dict) or not isinstance(target.get("files"), list) or not target["files"]:
            raise StartupError("runtime 需要 directory、project 和非空 files 列表")
        directory = Path(target["directory"]).expanduser()
        if not directory.is_absolute():
            raise StartupError("runtime.directory 必须使用绝对路径")
        return directory, target["project"], [directory / f for f in target["files"]]
    network = (config.get("network") or {}).get("name")
    if not network:
        return None
    networks = command([docker, "network", "ls", "--format", "{{.Name}}"]).splitlines()
    if network not in networks:
        return None
    project = command([docker, "network", "inspect", network, "--format",
                       '{{index .Labels "com.docker.compose.project"}}']).strip()
    if not project or project == "<no value>":
        return None
    rows = command([docker, "ps", "-a", "--filter", f"label=com.docker.compose.project={project}",
                    "--filter", "label=com.docker.compose.service=api", "--format", "{{.ID}}"]).split()
    if len(rows) != 1:
        return None
    labels = json.loads(command([docker, "inspect", rows[0], "--format", "{{json .Config.Labels}}"]))
    prefix = "com.docker.compose.project."
    files = [Path(f) for f in labels.get(prefix + "config_files", "").split(",") if f]
    if not files or files[-1].parts[-3:] != ("deploy", "agent-runtime", "compose.yaml"):
        return None
    directory = Path(labels[prefix + "working_dir"])
    envfile = labels.get(prefix + "environment_file")
    if envfile and (directory / envfile).resolve() != (directory / ".env").resolve():
        raise StartupError("Dify 使用独立环境文件，请在 runtime 中指定 env_file")
    if not directory.is_absolute() or not all(f.is_absolute() for f in files):
        raise StartupError("Dify 容器未记录绝对配置路径，请明确设置 runtime")
    return directory, project, files[:-1]


def split_waitable(topology, names):
    """Separate services compatible with `docker compose up --wait` from disabled-healthcheck ones."""
    services = topology.get("services") or {}
    checked, disabled = [], []
    for name in names:
        if (services.get(name, {}).get("healthcheck") or {}).get("disable"):
            disabled.append(name)
        else:
            checked.append(name)
    return checked, disabled


def prepare_runtime(docker, config, note):
    target = local_project(docker, config)
    if not target:
        note("runtime", "未接管本机 Dify，沿用现有服务；未核验运行时补丁")
        return
    directory, project, files = target
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", project) or not directory.is_absolute() or not files:
        raise StartupError("Dify Compose 项目名称或目录无效")
    envfile = directory / (config.get("runtime") or {}).get("env_file", ".env")
    if not all(path.is_file() for path in [envfile, *files]):
        raise StartupError("Dify Compose 配置文件或环境文件缺失")
    # Keep the original project name, order of overrides and environment file.
    args = [docker, "compose", "-p", project, "--env-file", str(envfile)]
    for path in [*files, RUNTIME / "compose.yaml"]:
        args.extend(["-f", str(path)])
    if any(path.resolve() == (RUNTIME / "compose.yaml").resolve() for path in files):
        raise StartupError("runtime.files 只填写原始 Compose 文件，运行时配置由启动程序追加")
    revision = fingerprint()
    env = dict(os.environ, SSAP_DIFY_RUNTIME_DIR=str(RUNTIME), SSAP_RUNTIME_REVISION=revision)

    def run(*options, capture=True, timeout=90):
        return command([*args, *options], directory=directory, env=env, capture=capture, timeout=timeout)

    services = set(run("config", "--services").splitlines())
    if not {*PATCHED, "worker_beat"} <= services:
        raise StartupError("Dify 项目缺少 api、worker、worker_beat 或 agent_backend")
    topology = json.loads(run("config", "--format", "json"))
    network = (config.get("network") or {}).get("name")
    if topology.get("name") != project:
        raise StartupError("Dify Compose 项目名称不匹配")
    if network and network not in {n.get("name") for n in topology["networks"].values()}:
        raise StartupError("Dify Compose 项目与平台使用的网络不一致")
    for service in PATCHED:
        spec = topology["services"][service]
        if Path(spec["build"]["context"]).resolve() != RUNTIME.resolve():
            raise StartupError("Dify 运行时构建目录不匹配")

    def current(service):
        ids = run("ps", "-a", "-q", service).split()
        return bool(ids) and all(command([docker, "inspect", cid, "--format",
            '{{index .Config.Labels "club.cyberpioneer.ssap.runtime"}}']).strip() == revision for cid in ids)

    rebuild = not all(current(service) for service in PATCHED)
    if rebuild:
        note("runtime", f"{project} 需要更新补丁，正在构建 {revision[:12]}")
        run("build", "agent_backend", "api", capture=False, timeout=1800)
    def ensure_running(service):
        ids = run("ps", "-q", service).split()
        if not ids or not all(
            command([docker, "inspect", cid, "--format", "{{.State.Status}}"]).strip() == "running"
            for cid in ids
        ):
            raise StartupError(f"{service} 容器未处于运行状态")

    def up(names, *flags, timeout=600):
        # Docker Compose --wait rejects services whose healthcheck is defined with disable: true.
        checked, disabled = split_waitable(topology, names)
        if checked:
            run("up", "-d", *flags, "--wait", "--wait-timeout", "180", *checked, capture=False, timeout=timeout)
        if disabled:
            run("up", "-d", *flags, *disabled, capture=False, timeout=timeout)
            for service in disabled:
                ensure_running(service)

    # Start dependencies without replacing unrelated services. Apply the patch only to the three owners.
    required = [*PATCHED, "worker_beat", *sorted(services & {"nginx", "plugin_daemon", "sandbox", "web"})]
    up(required, "--no-build", "--no-recreate", timeout=600)
    if rebuild:
        up(PATCHED, "--no-deps", "--no-build", timeout=240)
    for service in PATCHED:
        if not current(service):
            raise StartupError(f"{service} 运行时版本与仓库不一致")
        run("exec", "-T", service, "python", "/opt/ssap/patch_runtime.py",
            "check-backend" if service == "agent_backend" else "check-api")
    note("runtime", f"{project} 运行时 {revision[:12]} 已核验，报告最多 8 次请求、270 秒，"
         + ("已构建镜像" if rebuild else "沿用原镜像"))


def next_weekly(now):
    local = now.astimezone(timezone(timedelta(hours=8)))
    due = local.replace(hour=7, minute=0, second=0, microsecond=0) + timedelta(days=(-local.weekday()) % 7)
    return due if due > local else due + timedelta(days=7)


def collector_status(home):
    home = Path(home).expanduser().resolve()
    python = home / "runtime/venv/bin/python"
    if not python.is_file():
        return "未检测到本机采集服务，请在采集主机核对"
    schedule = "已暂停" if (home / "runtime/schedule.disabled").exists() else "未暂停"
    # Check window metadata only. Do not launch WeChat, read screen pixels or change the schedule.
    probe = """import os
from collector.config import Config
os.environ["DISPLAY"] = Config.load().display
from collector import x11
pid = x11.wechat_pid()
print("未运行" if not pid else "已检测到登录主窗口" if x11.main_window(pid) is not None else "登录状态待确认")
"""
    try:
        service = subprocess.run(["systemctl", "--user", "is-active", "campuswall.service"],
                                 capture_output=True, timeout=8, text=True)
        result = subprocess.run([str(python), "-c", probe], cwd=home, capture_output=True, timeout=15,
                                env=dict(os.environ, CAMPUSWALL_HOME=str(home)), text=True)
    except (OSError, subprocess.TimeoutExpired):
        return f"定时采集{schedule}，无法完成本机服务检查"
    login = result.stdout.strip() if result.returncode == 0 else "检查失败"
    if login not in ("未运行", "已检测到登录主窗口", "登录状态待确认"):
        login = "检查失败"
    return f"守护服务{'运行中' if service.returncode == 0 else '未确认运行'}，定时采集{schedule}，微信{login}"
