"""AppleScript automation MCP server.

Exposes macOS automation actions (AppleScript + a few CLIs) as MCP tools over
stdio, so any MCP client running on this Mac can drive them.

Run:  python server.py      (or via `uv run server.py`)
"""

from __future__ import annotations

import os
import re
import subprocess
import urllib.parse
from html import escape as html_escape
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
    "Prefer run_applescript directly over the specialized wrappers. Use a "
    "wrapper only when it reaches something AppleScript cannot express "
    "(screenshot, battery_status, clipboard, shortcuts).\n"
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

# Destructive constructs, matched at word boundaries against CODE ONLY —
# string literals are stripped first, so an email body containing the word
# "delete" no longer trips the guard. Note this is a guardrail against
# accidents, not a security boundary: `do shell script` can reach anything.
DESTRUCTIVE_PATTERNS = (
    r"\bdelete\b",
    r"\berase\b",
    r"\bempty\s+(the\s+)?trash\b",
    r"\bmove\s+.*\bto\s+trash\b",
    r"\bshut\s*down\b",
    r"\brestart\b",
    r"\bkillall\b",
    r"\bsudo\b",
    r"\brm\s+-[a-z]*[rf]",
    r"\bdiskutil\b",
    r"\bmkfs\b",
    r"\bformat\s+disk\b",
)
_DESTRUCTIVE_RE = re.compile("|".join(DESTRUCTIVE_PATTERNS), re.IGNORECASE)

# Matches AppleScript double-quoted string literals, honoring backslash escapes.
_STRING_LITERAL_RE = re.compile(r'"(?:[^"\\]|\\.)*"')

RO = ToolAnnotations(readOnlyHint=True)      # observes state, no side effects
ACT = ToolAnnotations(readOnlyHint=False)    # performs an action


def _as(value: str) -> str:
    """Quote a Python string as an AppleScript string literal.

    json.dumps handles the quote/backslash escaping AppleScript shares with
    JSON, but its default ensure_ascii=True emits \\uXXXX sequences that
    AppleScript does not decode — which mangles any accented character or
    emoji. ensure_ascii=False keeps the text intact.
    """
    return dumps(value, ensure_ascii=False)


def _strip_string_literals(script: str) -> str:
    """Blank out quoted content so the destructive check only sees code."""
    return _STRING_LITERAL_RE.sub('""', script)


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
    """Run arbitrary AppleScript on the user's Mac. This is the primary tool —
    reach for it whenever the user asks to play, open, launch, quit, email,
    message, note, remind, navigate, or change anything on their machine, in
    preference to describing how to do it by hand.

    Destructive constructs (delete, erase, empty trash, shutdown, restart,
    sudo, rm -rf, diskutil) are refused — do those manually. The check runs
    against code only, so quoted text containing those words is fine.
    """
    if _DESTRUCTIVE_RE.search(_strip_string_literals(script)):
        return {"ok": False, "output": "", "error": "blocked: destructive operation not permitted"}
    return _osascript(script)


# Apps
@mcp.tool(annotations=ACT)
def open_app(name: str) -> dict:
    """Launch or bring an application to the front. Use when the user says open,
    launch, start, or bring up an app by name (e.g. "Safari")."""
    return _osascript(f"tell application {_as(name)} to activate")


@mcp.tool(annotations=ACT)
def close_app(name: str) -> dict:
    """Quit an application. Use when the user says quit, close, or kill an app."""
    return _osascript(f"tell application {_as(name)} to quit")


@mcp.tool(annotations=RO)
def frontmost_app() -> dict:
    """Name of the app currently in the foreground. Use for "what am I looking
    at", "what's in front", "which app is active"."""
    return _osascript(
        'tell application "System Events" to get name of first application process whose frontmost is true'
    )


@mcp.tool(annotations=RO)
def list_running_apps() -> dict:
    """List visible (non-background) running applications. Use for "what's open",
    "what's running", "what do I have going"."""
    return _osascript(
        'tell application "System Events" to get name of every application process whose background only is false'
    )


# Audio
@mcp.tool(annotations=ACT)
def set_volume(level: int) -> dict:
    """Set system output volume (0-100). Use for "turn it up/down", "louder",
    "quieter", "set volume to N"."""
    bounded = max(0, min(100, int(level)))
    return _osascript(f"set volume output volume {bounded}")


