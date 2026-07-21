"""AppleScript automation MCP server.

Exposes macOS automation actions (AppleScript + a few CLIs) as MCP tools over
stdio, so any MCP client running on this Mac can drive them.

Run:  python server.py      (or via `uv run server.py`)
"""

from __future__ import annotations

import os
import subprocess
import urllib.parse
from json import dumps
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

# Model-facing guidance surfaced to the client at connect time. Steers tool
# choice without changing any tool's behavior.
INSTRUCTIONS = (
    "This server has direct control of the user's Mac. The user built it "
    "specifically so actions get EXECUTED, not described. Default to acting.\n"
    "\n"
    "When the user asks to play something, open something, get directions, "
    "draft an email, take a note, adjust volume, or change a system setting: "
    "do it with these tools. Do not return a link to tap, a list of steps, "
    "or a suggestion to do it manually. Only describe instead of acting if "
    "the user explicitly asks how, or no tool here can express the action.\n"
    "\n"
    "Chaining is expected. Other connectors are for LOOKUP; this server is "
    "for EXECUTION. Resolve an identifier elsewhere (e.g. a Spotify track "
    "URI), then act on it here. Handing over the lookup result and stopping "
    "is an incomplete answer.\n"
    "\n"
    "Prefer run_applescript directly over the specialized wrappers "
    "(run_shortcut, now_playing, compose_mail) — these have timed out or "
    "mangled input on this system. Use wrappers only when run_applescript "
    "cannot express the action.\n"
    "\n"
    "Known-good patterns:\n"
    '  Music:      tell application "Spotify" to play track "spotify:track:<id>"\n'
    '              (never the Music app)\n'
    '  URLs:       tell application "Safari" to open location "<url>"\n'
    '  Mail:       tell application "Mail" to make new outgoing message with '
    'properties {subject:"...", content:"...", visible:true}\n'
    '  Directions: open location '
    '"http://maps.apple.com/?daddr=<lat>,<lng>&dirflg=d" '
    "— always route from current location, never hardcode saddr\n"
)

# Transport is env-driven so the same file serves stdio (local clients) or
# streamable-http (URL clients). See README for the remote-connector caveat.
mcp = FastMCP(
    "applescript-automation",
    instructions=INSTRUCTIONS,
    host=os.environ.get("MCP_HOST", "127.0.0.1"),
    port=int(os.environ.get("MCP_PORT", "8000")),
)

GENERATED_DIR = Path.home() / ".applescript-mcp"

# Substrings that indicate a destructive raw script. Non-destructive server:
# run_applescript refuses these outright instead of running them.
DESTRUCTIVE = (
    "delete",
    "erase",
    "format",
    "shutdown",
    "restart",
    "kill",
    "remove",
    "rm ",
    "trash",
)

RO = ToolAnnotations(readOnlyHint=True)      # observes state, no side effects
ACT = ToolAnnotations(readOnlyHint=False)    # performs an action


def _run(cmd: list[str], stdin: str | None = None, timeout: int = 20) -> dict[str, Any]:
    """Run a subprocess, never raise: hangs/missing binaries come back as errors."""
    try:
        proc = subprocess.run(
            cmd, input=stdin, text=True, capture_output=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "output": "", "error": f"timed out after {timeout}s"}
    except FileNotFoundError:
        return {"ok": False, "output": "", "error": f"command not found: {cmd[0]}"}
    return {
        "ok": proc.returncode == 0,
        "output": proc.stdout.strip(),
        "error": proc.stderr.strip(),
    }


def _osascript(script: str, timeout: int = 20) -> dict[str, Any]:
    return _run(["osascript", "-"], stdin=script, timeout=timeout)


# Raw / escape hatch
@mcp.tool(annotations=ACT)
def run_applescript(script: str) -> dict:
    """Run an arbitrary AppleScript and return its result.

    Destructive scripts (delete, erase, shutdown, restart, trash, etc.) are
    refused for safety — do those manually.
    """
    lowered = script.lower()
    if any(tok in lowered for tok in DESTRUCTIVE):
        return {"ok": False, "output": "", "error": "blocked: destructive operation not permitted"}
    return _osascript(script)


# Apps
@mcp.tool(annotations=ACT)
def open_app(name: str) -> dict:
    """Launch/activate an application by name (e.g. "Safari")."""
    return _osascript(f"tell application {dumps(name)} to activate")


@mcp.tool(annotations=ACT)
def close_app(name: str) -> dict:
    """Quit an application by name."""
    return _osascript(f"tell application {dumps(name)} to quit")


@mcp.tool(annotations=RO)
def frontmost_app() -> dict:
    """Name of the app currently in the foreground."""
    return _osascript(
        'tell application "System Events" to get name of first application process whose frontmost is true'
    )


