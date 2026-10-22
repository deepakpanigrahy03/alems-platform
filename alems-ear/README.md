# alems-ear: energy aware recovery for agentic LLM workflows

When an agent step fails, the agent has to decide where to restart.
`alems-ear` makes that decision with EAR, the decider of the RAF study.
It needs no model, no GPU and no network: a decision is a weighted sum, a table lookup and a little arithmetic, in the Python standard library only.
The decision code is copied from the study's code; `src/alems_ear/_vendor/SOURCES.json` gives each file's hash as run and as shipped.

## What EAR decides

At a failure EAR returns one recovery option, a depth and a cache:

| Depth | Meaning |
|---|---|
| `FR` | full restart of the goal |
| `SR` | step resume: retry the failed step |
| `RB` | roll back to the start of the failed turn |
| `SG` | state grounded resume |

Each depth comes with a `warm` or `cold` cache, for example `RB_warm`.

## Inputs

Only what is known at the failure:

* the failure class, from the error text or passed as `failure_class`: json_parse, rate_limit, silent_detected, timeout or tool_error (anything else is an unseen class);
* calls done: the number of model plus tool calls before the failure.

## How EAR decides

1. A logistic regression selector (`params/selector_lr_v2.json`) computes p = 1 / (1 + exp(-(intercept + coef · x))), where x is the one hot failure class (all zeros for an unseen class) and the unscaled calls done.
2. If p > 0.5, the token rule decides: the option with the fewest predicted uncached prompt tokens, tok_a + tok_b × calls done, from the parameters.
3. Otherwise the cost model decides in mean mode: the posterior mean success rate of each option, from the priors in the parameters, with the fitted energy law; the option with the lowest expected energy per achieved goal wins.

Stated plainly: in effect EAR is the token prediction for every class except silent_detected, where the cost model in mean mode decides; no significant offline gain on training tasks.
The selector's weight on calls done is small, so within the observed range of calls the choice between the two depends on the class only.

## Install

```bash
pip install alems-ear
```

## Use

```python
from alems_ear import Controller, record_outcome

ctl = Controller.load()          # the shipped parameters (v2) and selector
d = ctl.decide(error="HTTP 429 Too Many Requests", calls_done=7)
print(d["option"], d["decider_used"], round(d["p"], 4))    # RB_warm token_rule 0.5623
```

Each answer also carries the failure class, the predicted tokens (token rule) or the scores (cost model), and the selector's sha256.
When the token rule has no token fit for a class, `option` is `None`: keep your agent's own recovery policy (the study logged this as `keep`).

## Modes

| Mode | Rule | Use when |
|---|---|---|
| `ear` (default) | the selector chooses the token rule or the cost model in mean mode | the decision as defined above |
| `token_rule` | the option with the fewest predicted uncached prompt tokens | you want the token rule alone |
| `mean` | cost model, posterior mean, deterministic | no history, or you need the same answer every time |
| `thompson` | the study's online controller: one seeded draw per option from the Beta posterior of its success rate | you keep history and want the controller to keep learning |

In `thompson` mode the returned `seed`, together with the `counts` you passed, reproduces the decision exactly.

## Learning from your own runs

The `thompson` and `mean` modes use your history:

```python
history = {}
# after each goal: the (class, option) pairs chosen, in order, and whether the goal passed
record_outcome(history, [("timeout", "SR_warm"), ("timeout", "FR_warm")], passed=True)
d = ctl.decide(error="timeout", calls_done=5, counts=history, mode="thompson")
```

## Calibration

`controller_params_v2.json` (the default) holds, per failure class and option, the prior success counts, the token fit and the energy law fitted on measured runs.
`controller_params_r5-1.json` holds the parameters the E3 study ran with; it is shipped for the parity replays.
The shipped parameters were measured on one model and one machine, named in the manifest.
For another model or machine, measure your own runs with A-LEMS and fit new parameters.

## Parity

`alems-ear-parity` replays logged decisions and reports whether every option is reproduced:

* `--mode ear` and `--mode token_rule` replay the logged token rule decisions; when the parameters carry the params version and data tag the run logged, every predicted token count must also match;
* `--mode thompson` replays the online controller's decisions from their recorded counts and seeds.

## License

Apache 2.0.
