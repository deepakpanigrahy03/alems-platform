# hprc_env.sh: load the Laya working environment on any Grace node.
# Usage (login or compute node):  source $SCRATCH/laya/run/hprc_env.sh
# Must be sourced, not executed, so the venv stays active in your shell.
# Safe to source many times.

LAYA_ROOT="${LAYA_ROOT:-$SCRATCH/laya}"
export LAYA_ROOT
export LAYA_CKPT="$LAYA_ROOT/ckpt/typed"
export LAYA_DATA="$LAYA_ROOT/data"
export LAYA_RUN="$LAYA_ROOT/run"
export LAYA_OUT="$LAYA_ROOT/out"
mkdir -p "$LAYA_DATA" "$LAYA_RUN" "$LAYA_OUT" "$LAYA_ROOT/logs"

module purge >/dev/null 2>&1
module load GCCcore/13.2.0 Python/3.11.5
source "$LAYA_ROOT/venv/bin/activate"

# Compute nodes have no internet: never let Hugging Face try the network.
# On the login node (internet) run `unset HF_HUB_OFFLINE TRANSFORMERS_OFFLINE`
# before downloading.
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
export HF_HOME="$LAYA_ROOT/.hf"

# Scripts live in run/, never next to the cloned repo folder `laya`,
# otherwise `import laya` picks up the repo folder instead of the package.
cd "$LAYA_RUN"

echo "laya env: $(hostname) | $(python --version 2>&1) | cwd $PWD"
if command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1; then
  nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader
else
  echo "no GPU here (login node): use gpu.sh for an interactive GPU shell"
fi
