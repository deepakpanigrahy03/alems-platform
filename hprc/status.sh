#!/bin/bash
# status.sh: where things stand, after any new login.
# Usage (login node):  bash $SCRATCH/laya/run/status.sh

R="$SCRATCH/laya"
echo "== jobs";      squeue -u "$USER" -o "%.10i %.9P %.20j %.8T %.10M %.10l %R" 2>/dev/null
echo "== recent";    sacct -u "$USER" -S now-2days -X -o JobID,JobName%20,State,Elapsed,ExitCode 2>/dev/null | tail -8
echo "== quota";     showquota 2>/dev/null | grep -E "home|scratch"
echo "== files"
for p in venv ckpt/typed data run out logs; do
  case "$p" in venv|ckpt/typed) SZ="" ;; *) SZ="$(du -sh "$R/$p" 2>/dev/null | cut -f1)" ;; esac
  [ -e "$R/$p" ] && printf "  ok   %-12s %s\n" "$p" "$SZ" \
                 || printf "  MISS %s\n" "$p"
done
echo "== data";      ls -1 "$R/data" 2>/dev/null | sed 's/^/  /'
echo "== outputs";   ls -1t "$R/out" 2>/dev/null | head -5 | sed 's/^/  /'
echo "== last log";  L=$(ls -1t "$R/logs" 2>/dev/null | head -1); [ -n "$L" ] && tail -5 "$R/logs/$L"
