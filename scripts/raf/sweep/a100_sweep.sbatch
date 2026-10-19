#!/bin/bash
#SBATCH --job-name=a100_sweep
#SBATCH --partition=gpu
#SBATCH --gres=gpu:a100:1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=64G
#SBATCH --time=01:30:00
#SBATCH --output=/scratch/user/deepakp/sweep/logs/sweep_%j.log

# A100 per call energy sweep (R7). Step 1 checks the GPU and stops early if
# torch cannot use it; step 2 runs the sweep at 32k, then 24k, then 16k
# maximum context until one fits in GPU memory.

S=/scratch/user/deepakp/sweep
source /scratch/user/deepakp/laya/run/hprc_env.sh
export HF_HOME=$S/hf HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
export XDG_CACHE_HOME=$S/cache TMPDIR=$S/tmp
export TRITON_CACHE_DIR=$S/cache/triton TORCHINDUCTOR_CACHE_DIR=$S/cache/inductor
export VLLM_CACHE_ROOT=$S/cache/vllm CUDA_CACHE_PATH=$S/cache/nv
export FLASHINFER_WORKSPACE_BASE=$S/cache/flashinfer
export VLLM_USE_FLASHINFER_SAMPLER=0
PY=$S/venv/bin/python
MODEL=$S/hf/Qwen3-30B-A3B-Instruct-2507-FP8

echo "== step 1: GPU check on $(hostname)"
nvidia-smi --query-gpu=name,memory.total,driver_version,power.limit --format=csv
$PY -c "import torch; print('torch', torch.__version__, 'cuda', torch.version.cuda, 'available', torch.cuda.is_available())"
$PY -c "import torch, sys; sys.exit(0 if torch.cuda.is_available() else 1)" || { echo "STOP: torch cannot use this GPU (driver too old for this CUDA build)"; exit 2; }

echo "== step 2: sweep"
for MAX in 32768 24576 16384; do
  OUT=$S/out/sweep_${SLURM_JOB_ID}_max${MAX}
  echo "-- trying max context $MAX"
  if $PY $S/run/a100_sweep.py --model $MODEL --out $OUT --max-ctx $MAX; then
    echo "DONE: max context $MAX, results in $OUT"
    exit 0
  fi
  echo "-- max context $MAX failed, trying smaller"
done
echo "STOP: no context size fitted"
exit 3
