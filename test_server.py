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
    assert 'buddy "test@x.com"' in s and 'send "say \\"hi\\""' in s  # JSON-escaped


def test_compose_mail_builds_mailto(calls):
    server.compose_mail(to="a@b.com", subject="Hi there")
    url = calls[0]["cmd"][1]
    assert url.startswith("mailto:a%40b.com?") and "subject=Hi+there" in url


def test_set_clipboard_pipes_stdin(calls):
    server.set_clipboard("copied")
    assert calls[0]["cmd"] == ["pbcopy"] and calls[0]["stdin"] == "copied"


def test_run_shortcut_builds_cli(calls):
    server.run_shortcut("Good Morning")
    assert calls[0]["cmd"] == ["shortcuts", "run", "Good Morning"]


def test_screenshot_returns_path(calls):
    r = server.screenshot()
    assert r["ok"] and r["output"].endswith("screenshot.png")


# _run never raises (timeout / missing binary come back as errors)
def test_run_timeout_is_error():
    r = server._run(["sleep", "5"], timeout=1)
    assert r["ok"] is False and "timed out" in r["error"]


def test_run_missing_binary_is_error():
    r = server._run(["no-such-binary-xyz"])
    assert r["ok"] is False and "command not found" in r["error"]


# MCP surface: every tool registers with correct annotations
def test_tools_and_annotations():
    tools = asyncio.run(server.mcp.list_tools())
    assert len(tools) == 39
    by_name = {t.name: t for t in tools}
    read_only = {
        "frontmost_app", "list_running_apps", "get_volume", "is_muted",
        "battery_status", "get_ip", "get_datetime", "disk_usage", "memory_stats",
        "get_clipboard", "lookup_contact", "now_playing", "list_shortcuts",
    }
    for name, t in by_name.items():
        want = name in read_only
        assert t.annotations.readOnlyHint is want, f"{name} readOnlyHint={t.annotations.readOnlyHint}"
