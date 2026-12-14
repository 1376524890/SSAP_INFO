"""The 云上校友圈 mini-program as the collector reads and drives it.

Everything is located by what the page publishes about itself — its CSS classes and its exact
text — never by a screen position and never by a list that belongs to the signed-in account.
So the collector still works when the window is resized, when the account is replaced, or when
a list is reordered; and when the page is not the one it expects it stops with an error instead
of clicking somewhere it should not.

Only two boards are ever opened: 今日 and 本周. A board is used only after the page itself
reports it as the active tab, so a layout change cannot send the collector to 本月 or 总榜.
"""
import time
from concurrent.futures import ThreadPoolExecutor

from collector import atspi
from collector.posts import PAGE_TEXT, SOURCE, Post, parse_count, parse_time

APPLET_TITLE = "云上校友圈"
CIRCLE_TITLE = "校友圈"
# Only these two boards are collected; the others the page offers are never opened.
BOARDS = {"today": "今日", "week": "本周"}
OTHER_BOARDS = ("本月", "本年", "总榜")
# The page labels its third interaction 蹲蹲. 蹭蹭 is accepted in case a version renames it.
INTERACTION_LABELS = ("蹲蹲", "蹭蹭")
VIEW_SUFFIX = "次围观"
END_MARKERS = ("没有更多", "到底", "加载完", "已经到底", "暂无更多", "没有更多了")
UNSELECTED_SCHOOL_MARKERS = ("切换学校", "进入到自己学校的圈子")


class PageError(RuntimeError):
    """The mini-program is not showing the page the collector expected."""


def documents(frame):
    """The mini-program's page documents in stack order; the last one is on top."""
    found = []
    queue = [frame]
    while queue:
        node = queue.pop(0)
        if node.role == "document web" and node.name == "Page-Frame":
            found.append(node)
            continue
        queue.extend(node.children())
    return found


def top(frame, timeout=20):
    """The page on top of the stack, waiting for the program to publish one after it opens."""
    deadline = time.monotonic() + timeout
    while True:
        pages = documents(frame)
        if pages:
            return pages[-1]
        if time.monotonic() >= deadline:
            raise PageError("小程序没有打开任何页面")
        time.sleep(0.4)


def title(page):
    """The title the page shows in its navigation bar."""
    bar = page.find_class("nav-common-title", limit=80)
    return first_text(bar) if bar is not None else ""


def first_text(node):
    """The first text a subtree shows, in reading order."""
    found = node.leaf_texts(limit=40)
    return found[0] if found else ""


def texts(node):
    """Every text a subtree shows, in reading order."""
    return node.leaf_texts()


def verify_circle(frame, expected_circle="", timeout=15):
    """Confirm the open mini-program is inside the target school circle, not the unselected guide."""
    deadline = time.monotonic() + timeout
    while True:
        # Check every stacked page document (home page carries the school circle header even when
        # the 校友圈 ranking page is pushed on top), falling back to the frame itself for stubs.
        roots = documents(frame) if hasattr(frame, "children") and hasattr(frame, "role") else [frame]
        seen = []
        for root in roots:
            seen.extend(root.leaf_texts(limit=120))
        joined = "\n".join(seen)
        if any(marker in joined for marker in UNSELECTED_SCHOOL_MARKERS):
            raise PageError("小程序停留在未选择学校的默认引导页，请从指定学校卡片或链接重新打开")
        if joined and (not expected_circle or expected_circle in joined):
            return
        if time.monotonic() >= deadline:
            if expected_circle:
                raise PageError(f"小程序当前未处于预期圈子「{expected_circle}」")
            raise PageError("小程序页面内容未加载完成")
        time.sleep(0.5)


def enter_circle(frame, timeout=25):
    """Open the ranking page from the mini-program home and return it.

    The home page carries the entry at the end of its hot-topic banner. The entry has no text, so
    it is found by its class; a later version that names the entry is found by that name instead.
    The home page takes a moment to render after the program opens, so both are waited for.
    """
    deadline = time.monotonic() + timeout
    entry = how = None
    while True:
        page = top(frame, timeout=max(3.0, deadline - time.monotonic()))
        name = title(page)
        if name == CIRCLE_TITLE:
            return page
        if entry is None:
            entry = (page.find_class("remenhuati", limit=200, under="home-swiper")
                     or page.find_text(CIRCLE_TITLE, limit=200) or page.find_text("热门话题", limit=200))
            if entry is not None:
                how, _ = entry.activate()
        if time.monotonic() >= deadline:
            if entry is None:
                raise PageError(f"小程序首页没有找到「校友圈」入口（当前页面：{name!r}）")
            raise PageError(f"点击后没有进入「校友圈」（当前页面：{name!r}，点击方式 {how}）")
        time.sleep(0.6)