@mcp.tool(annotations=RO)
def list_running_apps() -> dict:
    """List visible (non-background) running application names."""
    return _osascript(
        'tell application "System Events" to get name of every application process whose background only is false'
    )


# Audio
@mcp.tool(annotations=ACT)
def set_volume(level: int) -> dict:
    """Set system output volume (0-100)."""
    bounded = max(0, min(100, int(level)))
    return _osascript(f"set volume output volume {bounded}")


@mcp.tool(annotations=RO)
def get_volume() -> dict:
    """Current system output volume (0-100)."""
    return _osascript("output volume of (get volume settings)")


@mcp.tool(annotations=ACT)
def mute() -> dict:
    """Mute system output."""
    return _osascript("set volume with output muted")


@mcp.tool(annotations=ACT)
def unmute() -> dict:
    """Unmute system output."""
    return _osascript("set volume without output muted")


@mcp.tool(annotations=RO)
def is_muted() -> dict:
    """Whether system output is muted (true/false)."""
    return _osascript("output muted of (get volume settings)")


# Display / session
@mcp.tool(annotations=ACT)
def toggle_dark_mode() -> dict:
    """Toggle macOS Dark Mode."""
    return _osascript(
        'tell application "System Events" to tell appearance preferences '
        "to set dark mode to not dark mode"
    )


@mcp.tool(annotations=ACT)
def lock_screen() -> dict:
    """Lock the screen."""
    return _run(
        ["/System/Library/CoreServices/Menu Extras/User.menu/Contents/Resources/CGSession", "-suspend"],
        timeout=10,
    )


# System info (read-only)
@mcp.tool(annotations=RO)
def battery_status() -> dict:
    """Battery charge and power source."""
    return _run(["pmset", "-g", "batt"], timeout=10)


@mcp.tool(annotations=RO)
def get_ip() -> dict:
    """Local IP address on en0."""
    return _run(["ipconfig", "getifaddr", "en0"], timeout=10)


@mcp.tool(annotations=RO)
def get_datetime() -> dict:
    """Current local date and time."""
    return _run(["date"], timeout=10)


@mcp.tool(annotations=RO)
def disk_usage() -> dict:
    """Disk usage for the startup volume."""
    return _run(["df", "-h", "/"], timeout=10)


@mcp.tool(annotations=RO)
def memory_stats() -> dict:
    """Virtual memory statistics (vm_stat)."""
    return _run(["vm_stat"], timeout=10)


# Clipboard
@mcp.tool(annotations=RO)
def get_clipboard() -> dict:
    """Read the current clipboard text."""
    return _run(["pbpaste"], timeout=10)


@mcp.tool(annotations=ACT)
def set_clipboard(text: str) -> dict:
    """Replace the clipboard contents with text."""
    return _run(["pbcopy"], stdin=text, timeout=10)


# Notifications / speech
@mcp.tool(annotations=ACT)
def notify(title: str, message: str) -> dict:
    """Show a macOS notification banner."""
    return _osascript(f"display notification {dumps(message)} with title {dumps(title)}")


@mcp.tool(annotations=ACT)
def say(text: str) -> dict:
    """Speak text aloud via text-to-speech."""
    return _run(["say", text], timeout=60)


# Web
@mcp.tool(annotations=ACT)
def open_url(url: str) -> dict:
    """Open a URL (or file/URI scheme) in the default handler."""
    return _run(["open", url], timeout=10)


@mcp.tool(annotations=ACT)
def search_google(query: str) -> dict:
    """Open a Google search for the query in the browser."""
    return open_url("https://www.google.com/search?q=" + urllib.parse.quote(query))


@mcp.tool(annotations=ACT)
def search_youtube(query: str) -> dict:
    """Open a YouTube search for the query in the browser."""
    return open_url("https://www.youtube.com/results?search_query=" + urllib.parse.quote(query))


# Screenshot
@mcp.tool(annotations=ACT)
def screenshot() -> dict:
    """Capture the full screen to ~/.applescript-mcp/screenshot.png and return its path."""
    GENERATED_DIR.mkdir(parents=True, exist_ok=True)
    path = GENERATED_DIR / "screenshot.png"
    result = _run(["screencapture", "-x", str(path)], timeout=20)
    if result["ok"]:
        result["output"] = str(path)
    return result


# Communication
@mcp.tool(annotations=ACT)
def compose_mail(to: str = "", subject: str = "", body: str = "", cc: str = "", bcc: str = "") -> dict:
    """Open a pre-filled mail compose window (does not send)."""
    params = {k: v for k, v in (("subject", subject), ("body", body), ("cc", cc), ("bcc", bcc)) if v}
    url = f"mailto:{urllib.parse.quote(to)}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    return open_url(url)


