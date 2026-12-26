#!/usr/bin/env bash
# A-LEMS Unified Installer
# One script, all platforms. Platform-specific logic in scripts/platforms/.
#
# Usage:
#   bash scripts/install.sh
#
# Sequencing is critical. Do not reorder steps.
# schema_version must exist before detect_environment.py reads it.
set -euo pipefail

# Block if another venv is active.
# source venv/bin/activate does not fully switch venvs.
# The wrong venv causes store resolver to point at wrong DB.
if [ -n "${VIRTUAL_ENV:-}" ]; then
    echo ""
    echo "  ERROR: A virtual environment is already active:"
    echo "  ${VIRTUAL_ENV}"
    echo ""
    echo "  Run: deactivate"
    echo "  Then run: bash scripts/install.sh"
    echo ""
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_ROOT"
export PYTHONPATH="${PROJECT_ROOT}"
# G11: engine installs never see the user site.
export PYTHONNOUSERSITE=1
_usersite="$(python3 -c 'import site; print(site.getusersitepackages())' 2>/dev/null || true)"
if [ -n "${_usersite}" ] && ls "${_usersite}" 2>/dev/null | grep -qi "alems"; then
    echo "  ❌ alems packages found in the user site: ${_usersite}"
    ls "${_usersite}" | grep -i alems | sed 's/^/     /'
    echo "  Remove them first (they shadow this engine), then rerun install."
    exit 1
fi

# ── Step 0: Detect platform ──────────────────────────────────────────
# Run a fast hardware probe to get platform_class from detect_hardware.py.
# This is the single source of truth for platform identity across the
# entire install system. All downstream steps key off platform_class,
# not OS/ARCH strings, so adding a new platform to detect_hardware.py
# automatically makes it work here without any install.sh changes.
OS="$(uname -s)"
ARCH="$(uname -m)"

echo "A-LEMS Installer"
echo "  OS/Arch:  ${OS} ${ARCH}"
echo "  Project:  ${PROJECT_ROOT}"
echo ""

# Root guard — install.sh must never run as root or with sudo.
# Individual steps call sudo internally where needed.
if [ "$(id -u)" = "0" ]; then
    echo "❌ Do not run install.sh with sudo or as root."
    echo "   Run as your normal user: bash scripts/install.sh"
    exit 1
fi

# 46.22: --no-sudo (or ALEMS_NO_SUDO=1) runs every user step and skips every
# root step. Skipped commands are listed at the end for an admin (HPRC, shared
# machines). install.sh runs under set -e, so the stub returns 0; only "sudo ln"
# returns 1, so the ~/.local/bin fallback link in step 12b runs instead.
for _alems_arg in "$@"; do
    [ "$_alems_arg" = "--no-sudo" ] && ALEMS_NO_SUDO=1
done
if [ "${ALEMS_NO_SUDO:-0}" = "1" ]; then
    ALEMS_ADMIN_TODO="$(mktemp -t alems_admin_todo.XXXXXX)"
    export ALEMS_NO_SUDO ALEMS_ADMIN_TODO
    sudo() {
        echo "  SKIP (no sudo): sudo $*"
        echo "sudo $*" >> "${ALEMS_ADMIN_TODO}"
        [ "${1:-}" = "ln" ] && return 1
        return 0
    }
    export -f sudo
    _alems_admin_report() {
        if [ -s "${ALEMS_ADMIN_TODO}" ]; then
            echo ""
            echo "Root steps were skipped (--no-sudo). An admin can run these later:"
            sort -u "${ALEMS_ADMIN_TODO}" | sed 's/^/  /'
        fi
        rm -f "${ALEMS_ADMIN_TODO}"
    }
    trap _alems_admin_report EXIT
    echo "  Mode: --no-sudo (root steps are skipped and listed at the end)"
fi

# Pass 0: fast detection to get platform_class before venv/deps are set up.
# Uses --stdout so no file is written yet; full detection runs in Step 4.
echo "[0/12] Platform identification..."
PLATFORM=$(python3 scripts/detect_hardware.py --stdout 2>/dev/null \
    | python3 -c "import json,sys; print(json.load(sys.stdin).get('platform_class','unknown'))" \
    2>/dev/null || echo "unknown")

# SPEC 35C: synthetic platform override for CI testing.
if [ "${ALEMS_PLATFORM_OVERRIDE:-}" = "synthetic" ]; then
    PLATFORM="synthetic"
    echo "  ALEMS_PLATFORM_OVERRIDE=synthetic: using synthetic platform"
fi
 
