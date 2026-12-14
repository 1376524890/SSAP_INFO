"""Collector settings: one TOML file in the service directory.

The file holds the platform token as well, so it stays in the service directory with owner-only
permissions and is never committed; ``config/campuswall.example.toml`` in the repository is the
template.
"""
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


def home():
    """The service directory: ``CAMPUSWALL_HOME``, or the parent of this package."""
    return Path(os.environ.get("CAMPUSWALL_HOME") or Path(__file__).resolve().parents[1]).resolve()


class ConfigError(RuntimeError):
    """The configuration is missing or inconsistent."""


@dataclass
class Config:
    base_url: str = "http://127.0.0.1:8080"
    token: str = ""
    # The scope the platform's campus wall credential is bound to, and the scope of a report.
    # The wall is the whole school's: "全校", not one department.
    scope: str = ""
    boards: tuple = ("today", "week")
    # A board is read from its top down to this many posts. The today board alone runs to
    # several hundred; the head of a ranking is what the later analysis works with.
    limit: int = 150
    # OCR reads the screen only where nothing else can: the sign-in window of WeChat. By default
    # no post is re-read from the screen; raise this to have the first N posts of each board
    # checked against a screenshot.
    verify_cards: int = 0
    verify_pixels: bool = True
    daily_at: str = "08:00"
    # Day of week for scheduled ``week`` board runs (mon..sun, or empty for every day).
    weekly_day: str = "mon"
    timezone: str = "Asia/Shanghai"
    # How long one run waits for a person to sign WeChat in before it hands control back. The
    # daemon then keeps tending the desktop and starts the run again, so the wait does not hold
    # up the supervision.
    login_wait: int = 120
    request_timeout: int = 30
    chunk_size: int = 50
    directory: Path = field(default_factory=home)
    # How often the daemon looks at the desktop and the schedule, in seconds.
    tick: int = 60
    # The WeChat desktop, as ~/apps/wechat/start.sh sets it up.
    display: str = ":99"
    screen: str = "1440x900x24"
    lang: str = "en_US.UTF-8"
    vnc_port: int = 5900
    novnc_port: int = 6080
    novnc_web: str = "/usr/share/novnc"
    # Optional webhook that receives operational alerts as JSON when a person is needed.
    webhook: str = ""
    # Optional fixed WeChat chat entry (Option B): open the school-specific mini-program card/link
    # from a dedicated chat (e.g. "File Transfer" / "文件传输助手") instead of the generic panel.
    entry_chat: str = ""
    entry_text: str = ""
    expected_circle: str = ""

    @classmethod
    def load(cls, path=None):
        file = Path(path) if path else home() / "config" / "campuswall.toml"
        if not file.is_file():
            raise ConfigError(f"找不到配置文件 {file}")
        with file.open("rb") as handle:
            data = tomllib.load(handle)
        boards = tuple(data.get("collect", {}).get("boards", list(cls.boards)))
        if not boards or any(board not in ("today", "week") for board in boards):
            raise ConfigError("collect.boards 只能包含 today 和 week")
        config = cls(
            base_url=data.get("platform", {}).get("base_url", cls.base_url).rstrip("/"),
            token=data.get("platform", {}).get("token", "").strip(),
            scope=data.get("platform", {}).get("scope", "").strip(),
            boards=boards,
            limit=int(data.get("collect", {}).get("limit", cls.limit)),
            verify_cards=int(data.get("collect", {}).get("verify_cards", cls.verify_cards)),
            verify_pixels=bool(data.get("collect", {}).get("verify_pixels", cls.verify_pixels)),
            daily_at=data.get("schedule", {}).get("daily_at", cls.daily_at),
            weekly_day=str(data.get("schedule", {}).get("weekly_day", cls.weekly_day)).strip(),
            timezone=data.get("schedule", {}).get("timezone", cls.timezone),
            login_wait=int(data.get("session", {}).get("login_wait", cls.login_wait)),
            tick=int(data.get("service", {}).get("tick", cls.tick)),
            display=data.get("session", {}).get("display", cls.display),
            screen=data.get("session", {}).get("screen", cls.screen),
            lang=data.get("session", {}).get("lang", cls.lang),
            vnc_port=int(data.get("session", {}).get("vnc_port", cls.vnc_port)),
            novnc_port=int(data.get("session", {}).get("novnc_port", cls.novnc_port)),
            novnc_web=data.get("session", {}).get("novnc_web", cls.novnc_web),
            webhook=data.get("notify", {}).get("webhook", "").strip(),
            chunk_size=int(data.get("collect", {}).get("chunk_size", cls.chunk_size)),
            directory=Path(data.get("service", {}).get("directory", home())).resolve(),
            entry_chat=str(data.get("applet", {}).get("entry_chat", cls.entry_chat)).strip(),
            entry_text=str(data.get("applet", {}).get("entry_text", cls.entry_text)).strip(),
            expected_circle=str(data.get("applet", {}).get("expected_circle", cls.expected_circle)).strip(),
        )
        if config.limit < 1 or config.chunk_size < 1 or config.verify_cards < 0:
            raise ConfigError("limit、chunk_size 须大于 0，verify_cards 不能为负")
        from recovery.schedule import parse_weekday
        try:
            parse_weekday(config.weekly_day)
        except ValueError as error:
            raise ConfigError(str(error)) from None
        return config

    @property
    def storage(self):
        return self.directory / "storage"

    @property
    def logs(self):
        return self.directory / "logs"

    @property
    def runtime(self):
        return self.directory / "runtime"