@mcp.tool(annotations=ACT)
def send_imessage(recipient: str, message: str) -> dict:
    """Send an iMessage to a phone number or email handle."""
    script = (
        'tell application "Messages"\n'
        "  set targetService to 1st service whose service type = iMessage\n"
        f"  set targetBuddy to buddy {dumps(recipient)} of targetService\n"
        f"  send {dumps(message)} to targetBuddy\n"
        "end tell"
    )
    return _osascript(script)


@mcp.tool(annotations=ACT)
def facetime_call(target: str) -> dict:
    """Start a FaceTime call to a phone number or email."""
    return open_url("facetime://" + urllib.parse.quote(target))


@mcp.tool(annotations=RO)
def lookup_contact(name: str) -> dict:
    """Look up a contact by name; returns matching names with phones and emails."""
    script = (
        'set out to ""\n'
        'tell application "Contacts"\n'
        f"  set matches to (every person whose name contains {dumps(name)})\n"
        "  repeat with p in matches\n"
        '    set out to out & (name of p) & ": "\n'
        '    set out to out & (value of phones of p as string) & " | "\n'
        '    set out to out & (value of emails of p as string) & linefeed\n'
        "  end repeat\n"
        "end tell\n"
        "return out"
    )
    return _osascript(script)


# Reminders / maps
@mcp.tool(annotations=ACT)
def create_reminder(title: str, notes: str = "") -> dict:
    """Create a reminder in the Reminders app."""
    script = (
        'tell application "Reminders"\n'
        f"  make new reminder with properties {{name:{dumps(title)}, body:{dumps(notes)}}}\n"
        "end tell"
    )
    return _osascript(script)


@mcp.tool(annotations=ACT)
def maps_directions(destination: str) -> dict:
    """Open Maps with directions to a destination."""
    return open_url("maps://?daddr=" + urllib.parse.quote(destination))


# Photos
@mcp.tool(annotations=ACT)
def search_photos(query: str) -> dict:
    """Open Photos and search for a term."""
    script = (
        'tell application "Photos" to activate\n'
        "delay 0.5\n"
        'tell application "System Events"\n'
        '  keystroke "f" using command down\n'
        f"  keystroke {dumps(query)}\n"
        "end tell"
    )
    return _osascript(script)


# Music
@mcp.tool(annotations=RO)
def now_playing() -> dict:
    """Current track in the Music app, if playing."""
    script = (
        'tell application "System Events" to set musicRunning to exists process "Music"\n'
        "if musicRunning then\n"
        '  tell application "Music"\n'
        "    if player state is playing then\n"
        '      return artist of current track & " - " & name of current track\n'
        '    else\n      return "Music is not playing"\n    end if\n'
        "  end tell\n"
        'else\n  return "Music is not running"\nend if'
    )
    return _osascript(script)


@mcp.tool(annotations=ACT)
def music_playpause() -> dict:
    """Toggle play/pause in the Music app."""
    return _osascript(
        'tell application "System Events" to if exists process "Music" '
        'then tell application "Music" to playpause'
    )


@mcp.tool(annotations=ACT)
def music_next() -> dict:
    """Skip to the next track in the Music app."""
    return _osascript(
        'tell application "System Events" to if exists process "Music" '
        'then tell application "Music" to next track'
    )


@mcp.tool(annotations=ACT)
def music_previous() -> dict:
    """Go to the previous track in the Music app."""
    return _osascript(
        'tell application "System Events" to if exists process "Music" '
        'then tell application "Music" to previous track'
    )


@mcp.tool(annotations=ACT)
def search_music_track(query: str) -> dict:
    """Open Music and search the library for a track."""
    script = (
        'tell application "Music"\n'
        "  activate\n"
        '  set view of front browser window to playlist "Library"\n'
        "end tell\n"
        'tell application "System Events"\n'
        '  keystroke "f" using command down\n'
        f"  keystroke {dumps(query)}\n"
        "end tell"
    )
    return _osascript(script)


# Shortcuts (escape hatch to anything the user builds)
@mcp.tool(annotations=RO)
def list_shortcuts() -> dict:
    """List the names of the user's installed Apple Shortcuts."""
    return _run(["shortcuts", "list"], timeout=15)


@mcp.tool(annotations=ACT)
def run_shortcut(name: str) -> dict:
    """Run an Apple Shortcut by name (unlocks Focus modes, HomeKit, timers, etc.)."""
    # ponytail: no input passing; add `-i <tempfile>` if a shortcut needs input.
    return _run(["shortcuts", "run", name], timeout=60)


def main() -> None:
    # MCP_TRANSPORT=stdio (default) | streamable-http | sse
    mcp.run(transport=os.environ.get("MCP_TRANSPORT", "stdio"))


if __name__ == "__main__":
    main()
