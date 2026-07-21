"""Behavioral eval for the AppleScript MCP server.

Action servers can't use the string-match QA harness (answers are live/per-Mac),
so we test the thing that actually matters: does each tool build the right
command, handle errors, and enforce the safety guard? All offline — subprocess
is mocked, so no real Mac / osascript needed.

Run:  pip install pytest && pytest test_server.py -q
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

import server


@pytest.fixture
def calls(monkeypatch):
    """Capture subprocess calls; return a canned success by default."""
    recorded = []

    def fake_run(cmd, **kw):
        recorded.append({"cmd": cmd, "stdin": kw.get("input"), "timeout": kw.get("timeout")})
        return SimpleNamespace(returncode=0, stdout="OK", stderr="")

    monkeypatch.setattr(server.subprocess, "run", fake_run)
    return recorded


# safety guard (machine-independent, the one truly stable behavior)
def test_run_applescript_blocks_destructive(calls):
    r = server.run_applescript('tell application "Finder" to delete every item')
    assert r["ok"] is False and "blocked" in r["error"]
    assert calls == []  # never reached osascript


def test_run_applescript_allows_safe(calls):
    server.run_applescript('display dialog "hi"')
    assert calls[0]["cmd"] == ["osascript", "-"]
    assert calls[0]["stdin"] == 'display dialog "hi"'


def test_destructive_check_ignores_string_literals(calls):
    """The guard reads code, not content: a body saying "delete" must pass."""
    script = (
        'tell application "Mail" to make new outgoing message with '
        'properties {content:"please delete the old draft and remove me"}'
    )
    r = server.run_applescript(script)
    assert r["ok"] is True
    assert calls[0]["stdin"] == script


@pytest.mark.parametrize(
    "script",
    [
        'tell application "Notes" to delete note 1',
        'tell application "Finder" to empty trash',
        "set x to 1\nsudo rm -rf /tmp/x",
        'tell application "System Events" to shut down',
        "do shell script diskutil",
    ],
)
def test_destructive_variants_blocked(calls, script):
    assert server.run_applescript(script)["ok"] is False


def test_destructive_check_is_word_bounded(calls):
    """Substrings inside larger words must not trip the guard."""
    r = server.run_applescript('set formatter to "x"\nset undeleted to 1')
    assert r["ok"] is True


# AppleScript string escaping
def test_as_preserves_non_ascii():
    """json.dumps' default ensure_ascii=True emits \\uXXXX, which AppleScript
    does not decode — accents and emoji would arrive mangled."""
    out = server._as("Café ☕ — 5pm")
    assert "\\u" not in out
    assert out == '"Café ☕ — 5pm"'


def test_as_escapes_quotes():
    assert server._as('say "hi"') == '"say \\"hi\\""'


# command construction
def test_open_app_builds_osascript(calls):
    server.open_app("Safari")
    assert calls[0]["stdin"] == 'tell application "Safari" to activate'


def test_set_volume_clamps(calls):
    server.set_volume(250)
    assert "set volume output volume 100" in calls[0]["stdin"]
    server.set_volume(-5)
    assert "set volume output volume 0" in calls[1]["stdin"]


def test_search_google_encodes_and_opens(calls):
    server.search_google("hello world")
    assert calls[0]["cmd"] == ["open", "https://www.google.com/search?q=hello%20world"]


def test_send_imessage_quotes_handle(calls):
    server.send_imessage("test@x.com", 'say "hi"')
    s = calls[0]["stdin"]
    assert 'buddy "test@x.com"' in s and 'send "say \\"hi\\""' in s


def test_compose_mail_uses_applescript(calls):
    """Was a mailto: URL, which turned spaces into '+' and truncated bodies."""
    server.compose_mail(to="a@b.com", subject="Hi there", body="line one")
    assert calls[0]["cmd"] == ["osascript", "-"]
    s = calls[0]["stdin"]
    assert 'tell application "Mail"' in s
    assert 'subject:"Hi there"' in s and 'content:"line one"' in s
    assert 'to recipients with properties {address:"a@b.com"}' in s
    assert "+" not in s
    assert "mailto" not in s


def test_compose_mail_splits_recipient_lists(calls):
    server.compose_mail(to="a@b.com, c@d.com", cc="e@f.com")
    s = calls[0]["stdin"]
    assert s.count("to recipient at end of to recipients") == 2
    assert 'cc recipients with properties {address:"e@f.com"}' in s


def test_set_clipboard_pipes_stdin(calls):
    server.set_clipboard("copied")
    assert calls[0]["cmd"] == ["pbcopy"] and calls[0]["stdin"] == "copied"


def test_run_shortcut_builds_cli(calls):
    server.run_shortcut("Good Morning")
    assert calls[0]["cmd"] == ["shortcuts", "run", "Good Morning"]


def test_screenshot_returns_path(calls):
    r = server.screenshot()
    assert r["ok"] and r["output"].endswith("screenshot.png")


# music targets Spotify, never the Music app
def test_spotify_play_uses_uri(calls):
    server.spotify_play("spotify:track:3WFgRhgECxQYyy8Ldhk2PG")
    s = calls[0]["stdin"]
    assert 'tell application "Spotify"' in s
    assert 'play track "spotify:track:3WFgRhgECxQYyy8Ldhk2PG"' in s
    assert '"Music"' not in s


def test_spotify_play_without_uri_resumes(calls):
    server.spotify_play()
    assert calls[0]["stdin"] == 'tell application "Spotify" to play'


@pytest.mark.parametrize(
    "action,verb",
    [("pause", "pause"), ("next", "next track"), ("previous", "previous track")],
)
def test_spotify_control_maps_actions(calls, action, verb):
    server.spotify_control(action)
    assert calls[0]["stdin"] == f'tell application "Spotify" to {verb}'


def test_spotify_control_rejects_unknown(calls):
    r = server.spotify_control("explode")
    assert r["ok"] is False and "unknown action" in r["error"]
    assert calls == []


def test_now_playing_reads_spotify(calls):
    server.now_playing()
    s = calls[0]["stdin"]
    assert 'process "Spotify"' in s and 'process "Music"' not in s


# notes
def test_create_note_wraps_body_in_html(calls):
    server.create_note("Groceries", "milk\neggs")
    s = calls[0]["stdin"]
    assert 'tell application "Notes"' in s
    assert "<div>milk</div>" in s and "<div>eggs</div>" in s
    assert 'name:"Groceries"' in s


def test_create_note_escapes_html(calls):
    server.create_note("A & B", "<script>")
    s = calls[0]["stdin"]
    assert "&amp;" in s and "&lt;script&gt;" in s


# directions never hardcode a start point
def test_maps_directions_omits_saddr(calls):
    server.maps_directions("30.7333,76.7794")
    url = calls[0]["cmd"][1]
    assert url.startswith("http://maps.apple.com/?daddr=")
    assert "saddr" not in url
    assert url.endswith("&dirflg=d")


def test_maps_directions_travel_mode(calls):
    server.maps_directions("Sector 67", mode="w")
    assert calls[0]["cmd"][1].endswith("&dirflg=w")
    server.maps_directions("Sector 67", mode="bogus")
    assert calls[1]["cmd"][1].endswith("&dirflg=d")


# _run never raises (timeout / missing binary come back as errors)
def test_run_timeout_is_error():
    r = server._run(["sleep", "5"], timeout=1)
    assert r["ok"] is False and "timed out" in r["error"]


def test_run_missing_binary_is_error():
    r = server._run(["no-such-binary-xyz"])
    assert r["ok"] is False and "command not found" in r["error"]


# MCP surface: every tool registers with correct annotations
READ_ONLY = {
    "frontmost_app",
    "list_running_apps",
    "get_volume",
    "is_muted",
    "battery_status",
    "get_ip",
    "get_datetime",
    "disk_usage",
    "memory_stats",
    "get_clipboard",
    "lookup_contact",
    "now_playing",
    "list_shortcuts",
}

ACTIONS = {
    "run_applescript",
    "open_app",
    "close_app",
    "set_volume",
    "mute",
    "unmute",
    "spotify_play",
    "spotify_control",
    "toggle_dark_mode",
    "lock_screen",
    "set_clipboard",
    "notify",
    "say",
    "open_url",
    "search_google",
    "search_youtube",
    "screenshot",
    "compose_mail",
    "send_imessage",
    "facetime_call",
    "create_note",
    "create_reminder",
    "maps_directions",
    "search_photos",
    "run_shortcut",
}

RETIRED = {
    "music_playpause",
    "music_next",
    "music_previous",
    "search_music_track",
}


def _tool_names():
    return {t.name for t in asyncio.run(server.mcp.list_tools())}


def test_tool_inventory_matches_expected():
    """Named sets rather than a count, so a rename fails loudly."""
    assert _tool_names() == READ_ONLY | ACTIONS


def test_music_app_tools_are_gone():
    """These misbehaved and competed with the Spotify path for selection."""
    assert _tool_names().isdisjoint(RETIRED)


def test_annotations():
    for t in asyncio.run(server.mcp.list_tools()):
        want = t.name in READ_ONLY
        assert t.annotations.readOnlyHint is want, f"{t.name} readOnlyHint={t.annotations.readOnlyHint}"


def test_every_tool_has_a_description():
    """Descriptions are the triggering mechanism — an empty one is a real bug."""
    for t in asyncio.run(server.mcp.list_tools()):
        assert t.description and len(t.description.strip()) > 20, t.name
