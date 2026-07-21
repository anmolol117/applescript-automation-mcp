#!/usr/bin/env bash
# One-shot setup: venv + deps, wire this server into Claude Desktop, and
# package the mac-control skill for upload.
# Usage:  bash install.sh
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

[[ "$(uname)" == "Darwin" ]] || { echo "This server controls macOS apps; macOS only."; exit 1; }
command -v python3 >/dev/null || { echo "python3 not found. Install Python 3.10+."; exit 1; }

echo "→ Creating venv and installing dependencies…"
python3 -m venv "$DIR/.venv"
"$DIR/.venv/bin/pip" install -q --upgrade pip
"$DIR/.venv/bin/pip" install -q -r "$DIR/requirements.txt"

CONFIG="$HOME/Library/Application Support/Claude/claude_desktop_config.json"

echo "→ Registering with Claude Desktop…"
"$DIR/.venv/bin/python" - "$DIR" "$CONFIG" <<'PY'
import json, os, shutil, sys

repo, config = sys.argv[1], sys.argv[2]
os.makedirs(os.path.dirname(config), exist_ok=True)

try:
    with open(config) as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError
except (FileNotFoundError, json.JSONDecodeError, ValueError):
    data = {}

if os.path.exists(config):
    shutil.copy(config, config + ".bak")          # never clobber silently

data.setdefault("mcpServers", {})["applescript"] = {
    "command": os.path.join(repo, ".venv", "bin", "python"),
    "args": [os.path.join(repo, "server.py")],
}

with open(config, "w") as f:
    json.dump(data, f, indent=2)
print(f"   wrote {config}")
PY

echo "→ Packaging the mac-control skill…"
SKILL_ZIP=""
if [[ ! -d "$DIR/skills/mac-control" ]]; then
  echo "   skills/mac-control not found — skipping."
elif ! command -v zip >/dev/null 2>&1; then
  echo "   zip not found — skipping. The skill folder is at skills/mac-control."
else
  mkdir -p "$DIR/dist"
  rm -f "$DIR/dist/mac-control.zip"
  # Zip from inside skills/ so mac-control/ is the top-level entry — a zip
  # rooted at skills/ will not import.
  ( cd "$DIR/skills" && zip -qr "$DIR/dist/mac-control.zip" mac-control )
  SKILL_ZIP="$DIR/dist/mac-control.zip"
  echo "   dist/mac-control.zip"
fi

echo
echo "✅ Done. Quit Claude Desktop completely (Cmd-Q) and reopen it."
echo "   Then check Settings → Developer for the 'applescript' server."
echo "   macOS will prompt for Automation/Accessibility the first time a tool runs."

if [[ -n "$SKILL_ZIP" ]]; then
  echo
  echo "→ Install the skill (recommended — it teaches Claude when to use these tools):"
  echo "   Claude Desktop → Customize → Skills → + → upload"
  echo "   $SKILL_ZIP"
fi
