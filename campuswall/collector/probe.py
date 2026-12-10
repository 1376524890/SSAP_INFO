"""Diagnostic views of the live mini-program: what the windows are and what the page exposes.

Run with ``python3 -m collector.probe <view>``. Read-only; used when installing or when a
collection run fails and the cause has to be seen from the host.
"""
import sys

from collector import atspi, x11


def brief(node):
    x, y, width, height = node.extents or (0, 0, 0, 0)
    flags = "".join(sorted(state[0] for state in node.states & {"showing", "visible", "offscreen", "active"}))
    return (f"{node.role} {node.name[:26]!r} ({x},{y},{width},{height}) kids={node.child_count} st={flags}"
            f" …/{node.path.rsplit('/', 1)[1]}")


def show(node, depth, limit, width=8):
    print("  " * depth + brief(node))
    if depth >= limit:
        return
    for child in node.children()[:width]:
        show(child, depth + 1, limit, width)


def windows():
    """The WeChat windows on the display and their content area."""
    pid, host = x11.wechat_pid(), x11.host_pid()
    print("wechat pid", pid, "main:", x11.main_window(pid))
    print("host pid", host, "applets:", x11.applet_windows(host, "云上校友圈"))
    for item in x11.wechat_windows():
        print("  window", item, "content:", x11.content_area(item.id))


def tree(bus, app, limit):
    for frame in bus.frames(app):
        show(frame, 0, limit)


def subtree(bus, app, suffix, limit):
    """Subtree of the node whose object path ends with ``suffix``, breadth of children capped."""
    for frame in bus.frames(app):
        for node in frame.walk():
            if node.path.endswith("/" + suffix):
                show(node, 0, limit)
                return


def statics(bus, app):
    """Every text the topmost mini-program page shows, in reading order."""
    for frame in bus.frames(app):
        fx, fy, fw, fh = frame.extents
        print("frame", brief(frame))
        rows = []
        for node in frame.walk():
            if node.role == "static" and node.name.strip() and node.extents:
                x, y, w, h = node.extents
                if fx <= x < fx + fw and fy <= y < fy + fh:
                    rows.append((y, x, w, h, node.name, "showing" in node.states))
        for y, x, w, h, name, showing in sorted(rows):
            print(f"  ({x},{y},{w},{h}) {name!r}{'' if showing else '  [not showing]'}")


def applications(bus):
    """What the accessibility registry lists; WeChatAppEx must be among them to read a page."""
    print("bus address", atspi.bus_address())
    for name, path in bus.applications():
        print(f"  {name} pid={bus.pid(name)} root={path}")


def main():
    view = sys.argv[1] if len(sys.argv) > 1 else "windows"
    if view == "windows":
        return windows()
    bus = atspi.AccessibilityBus()
    if view == "apps":
        return applications(bus)
    bus.register()
    app = bus.find_application(x11.host_pid(), timeout=15)
    if app is None:
        sys.exit("WeChatAppEx 未在辅助功能总线上发布页面树")
    if view == "statics":
        return statics(bus, app)
    if view == "sub":
        return subtree(bus, app, sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 4)
    return tree(bus, app, int(sys.argv[2]) if len(sys.argv) > 2 else 3)


if __name__ == "__main__":
    main()