if [ "$PLATFORM" = "unknown" ]; then
    # Fallback: derive from OS/ARCH if detect_hardware.py not yet available
    case "${OS}_${ARCH}" in
        Linux_x86_64)
            if grep -q "AuthenticAMD" /proc/cpuinfo 2>/dev/null; then
                PLATFORM="amd_x86"
            elif grep -q "GenuineIntel" /proc/cpuinfo 2>/dev/null; then
                PLATFORM="intel_x86"
            else
                PLATFORM="linux_x86_unknown"
            fi
            ;;
        Linux_aarch64)  PLATFORM="linux_arm"     ;;
        Darwin_arm64)   PLATFORM="apple_silicon"  ;;
        Darwin_x86_64)  PLATFORM="intel_mac"      ;;
        *)              PLATFORM="linux_x86_unknown" ;;
    esac
    echo "  WARNING: detect_hardware.py unavailable, derived platform: ${PLATFORM}"
fi

PLATFORM_DIR="${SCRIPT_DIR}/platforms/${PLATFORM}"
if [ ! -d "$PLATFORM_DIR" ]; then
    echo "  WARNING: No platform dir for ${PLATFORM}, using linux_x86_unknown fallback"
    PLATFORM_DIR="${SCRIPT_DIR}/platforms/linux_x86_unknown"
fi

echo "  Platform: ${PLATFORM}"
echo "  Platform dir: ${PLATFORM_DIR}"
echo ""

# ── Step 0.5: Prerequisites check ────────────────────────────────────
# Checks required and optional tools per platform before any installation.
# Hard fails on missing required tools so the user knows exactly what to
# fix before anything is changed on their system.
echo "[0.5/12] Checking prerequisites for platform: ${PLATFORM}..."
PREREQ_FAILED=0

# Detect package manager once for all hint messages below.
# G146: real package names come from scripts/platforms/packages.map for this
# OS (os-release ID, then ID_LIKE); one table for every distro.
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib/pkg.sh"
pkg_detect
PKG_INSTALL="${ALEMS_PKG_INSTALL}"
PKG_DEV="$(pkg_name python3-dev)"
PKG_BUILD="$(pkg_name build-essential)"
PKG_SQLITE="$(pkg_name sqlite3)"
PKG_VENV="$(pkg_name python3-venv)"
PKG_PERF="$(pkg_name perf)"
PKG_MSR="$(pkg_name msr)"

# ── Resolve a supported Python (3.13 > 3.12 > 3.11) ─────────────────
# Bleeding-edge system python (3.14+) breaks C extension wheels (lxml,
# psutil, etc.) for months after release.
# A-LEMS pins to the newest available Python in the supported window.
ALEMS_SUPPORTED_PYTHONS="python3.13 python3.12 python3.11"
ALEMS_PYTHON=""

for candidate in ${ALEMS_SUPPORTED_PYTHONS}; do
    if command -v "${candidate}" &>/dev/null; then
        ALEMS_PYTHON="${candidate}"
        break
    fi
done

if [ -z "${ALEMS_PYTHON}" ]; then
    echo "  No supported Python (3.11 through 3.13) found."
    echo "  System python3 is $(python3 --version 2>&1)."
    echo "  Installing python3.12..."
    if command -v apt &>/dev/null; then
        sudo add-apt-repository -y ppa:deadsnakes/ppa 2>/dev/null || true
        sudo apt update -qq
        sudo apt install -y python3.12 python3.12-venv python3.12-dev
    elif command -v dnf &>/dev/null; then
        ${PKG_INSTALL} python3.12 python3.12-devel
    elif command -v pacman &>/dev/null; then
        echo "ERROR: Arch Linux detected but no python 3.11/3.12/3.13 found."
        echo "  Install one manually: sudo pacman -S python312"
        exit 1
    fi
    ALEMS_PYTHON="python3.12"
fi

ALEMS_PYTHON_VERSION=$("${ALEMS_PYTHON}" --version 2>&1)
echo "  A-LEMS Python: ${ALEMS_PYTHON} (${ALEMS_PYTHON_VERSION})"

check_tool() {
    local tool="$1"
    local required="$2"
    local install_hint="$3"
    if command -v "$tool" &>/dev/null; then
        echo "  ✅ ${tool}"
    elif [ "$required" = "required" ]; then
        echo "  ❌ ${tool} — REQUIRED. ${install_hint}"
        PREREQ_FAILED=1
    else
        echo "  ⚠️  ${tool} — optional. ${install_hint}"
    fi
}

# Python version — resolver already picked ALEMS_PYTHON in supported range
echo "  ✅ ${ALEMS_PYTHON_VERSION} (venv target: ${ALEMS_PYTHON})"

if [ "${OS}" = "Linux" ]; then
    check_tool "gcc"        "required" "${PKG_INSTALL} ${PKG_BUILD}"
    check_tool "sqlite3"    "required" "${PKG_INSTALL} ${PKG_SQLITE}"
    python3 -c "import sysconfig; sysconfig.get_path('include')" &>/dev/null \
        && echo "  ✅ python3-dev" \
        || { echo "  ❌ python3-dev — REQUIRED. ${PKG_INSTALL} ${PKG_DEV}"; PREREQ_FAILED=1; }
fi