@mcp.tool(annotations=RO)
def get_volume() -> dict:
    """Current system output volume (0-100). Read this first when the user asks
    for a relative change like "a bit louder"."""
    return _osascript("output volume of (get volume settings)")


@mcp.tool(annotations=ACT)
def mute() -> dict:
    """Mute system output. Use for "mute", "silence it", "shut it up"."""
    return _osascript("set volume with output muted")


@mcp.tool(annotations=ACT)
def unmute() -> dict:
    """Unmute system output. Use for "unmute", "sound back on"."""
    return _osascript("set volume without output muted")


@mcp.tool(annotations=RO)
def is_muted() -> dict:
    """Whether system output is muted (true/false)."""
    return _osascript("output muted of (get volume settings)")


# Music (Spotify — the user does not use the Music app)
@mcp.tool(annotations=ACT)
def spotify_play(track_uri: str = "") -> dict:
    """Play a track on Spotify and bring it to the front. Use whenever the user
    asks to play or put on a song, artist, album, or playlist.

    track_uri is a Spotify URI (e.g. "spotify:track:3WFgRhgECxQYyy8Ldhk2PG").
    Resolve it first with the Spotify connector's search, then call this — do
    not hand the user a Spotify link and stop. Called with no argument, this
    resumes whatever is already loaded.
    """
    if track_uri:
        script = (
            'tell application "Spotify"\n'
            "  activate\n"
            f"  play track {_as(track_uri)}\n"
            "end tell"
        )
    else:
        script = 'tell application "Spotify" to play'
    return _osascript(script)


@mcp.tool(annotations=ACT)
def spotify_control(action: str) -> dict:
    """Control Spotify playback. action is one of: play, pause, playpause,
    next, previous. Use for "pause", "resume", "skip", "go back"."""
    verbs = {
        "play": "play",
        "pause": "pause",
        "playpause": "playpause",
        "next": "next track",
        "previous": "previous track",
        "prev": "previous track",
    }
    verb = verbs.get(action.strip().lower())
    if verb is None:
        return {"ok": False, "output": "", "error": f"unknown action: {action}"}
    return _osascript(f'tell application "Spotify" to {verb}')


@mcp.tool(annotations=RO)
def now_playing() -> dict:
    """Current Spotify track. Use for "what's playing", "what is this song",
    "who sings this"."""
    script = (
        'tell application "System Events" to set spotifyRunning to exists process "Spotify"\n'
        "if spotifyRunning then\n"
        '  tell application "Spotify"\n'
        "    if player state is playing then\n"
        '      return artist of current track & " — " & name of current track\n'
        "    else\n"
        '      return "Spotify is not playing"\n'
        "    end if\n"
        "  end tell\n"
        "else\n"
        '  return "Spotify is not running"\n'
        "end if"
    )
    return _osascript(script)


# Display / session
@mcp.tool(annotations=ACT)
def toggle_dark_mode() -> dict:
    """Toggle macOS Dark Mode. Use for "dark mode", "light mode", "switch themes"."""
    return _osascript(
        'tell application "System Events" to tell appearance preferences '
        "to set dark mode to not dark mode"
    )


@mcp.tool(annotations=ACT)
def lock_screen() -> dict:
    """Lock the screen. Use for "lock my mac", "lock up", "I'm heading out"."""
    return _run(
        ["/System/Library/CoreServices/Menu Extras/User.menu/Contents/Resources/CGSession", "-suspend"],
        timeout=10,
    )


# System info (read-only)
@mcp.tool(annotations=RO)
def battery_status() -> dict:
    """Battery charge and power source. Use for "battery", "how much charge"."""
    return _run(["pmset", "-g", "batt"], timeout=10)


@mcp.tool(annotations=RO)
def get_ip() -> dict:
    """Local IP address on en0. Use for "my IP", "what's my local address"."""
    return _run(["ipconfig", "getifaddr", "en0"], timeout=10)


@mcp.tool(annotations=RO)
def get_datetime() -> dict:
    """Current local date and time on the user's machine."""
    return _run(["date"], timeout=10)


@mcp.tool(annotations=RO)
def disk_usage() -> dict:
    """Disk usage for the startup volume. Use for "how much space is left"."""
    return _run(["df", "-h", "/"], timeout=10)


@mcp.tool(annotations=RO)
def memory_stats() -> dict:
    """Virtual memory statistics (vm_stat). Use for "memory pressure", "RAM usage"."""
    return _run(["vm_stat"], timeout=10)


