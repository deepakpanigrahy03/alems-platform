#!/bin/bash
#SBATCH --job-name=laya_r3
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=4
#SBATCH --mem=32G
#SBATCH --partition=gpu
#SBATCH --gres=gpu:a100:1
#SBATCH --time=06:00:00
#SBATCH --output=/scratch/user/deepakp/laya/logs/%x_%j.out

# Round 3 (offline research): 5 folds, one setting, stacked with Beta.
# Usage (login node):
#   sbatch laya_r3.sbatch <r3 data.jsonl> <run_name> [extra laya_cv_r3.py args]
# Real run:      sbatch laya_r3.sbatch $LAYA_DATA/laya_r3.jsonl r3_real
# Shuffled run:  sbatch laya_r3.sbatch $LAYA_DATA/laya_r3.jsonl r3_shuffled --shuffle-trajectory

set -euo pipefail
DATA="$1"; RUN="$2"; shift 2
source /scratch/user/deepakp/laya/run/hprc_env.sh
export PYTHONUNBUFFERED=1
OUT="$LAYA_OUT/$RUN"
mkdir -p "$OUT"
nvidia-smi --query-gpu=name,memory.total --format=csv,noheader

python laya_cv_r3.py --data "$DATA" --ckpt "$LAYA_CKPT" --out "$OUT" \
    --r2-summary "$LAYA_OUT/r2_v3/cv_summary.json" "$@"
echo "done: $OUT"