case "$PLATFORM" in
    nvidia_grace)
        check_tool "nvidia-smi" "required" "Install NVIDIA drivers"
        check_tool "perf"       "required" "${PKG_INSTALL} ${PKG_PERF}"
        # 46.23: DCGM must match the driver's CUDA major and see the GPU; present is not enough
        _alems_cuda_major=$(nvidia-smi 2>/dev/null | sed -n 's/.*CUDA Version: *\([0-9][0-9]*\)\..*/\1/p' | head -n 1)
        _alems_cuda_major="${_alems_cuda_major:-13}"
        # 46.23b: with --no-sudo a DCGM problem is a warning on the admin list (only an admin can
        # fix it; SPBM still measures); a normal install stops on it as before
        _alems_dcgm_req="required"
        [ "${ALEMS_NO_SUDO:-0}" = "1" ] && _alems_dcgm_req="optional"
        _alems_dcgm_fail() {
            if [ "${ALEMS_NO_SUDO:-0}" = "1" ]; then
                echo "      (--no-sudo: warning only, added to the admin list)"
                echo "fix DCGM (see the install log line above), then: alems dev detect" >> "${ALEMS_ADMIN_TODO:-/dev/null}"
            else
                PREREQ_FAILED=1
            fi
        }
        check_tool "dcgmi"      "${_alems_dcgm_req}" "${PKG_INSTALL} datacenter-gpu-manager-4-cuda${_alems_cuda_major} && sudo systemctl enable --now nvidia-dcgm"
        if command -v dcgmi &>/dev/null; then
            _alems_dcgm_major=$(dcgmi --version 2>/dev/null | sed -n 's/.*version: *\([0-9][0-9]*\)\..*/\1/p' | head -n 1)
            if [ -n "${_alems_dcgm_major}" ] && [ "${_alems_dcgm_major}" -lt 4 ] && [ "${_alems_cuda_major}" -ge 13 ]; then
                echo "  ❌ DCGM ${_alems_dcgm_major}.x is too old for CUDA ${_alems_cuda_major} — REQUIRED. sudo apt remove -y datacenter-gpu-manager && ${PKG_INSTALL} datacenter-gpu-manager-4-cuda${_alems_cuda_major} && sudo systemctl restart nvidia-dcgm"
                _alems_dcgm_fail
            elif ! pgrep -x nv-hostengine >/dev/null 2>&1; then
                echo "  ❌ DCGM host engine not running — REQUIRED. sudo systemctl restart nvidia-dcgm; reason: sudo tail -n 20 /var/log/nv-hostengine.log (GPU requires reset: reboot)"
                _alems_dcgm_fail
            elif dcgmi discovery -l 2>/dev/null | grep -q "<<<NULL>>>"; then
                echo "  ❌ DCGM runs but cannot see the GPU — REQUIRED. reboot, then check: dcgmi discovery -l"
                _alems_dcgm_fail
            else
                echo "  ✅ DCGM ${_alems_dcgm_major:-?}.x sees the GPU (CUDA ${_alems_cuda_major})"
            fi
        fi
        # SPBM hwmon requires Secure Boot disabled to load unsigned kernel module
        SB_STATE=$(mokutil --sb-state 2>/dev/null || echo "unknown")
        if echo "$SB_STATE" | grep -q "enabled"; then
            echo "  ⚠️  Secure Boot enabled — SPBM hwmon (CPU/system energy) unavailable"
            echo "      Disable Secure Boot in BIOS to enable full energy measurement"
            echo "      GPU energy via DCGM will still work"
        else
            echo "  ✅ Secure Boot disabled — SPBM hwmon available"
        fi
        ;;
    intel_x86)
        check_tool "perf"       "required" "${PKG_INSTALL} ${PKG_PERF}"
        check_tool "turbostat"  "optional" "${PKG_INSTALL} $(pkg_name turbostat)"
        check_tool "rdmsr"      "optional" "${PKG_INSTALL} ${PKG_MSR} (enables MSR/C-state readings)"
        ;;
    amd_x86)
        check_tool "perf"       "required" "${PKG_INSTALL} ${PKG_PERF}"
        check_tool "rdmsr"      "optional" "${PKG_INSTALL} ${PKG_MSR}"
        ;;
    apple_silicon)
        check_tool "powermetrics" "required" "Included with macOS — check SIP settings"
        check_tool "brew"         "required" "Install from https://brew.sh"
        ;;
    linux_arm)
        check_tool "perf"       "required" "${PKG_INSTALL} ${PKG_PERF}"
        ;;
    linux_x86_unknown)
        check_tool "perf"       "required" "${PKG_INSTALL} ${PKG_PERF}"
        check_tool "rdmsr"      "optional" "${PKG_INSTALL} ${PKG_MSR}"
        ;;
esac

if [ "$PREREQ_FAILED" -eq 1 ]; then
    echo ""
    echo "  ❌ Required tools missing. Run the install hints above, then:"
    echo "     bash scripts/install.sh"
    echo ""
    echo "  Tip: install all at once:"
    echo "     ${PKG_INSTALL} ${PKG_BUILD} ${PKG_SQLITE} ${PKG_PERF} ${PKG_MSR}"
    exit 1
