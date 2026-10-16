# HPRC Quickstart (Laya on Grace)

## Every new session
```bash
sudo openconnect connect.tamu.edu          # VPN (GN100 or laptop)
ssh deepakp@grace.hprc.tamu.edu
bash $SCRATCH/laya/run/status.sh           # what is running, what exists
bash $SCRATCH/laya/run/gpu.sh              # A100 shell, env loaded (gpu.sh rtx 60 for RTX)
```
Inside the GPU shell everything is ready: venv active, offline mode on, cwd run/.
`exit` releases the GPU.

On the login node without a GPU: `source $SCRATCH/laya/run/hprc_env.sh`.

## What survives and what does not
| Survives (scratch) | Lost when a session ends |
|---|---|
| venv, ckpt, data, run, out, logs | the shell, loaded modules, the interactive GPU |

Long work goes through sbatch (keeps running after logout); results land in out/ and logs/.

## Layout
```
$SCRATCH/laya/
  laya/   cloned repo (never put scripts here)
  venv/   python env
  ckpt/   checkpoints (typed = base)
  data/   exported JSONL
  run/    our scripts
  out/    model outputs, metrics
  logs/   sbatch logs
```

## Copy a file from GN100
```bash
scp ~/Downloads/alems-platform/chunk39/raf/R7/<file> deepakp@grace.hprc.tamu.edu:/scratch/user/deepakp/laya/run/
```

## Useful
squeue -u deepakp (jobs), scancel <id> (stop), myproject (SU balance), showquota (disk).
