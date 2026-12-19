# Golden test cases: proposal for review

**Status:** approved by Li (Dec 18, 2026); implemented in `tests/test_golden.py`. No engine code has changed.
**Baseline (Dec 18, 2026):** 107 existing tests pass (the OpenAI review plugin tests were excluded). The smoke run (`run_e2e.py --sims 200 --seed 42`) gives α = 15.9% for East Africa and 17.0% for West Africa, with portfolio leverage of 5.03x.

## Why we need these
The current tests mostly check properties: values fall in a range, nothing crashes, the solver runs. None of them pin the engine's actual numbers. Golden cases fix the inputs and the seed, then lock the expected outputs, so that any change that moves α, IRR or CVaR fails loudly. For a methodology we are open-sourcing, they double as public evidence that the numbers are reproducible.

**Two kinds of check**
- **Exact:** deterministic inputs (zero volatility) checked against hand-calculated answers. These prove the logic.
- **Pinned:** Monte Carlo runs at a fixed seed, held within a small tolerance (for example, α within ±0.5 percentage points). These catch drift.

## Proposed cases (25)

### IRR utilities (3)
| # | Case | Check |
|---|---|---|
| I1 | Simple cashflows with a known IRR (−100, +110 → 10%) | Exact |
| I2 | Total loss (outflow, no inflows) → −1.0 sentinel | Exact |
| I3 | No outflow at t=0 → treated as undefined | Exact |

### Project layer (6)
| # | Case | Check |
|---|---|---|
| P1 | Zero-volatility project: cashflows and NPV match a hand calculation | Exact |
| P2 | Revenue/cost (GBM) mode, fixed seed: median, p10 and p90 IRR, plus loss probability | Pinned |
| P3 | Cashflow (lognormal) mode, fixed seed | Pinned |
| P4 | Multi-year construction capex | Exact |
| P5 | Structural delay probability: loss probability moves in the expected direction | Pinned |
| P6 | Extremely profitable project: IRR should be capped at 10.0, **not** reported as −100% | Exact (**fails today**, see finding 1) |

### Vehicle waterfall (7), hand-calculated
| # | Case | Check |
|---|---|---|
| V1 | No-loss scenario: every tranche is repaid in full | Exact |
| V2 | Loss smaller than first-loss: only the junior layers are hit | Exact |
| V3 | Loss exhausts first-loss and reaches mezzanine | Exact |
| V4 | Guarantee covers senior only after all subordination is used | Exact |
| V5 | Grant reserve absorbs loss first | Exact |
| V6 | discount_rate > 0 produces a loss ≥ the undiscounted loss | Exact |
| V7 | Cashflow waterfall pays coupons in priority order | Exact |

### Calibration (5)
| # | Case | Check |
|---|---|---|
| C1 | Sample vehicle at a fixed seed: α* and leverage | Pinned |
| C2 | Monotone case takes the Brent fast path | Exact (which path ran) |
| C3 | Non-monotone case falls back to grid search | Pinned |
| C4 | Infeasible constraints raise `ValueError` | Exact (**fails today**, see finding 2) |
| C5 | A higher hurdle IRR never lowers α* | Property |

### Portfolio (4)
| # | Case | Check |
|---|---|---|
| F1 | Sample portfolio (seed 42, 200 sims): per-vehicle α, allocations, leverage 5.03x | Pinned |
| F2 | Catalytic budget constraint is binding | Exact |
| F3 | CVaR limit set too tight → status `infeasible` | Exact |
| F4 | `min_deployment` prevents an all-zero allocation | Exact |

## Findings to review (nothing changed)

1. **Very profitable paths are reported as total losses.** If an IRR is above 1000%, it has no root in the solver's bracket, so the solver returns NaN, and `clean_irr` then turns NaN into −1.0. In the sample run, all 526 NaN paths were net-profitable, and every one of them was in the **first-loss tranche**. At low α the first-loss notional is tiny, so its returns are enormous, yet the tool reports its median IRR as −100%. **α itself is not affected**, because calibration uses senior IRR only. But any displayed first-loss returns are wrong. Fix: return the 10.0 cap when NPV is still positive at the top of the bracket. Guarded by P6 (currently `xfail`).
2. **An unreachable hurdle is reported as feasible.** When no α can meet the hurdle, the search runs to α ≈ 0.90. There the senior tranche shrinks to about $0 (for example, $382 of a $4m vehicle) or disappears altogether. `_h()` treats a vehicle with no senior tranche as "feasible", so `calibrate()` returns ≈0.90 instead of raising "infeasible". The sample run (α = 15.9%) is unaffected, but a user who enters a demanding hurdle gets a meaningless α instead of a warning. Fix: treat a missing or near-zero senior tranche as infeasible. Guarded by C4 (currently `xfail`).
3. **There is no LICENSE file.** One is needed before going public. Recommendation: Apache-2.0.
4. **The README says the tests take under 10 seconds.** They take about 60 seconds. Minor; fix it with the release docs.
5. **Example data looks synthetic.** Li to confirm that nothing in `examples/` comes from a real partner.

## Next steps once approved
1. Write the 25 cases in `tests/test_golden.py` (tests only, no engine changes).
2. Investigate finding 1 in a separate, small pull request with a before/after α comparison.
3. Release prep: LICENSE, README, and a worked example on open data.
