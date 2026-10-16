#!/bin/bash
#SBATCH --job-name=laya_train
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=4
#SBATCH --mem=32G
#SBATCH --partition=gpu
#SBATCH --gres=gpu:a100:1
#SBATCH --time=01:30:00
#SBATCH --output=/scratch/user/deepakp/laya/logs/%x_%j.out

# Usage (login node):
#   sbatch laya_train.sbatch <data.jsonl> <run_name> [extra laya_train.py args]
# Example (pilot, G2):
#   sbatch laya_train.sbatch $LAYA_DATA/laya_pilot_v1.jsonl pilot_v1 --with-base
# Progress: tail -f /scratch/user/deepakp/laya/logs/laya_train_<jobid>.out

set -euo pipefail
DATA="$1"; RUN="$2"; shift 2
source /scratch/user/deepakp/laya/run/hprc_env.sh
OUT="$LAYA_OUT/$RUN"
mkdir -p "$OUT"
nvidia-smi --query-gpu=name,memory.total --format=csv,noheader

python laya_train.py --data "$DATA" --ckpt "$LAYA_CKPT" --out "$OUT" "$@"
python laya_eval.py --pred "$OUT/predictions.jsonl" --out "$OUT" --run "$RUN"
echo "done: $OUT"