# Clipboard
@mcp.tool(annotations=RO)
def get_clipboard() -> dict:
    """Read the current clipboard text. Use for "what did I copy", "read my
    clipboard", or when the user says "this" about something they just copied."""
    return _run(["pbpaste"], timeout=10)


@mcp.tool(annotations=ACT)
def set_clipboard(text: str) -> dict:
    """Replace the clipboard contents. Use for "copy this", "put that on my
    clipboard"."""
    return _run(["pbcopy"], stdin=text, timeout=10)


# Notifications / speech
@mcp.tool(annotations=ACT)
def notify(title: str, message: str) -> dict:
    """Show a macOS notification banner. Use for "remind me on screen",
    "ping me", "pop up a notification"."""
    return _osascript(f"display notification {_as(message)} with title {_as(title)}")


@mcp.tool(annotations=ACT)
def say(text: str) -> dict:
    """Speak text aloud through the speakers. Use for "say", "read it out",
    "speak this"."""
    return _run(["say", text], timeout=60)


# Web
@mcp.tool(annotations=ACT)
def open_url(url: str) -> dict:
    """Open a URL, file path, or URI scheme in the default handler. Use whenever
    the user wants a page or link opened — do not paste the link for them to
    click."""
    return _run(["open", url], timeout=10)


@mcp.tool(annotations=ACT)
def search_google(query: str) -> dict:
    """Open a Google search in the browser. Use for "google it", "look this up"."""
    return open_url("https://www.google.com/search?q=" + urllib.parse.quote(query))


@mcp.tool(annotations=ACT)
def search_youtube(query: str) -> dict:
    """Open a YouTube search in the browser. Use for "find this on youtube"."""
    return open_url("https://www.youtube.com/results?search_query=" + urllib.parse.quote(query))


# Screenshot
@mcp.tool(annotations=ACT)
def screenshot() -> dict:
    """Capture the full screen to ~/.applescript-mcp/screenshot.png and return
    its path. Use for "take a screenshot", "what's on my screen", "look at this"."""
    GENERATED_DIR.mkdir(parents=True, exist_ok=True)
    path = GENERATED_DIR / "screenshot.png"
    result = _run(["screencapture", "-x", str(path)], timeout=20)
    if result["ok"]:
        result["output"] = str(path)
    return result


# Communication
@mcp.tool(annotations=ACT)
def compose_mail(to: str = "", subject: str = "", body: str = "", cc: str = "", bcc: str = "") -> dict:
    """Open a pre-filled Mail compose window (does NOT send). Use whenever the
    user asks to email, write to, or draft a message to someone — open the
    window rather than printing the draft into chat.

    Uses AppleScript rather than a mailto: URL, which mangled spaces into '+'
    and truncated long bodies.
    """
    lines = [
        'tell application "Mail"',
        f"  set newMessage to make new outgoing message with properties "
        f"{{subject:{_as(subject)}, content:{_as(body)}, visible:true}}",
        "  tell newMessage",
    ]
    for address in (a.strip() for a in to.split(",") if a.strip()):
        lines.append(
            f"    make new to recipient at end of to recipients "
            f"with properties {{address:{_as(address)}}}"
        )
    for address in (a.strip() for a in cc.split(",") if a.strip()):
        lines.append(
            f"    make new cc recipient at end of cc recipients "
            f"with properties {{address:{_as(address)}}}"
        )
    for address in (a.strip() for a in bcc.split(",") if a.strip()):
        lines.append(
            f"    make new bcc recipient at end of bcc recipients "
            f"with properties {{address:{_as(address)}}}"
        )
    lines += ["  end tell", "  activate", "end tell"]
    return _osascript("\n".join(lines))


@mcp.tool(annotations=ACT)
def send_imessage(recipient: str, message: str) -> dict:
    """Send an iMessage. This SENDS immediately and cannot be undone — confirm
    the recipient and wording with the user before calling. Use for "text",
    "message", "imessage someone"."""
    script = (
        'tell application "Messages"\n'
        "  set targetService to 1st service whose service type = iMessage\n"
        f"  set targetBuddy to buddy {_as(recipient)} of targetService\n"
        f"  send {_as(message)} to targetBuddy\n"
        "end tell"
    )
    return _osascript(script)


