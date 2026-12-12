"""macOS Computer-Use MCP Server for Hermes Agent.

Provides hybrid semantic (AXUIElement + AppleScript) and visual
(screencapture + Vision OCR + CGEvent) desktop automation over stdio.
"""

from __future__ import annotations

import io
import os
import subprocess
import tempfile
import time
from typing import Any

import AppKit
import ApplicationServices as AS
import Quartz
import Vision
from mcp.server.mcpserver import Image, MCPServer
from PIL import Image as PILImage

mcp = MCPServer("cua")

BLOCKED_APPS = {
    "Keychain Access",
    "Passwords",
    "1Password",
    "Bitwarden",
    "LastPass",
}

INTERACTIVE_ROLES = {
    "AXButton",
    "AXTextField",
    "AXTextArea",
    "AXSecureTextField",
    "AXCheckBox",
    "AXRadioButton",
    "AXPopUpButton",
    "AXMenuItem",
    "AXMenuButton",
    "AXLink",
    "AXTab",
    "AXStaticText",
    "AXComboBox",
    "AXSlider",
}

KEY_CODES = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7,
    "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14, "r": 15,
    "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22,
    "5": 23, "=": 24, "9": 25, "7": 26, "-": 27, "8": 28, "0": 29,
    "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "return": 36,
    "enter": 36, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42,
    ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "tab": 48, "space": 49,
    "`": 50, "delete": 51, "backspace": 51, "escape": 53, "esc": 53,
    "left": 123, "right": 124, "down": 125, "up": 126,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97,
    "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
}

MODIFIER_FLAGS = {
    "command": Quartz.kCGEventFlagMaskCommand,
    "cmd": Quartz.kCGEventFlagMaskCommand,
    "shift": Quartz.kCGEventFlagMaskShift,
    "option": Quartz.kCGEventFlagMaskAlternate,
    "alt": Quartz.kCGEventFlagMaskAlternate,
    "control": Quartz.kCGEventFlagMaskControl,
    "ctrl": Quartz.kCGEventFlagMaskControl,
}


def _frontmost_app_name() -> str:
    app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
    return str(app.localizedName()) if app else ""


def _guard_safety(check_kill_switch: bool = True) -> None:
    """Enforce blocked-app policy and top-left corner kill switch."""
    front = _frontmost_app_name()
    if front in BLOCKED_APPS:
        raise RuntimeError(f"Blocked: frontmost app '{front}' is protected.")

    if check_kill_switch:
        ev = Quartz.CGEventCreate(None)
        loc = Quartz.CGEventGetLocation(ev)
        if loc.x <= 2.0 and loc.y <= 2.0:
            raise RuntimeError(
                "Kill switch triggered: mouse cursor is at (0, 0). Aborting input."
            )


def _logical_screen_size() -> tuple[float, float, float]:
    """Return (logical_width, logical_height, backing_scale_factor)."""
    screen = AppKit.NSScreen.mainScreen()
    frame = screen.frame()
    scale = float(screen.backingScaleFactor())
    return float(frame.size.width), float(frame.size.height), scale


def _ax_attr(element: Any, attr: str) -> Any:
    err, value = AS.AXUIElementCopyAttributeValue(element, attr, None)
    return value if err == 0 else None


def _ax_frame(element: Any) -> dict[str, float] | None:
    pos_val = _ax_attr(element, AS.kAXPositionAttribute)
    size_val = _ax_attr(element, AS.kAXSizeAttribute)
    if not pos_val or not size_val:
        return None
    ok_pos, pos = AS.AXValueGetValue(pos_val, AS.kAXValueCGPointType, None)
    ok_size, size = AS.AXValueGetValue(size_val, AS.kAXValueCGSizeType, None)
    if not (ok_pos and ok_size):
        return None
    x, y, w, h = float(pos.x), float(pos.y), float(size.width), float(size.height)
    if w <= 0 or h <= 0:
        return None
    return {
        "x": round(x, 1),
        "y": round(y, 1),
        "w": round(w, 1),
        "h": round(h, 1),
        "cx": round(x + w / 2.0, 1),
        "cy": round(y + h / 2.0, 1),
    }