def tabs(page):
    """Board tabs of the ranking page: (label, node, is_active), left to right."""
    container = page.find_class("tabs", limit=120)
    if container is None:
        return []
    result = []
    for item in container.children():
        label = "".join(texts(item))
        if label:
            result.append((label, item, item.has_class("active")))
    return result


def post_list(page):
    return page.find_class("post-list", limit=260)


def cards(page):
    """The post cards the board has rendered, in rank order."""
    listing = post_list(page)
    if listing is None:
        return []
    return [child for child in listing.children() if child.has_class("post-item")]


def select_board(frame, board_type, timeout=25):
    """Make ``board_type`` the active board and return its page.

    The wanted tab is the only one ever activated, and the page must then report that same tab
    as active with a rendered list before the board is used.
    """
    if board_type not in BOARDS:
        raise ValueError(f"不采集的榜单：{board_type}")
    wanted = BOARDS[board_type]
    deadline = time.monotonic() + timeout
    page = enter_circle(frame, timeout=max(5.0, deadline - time.monotonic()))
    clicked = False
    while True:
        current = tabs(page)
        active = [label for label, _, is_active in current if is_active]
        if active == [wanted]:
            if post_list(page) is not None:
                return page
        elif not clicked and any(label == wanted for label, _, _ in current):
            # Never a neighbouring tab, even when the active one is missing.
            node = next(item for label, item, _ in current if label == wanted)
            node.activate()
            clicked = True
        if time.monotonic() >= deadline:
            state = f"当前榜单 {active}" if active else "未找到榜单标签"
            raise PageError(f"未能进入「{wanted}」榜单：{state}")
        time.sleep(0.8)
        page = top(frame)


def read_card(item, rank, board_type, collected_at):
    """Read one rendered post card into a Post. Unknown fields stay empty, never guessed.

    The footer's three counts are told apart by the page's own classes; the third is the one
    that carries the interaction label. Without those classes the footer falls back to being
    read from its labels alone.

    ``post.evidence`` keeps what the page showed for the time and count fields together with
    where it showed it, so the screen can be read again at those places as a check.
    """
    header = item.find_class("post-header", max_depth=1, limit=12)
    bottom = item.find_class("post-bottom-container", max_depth=1, limit=12)
    if bottom is None:
        raise PageError(f"第 {rank} 张卡片没有正文区域")
    fields = dict(published_text="", content="", view_text="", like_text="", comment_text="",
                  interaction_text="", has_more_link=False)
    evidence = {}

    def note(name, node):
        if node is not None:
            evidence[name] = node.name
            fields[name + "_node"] = node

    if header is not None:
        when = header.find_class("post-time-detail", max_depth=2, limit=12)
        leaves = when.leaves() if when is not None else []
        if leaves:
            fields["published_text"] = leaves[0].name
            note("published", leaves[0])
        if not fields["published_text"]:
            # No class hook for the time: take the header text that is a time label.
            fields["published_text"] = next(
                (name for name in texts(header) if parse_time(name, collected_at)[0] is not None), "")
    parts = bottom.children()
    content = bottom.find_class("post-content", max_depth=2, limit=12)
    if content is None and parts:
        content = parts[0]
    if content is not None:
        fields["content"] = "\n".join(texts(content))
    fields["has_more_link"] = bottom.find_class("post-content-more", max_depth=1, limit=12) is not None
    for group in parts:
        leaves = group.leaves()
        if group.has_class("post-time") and leaves:
            fields["view_text"] = leaves[0].name.removesuffix(VIEW_SUFFIX)
            note("views", leaves[0])
        elif group.has_class("action-item-like") and leaves:
            fields["like_text"] = leaves[0].name
            note("like", leaves[0])
        elif group.has_class("action-item"):
            if any(leaf.name in INTERACTION_LABELS for leaf in leaves):
                number = next((leaf for leaf in leaves if parse_count(leaf.name) is not None), None)
                if number is not None:
                    fields["interaction_text"] = number.name
                    note("interaction", number)
            elif not fields["comment_text"] and leaves:
                fields["comment_text"] = leaves[0].name
                note("comment", leaves[0])
    nodes = {name.removesuffix("_node"): fields.pop(name) for name in list(fields) if name.endswith("_node")}
    post = Post(SOURCE, board_type, rank, collected_at, extraction_method=PAGE_TEXT, **fields)
    post.evidence = {name: (evidence[name], nodes[name].extents) for name in nodes}
    if not post.view_text and not post.like_text:
        read_footer_by_pattern(bottom, post)
    return post


def read_cards(items, board_type, collected_at, first_rank=1, workers=6):
    """Read rendered cards in parallel: each card is a few dozen bus calls.

    ``first_rank`` is the rank of the first item given, so a slice of the board keeps its ranks.
    """
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(
            lambda pair: read_card(pair[1], first_rank + pair[0], board_type, collected_at), enumerate(items)))