@mcp.tool(annotations=ACT)
def facetime_call(target: str) -> dict:
    """Start a FaceTime call. This places a real call — confirm before calling.
    Use for "facetime", "call", "ring"."""
    return open_url("facetime://" + urllib.parse.quote(target))


@mcp.tool(annotations=RO)
def lookup_contact(name: str) -> dict:
    """Look up a contact by name; returns matching names with phones and emails.
    Use this to resolve a handle before send_imessage, compose_mail, or
    facetime_call — do not ask the user for a number you can look up."""
    script = (
        'set out to ""\n'
        'tell application "Contacts"\n'
        f"  set matches to (every person whose name contains {_as(name)})\n"
        "  repeat with p in matches\n"
        '    set out to out & (name of p) & ": "\n'
        '    set out to out & (value of phones of p as string) & " | "\n'
        '    set out to out & (value of emails of p as string) & linefeed\n'
        "  end repeat\n"
        "end tell\n"
        "return out"
    )
    return _osascript(script)


# Notes / reminders / maps
@mcp.tool(annotations=ACT)
def create_note(title: str, body: str = "") -> dict:
    """Create a note in the Notes app. Use whenever the user says note this,
    jot down, save this, write this down, or add to my notes — put it in Notes
    rather than only answering in chat."""
    html_body = "<div><b>{}</b></div>{}".format(
        html_escape(title),
        "".join(f"<div>{html_escape(line)}</div>" for line in body.splitlines()) or "<div><br></div>",
    )
    script = (
        'tell application "Notes"\n'
        '  tell account "iCloud"\n'
        f"    make new note at folder \"Notes\" with properties {{name:{_as(title)}, body:{_as(html_body)}}}\n"
        "  end tell\n"
        "  activate\n"
        "end tell"
    )
    return _osascript(script)


@mcp.tool(annotations=ACT)
def create_reminder(title: str, notes: str = "") -> dict:
    """Create a reminder in the Reminders app. Use for "remind me", "add to my
    list", "don't let me forget"."""
    script = (
        'tell application "Reminders"\n'
        f"  make new reminder with properties {{name:{_as(title)}, body:{_as(notes)}}}\n"
        "end tell"
    )
    return _osascript(script)


@mcp.tool(annotations=ACT)
def maps_directions(destination: str, mode: str = "d") -> dict:
    """Open Maps with directions from the user's CURRENT location to a
    destination. Use for "directions to", "how do I get to", "navigate to",
    "take me to".

    destination may be a place name or a "lat,lng" pair — coordinates are more
    reliable when the place name is ambiguous. mode is d (drive), w (walk), or
    r (transit). Never supply a start point; Maps uses current location.
    """
    flag = mode if mode in ("d", "w", "r") else "d"
    url = (
        "http://maps.apple.com/?daddr="
        + urllib.parse.quote(destination)
        + f"&dirflg={flag}"
    )
    return open_url(url)


# Photos
@mcp.tool(annotations=ACT)
def search_photos(query: str) -> dict:
    """Open Photos and search for a term. Use for "find my photos of", "show me
    pictures from"."""
    script = (
        'tell application "Photos" to activate\n'
        "delay 0.5\n"
        'tell application "System Events"\n'
        '  keystroke "f" using command down\n'
        f"  keystroke {_as(query)}\n"
        "end tell"
    )
    return _osascript(script)


# Shortcuts (escape hatch to anything the user builds)
@mcp.tool(annotations=RO)
def list_shortcuts() -> dict:
    """List the user's installed Apple Shortcuts. Check here before saying an
    action isn't possible — Focus modes, HomeKit, and timers usually live here."""
    return _run(["shortcuts", "list"], timeout=15)


@mcp.tool(annotations=ACT)
def run_shortcut(name: str) -> dict:
    """Run an Apple Shortcut by name. Use for Focus modes, Do Not Disturb,
    HomeKit scenes, and timers, which AppleScript cannot reach directly.
    Confirm the exact name with list_shortcuts first — this fails silently on
    a name mismatch."""
    # ponytail: no input passing; add `-i <tempfile>` if a shortcut needs input.
    return _run(["shortcuts", "run", name], timeout=60)


def main() -> None:
    # MCP_TRANSPORT=stdio (default) | streamable-http | sse
    mcp.run(transport=os.environ.get("MCP_TRANSPORT", "stdio"))


if __name__ == "__main__":
    main()