fi
echo "  Prerequisites OK"
echo ""

# ── Step 1: System build dependencies (must run before venv) ─────────
# python3-dev and build-essential are required to compile Python packages
# like psutil. Install system deps first, then create venv.
echo "[1/12] System build dependencies..."
if [ "${OS}" = "Linux" ]; then
    pkg_install_names python3-dev python3-venv build-essential || exit 1
fi

# ── Step 1b: Python venv ─────────────────────────────────────────────
echo "[1b/12] Python virtual environment..."
if [ ! -d "venv" ]; then
    "${ALEMS_PYTHON}" -m venv venv
    echo "  Created venv/ using ${ALEMS_PYTHON}"
else
    # Verify existing venv uses a supported Python
    VENV_PY_VERSION=$(venv/bin/python3 --version 2>&1 | awk '{print $2}')
    VENV_PY_MINOR=$(echo "${VENV_PY_VERSION}" | cut -d. -f1,2)
    case "${VENV_PY_MINOR}" in
        3.11|3.12|3.13)
            echo "  venv/ already exists (Python ${VENV_PY_VERSION}), reusing"
            ;;
        *)
            echo "  WARNING: existing venv uses Python ${VENV_PY_VERSION} (unsupported)"
            echo "  Rebuilding with ${ALEMS_PYTHON}..."
            rm -rf venv
            "${ALEMS_PYTHON}" -m venv venv
            echo "  Rebuilt venv/ using ${ALEMS_PYTHON}"
            ;;
    esac
fi
# shellcheck disable=SC1091
# Deactivate any active venv before activating ours.
# source alone does not fully switch if another venv is active.
if [ -n "${VIRTUAL_ENV:-}" ]; then
    echo "  Deactivating active venv: ${VIRTUAL_ENV}"
    deactivate 2>/dev/null || true
fi
source venv/bin/activate

# ── Step 2: Platform-specific deps + Python packages ─────────────────
echo "[2/12] Python dependencies..."
if [ -f "${PLATFORM_DIR}/provision.sh" ]; then
    bash "${PLATFORM_DIR}/provision.sh" deps
else
    echo "  No platform deps script, installing base requirements..."
    pip install --upgrade pip
    pip install -r requirements.txt
fi

# G143: later steps (data root, DB init, migrations) import core, which needs
# alems_sdk. Install SDK then runtime here, in that order (G10). Plugins are
# installed at the end of the script.
echo "[2b/12] alems-sdk and runtime (editable)..."
"${PROJECT_ROOT}/venv/bin/pip" install -e "${PROJECT_ROOT}/alems-sdk"
"${PROJECT_ROOT}/venv/bin/pip" install -e "${PROJECT_ROOT}"

# ── Step 3: Permissions ──────────────────────────────────────────────
echo "[3/12] Permissions..."
if [ -f "${PLATFORM_DIR}/provision.sh" ]; then
    bash "${PLATFORM_DIR}/provision.sh" permissions
else
    echo "  No platform permissions script, skipping"
fi

# kperf PMU helper (Darwin arm64) is handled inside fix_permissions.sh Mac branch.
# Removed from install.sh to avoid duplication.

# ── Step 4: Hardware detection pass 1 (baseline, pre-permissions) ────
echo "[4/12] Hardware detection (pass 1)..."
python3 scripts/detect_hardware.py
echo "  hw_config.json written (baseline)"

# ── Step 4b: Hardware detection pass 2 (post-permissions, merge) ─────
# Re-run after fix_permissions.sh so MSR devices, turbostat caps,
# and setcap rdmsr are in place. Merge preserves custom fields.
echo "[4b/12] Hardware detection (pass 2, post-permissions)..."
python3 scripts/detect_hardware.py
echo "  hw_config.json updated (post-permissions)"

# ── Step 4c: Hardware verification ───────────────────────────────────
# Confirms every path in hw_config.json is actually readable.
# Halts install if any required check fails.
echo "[4c/12] Hardware verification..."
python3 scripts/verify_hardware.py || {
    echo "  ❌ Hardware verification failed — fix issues above before continuing"
    exit 1
}

# ── Step 4d: Thermal sensor discovery and measurement ────────────────
# Describes every temperature sensor through the platform's readers and
# measures each one for about 60 s at idle (no sudo). Writes the
# thermal_sensors key of hw_config.json. A failure never stops the install.
echo "[4d/12] Thermal sensors (about 60 s, read-only)..."
if [ "$(uname -s)" = "Darwin" ] && [ ! -x core/readers/darwin/vendor/sensors ] && command -v clang >/dev/null; then
    clang -Wall -O2 -framework IOKit -framework Foundation \
        -o core/readers/darwin/vendor/sensors core/readers/darwin/vendor/sensors.m \
        && echo "  Mac die-temperature helper built" \
        || echo "  WARNING: Mac die-temperature helper not built (die temperatures unavailable)"