def view_area(frame, page):
    """(x, y, width, height) of the board's visible list: the window below its fixed tab bar."""
    x, y, width, height = frame.extents
    tabs = page.find_class("tabs", limit=120)
    bottom = tabs.extents[1] + tabs.extents[3] + 2 if tabs is not None and tabs.extents else y + 120
    return x + 2, bottom, width - 4, y + height - bottom - 2


def scroll_by(pointer, view, delta, pixels_per_click):
    """Scroll the list by ``delta`` pixels; positive is down."""
    x, y, width, height = view
    pointer.wheel(x + width // 2, y + height // 2, clicks=max(1, round(abs(delta) / pixels_per_click)),
                  down=delta > 0)


def pixels_per_click(pointer, view, listing):
    """How far one wheel notch moves this list, measured rather than assumed."""
    x, y, width, height = view
    before = listing.extents[1]
    pointer.wheel(x + width // 2, y + height // 2, clicks=5)
    time.sleep(0.6)
    after = listing.extents[1]
    return max(20.0, (before - after) / 5) if before > after else 130.0


# The first card of a board sits directly under the fixed tab bar; a few pixels of overlap
# with the bar are not an obstruction.
EDGE_TOLERANCE = 6


def reveal(pointer, view, item, pixels_per_click, attempts=8):
    """Scroll so the whole card is inside the visible list area. False if it never fits.

    When a scroll does not move the list the list is at an end, and the card is taken as it
    lies there instead of scrolling again.
    """
    for _ in range(attempts):
        top, bottom = view[1], view[1] + view[3]
        x, y, width, height = item.extents
        if y >= top - EDGE_TOLERANCE and y + height <= bottom:
            return True
        down = y + height > bottom
        delta = y + height - bottom + 8 if down else y - top - 8
        scroll_by(pointer, view, delta, pixels_per_click)
        time.sleep(0.35)
        moved = item.extents[1] != y
        if not moved:
            x, y, width, height = item.extents
            return y >= top - EDGE_TOLERANCE and y + height <= bottom
    return False


def read_footer_by_pattern(bottom, post):
    """Footer counts without class hooks: by what the page's own labels say.

    The views label is unambiguous. Of the bare numbers that follow it, the one after the
    interaction label is that interaction, and the two before it are likes then comments, in
    the order the page shows them. Anything that does not fit stays unread.
    """
    post.view_text = ""
    numbers = []
    seen_views = False
    for name in bottom.leaf_texts():
        name = name.strip()
        if name.endswith(VIEW_SUFFIX):
            post.view_text, seen_views = name.removesuffix(VIEW_SUFFIX), True
        elif seen_views and parse_count(name) is not None:
            numbers.append(name)
        elif seen_views and name in INTERACTION_LABELS:
            numbers.append(name)
    if not seen_views:
        return
    if INTERACTION_LABELS[0] in numbers or INTERACTION_LABELS[1] in numbers:
        labels = [name for name in numbers if name in INTERACTION_LABELS]
        index = numbers.index(labels[0])
        post.like_text, post.comment_text = (numbers + ["", ""])[:2]
        post.interaction_text = numbers[index + 1] if index + 1 < len(numbers) else ""
    else:
        post.like_text, post.comment_text = (numbers + ["", ""])[:2]


def at_bottom(frame, listing):
    """True when the board's list ends inside the window: nothing is left to scroll to."""
    _, list_y, _, list_height = listing.extents
    return list_y + list_height <= frame.extents[1] + frame.extents[3] + 8


def end_marker(page):
    """The text the page shows after its last post, when it shows one."""
    listing = post_list(page)
    if listing is None:
        return ""
    for child in reversed(listing.children()):
        if not child.has_class("post-item"):
            names = [name for name in texts(child) if name.strip()]
            if names:
                return " ".join(names)[:80]
    return ""


def load_board(frame, page, pointer, *, wheel=10, settle=1.8, max_rounds=150, stable_rounds=3,
               on_round=None):
    """Scroll the board until the page adds nothing more.

    The page renders a board in pages: more posts are appended while the list is scrolled
    towards its end. A round is one wheel step; the board is complete when the count of cards
    has stopped growing and the list ends inside the window.
    """
    x, y, width, height = frame.extents
    seen = -1
    stable = 0
    listing = post_list(page)
    for round_index in range(max_rounds):
        page = top(frame)
        listing = post_list(page)
        if listing is None:
            raise PageError("榜单没有帖子列表")
        rendered = [child for child in listing.children() if child.has_class("post-item")]
        if on_round is not None:
            on_round(round_index, rendered, listing)
        stable = stable + 1 if len(rendered) == seen else 0
        seen = len(rendered)
        if stable >= stable_rounds and at_bottom(frame, listing):
            return page, rendered, True
        pointer.wheel(x + width // 2, y + height - 160, clicks=wheel)
        time.sleep(settle)
    return page, rendered, False
