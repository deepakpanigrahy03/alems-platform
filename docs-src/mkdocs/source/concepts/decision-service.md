# Decision Service (Laya)

A local, calibrated decision service that experiments call through the Decider interface. It answers one typed question about a situation described in text, with a probability.

First decision: `ear_recovery_success`, the probability that a recovery option succeeds after a failure.

## How it fits

```
GN100
  vLLM (agent model)
  laya-serve (127.0.0.1:8000, one checkpoint per decision)
  A-LEMS run
    attempt 1 fails
    pre attempt hook -> configured decider
      laya_p: render template text -> POST /v1/systemone -> p
      J(option) = C(option) / p(option)   (C measured, p from Laya)
    attempt 2 runs with the cheapest option
```

The experiment selects the decider in its config (`decider: laya_p`). The default, `analytical_beta`, never calls Laya.

## Guarantees

| Rule | Behaviour |
|---|---|
| Timeout | over 2 s, server down or a bad answer: the analytical decision is used and the fallback is logged |
| No leakage | the decider sees the failure state only, never the checker output of the current goal |
| Contract | the text template version is recorded in the checkpoint; laya-serve refuses to start on a mismatch with the plugin |
| Local only | laya-serve binds 127.0.0.1 |
| Memory | one checkpoint resident, budget 3 GB |
| Overhead | latency and energy per decision are logged by the hook |

## Input contract (template v2)

```
decision: <name>
class: <cls> | point: <early|late> | option: <depth>,<cache> | attempt: <n>
error: <error text>
last_user: <last user turn>
last_agent: <last two agent messages>
```

Error text: the error in the agent context if present; else the harness error of the failed call of attempt 1, prefixed `harness: `; else `none`.
The fixed retry notice is removed. No energy numbers, token counts, task or goal ids.

## Components

| Component | Where |
|---|---|
| Export from the store (read only) | `scripts/raf/laya_export.py`, `laya_goals_from_ledgers.py` |
| Training and evaluation (HPRC) | `scripts/raf/laya_train.py`, `laya_cv.py`, `laya_eval.py`, `hprc/*.sbatch` |
| Client and decider | `alems-plugin-laya` (`LayaClient`, `LayaDecider`, `render`) |
| Serving on GN100 | `hprc/laya_serve_gn100.sh`, `scripts/raf/laya_g4_check.py` |

## Adding a decision

A new decision needs data and a checkpoint, not new plumbing:

1. A question entry (name and instructions) in the client and in training.
2. A template version for its text, recorded in the checkpoint.
3. An export of labelled examples, then training with `laya_cv.py --decision <name>`.
4. Register the checkpoint in `LAYA_EXTRA_MODELS` under the decision name.
