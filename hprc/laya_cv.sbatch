#!/bin/bash
#SBATCH --job-name=laya_cv
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=4
#SBATCH --mem=32G
#SBATCH --partition=gpu
#SBATCH --gres=gpu:a100:1
#SBATCH --time=08:00:00
#SBATCH --output=/scratch/user/deepakp/laya/logs/%x_%j.out

# G3: cross validation on non test tasks, then one final fit and one test score.
# Usage (login node):
#   sbatch laya_cv.sbatch <data.jsonl> <test_tasks.txt> <run_name> [extra laya_cv.py args]
# Example:
#   sbatch laya_cv.sbatch $LAYA_DATA/laya_e1_v1.jsonl $LAYA_DATA/e3_heldout_tasks.txt e1_cv --with-base

set -euo pipefail
DATA="$1"; TEST="$2"; RUN="$3"; shift 3
source /scratch/user/deepakp/laya/run/hprc_env.sh
export PYTHONUNBUFFERED=1
OUT="$LAYA_OUT/$RUN"
mkdir -p "$OUT"
nvidia-smi --query-gpu=name,memory.total --format=csv,noheader

python laya_cv.py --data "$DATA" --test-tasks "$TEST" --ckpt "$LAYA_CKPT" --out "$OUT" "$@"
MODE=$(python -c "import json; print(json.load(open('$OUT/cv_summary.json'))['mode'])")
EVAL_FLAGS=""
if [ "$MODE" = "cv_only" ]; then EVAL_FLAGS="--oof"; fi
python laya_eval.py --pred "$OUT/predictions.jsonl" --out "$OUT" --run "$RUN" $EVAL_FLAGS
echo "done: $OUT"
