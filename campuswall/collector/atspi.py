"""Read the mini-program page through the accessibility bus (AT-SPI).

The mini-program is drawn by WeChat's Chromium-based host (``WeChatAppEx``). Chromium publishes a
page to the accessibility bus only while an assistive technology is registered on the registry,
meaning a client that has registered event listeners. ``AccessibilityBus`` keeps one such
connection open for as long as the collector runs; without it the page has no readable text.

Nothing here interprets pixels. Every name and text is the string the page itself holds, and
every node carries its DOM ``class`` and ``tag``, which is what the collector locates page
elements by: not by screen position, and not by anything tied to the signed-in account.
"""
import os
import time

from collector import x11


def bindings():
    """The GObject Introspection bindings, imported when the bus is first used.

    Reading a record or telling a sign-in screen apart needs none of them; only talking to the
    accessibility bus does.
    """
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib
    return Gio, GLib

A11Y = "org.a11y.atspi"
ROOT = "/org/a11y/atspi/accessible/root"
REGISTRY = "/org/a11y/atspi/registry"
PROPERTIES = "org.freedesktop.DBus.Properties"
CALL_MS = 4000
# The listeners a screen reader registers. Chromium turns its accessibility tree on once it sees
# such listeners on the registry; which events are named does not matter, only that there are any.
LISTENER_EVENTS = ("object:children-changed", "object:text-change", "object:text-selection-change",
                   "object:state-changed", "window:activate", "window:create", "document:load-complete",
                   "object:event-focus", "object:property-change")


class AtSpiError(RuntimeError):
    """The accessibility bus or one of its applications could not be reached."""


def bus_path():
    """The well-known per-user, per-display socket of the accessibility bus."""
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    display = (os.environ.get("DISPLAY") or ":99").lstrip(":").split(".")[0]
    return f"{runtime}/at-spi/bus_{display}"


def bus_address():
    path = bus_path()
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        # at-spi2 2.52 binds the bus socket at this path itself; older releases write the address in a file.
        return "unix:path=" + path


def centre(extents):
    x, y, width, height = extents
    return x + width // 2, y + height // 2


