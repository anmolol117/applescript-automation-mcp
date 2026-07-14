#!/usr/bin/env bash
# One-shot setup: venv + deps, then wire this server into Claude Desktop.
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

echo
echo "✅ Done. Quit Claude Desktop completely (Cmd-Q) and reopen it."
echo "   Then check Settings → Developer for the 'applescript' server."
echo "   macOS will prompt for Automation/Accessibility the first time a tool runs."