def _find_app_pid(app_name: str) -> int | None:
    ws = AppKit.NSWorkspace.sharedWorkspace()
    if not app_name:
        front = ws.frontmostApplication()
        return int(front.processIdentifier()) if front else None
    target = app_name.lower()
    for app in ws.runningApplications():
        name = str(app.localizedName() or "")
        if name.lower() == target or target in name.lower():
            return int(app.processIdentifier())
    return None


@mcp.tool()
def list_windows() -> list[dict[str, Any]]:
    """List visible on-screen windows with app name, title, ID, and logical bounds."""
    opts = (
        Quartz.kCGWindowListOptionOnScreenOnly
        | Quartz.kCGWindowListExcludeDesktopElements
    )
    raw = Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []
    windows: list[dict[str, Any]] = []
    for win in raw:
        layer = int(win.get("kCGWindowLayer", 0))
        if layer != 0:
            continue
        owner = str(win.get("kCGWindowOwnerName", ""))
        title = str(win.get("kCGWindowName", ""))
        bounds = win.get("kCGWindowBounds", {})
        windows.append(
            {
                "window_id": int(win.get("kCGWindowNumber", 0)),
                "app": owner,
                "title": title,
                "bounds": {
                    "x": bounds.get("X", 0),
                    "y": bounds.get("Y", 0),
                    "w": bounds.get("Width", 0),
                    "h": bounds.get("Height", 0),
                },
            }
        )
    return windows


@mcp.tool()
def get_ax_tree(
    app_name: str = "", max_depth: int = 8, max_elements: int = 150
) -> dict[str, Any]:
    """Read interactive Accessibility elements for an app (defaults to frontmost app)."""
    pid = _find_app_pid(app_name)
    if pid is None:
        raise ValueError(f"Application '{app_name}' not found.")

    app_el = AS.AXUIElementCreateApplication(pid)
    AS.AXUIElementSetAttributeValue(app_el, "AXManualAccessibility", True)
    AS.AXUIElementSetAttributeValue(app_el, "AXEnhancedUserInterface", True)
    resolved_name = app_name or _frontmost_app_name()
    if resolved_name in BLOCKED_APPS:
        raise RuntimeError(f"Blocked: app '{resolved_name}' is protected.")

    results: list[dict[str, Any]] = []

    def walk(el: Any, depth: int) -> None:
        if depth > max_depth or len(results) >= max_elements:
            return
        role = str(_ax_attr(el, AS.kAXRoleAttribute) or "")
        title = str(_ax_attr(el, AS.kAXTitleAttribute) or "")
        desc = str(_ax_attr(el, AS.kAXDescriptionAttribute) or "")
        val = _ax_attr(el, AS.kAXValueAttribute)
        val_str = str(val)[:120] if val is not None else ""

        if role in INTERACTIVE_ROLES and (title or desc or val_str):
            frame = _ax_frame(el)
            if frame:
                results.append(
                    {
                        "role": role,
                        "title": title or desc,
                        "value": val_str,
                        **frame,
                    }
                )

        children = _ax_attr(el, AS.kAXChildrenAttribute) or []
        for child in children:
            if len(results) >= max_elements:
                break
            walk(child, depth + 1)

    walk(app_el, 0)
    return {"app": resolved_name, "count": len(results), "elements": results}


@mcp.tool()
def ax_press(app_name: str = "", role: str = "", title: str = "") -> str:
    """Trigger AXPress directly on a matching Accessibility element."""
    _guard_safety(check_kill_switch=True)
    pid = _find_app_pid(app_name)
    if pid is None:
        raise ValueError(f"Application '{app_name}' not found.")

    app_el = AS.AXUIElementCreateApplication(pid)
    AS.AXUIElementSetAttributeValue(app_el, "AXManualAccessibility", True)
    AS.AXUIElementSetAttributeValue(app_el, "AXEnhancedUserInterface", True)
    target_title = title.lower()
    target_role = role.lower()

    def find_and_press(el: Any, depth: int) -> bool:
        if depth > 7:
            return False
        el_role = str(_ax_attr(el, AS.kAXRoleAttribute) or "").lower()
        el_title = str(_ax_attr(el, AS.kAXTitleAttribute) or "").lower()
        el_desc = str(_ax_attr(el, AS.kAXDescriptionAttribute) or "").lower()

        role_ok = (not target_role) or (el_role == target_role)
        title_ok = (not target_title) or (
            target_title in el_title or target_title in el_desc
        )
        if role_ok and title_ok and (el_title or el_desc):
            err = AS.AXUIElementPerformAction(el, AS.kAXPressAction)
            if err == 0:
                return True

        for child in _ax_attr(el, AS.kAXChildrenAttribute) or []:
            if find_and_press(child, depth + 1):
                return True
        return False

    if find_and_press(app_el, 0):
        return f"Pressed element (role='{role}', title='{title}')."
    return (
        f"ERROR: No pressable AX element matched role='{role}', title='{title}'. "
        "Use mcp__cua__ocr_screen or mcp__cua__screenshot + mcp__cua__mouse_click instead."
    )


