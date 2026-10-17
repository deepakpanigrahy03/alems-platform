#!/bin/bash
#SBATCH --job-name=laya_g4_rehearsal
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=4
#SBATCH --mem=32G
#SBATCH --partition=gpu
#SBATCH --gres=gpu:a100:1
#SBATCH --time=01:00:00
#SBATCH --output=/scratch/user/deepakp/laya/logs/%x_%j.out

# G4 rehearsal on Grace: start laya-serve with a trained checkpoint, wait as long
# as the shared filesystem needs, run the acceptance check, stop the server.
# Usage (login node):
#   sbatch laya_g4_rehearsal.sbatch <checkpoint dir> <examples.jsonl>

set -uo pipefail
CKPT="$1"; DATA="$2"
source /scratch/user/deepakp/laya/run/hprc_env.sh
export PYTHONUNBUFFERED=1

# How long torch alone takes to import on this node (cold shared storage is slow).
/usr/bin/time -f "torch import: %e s" python -c "import torch" 2>&1 | tail -1

export LAYA_HOST=127.0.0.1 LAYA_PORT=8765 LAYA_MAX_LOADED=1
TV=$(python -c "import json; print(json.load(open('$CKPT/laya_r7_meta.json'))['template_version'])")
NAME="ear_recovery_success_$TV"
export LAYA_MODELS="$NAME"
export LAYA_EXTRA_MODELS="{\"$NAME\": \"$CKPT\"}"
SERVE_LOG="$LAYA_OUT/g4_rehearsal_serve_${SLURM_JOB_ID}.log"
laya-serve > "$SERVE_LOG" 2>&1 &
PID=$!
T0=$(date +%s)
until curl -sf "http://127.0.0.1:8765/health" > /dev/null; do
  if ! kill -0 "$PID" 2>/dev/null; then echo "laya-serve exited:"; tail -30 "$SERVE_LOG"; exit 1; fi
  if [ $(( $(date +%s) - T0 )) -gt 2400 ]; then echo "not healthy after 40 min"; tail -30 "$SERVE_LOG"; kill "$PID"; exit 1; fi
  sleep 5
done
echo "laya-serve healthy after $(( $(date +%s) - T0 )) s"
curl -s "http://127.0.0.1:8765/health"; echo

python laya_g4_check.py --pid "$PID" --url http://127.0.0.1:8765 --jsonl "$DATA" --n 200 --template "$TV"
RC=$?
kill "$PID"
echo "--- serve log tail"; tail -15 "$SERVE_LOG"
exit $RC
