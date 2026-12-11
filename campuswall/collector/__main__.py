"""Command line of the collector.

    python3 -m collector run [--boards today,week] [--limit 150] [--trigger manual] [--no-submit]
    python3 -m collector status      last run, and what the platform holds
    python3 -m collector health      Xvfb, Openbox, WeChat, the accessibility bus, the mini-program

Exit status: 0 the run finished, 2 it was interrupted and can be resumed, 3 WeChat needs a person
to sign in, 4 the platform refused the service credential, 1 anything else.
"""
import argparse
import logging
import os
import sys
from datetime import datetime

from collector.client import PlatformError
from collector.config import Config, ConfigError
from collector.posts import CAMPUS_TIME
from collector.runner import Collector, Interrupted
from collector.wechat import LoginRequired

EXIT_OK, EXIT_ERROR, EXIT_INTERRUPTED, EXIT_LOGIN, EXIT_REFUSED = 0, 1, 2, 3, 4


def configure_logging(directory):
    directory.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    formatter.converter = lambda *args: datetime.now(CAMPUS_TIME).timetuple()
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for handler in (logging.FileHandler(directory / "collector.log", encoding="utf-8"),
                    logging.StreamHandler(sys.stderr)):
        handler.setFormatter(formatter)
        root.addHandler(handler)


def command_run(config, args):
    boards = tuple(board for board in args.boards.split(",") if board) or None
    if args.limit:
        config.limit = args.limit
    if args.verify_cards is not None:
        config.verify_cards = args.verify_cards
    try:
        state = Collector(config).run(trigger=args.trigger, boards=boards, deliver=not args.no_deliver)
    except LoginRequired as error:
        print(f"微信需要人工登录：{error}", file=sys.stderr)
        return EXIT_LOGIN
    except Interrupted as error:
        print(f"采集中断，可续作：{error}", file=sys.stderr)
        return EXIT_INTERRUPTED
    print(f"运行 {state['run_id']} {state['status']}")
    for board, entry in state["boards"].items():
        print(f"  {board}: {entry['status']}，读取 {len(entry['posts'])} 条，截图核对 {entry['verified']} 条，"
              f"不一致 {entry['mismatch']} 条")
    if state.get("delivery"):
        print(f"  上报：{state['delivery']}")
    return EXIT_OK


def command_flush(config, args):
    """Send the reports earlier runs left waiting."""
    collector = Collector(config)
    if collector.delivery is None:
        print("未配置平台凭据")
        return EXIT_OK
    sent, error = collector.delivery.flush()
    for item in sent:
        print(f"{item['board']}：{item['status']}，{item['entries']} 条"
              + ("（平台已有同一条上报）" if item["duplicate"] else ""))
    pending = collector.delivery.pending
    if error is not None:
        print(f"还有 {len(pending)} 条上报待发：{error}", file=sys.stderr)
        return EXIT_REFUSED if error.status in (401, 403) else EXIT_INTERRUPTED
    print(f"待发 {len(pending)} 条" if pending else "没有待发的上报")
    return EXIT_OK


def command_abandon(config, args):
    """End a run that will not be finished and report it."""
    state = Collector(config).abandon(args.reason)
    if state is None:
        print("没有未结束的运行")
    return EXIT_OK


def command_status(config, args):
    collector = Collector(config)
    state = collector.load_state()
    if state:
        print(f"上次运行 {state['run_id']}：{state['status']}，开始于 {state['started_at']}，{'已结束' if state['finished'] else '未结束'}")
        for board, entry in state["boards"].items():
            print(f"  {board}: {entry['status']}，读取 {len(entry['posts'])} 条（续作位置 {entry['read']}），"
                  f"错误：{entry['error'] or '无'}")
    else:
        print("还没有运行记录")
    if state and state.get("delivery"):
        print(f"  上报：{state['delivery']}")
    if collector.delivery is not None:
        waiting = collector.delivery.status()
        if waiting["pending"]:
            print(f"  待发上报 {waiting['pending']} 条（{waiting['oldest']} 至 {waiting['newest']}）")


def command_health(config, args):
    from recovery.health import report
    print(report(config))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="campuswall", description="云上校友圈今日、本周榜单采集")
    parser.add_argument("--config", help="配置文件路径（默认 <服务目录>/config/campuswall.toml）")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="采集榜单并提交平台")
    run.add_argument("--boards", default="", help="逗号分隔：today,week")
    run.add_argument("--limit", type=int, help="每个榜单最多读取的条数")
    run.add_argument("--verify-cards", type=int, help="每个榜单开头做截图核对的条数")
    run.add_argument("--trigger", default="manual", choices=("manual", "scheduled", "recovery"))
    run.add_argument("--no-deliver", action="store_true", help="只采集并保存本地结果，不向平台上报")
    commands.add_parser("status", help="上次运行状态与上报的送达情况")
    commands.add_parser("flush", help="重发此前未能送达的上报")
    abandon = commands.add_parser("abandon", help="结束未完成的运行并上报")
    abandon.add_argument("--reason", default="运行未能完成")
    commands.add_parser("health", help="运行环境检查")
    args = parser.parse_args(argv)
    try:
        config = Config.load(args.config)
    except ConfigError as error:
        parser.exit(EXIT_ERROR, f"{error}\n")
    os.environ["DISPLAY"] = config.display
    configure_logging(config.logs)
    return {"run": command_run, "status": command_status, "health": command_health,
            "flush": command_flush, "abandon": command_abandon}[args.command](config, args)


if __name__ == "__main__":
    sys.exit(main())