@mcp.tool(structured_output=False)
def screenshot(max_width: int = 1280) -> list[Image | str]:
    """Capture the main screen, downscaled to max_width. Coordinates in mouse_click use logical points."""
    _guard_safety(check_kill_switch=False)
    logical_w, logical_h, scale = _logical_screen_size()

    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
        tmp_path = tmp.name

    try:
        subprocess.run(["screencapture", "-x", tmp_path], check=True)
        img = PILImage.open(tmp_path)
        if img.width > max_width:
            ratio = max_width / float(img.width)
            new_size = (max_width, int(img.height * ratio))
            img = img.resize(new_size, PILImage.Resampling.LANCZOS)

        buf = io.BytesIO()
        img.save(buf, format="PNG")
        meta = (
            f"Frontmost app: {_frontmost_app_name()} | "
            f"Logical screen: {int(logical_w)}x{int(logical_h)} | "
            f"Image size: {img.width}x{img.height} | "
            f"Backing scale: {scale}"
        )
        return [Image(data=buf.getvalue(), format="png"), meta]
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


@mcp.tool()
def ocr_screen() -> list[dict[str, Any]]:
    """Run Apple Vision OCR on the screen and return text blocks with logical (cx, cy) coordinates."""
    _guard_safety(check_kill_switch=False)
    logical_w, logical_h, _ = _logical_screen_size()

    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
        tmp_path = tmp.name

    try:
        subprocess.run(["screencapture", "-x", tmp_path], check=True)
        url = AppKit.NSURL.fileURLWithPath_(tmp_path)
        handler = Vision.VNImageRequestHandler.alloc().initWithURL_options_(url, None)
        request = Vision.VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        ok, err = handler.performRequests_error_([request], None)
        if not ok:
            raise RuntimeError(f"Vision OCR failed: {err}")

        items: list[dict[str, Any]] = []
        for obs in request.results() or []:
            candidates = obs.topCandidates_(1)
            if not candidates:
                continue
            text = str(candidates[0].string())
            box = obs.boundingBox()
            # Vision coordinates are normalized with origin at bottom-left.
            cx = (box.origin.x + box.size.width / 2.0) * logical_w
            cy = (1.0 - (box.origin.y + box.size.height / 2.0)) * logical_h
            items.append(
                {
                    "text": text,
                    "cx": round(cx, 1),
                    "cy": round(cy, 1),
                }
            )
        return items
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


@mcp.tool()
def mouse_click(
    x: float, y: float, button: str = "left", clicks: int = 1
) -> str:
    """Click at logical screen coordinates (x, y). button: 'left' or 'right'."""
    _guard_safety(check_kill_switch=True)
    point = Quartz.CGPointMake(float(x), float(y))

    if button == "right":
        down_type = Quartz.kCGEventRightMouseDown
        up_type = Quartz.kCGEventRightMouseUp
        btn_const = Quartz.kCGMouseButtonRight
    else:
        down_type = Quartz.kCGEventLeftMouseDown
        up_type = Quartz.kCGEventLeftMouseUp
        btn_const = Quartz.kCGMouseButtonLeft

    move = Quartz.CGEventCreateMouseEvent(
        None, Quartz.kCGEventMouseMoved, point, btn_const
    )
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, move)
    time.sleep(0.03)

    for click_idx in range(1, max(1, clicks) + 1):
        down = Quartz.CGEventCreateMouseEvent(None, down_type, point, btn_const)
        up = Quartz.CGEventCreateMouseEvent(None, up_type, point, btn_const)
        Quartz.CGEventSetIntegerValueField(
            down, Quartz.kCGMouseEventClickState, click_idx
        )
        Quartz.CGEventSetIntegerValueField(
            up, Quartz.kCGMouseEventClickState, click_idx
        )
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)
        time.sleep(0.04)

    return f"Clicked {button} ({clicks}x) at ({x}, {y})."


