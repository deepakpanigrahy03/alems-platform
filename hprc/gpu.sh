#!/bin/bash
# gpu.sh: interactive GPU shell on Grace, environment ready.
# Usage (login node):  bash $SCRATCH/laya/run/gpu.sh [a100|rtx] [minutes]
# Defaults: a100, 60 minutes. Type `exit` when done to stop SU billing.

TYPE="${1:-a100}"
MIN="${2:-60}"
case "$TYPE" in a100|rtx) ;; *) echo "type must be a100 or rtx"; exit 1 ;; esac

echo "requesting 1 x $TYPE for $MIN min (Ctrl+C to cancel while queued)"
exec srun --nodes=1 --ntasks=1 --cpus-per-task=4 --mem=32G \
  --partition=gpu --gres=gpu:"$TYPE":1 --time="$MIN" \
  --pty bash --rcfile <(echo "source ~/.bashrc 2>/dev/null; source $SCRATCH/laya/run/hprc_env.sh")
