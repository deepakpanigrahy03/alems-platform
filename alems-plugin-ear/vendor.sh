#!/bin/bash
# Refresh the vendored controller files from the platform repository and
# verify each sha256 against _vendor/SOURCES.json. Never edit vendored files.
# Usage: ./vendor.sh <path to an alems-platform checkout>
set -euo pipefail
REPO="${1:?path to alems-platform}"
HERE="$(cd "$(dirname "$0")" && pwd)"
V="$HERE/src/alems_ear/_vendor"
python3 - "$REPO" "$V" <<'EOF'
import hashlib, json, subprocess, sys
repo, v = sys.argv[1], sys.argv[2]
src = json.load(open(v + "/SOURCES.json"))["files"]
ok = True
for name, m in src.items():
    data = subprocess.run(["git", "-C", repo, "show", "%s:%s" % (m["commit"], m["path"])],
                          check=True, capture_output=True).stdout
    sha = hashlib.sha256(data).hexdigest()
    if sha != m["sha256"]:
        print("HASH MISMATCH", name, sha); ok = False; continue
    open(v + "/" + name, "wb").write(data)
    print("ok", name, sha[:12], "from", m["commit"][:7])
sys.exit(0 if ok else 1)
EOF
