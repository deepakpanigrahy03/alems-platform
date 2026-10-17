# alems-ear: energy aware recovery for agentic LLM workflows

When an agent step fails, you can restart the goal, resume from the failed step, or roll back to the start of the failed turn, with a warm or cold cache.
These choices cost different amounts of energy and succeed at different rates.
`alems-ear` picks the option with the lowest expected energy per achieved goal.

It is the controller measured in the A-LEMS RAF study, packaged so any agent loop can call it.
The decision code is a byte identical copy of the study's controller (see `src/alems_ear/_vendor/SOURCES.json`).
It needs no model, no GPU and no network: a decision is a table lookup and a little arithmetic.

## Install

```bash
pip install alems-ear
```

## Use

```python
from alems_ear import Controller, record_outcome

ctl = Controller.load("controller_params.json")
d = ctl.decide(error="HTTP 429 Too Many Requests", calls_done=7)
print(d["option"])    # one of FR_warm, FR_cold, SR_warm, SR_cold, RB_warm, RB_cold, SG_warm, SG_cold, ABANDON
```

Inputs are only what is known at the failure: the failure class (from the error text, or passed as `failure_class`) and the number of model plus tool calls done so far.
Optional: prompt and cached tokens of the last call, options already tried in this goal.

## Modes

| Mode | Rule | Use when |
|---|---|---|
| `thompson` (default) | one seeded draw per option from the Beta posterior of its success rate | you keep history and want the controller to keep learning |
| `mean` | posterior mean, deterministic | no history, or you need the same answer every time |

In `thompson` mode the returned `seed`, together with the `counts` you passed, reproduces the decision exactly.

## Learning from your own runs

```python
history = {}
# after each goal: the (class, option) pairs chosen, in order, and whether the goal passed
record_outcome(history, [("timeout", "SR_warm"), ("timeout", "FR_warm")], passed=True)
d = ctl.decide(error="timeout", calls_done=5, counts=history)
```

## Calibration

`controller_params.json` holds, per failure class and option, the prior success counts and the energy law fitted on measured runs.
The shipped parameters were measured on one model and one machine, named in the manifest.
For another model or machine, measure your own runs with A-LEMS and fit new parameters.

## Parity

`alems-ear-parity --params controller_params.json --decisions decisions.jsonl` replays logged controller decisions from their recorded counts and seeds and reports whether every option is reproduced.

## License

Apache 2.0.