class Node:
    """One accessible object of an application tree."""

    def __init__(self, bus, app, path, name, child_count):
        self.bus = bus
        self.app = app
        self.path = path
        self.name = name or ""
        self.child_count = child_count
        self._role = None
        self._interfaces = None
        self._states = None
        self._attributes = None

    def __repr__(self):
        return f"<{self.role} {self.name[:40]!r} {self.path.rsplit('/', 1)[1]}>"

    @property
    def role(self):
        if self._role is None:
            self._role = self.bus.call(self, "Accessible", "GetRoleName")
        return self._role

    @property
    def interfaces(self):
        if self._interfaces is None:
            # Short names: Text, Component, Action...
            self._interfaces = [entry.rsplit(".", 1)[-1] for entry in
                                self.bus.call(self, "Accessible", "GetInterfaces")]
        return self._interfaces

    @property
    def states(self):
        """State names of the object (``showing``, ``offscreen``...), as a set."""
        if self._states is None:
            words = self.bus.call(self, "Accessible", "GetState")
            self._states = set()
            for word in words:
                for bit in range(32):
                    if word >> bit & 1 and bit in STATE_NAMES:
                        self._states.add(STATE_NAMES[bit])
        return self._states

    @property
    def attributes(self):
        """DOM attributes the page publishes for the object: ``class``, ``tag`` and a few others."""
        if self._attributes is None:
            try:
                self._attributes = self.bus.call(self, "Accessible", "GetAttributes")
            except AtSpiError:
                self._attributes = {}
        return self._attributes

    @property
    def klass(self):
        return self.attributes.get("class", "")

    def has_class(self, *tokens):
        """True when every token is a CSS class of the object or the suffix of one.

        The home feed and the ranking page name their parts ``post-item--post-time-detail`` and
        ``item--post-time-detail``; matching the suffix reads both with one rule.
        """
        parts = self.klass.split()
        return all(any(part == token or part.endswith("-" + token) for part in parts) for token in tokens)

    @property
    def text(self):
        """The object's text content, as the page holds it."""
        if "Text" not in self.interfaces:
            return ""
        count = self.bus.property(self.app, self.path, "CharacterCount", A11Y + ".Text")
        return self.bus.call(self, "Text", "GetText", "(ii)", (0, count)) if count > 0 else ""

    @property
    def extents(self):
        """(x, y, width, height) in screen coordinates; None for an object without a position."""
        if "Component" not in self.interfaces:
            return None
        return tuple(self.bus.call(self, "Component", "GetExtents", "(u)", (0,)))

    @property
    def actions(self):
        """Action names the object performs; the first one is its default click."""
        if "Action" not in self.interfaces:
            return []
        return [entry[0] for entry in self.bus.call(self, "Action", "GetActions")]

    @property
    def parent(self):
        """The object's parent, or None at the application root."""
        app, path = self.bus.property(self.app, self.path, "Parent")
        if app != self.app:
            return None
        return self.bus.node(app, path)

    def children(self):
        return self.bus.children(self)

    def walk(self, max_nodes=4000):
        """This node and every descendant in tree order, breadth of the walk capped for safety."""
        stack = [self]
        count = 0
        while stack:
            node = stack.pop()
            yield node
            count += 1
            if count >= max_nodes:
                return
            stack.extend(reversed(node.children()))

    def leaves(self, limit=200):
        """Leaf nodes that carry text, in document order, which for a card is reading order."""
        found = []
        stack = [self]
        seen = 0
        while stack and seen < limit:
            node = stack.pop()
            seen += 1
            if node.child_count == 0:
                if node.name.strip():
                    found.append(node)
            else:
                stack.extend(reversed(node.children()))
        return found

    def leaf_texts(self, limit=200):
        return [leaf.name for leaf in self.leaves(limit)]

    def find_class(self, *tokens, max_depth=14, limit=600, under=None):
        """Nearest descendant whose CSS classes match ``tokens``.

        The search is breadth-first and capped: a page holds thousands of nodes below its
        lists, and a header control is always near the top of the tree. ``under`` stops the
        search at a container, so a list further down is not walked.
        """
        stack = [(self, 0)]
        seen = 0
        while stack and seen < limit:
            node, depth = stack.pop(0)
            seen += 1
            if depth and node.klass and node.has_class(*tokens):
                return node
            if depth < max_depth and not (under and node.has_class(*under)):
                stack.extend((child, depth + 1) for child in node.children())
        return None

    def find_text(self, text, max_depth=14, limit=600):
        """Nearest descendant whose name is exactly ``text``."""
        stack = [(self, 0)]
        seen = 0
        while stack and seen < limit:
            node, depth = stack.pop(0)
            seen += 1
            if node.name == text:
                return node
            if depth < max_depth:
                stack.extend((child, depth + 1) for child in node.children())
        return None

    def texts_named(self, text, limit=3000):
        """Every text descendant named exactly ``text``, in tree order."""
        return [node for node in self.walk(max_nodes=limit) if node.name == text]

    def invoke(self, index=0):
        """Perform the object's own action (press, click...). True when the action ran."""
        return bool(self.bus.call(self, "Action", "DoAction", "(i)", (index,)))

    def activate(self):
        """Click the object: its own action, else the nearest ancestor's, else its centre on screen.

        Page items carry the click on a container rather than on the text itself, so the action is
        looked for upwards. The screen click is the last resort for pages that publish no action.
        """
        node = self
        while node is not None and node.app == self.app:
            if node.actions:
                return "action", node.invoke(0)
            node = node.parent
        extents = self.extents
        if extents is None:
            return "pointer", False
        self.bus.pointer.click(*centre(extents))
        return "pointer", True


STATE_NAMES = {0: "invalid", 1: "active", 2: "armed", 3: "busy", 4: "checked", 5: "collapsed",
               6: "defunct", 7: "editable", 8: "enabled", 9: "expandable", 10: "expanded",
               11: "focusable", 12: "focused", 13: "has_tooltip", 14: "horizontal", 15: "iconified",
               16: "modal", 17: "multi_line", 18: "multiselectable", 19: "opaque", 20: "pressed",
               21: "resizable", 22: "selectable", 23: "selected", 24: "sensitive", 25: "showing",
               26: "single_line", 27: "stale", 28: "transient", 29: "vertical", 30: "visible",
               31: "offscreen"}