fi
"${PROJECT_ROOT}/venv/bin/python" scripts/detect_thermal.py \
    || echo "  WARNING: thermal sensor discovery failed; rerun: python scripts/detect_thermal.py"

# ── Step 5: Data directory setup ─────────────────────────────────────
# Ab Initio: .alems-env in project root is single source of truth.
# If it exists, use it. If not, ask two questions and create it.
# ~/.alemsrc is written for fleet agent and remote connections only.
echo "[5/12] Data directory setup..."
ALEMS_ENV_FILE="${PROJECT_ROOT}/.alems-env"
ALEMSRC="$HOME/.alemsrc"
HOSTNAME_LOWER="$(hostname | tr '[:upper:]' '[:lower:]')"
USER_LOWER="$(whoami)"
PROJECT_NAME="$(basename "${PROJECT_ROOT}")"

if [ -f "$ALEMS_ENV_FILE" ] && grep -q "ALEMS_ENV" "$ALEMS_ENV_FILE"; then
    # .alems-env exists — use it, no questions asked
    ALEMS_ENV=$(grep "^ALEMS_ENV=" "$ALEMS_ENV_FILE" | cut -d= -f2)
    DATA_ROOT=$(grep "^ALEMS_DATA_ROOT=" "$ALEMS_ENV_FILE" | cut -d= -f2)
    echo "  Using existing .alems-env"
    echo "    ALEMS_ENV=${ALEMS_ENV}"
    echo "    ALEMS_DATA_ROOT=${DATA_ROOT}"