def _post_key(code: int, flags: int = 0) -> None:
    """Post a key down and key up Quartz event for a virtual keycode."""
    down = Quartz.CGEventCreateKeyboardEvent(None, code, True)
    up = Quartz.CGEventCreateKeyboardEvent(None, code, False)
    if flags:
        Quartz.CGEventSetFlags(down, flags)
        Quartz.CGEventSetFlags(up, flags)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)


@mcp.tool()
def type_text(
    text: str, press_enter: bool = False, press_tab: bool = False
) -> str:
    """Type unicode text into the focused element. Optionally press Enter (e.g. to confirm a chip) and/or Tab afterward."""
    _guard_safety(check_kill_switch=True)
    for ch in text:
        down = Quartz.CGEventCreateKeyboardEvent(None, 0, True)
        up = Quartz.CGEventCreateKeyboardEvent(None, 0, False)
        Quartz.CGEventKeyboardSetUnicodeString(down, len(ch), ch)
        Quartz.CGEventKeyboardSetUnicodeString(up, len(ch), ch)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)
        time.sleep(0.008)

    if press_enter:
        time.sleep(0.2)
        _post_key(KEY_CODES["return"])
        time.sleep(0.25)
    if press_tab:
        time.sleep(0.2)
        _post_key(KEY_CODES["tab"])
        time.sleep(0.2)

    return f"Typed {len(text)} characters (press_enter={press_enter}, press_tab={press_tab})."


@mcp.tool()
def key_press(
    key: str, modifiers: list[str] | None = None, count: int = 1
) -> str:
    """Press a key (optionally repeated `count` times) with optional modifiers."""
    _guard_safety(check_kill_switch=True)
    code = KEY_CODES.get(key.lower())
    if code is None:
        raise ValueError(f"Unsupported key '{key}'.")

    flags = 0
    for mod in modifiers or []:
        flag = MODIFIER_FLAGS.get(mod.lower())
        if flag is None:
            raise ValueError(f"Unsupported modifier '{mod}'.")
        flags |= flag

    repeats = max(1, count)
    for idx in range(repeats):
        _post_key(code, flags)
        if idx < repeats - 1:
            time.sleep(0.15)
    return f"Pressed key '{key}' {repeats}x with modifiers {modifiers or []}."


@mcp.tool()
def scroll(x: float, y: float, dy: int = -5) -> str:
    """Scroll vertically at logical coordinates (x, y). Negative dy scrolls down."""
    _guard_safety(check_kill_switch=True)
    point = Quartz.CGPointMake(float(x), float(y))
    move = Quartz.CGEventCreateMouseEvent(
        None, Quartz.kCGEventMouseMoved, point, Quartz.kCGMouseButtonLeft
    )
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, move)
    time.sleep(0.02)

    ev = Quartz.CGEventCreateScrollWheelEvent(
        None, Quartz.kCGScrollEventUnitLine, 1, int(dy)
    )
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
    return f"Scrolled dy={dy} at ({x}, {y})."


@mcp.tool()
def run_applescript(script: str) -> str:
    """Execute AppleScript to activate apps, open URLs, or inspect windows. Do NOT use for keystroke/key code — use key_press and type_text for typing and shortcuts."""
    _guard_safety(check_kill_switch=True)
    lowered = script.lower()
    if "keystroke" in lowered or "key code" in lowered:
        return (
            "ERROR: AppleScript 'keystroke' and 'key code' are disabled in run_applescript. "
            "Use mcp__cua__key_press (e.g. key='k', modifiers=['command']) and "
            "mcp__cua__type_text instead."
        )
    proc = subprocess.run(
        ["osascript", "-e", script],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if proc.returncode != 0:
        err_msg = proc.stderr.strip() or "AppleScript failed."
        return f"ERROR: {err_msg}"
    return proc.stdout.strip() or "OK"


if __name__ == "__main__":
    mcp.run(transport="stdio")
