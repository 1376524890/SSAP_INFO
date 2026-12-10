"""Command line of the collector.

    python3 -m collector run [--boards today,week] [--limit 150] [--trigger manual] [--no-submit]
    python3 -m collector status      last run, and what the platform holds
    python3 -m collector health      Xvfb, Openbox, WeChat, the accessibility bus, the mini-program

Exit status: 0 the run finished, 2 it was interrupted and can be resumed, 3 WeChat needs a person
to sign in, 1 anything else.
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

EXIT_OK, EXIT_ERROR, EXIT_INTERRUPTED, EXIT_LOGIN = 0, 1, 2, 3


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
        print(f"  平台批次：{state['delivery']}")
    return EXIT_OK


def command_flush(config, args):
    """Send batches earlier runs prepared but could not get through."""
    collector = Collector(config)
    if collector.delivery is None:
        print("未配置平台凭据")
        return EXIT_OK
    try:
        sent = collector.delivery.retry_pending()
    except PlatformError as error:
        print(f"批次仍未提交：{error}", file=sys.stderr)
        return EXIT_INTERRUPTED
    for item in sent:
        print(f"{item['week']}：已提交 {item['sent']}，修订号 {item['revision']}，{item['batch_posts']} 条")
    print("没有待重试的批次" if not sent else "")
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
    if collector.delivery is not None:
        for week in collector.delivery.status():
            delivered = week["delivered"]
            print(f"  {week['week']} 周：本地 {week['posts']} 条，"
                  + (f"平台已收修订号 {delivered['revision']}（{delivered['status']}，{delivered['posts']} 条）"
                     if delivered else "平台尚未收到批次")
                  + ("，有待重试的批次" if week["pending"] else ""))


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
    run.add_argument("--no-deliver", action="store_true", help="只采集并保存本地结果，不向平台提交批次")
    commands.add_parser("status", help="上次运行状态与各周批次的提交情况")
    commands.add_parser("flush", help="重试此前未能提交的批次")
    commands.add_parser("health", help="运行环境检查")
    args = parser.parse_args(argv)
    try:
        config = Config.load(args.config)
    except ConfigError as error:
        parser.exit(EXIT_ERROR, f"{error}\n")
    os.environ["DISPLAY"] = config.display
    configure_logging(config.logs)
    return {"run": command_run, "status": command_status, "health": command_health,
            "flush": command_flush}[args.command](config, args)


if __name__ == "__main__":
    sys.exit(main())
