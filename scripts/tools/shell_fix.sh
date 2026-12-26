#!/usr/bin/env bash
# shell_fix.sh (46.22b; run by install.sh, named by alems doctor)
# A-LEMS needs no shell function. scripts/alems finds its engine from its own
# real path, so one link on PATH makes alems work from any folder or sandbox.
#   1. removes the old "function alems()" block from ~/.bashrc and ~/.zshrc (backup first)
#   2. links ~/.local/bin/alems to this engine's scripts/alems
#   3. makes sure ~/.local/bin is on PATH (one marked line, added once)
# Never touches anything else in the rc files, and never touches ~/.alemsrc.
set -euo pipefail

SELF="$(readlink -f "${BASH_SOURCE[0]}" 2>/dev/null || python3 -c 'import os,sys;print(os.path.realpath(sys.argv[1]))' "${BASH_SOURCE[0]}")"
ENGINE="$(cd "$(dirname "$SELF")/../.." && pwd)"
ENTRY="${ENGINE}/scripts/alems"
[ -f "$ENTRY" ] || { echo "  ERROR: ${ENTRY} not found"; exit 1; }
STAMP="$(date +%Y%m%d_%H%M%S)"

for RC in "${HOME}/.bashrc" "${HOME}/.zshrc"; do
    [ -f "$RC" ] || continue
    if grep -qE '^[[:space:]]*function[[:space:]]+alems[[:space:]]*\(\)' "$RC"; then
        cp "$RC" "${RC}.bak_alems_${STAMP}"
        python3 - "$RC" <<'PY'
import re, sys
path = sys.argv[1]
lines = open(path).read().split("\n")
out, i, removed = [], 0, 0
start = re.compile(r"^\s*function\s+alems\s*\(\)")
while i < len(lines):
    if start.match(lines[i]):
        end = next((k for k in range(i + 1, len(lines)) if lines[k].strip() == "}"), None)
        if end is None:
            out.append(lines[i]); i += 1; continue
        if out and out[-1].lstrip().startswith("# A-LEMS CLI"):
            out.pop()
        removed += 1
        i = end + 1
        continue
    out.append(lines[i]); i += 1
open(path, "w").write("\n".join(out))
print("  %s: removed %d old alems function block(s)" % (path, removed))
PY
        echo "  backup: ${RC}.bak_alems_${STAMP}"
    else
        echo "  ${RC}: no alems function (OK)"
    fi
done

mkdir -p "${HOME}/.local/bin"
ln -sfn "$ENTRY" "${HOME}/.local/bin/alems"
echo "  link: ${HOME}/.local/bin/alems -> ${ENTRY}"

RC_MAIN="${HOME}/.bashrc"
[ "$(uname -s)" = "Darwin" ] && RC_MAIN="${HOME}/.zshrc"
MARK="# A-LEMS: alems CLI link on PATH (46.23)"
if ! grep -qF "$MARK" "$RC_MAIN" 2>/dev/null; then
    printf '\n%s\ncase ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) export PATH="$HOME/.local/bin:$PATH" ;; esac\n' "$MARK" >> "$RC_MAIN"
    echo "  ${RC_MAIN}: added ~/.local/bin to PATH"
fi

echo "  Done. In this terminal run: unset -f alems; hash -r   (new terminals are already fine)"