else
    # Fresh install — detect git branch and suggest environment
    GIT_BRANCH=$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo "unknown")
    case "$GIT_BRANCH" in
        main)             SUGGESTED_ENV="dev" ;;  # prod requires explicit choice
        integration*)     SUGGESTED_ENV="integration" ;;
        preprod*)         SUGGESTED_ENV="preprod" ;;
        dev/*|feature/*)  SUGGESTED_ENV="dev" ;;
        *)                SUGGESTED_ENV="dev" ;;
    esac

    echo ""
    echo "  ┌─────────────────────────────────────────────────┐"
    echo "  │  A-LEMS First-Time Setup                        │"
    echo "  └─────────────────────────────────────────────────┘"
    echo ""
    echo "  Git branch: ${GIT_BRANCH}"
    echo ""
    echo "  Question 1: Environment for this checkout"
    echo "  prod        = paper-citable runs, primary research machine"
    echo "  dev         = feature development and testing"
    echo "  integration = team PR validation"
    echo "  preprod     = final validation before paper"
    read -rp "  Environment [${SUGGESTED_ENV}]: " ALEMS_ENV
    ALEMS_ENV="${ALEMS_ENV:-${SUGGESTED_ENV}}"

    echo ""
    echo "  Question 2: Where should A-LEMS store experiment data?"
    echo "  This directory lives OUTSIDE the repo (survives git operations)."
    if [ "${OS}" = "Darwin" ]; then
        DEFAULT_DATA_ROOT="${HOME}/alems-data"
    else
        DEFAULT_DATA_ROOT="/mnt/alems-data"
    fi
    echo "  Default: ${DEFAULT_DATA_ROOT}"
    read -rp "  Data root [${DEFAULT_DATA_ROOT}]: " DATA_ROOT
    DATA_ROOT="${DATA_ROOT:-${DEFAULT_DATA_ROOT}}"

    # Write .alems-env — project-level config, gitignored
    cat > "$ALEMS_ENV_FILE" << EOF
ALEMS_ENV=${ALEMS_ENV}
ALEMS_DATA_ROOT=${DATA_ROOT}
EOF
    echo ""
    echo "  .alems-env written (gitignored, project-level config)"
    echo "    Branch:          ${GIT_BRANCH}"
    echo "    ALEMS_ENV:       ${ALEMS_ENV}"
    echo "    ALEMS_DATA_ROOT: ${DATA_ROOT}"
fi

# Always export for this session
# A data root inside the engine folder is refused at run time (stores, logs).
# Stop here with the fix instead of installing into it; existing config is never
# edited by this script. Symlinks are followed, so a link into the engine is caught.
_alems_realpath() { python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$1"; }
_ALEMS_ENGINE_REAL="$(_alems_realpath "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)")"
_ALEMSRC_ROOT=""
if [ -f "$ALEMSRC" ]; then
    _ALEMSRC_ROOT="$(grep -E '^export ALEMS_DATA_ROOT=' "$ALEMSRC" | tail -1 | cut -d= -f2-)"
fi
for _alems_root_value in "${DATA_ROOT}" "${_ALEMSRC_ROOT}"; do
    [ -z "${_alems_root_value}" ] && continue
    _alems_root_real="$(_alems_realpath "${_alems_root_value}")"
    case "${_alems_root_real}/" in
        "${_ALEMS_ENGINE_REAL}/"*)
            echo ""
            echo "  ERROR: ALEMS_DATA_ROOT=${_alems_root_value} is inside the engine folder ${_ALEMS_ENGINE_REAL}."
            echo "  Fix: set ALEMS_DATA_ROOT to a folder outside it (for example ${HOME}/alems-data)"
            echo "       in .alems-env and ~/.alemsrc, move any existing store there with mv,"
            echo "       then rerun: bash scripts/install.sh"
            exit 1
            ;;
    esac
done

export ALEMS_DATA_ROOT="${DATA_ROOT}"
export ALEMS_ENV="${ALEMS_ENV}"

# Write ~/.alemsrc for fleet agent and remote connections
# Never overrides existing machine-level config
if [ ! -f "$ALEMSRC" ] || ! grep -q "ALEMS_DATA_ROOT" "$ALEMSRC"; then
    echo "# A-LEMS machine-level config (fleet agent, remote connections)" > "$ALEMSRC"
    echo "export ALEMS_DATA_ROOT=${DATA_ROOT}" >> "$ALEMSRC"
    echo "  ~/.alemsrc written for fleet/remote access"
fi

# Create all required directories — mkdir -p is safe on existing dirs
DB_DIR="${DATA_ROOT}/${HOSTNAME_LOWER}/envs/${USER_LOWER}/${ALEMS_ENV}/${PROJECT_NAME}"

# Create data directories — use sudo if permission denied
mkdir -p "${DB_DIR}" 2>/dev/null || sudo mkdir -p "${DB_DIR}"
mkdir -p "${DATA_ROOT}/${HOSTNAME_LOWER}/baselines" 2>/dev/null || sudo mkdir -p "${DATA_ROOT}/${HOSTNAME_LOWER}/baselines"
mkdir -p "${DATA_ROOT}/${HOSTNAME_LOWER}/db-archive" 2>/dev/null || sudo mkdir -p "${DATA_ROOT}/${HOSTNAME_LOWER}/db-archive"
# Give current user ownership so no sudo needed for DB writes
sudo chown -R "${USER_LOWER}:${USER_LOWER}" "${DATA_ROOT}/${HOSTNAME_LOWER}" 2>/dev/null || true
echo "  DB directory ready: ${DB_DIR}"

# Resolve actual DB path via path_loader
DB_PATH=$(python3 -c "from scripts.tools.path_loader import get_alems_db_path; print(get_alems_db_path())")
DB_DIR="$(dirname "$DB_PATH")"
mkdir -p "$DB_DIR"
echo "  DB path: ${DB_PATH}"

# ── Step 6: Database init ────────────────────────────────────────────
echo "[6/12] Database initialization..."

# Guard: DB exists from a different project clone — same resolved path, different repo
if [ -f "${DB_PATH}" ]; then
    HAS_RUNS=$(sqlite3 "${DB_PATH}" \
        "SELECT COUNT(*) FROM runs;" \
        2>/dev/null || echo "0")
    DB_PROJECT="$(basename "$(dirname "${DB_PATH}")")"
    if [ "${HAS_RUNS}" != "0" ] && [ "${DB_PROJECT}" != "${PROJECT_NAME}" ]; then
        echo ""
        echo "ERROR: A database already exists at:"
        echo "  ${DB_PATH}"
        echo ""
        echo "  It belongs to project '${DB_PROJECT}', not '${PROJECT_NAME}'."
        echo "  Two clones of A-LEMS are resolving to the same DB path."
        echo ""
        echo "  Options:"
        echo "  1. Set ALEMS_DB_NAME=<name> in ~/.alemsrc and rerun install"
        echo "  2. Set ALEMS_DATA_ROOT to a different path and rerun install"
        echo ""
        exit 1
    fi
fi

# Guard: if DB exists but lacks the runs table, it is a partial init
# from a previously failed install — no experiment data can exist yet.
# Safe to remove and let create_tables() build a clean schema.
if [ -f "${DB_PATH}" ]; then
    HAS_RUNS_TABLE=$(sqlite3 "${DB_PATH}" \
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='runs';" \
        2>/dev/null || echo "0")
    if [ "${HAS_RUNS_TABLE}" = "0" ]; then
        echo "  Partial init detected (no runs table) — resetting DB..."
        rm -f "${DB_PATH}"
        BASELINE_CACHE=$(python3 -c "from scripts.tools.path_loader import get_baseline_cache_path; print(get_baseline_cache_path())" 2>/dev/null || echo "")
        [ -n "${BASELINE_CACHE}" ] && rm -f "${BASELINE_CACHE}" && echo "  Baseline cache cleared"
    else
        echo "  Existing DB verified (runs table present)"
    fi
fi

# Clear pyc cache to ensure latest schema.py is used, not cached version
find . -name "*.pyc" -delete 2>/dev/null || true
find . -name "__pycache__" -type d -exec rm -rf {} + 2>/dev/null || true
python3 -c "
from core.database.sqlite_adapter import SQLiteAdapter
db = SQLiteAdapter({'path': '${DB_PATH}'})
db.create_tables()
print('  Tables created')
"

# ── Step 7: Universal seed data ──────────────────────────────────────
echo "[7/12] Universal seed data..."
# G145: seeds are applied once and recorded by the migrator in step 8.
echo "  Applied with migrations in step 8"

# ── Step 8: Schema migrations ────────────────────────────────────────
echo "[8/12] Schema migrations..."
# G145: apply and record migrations and seeds; plan only mode recorded nothing.
python3 scripts/tools/alems_migrate.py --store "${DB_PATH}" --run \
    || { echo "  ERROR: migrations failed"; exit 1; }
echo "  Migrations applied"

# ── Step 9: Platform-specific seed data ──────────────────────────────
echo "[9/12] Platform seed data..."
PLATFORM_SEED="migrations/platform/${PLATFORM}"
if [ -d "$PLATFORM_SEED" ]; then
    for f in "$PLATFORM_SEED"/*.sql; do
        [ -f "$f" ] || continue
        sqlite3 "$DB_PATH" < "$f"
        echo "  Applied $(basename "$f")"
    done
else
    echo "  No platform-specific seed data for ${PLATFORM}"
fi

# ── Step 10: Environment detection ───────────────────────────────────
echo "[10/12] Environment detection..."
python3 scripts/detect_environment.py
echo "  environment.json written"

echo "[10b/12] Loading hardware and environment configs to DB..."
python3 scripts/load_hardware_env.py
echo "  Hardware and environment loaded to DB"
python3 scripts/load_configs_to_db.py
echo "  All configs loaded to DB"

# ── Step 11: Methodology seeding ─────────────────────────────────────
echo "[11/12] Methodology seeding..."
python3 scripts/seed_methodology.py
echo "  Methodology registry populated"

echo "[11b/12] Quality config seeding..."
PYTHONPATH="${PROJECT_ROOT}" python3 scripts/seed_quality_config.py
echo "  task_quality_config seeded"

echo "[11c/12] GPU config detection..."
PYTHONPATH="${PROJECT_ROOT}" python3 scripts/detect_gpu.py
echo "  gpu_config populated"

echo "[11d/12] YAML config migration to DB..."
PYTHONPATH="${PROJECT_ROOT}" python3 scripts/migrate_yaml_to_db.py
echo "  query_registry, task_categories, eval_criteria populated"

# ── Step 12: Model/API setup ─────────────────────────────────────────
echo "[12/12] Model and API setup..."
if [ -f "${PLATFORM_DIR}/provision.sh" ]; then
    bash "${PLATFORM_DIR}/provision.sh" models
else
    echo "  No platform model setup, skipping"
fi

# ── Step 12b: Install alems CLI ───────────────────────────────────────
echo "[12b/12] Installing alems CLI to PATH..."
sudo ln -sf "${PROJECT_ROOT}/scripts/alems" /usr/local/bin/alems 2>/dev/null || \
    mkdir -p "${HOME}/.local/bin" && \
    ln -sf "${PROJECT_ROOT}/scripts/alems" "${HOME}/.local/bin/alems" 2>/dev/null || true
echo "  alems CLI ready. Use 'alems dev pull' instead of 'git pull'"
# 46.23: no shell function. ~/.local/bin/alems links to scripts/alems, which finds
# its engine from its own real path, so alems works from any folder and sandbox.
bash "${PROJECT_ROOT}/scripts/tools/shell_fix.sh" || echo "  WARNING: shell setup failed; run: alems dev shell-fix"

# ── Verification ─────────────────────────────────────────────────────
echo ""
echo "Running verification..."
if [ -f "${PLATFORM_DIR}/verify.sh" ]; then
    bash "${PLATFORM_DIR}/verify.sh" "$DB_PATH"
fi

# ── Step 12: Idle baseline measurement ───────────────────────────────
# Measure once during install so first experiment run never hits
# foreign key constraint from missing baseline_id in idle_baselines.
# Skipped on platforms where energy_measurement != direct.
# Host readiness (L18 to L23): report every host prerequisite a measurement
# needs, so a fresh install shows gaps before the first experiment.
# Reports only; fixes stay in fix_permissions.sh (privileged, run once).
echo "[12c/12] Host readiness check..."
_ok()   { echo "  OK    $1"; }
_warn() { echo "  WARN  $1"; }
if [ "$(uname -s)" = "Linux" ]; then
    _par=$(cat /proc/sys/kernel/perf_event_paranoid 2>/dev/null || echo "?")
    if [ "$_par" = "-1" ]; then _ok "perf_event_paranoid=-1"; else _warn "perf_event_paranoid=${_par}; run: sudo bash scripts/fix_permissions.sh"; fi
    if [ -f /etc/sysctl.d/99-a-lems.conf ]; then _ok "perf_event_paranoid persists across reboot"; else _warn "no /etc/sysctl.d/99-a-lems.conf; setting is lost on reboot"; fi
    if [ -e /sys/class/powercap/intel-rapl:0/energy_uj ]; then
        if [ -r /sys/class/powercap/intel-rapl:0/energy_uj ]; then _ok "RAPL energy readable"; else _warn "RAPL energy not readable; run fix_permissions.sh"; fi
    fi
    _ts="/usr/lib/linux-tools/$(uname -r)/turbostat"
    if [ -x "$_ts" ]; then
        if getcap "$_ts" 2>/dev/null | grep -q cap_sys_rawio; then _ok "turbostat capability set for kernel $(uname -r)"; else _warn "turbostat lacks cap_sys_rawio for kernel $(uname -r); run fix_permissions.sh"; fi
    fi
fi
if [ -f "${PROJECT_ROOT}/config/hw_config.json" ]; then _ok "engine hw_config.json present"; else _warn "config/hw_config.json missing; run: python3 scripts/detect_hardware.py"; fi
if [ -n "${HF_TOKEN:-}" ] || [ -f "$HOME/.cache/huggingface/token" ]; then _ok "Hugging Face token present"; else _warn "no Hugging Face token; gated benchmarks need: huggingface-cli login"; fi
echo "[12/12] Idle baseline measurement..."
python3 -c "
import sys, os
sys.path.insert(0, '.')
sys.path.insert(0, 'scripts/tools')
os.environ.setdefault('ALEMS_DATA_ROOT', '${DATA_ROOT}')
os.environ.setdefault('ALEMS_ENV', '${ALEMS_ENV}')
from core.utils.baseline_manager import BaselineManager
import json
hw = json.load(open('config/hw_config.json'))
energy_tier = hw.get('energy_measurement', 'unavailable')
if energy_tier != 'direct':
    print(f'  Baseline skipped — energy_measurement={energy_tier}')
else:
    platform_class = hw.get('platform_class', '')
    if platform_class in ('apple_silicon', 'intel_mac'):
        import subprocess
        r = subprocess.run(['sudo', '-n', 'powermetrics', '--samplers', 'cpu_power', '-n', '1', '-i', '100'],
            capture_output=True, timeout=5)
        if r.returncode != 0:
            print('  Baseline skipped — powermetrics sudo not configured (run fix_permissions.sh first)')
            sys.exit(0)
    mgr = BaselineManager()
    existing = mgr.get_latest()
    if existing:
        print(f'  Existing baseline found: {existing.baseline_id}')
    else:
        print('  Measuring idle baseline (30s)...')
        from core.energy_engine import EnergyEngine
        from core.config_loader import ConfigLoader
        cl = ConfigLoader()
        engine = EnergyEngine(cl.get_hardware_config())
        baseline = engine.measure_idle_baseline(duration_seconds=10, num_samples=1, pre_wait_seconds=5)
        if baseline:
            if hasattr(baseline, 'package_power_w') and baseline.package_power_w == 0.0:
                print('  Baseline rejected — 0.000W reading invalid, skipping save')
            else:
                mgr.save(baseline)
                print(f'  Baseline saved: {baseline.baseline_id}')
        else:
            print('  Baseline measurement returned None')
" 2>/dev/null || echo "  Baseline measurement skipped (non-fatal)"

# Install all plugin packages and SDK editable into the project venv.
# This registers entry points so the registry can discover readers,
# engines, scorers, and harness components on any machine.
echo "[+] Installing plugin packages editable..."
# G143: plugins live in the repo root, not in the platform folder.
cd "${PROJECT_ROOT}"
# G10: order alems-sdk, runtime, plugins; the runtime depends on the SDK.
# G143: absolute pip path; the working directory has changed by this step.
"${PROJECT_ROOT}/venv/bin/pip" install -e "${PROJECT_ROOT}/alems-sdk"
"${PROJECT_ROOT}/venv/bin/pip" install -e "${PROJECT_ROOT}"
for pkg_dir in alems-plugin-*/; do
    if [ -f "${pkg_dir}/pyproject.toml" ]; then
        echo "    pip install -e ${pkg_dir}"
        "${PROJECT_ROOT}/venv/bin/pip" install -e "${pkg_dir}"
    fi
done
echo "    Plugin packages installed."



echo ""
echo "A-LEMS installation complete."
echo "  Platform: ${PLATFORM}"
echo "  Database: ${DB_PATH}"
echo ""
echo "IMPORTANT: Never run 'git pull' directly."
echo "  Always use: alems dev pull"
echo "  This keeps the DB schema and plugin entry points in sync with the code."
echo ""
echo "Next steps:"
echo "  # Deactivate any active venv before activating ours.
# source alone does not fully switch if another venv is active.
if [ -n "${VIRTUAL_ENV:-}" ]; then
    echo "  Deactivating active venv: ${VIRTUAL_ENV}"
    deactivate 2>/dev/null || true
fi
source venv/bin/activate"
echo "  alems dev pull"
echo "  python -m core.execution.tests.test_llm_setup --provider all --verbose"
echo "  python -m core.execution.tests.test_harness --task-id gsm8k_basic --repetitions 1 --save-db"