class AccessibilityBus:
    """A client of the accessibility bus that acts as the registered assistive technology."""

    def __init__(self, address=None):
        try:
            self.gio, self.glib = bindings()
        except (ImportError, ValueError) as error:
            raise AtSpiError(f"本机缺少 GObject Introspection，无法访问辅助功能总线：{error}") from None
        flags = self.gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | self.gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
        try:
            self.connection = self.gio.DBusConnection.new_for_address_sync(address or bus_address(), flags, None, None)
            self.dbus = self.proxy("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus")
            self.registry = self.proxy(A11Y + ".Registry", REGISTRY, A11Y + ".Registry")
            self.desktop = self.proxy(A11Y + ".Registry", ROOT, A11Y + ".Accessible")
        except self.glib.Error as error:
            raise AtSpiError(f"辅助功能总线不可用：{error.message}") from None
        self.name = self.connection.get_unique_name()
        self.pointer = x11.Pointer()

    def proxy(self, bus_name, path, interface):
        return self.gio.DBusProxy.new_sync(self.connection, self.gio.DBusProxyFlags.DO_NOT_AUTO_START, None,
                                      bus_name, path, interface, None)

    def call(self, target, interface, method, signature=None, params=(), timeout_ms=CALL_MS):
        """Call a method and drop the reply's outer tuple: ``(iiii)`` gives (x, y, w, h), ``s`` a string."""
        proxy = target if isinstance(target, self.gio.DBusProxy) else self.proxy(
            target.app, target.path, A11Y + "." + interface)
        try:
            variant = self.glib.Variant(signature, list(params)) if signature else None
            value = proxy.call_sync(method, variant, self.gio.DBusCallFlags.NO_AUTO_START, timeout_ms, None).unpack()
        except self.glib.Error as error:
            raise AtSpiError(f"{method} 失败（{proxy.get_object_path()}）：{error.message}") from None
        return value[0] if isinstance(value, tuple) and len(value) == 1 else value

    def property(self, app, path, name, interface=A11Y + ".Accessible"):
        """One of an object's properties (Accessible Name, Text CharacterCount...)."""
        return self.call(self.proxy(app, path, PROPERTIES), "Properties", "Get", "(ss)", (interface, name))

    def register(self):
        """Register as the assistive technology whose presence switches Chromium's tree on."""
        for event in LISTENER_EVENTS:
            try:
                self.call(self.registry, "Registry", "RegisterEvent", "(s)", (event,))
            except AtSpiError:
                # Already registered from this connection on an earlier call.
                pass

    def applications(self):
        """Bus name and root path of every application the desktop registry lists."""
        return [tuple(entry) for entry in self.call(self.desktop, "Accessible", "GetChildren")]

    def pid(self, app):
        """Process id behind a bus name; the application objects carry no pid of their own."""
        try:
            return int(self.call(self.dbus, "DBus", "GetConnectionUnixProcessID", "(s)", (app,)))
        except AtSpiError:
            return 0

    def node(self, app, path=ROOT):
        """The object at ``path``: its name, role and child count in two calls."""
        values = self.call(self.proxy(app, path, PROPERTIES), "Properties", "GetAll", "(s)", (A11Y + ".Accessible",))
        return Node(self, app, path, values.get("Name", ""), values.get("ChildCount", 0))

    def children(self, node):
        """The object's children. An application without windows answers with a placeholder
        object at ``/null``, and a window can disappear while it is being read; both are skipped."""
        try:
            pairs = self.call(node, "Accessible", "GetChildren")
        except AtSpiError:
            return []
        found = []
        for _, path in pairs:
            if path.endswith("/null"):
                continue
            try:
                found.append(self.node(node.app, path))
            except AtSpiError:
                continue
        return found

    def find_application(self, pid, timeout=0):
        """Root node of the application owned by ``pid``, waiting for it to publish its tree."""
        deadline = time.monotonic() + timeout
        while True:
            for app, path in self.applications():
                if self.pid(app) == pid:
                    try:
                        return self.node(app, path)
                    except AtSpiError:
                        continue       # the application is still publishing its root
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.5)

    def frames(self, application):
        """Top-level windows of an application, by their title."""
        return [node for node in application.children() if node.role == "frame"]
