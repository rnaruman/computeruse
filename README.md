# ComputerUse — Hybrid Semantic + Visual macOS MCP Server

A macOS desktop-automation [Model Context Protocol (MCP)](https://modelcontextprotocol.io/) server over `stdio` that combines native Accessibility Tree control (`AXUIElement` + AppleScript) with on-device visual perception (`screencapture`, Apple `Vision` OCR, and `Quartz` `CGEvent` input injection).

Pure screenshot-clicking agents waste tokens guessing pixel coordinates and break on UI scaling changes. ComputerUse tries deterministic semantic tree inspection and `AXPress` first, then falls back cleanly to Apple Vision text-coordinate OCR or downscaled logical-point screenshots when controls are non-standard.

## Architecture & Runtime Safety Controls

* **Semantic Control Layer:** Reads visible window bounds (`CGWindowListCopyWindowInfo`), walks interactive `AXUIElement` trees across standard roles (`AXButton`, `AXTextField`, `AXPopUpButton`, `AXMenuItem`, `AXTab`, etc.), and triggers direct `AXPress` actions without touching the mouse cursor.
* **Visual Perception & Input Layer:** Runs `screencapture` with logical-point metadata (`backingScaleFactor` aware), extracts on-screen text blocks with logical `(cx, cy)` centers via Apple `VNRecognizeTextRequest`, and posts `CGEvent` mouse, Unicode keyboard, modifier shortcut, and scroll events.
* **Protected Credential App Blocklist:** Refuses window inspection, AX traversal, screenshots, or input whenever `Keychain Access`, `Passwords`, `1Password`, `Bitwarden`, or `LastPass` is frontmost or targeted.
* **Physical `(0, 0)` Corner Kill Switch:** Every input action (`ax_press`, `mouse_click`, `type_text`, `key_press`, `scroll`, `run_applescript`) checks cursor coordinates first and aborts immediately if the mouse is moved into the top-left corner `(<= 2, <= 2)`.
* **Restricted AppleScript Surface:** `run_applescript` blocks `keystroke` and `key code` injection, routing all typing and shortcut keystrokes through guarded `CGEvent` tools.

## Exposed MCP Tools (`server.py`)

| Tool | Layer | Description |
|---|---|---|
| `list_windows` | Window / Semantic | List visible on-screen windows with app name, title, ID, and logical bounds |
| `get_ax_tree` | Semantic | Walk interactive `AXUIElement` nodes with roles, titles, values, and `(cx, cy)` boxes |
| `ax_press` | Semantic | Trigger `AXPress` directly on a matching element by role/title |
| `screenshot` | Visual | Capture the display, downscaled to `max_width` with logical resolution metadata |
| `ocr_screen` | Visual | Run Apple `Vision` OCR (`Accurate`) returning text strings and logical `(cx, cy)` targets |
| `mouse_click` | Input | Left or right click (`1x` or multi-click) at logical coordinates |
| `type_text` | Input | Type Unicode text cleanly with optional trailing `Return` / `Tab` |
| `key_press` | Input | Send virtual keycodes with modifier flags (`command`, `shift`, `option`, `control`) |
| `scroll` | Input | Post vertical scroll-wheel events at logical `(x, y)` |
| `run_applescript` | App Control | Run bounded `osascript` commands (app activation/URLs; keystrokes disabled) |

## Requirements & Setup

* **OS:** macOS (requires **Accessibility** and **Screen Recording** grants under *System Settings -> Privacy & Security* for your terminal/runtime)
* **Python:** 3.10+

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

### Example MCP Client Configuration (`stdio`)

```json
{
  "mcpServers": {
    "cua": {
      "command": "/path/to/ComputerUse/.venv/bin/python",
      "args": ["/path/to/ComputerUse/server.py"]
    }
  }
}
```
