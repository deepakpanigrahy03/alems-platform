"""
Energy above idle and temperature-accelerated exposure (TAE) from recorded sessions.

Integration rules (each series at its own rate, no resampling):
  temperature   hold each valid reading until the next one (trapezoid as a sensitivity check)
  power         trapezoid of P - P_idle over valid samples
  counter       difference corrected for wraparound; a reset (value goes down without a wrap)
                splits the window there; E_above = dE - P_idle x covered time
  edges         cut at exact times; an interval with valid samples on both sides is split by time;
                time with no valid sample on one side is a gap, never an invented value
  gaps          intervals longer than the series' maximum interval are never bridged

Terms (T in kelvin, T_ref = 323.15 K, k = 8.617333262e-5 eV/K):
  AF(T) = exp[(Ea/k)(1/T_ref - 1/T)],  beta = Ea / (k T_idle^2)
  TAE_exact  = integral [AF(T) - AF(T_idle)] dt
  TAE_energy = AF(T_idle) beta sum_j R_j E_j          (not computed in the association-only case)
  TAE_2nd    = AF(T_idle)/2 (beta^2 - 2 beta / T_idle) integral dT^2 dt
  TAE_rest   = TAE_exact - TAE_energy - TAE_2nd
Units: equivalent seconds at 50 C.
"""
import numpy as np

K_EV = 8.617333262e-5
T_REF_K = 323.15
METHOD_EXPOSURE = "thermal_exposure_terms_v1"
METHOD_ENERGY = "energy_above_idle_v1"
METHOD_BOOTSTRAP = "paired_block_bootstrap_v1"
METHOD_RAINFLOW = "rainflow_descriptive_v1"


def af(t_c, ea_ev):
    t_k = np.asarray(t_c, dtype=float) + 273.15
    return np.exp((ea_ev / K_EV) * (1.0 / T_REF_K - 1.0 / t_k))


def beta(t_idle_c, ea_ev):
    return ea_ev / (K_EV * (t_idle_c + 273.15) ** 2)


def _intervals(t_ns, valid, start_ns, end_ns, max_interval_s):
    """Clipped intervals between consecutive valid samples: (i, a_ns, b_ns, is_gap)."""
    t = np.asarray(t_ns, dtype=np.int64)
    idx = np.nonzero(np.asarray(valid, dtype=bool))[0]
    out = []
    covered_start = covered_end = None
    for j in range(len(idx) - 1):
        i, k = idx[j], idx[j + 1]
        a, b = max(t[i], start_ns), min(t[k], end_ns)
        if b <= a:
            continue
        gap = (t[k] - t[i]) / 1e9 > max_interval_s
        out.append((i, k, int(a), int(b), gap))
        if not gap:
            covered_start = a if covered_start is None else covered_start
            covered_end = b
    return out


def integrate_hold(t_ns, y, valid, start_ns, end_ns, max_interval_s):
    """Hold-last-value integral of y over [start, end]: (integral in y*s, covered s, gap s)."""
    total = covered = 0.0
    for i, k, a, b, gap in _intervals(t_ns, valid, start_ns, end_ns, max_interval_s):
        if not gap:
            total += y[i] * (b - a) / 1e9
            covered += (b - a) / 1e9
    return total, covered, (end_ns - start_ns) / 1e9 - covered


def integrate_trapz(t_ns, y, valid, start_ns, end_ns, max_interval_s):
    """Trapezoid integral with exact edge cuts (linear between the two samples of a cut interval)."""
    total = covered = 0.0
    for i, k, a, b, gap in _intervals(t_ns, valid, start_ns, end_ns, max_interval_s):
        if gap:
            continue
        ti, tk = t_ns[i], t_ns[k]
        ya = y[i] + (y[k] - y[i]) * (a - ti) / (tk - ti)
        yb = y[i] + (y[k] - y[i]) * (b - ti) / (tk - ti)
        total += (ya + yb) / 2 * (b - a) / 1e9
        covered += (b - a) / 1e9
    return total, covered, (end_ns - start_ns) / 1e9 - covered


def energy_above_idle_power(t_ns, p_w, valid, p_idle_w, start_ns, end_ns, max_interval_s):
    """Power channel: trapezoid of (P - P_idle); returns (J, covered s, gap s)."""
    return integrate_trapz(t_ns, np.asarray(p_w, dtype=float) - p_idle_w, valid, start_ns, end_ns, max_interval_s)


def energy_above_idle_counter(t_ns, e_uj, valid, p_idle_w, start_ns, end_ns, max_interval_s, wrap_uj=None):
    """Counter channel: sum of per-interval differences (wrap corrected; resets split); minus P_idle x covered time.

    Intervals crossing an edge contribute the share of their difference that falls inside (split by time).
    Returns (J above idle, covered s, gap s, resets).
    """
    total_uj = covered = 0.0
    resets = 0
    for i, k, a, b, gap in _intervals(t_ns, valid, start_ns, end_ns, max_interval_s):
        if gap:
            continue
        d = e_uj[k] - e_uj[i]
        if d < 0:
            if wrap_uj is not None and e_uj[i] > 0.5 * wrap_uj and e_uj[k] < 0.5 * wrap_uj:
                d += wrap_uj
            else:
                resets += 1
                continue                              # reset: the window splits here, interval not covered
        frac = (b - a) / (t_ns[k] - t_ns[i])
        total_uj += d * frac
        covered += (b - a) / 1e9
    return total_uj / 1e6 - p_idle_w * covered, covered, (end_ns - start_ns) / 1e9 - covered, resets


def tae_terms(t_ns, temp_c, valid, t_idle_c, start_ns, end_ns, max_interval_s, ea_ev, r_e_sum=None):
    """All TAE terms over a window. r_e_sum = sum_j R_j E_j (C s); None means association only."""
    temp_c = np.asarray(temp_c, dtype=float)
    a_idle = float(af(t_idle_c, ea_ev))
    d_af = af(np.where(np.isfinite(temp_c), temp_c, t_idle_c), ea_ev) - a_idle
    exact, covered, gap = integrate_hold(t_ns, d_af, valid, start_ns, end_ns, max_interval_s)
    exact_tr, _, _ = integrate_trapz(t_ns, d_af, valid, start_ns, end_ns, max_interval_s)
    rise = temp_c - t_idle_c
    int_rise, _, _ = integrate_hold(t_ns, rise, valid, start_ns, end_ns, max_interval_s)
    int_rise2, _, _ = integrate_hold(t_ns, rise ** 2, valid, start_ns, end_ns, max_interval_s)
    b = beta(t_idle_c, ea_ev)
    t_idle_k = t_idle_c + 273.15
    second = a_idle / 2 * (b ** 2 - 2 * b / t_idle_k) * int_rise2
    energy = a_idle * b * r_e_sum if r_e_sum is not None else None
    rest = exact - energy - second if energy is not None else None
    window = (end_ns - start_ns) / 1e9
    return dict(tae_exact_s=exact, tae_exact_trapz_s=exact_tr, tae_energy_s=energy, tae_2nd_s=second,
                tae_rest_s=rest, integral_rise_c_s=int_rise, coverage=covered / window if window > 0 else 0.0,
                gap_s=gap, af_idle=a_idle, beta=b)


def per_successful_goal(total, successful):
    """Session total / successful goals; zero successful goals gives None (unavailable), never 0 or inf."""
    if total is None or not successful:
        return None
    return total / successful


def goal_group(linear_success, agentic_success):
    """A: both succeed; B: only the agent; C: neither; None when a result is missing."""
    if linear_success is None or agentic_success is None:
        return None
    if linear_success and agentic_success:
        return "A"
    if agentic_success and not linear_success:
        return "B"
    if not linear_success and not agentic_success:
        return "C"
    return None                                        # only linear succeeds: not a defined group


def paired_block_bootstrap(blocks, statistic, b=2000, seed=42):
    """Two-level bootstrap.

    blocks: {block_id: [(goal_id, linear_value, agentic_value), ...]}, one block = one linear and one agentic
    session under the same condition, goal set and day block. Blocks are resampled with replacement; inside each
    drawn block, goal pairs are resampled with replacement and always drawn together. A linear value is never
    paired with an agentic value from another block or another goal.
    statistic(list_of_pairs) -> float. Returns dict(point, lower95, upper95, eligible_blocks, eligible_goals, excluded).
    """
    rng = np.random.default_rng(seed)
    clean, excluded = {}, []
    for bid, pairs in blocks.items():
        ok = []
        for g, lv, av in pairs:
            if lv is None or av is None or not np.isfinite(lv) or not np.isfinite(av):
                excluded.append("%s/%s: missing value" % (bid, g))
            else:
                ok.append((g, lv, av))
        if ok:
            clean[bid] = ok
        else:
            excluded.append("%s: no complete pair" % bid)
    ids = sorted(clean)
    if not ids:
        return dict(point=None, lower95=None, upper95=None, eligible_blocks=0, eligible_goals=0, excluded=excluded)
    pooled = [p for bid in ids for p in clean[bid]]
    point = statistic(pooled)
    vals = []
    for _ in range(b):
        drawn = []
        for bi in rng.integers(0, len(ids), len(ids)):
            pairs = clean[ids[bi]]
            for gi in rng.integers(0, len(pairs), len(pairs)):
                drawn.append(pairs[gi])
        v = statistic(drawn)
        if v is not None and np.isfinite(v):
            vals.append(v)
    lo, hi = (np.percentile(vals, [2.5, 97.5]) if vals else (np.nan, np.nan))
    return dict(point=point, lower95=float(lo), upper95=float(hi), eligible_blocks=len(ids),
                eligible_goals=len(pooled), excluded=excluded)


def ratio_of_means(pairs):
    lin = np.mean([p[1] for p in pairs])
    agt = np.mean([p[2] for p in pairs])
    return float(agt / lin) if lin else np.nan


def noise_filter(y, threshold):
    """Hysteresis filter: keep a new turning value only when it moves by at least `threshold`."""
    out = []
    for v in y:
        if not np.isfinite(v):
            continue
        if not out or abs(v - out[-1]) >= threshold:
            out.append(float(v))
    return out


def turning_points(y):
    if len(y) < 3:
        return list(y)
    tp = [y[0]]
    for i in range(1, len(y) - 1):
        if (y[i] - tp[-1]) * (y[i + 1] - y[i]) < 0:
            tp.append(y[i])
    tp.append(y[-1])
    return tp


def rainflow(y):
    """ASTM E1049 three-point rainflow: list of (range, count) with count 1 or 0.5."""
    stack, out = [], []
    for v in turning_points(list(y)):
        stack.append(v)
        while len(stack) >= 3:
            x = abs(stack[-1] - stack[-2])
            yv = abs(stack[-2] - stack[-3])
            if x < yv:
                break
            if len(stack) == 3:
                out.append((yv, 0.5))
                stack.pop(0)
            else:
                out.append((yv, 1.0))
                last = stack.pop()
                stack.pop()
                stack.pop()
                stack.append(last)
    for i in range(len(stack) - 1):
        out.append((abs(stack[i + 1] - stack[i]), 0.5))
    return out


def rainflow_groups(temp_c, resolution_c, thresholds=(2.0, 5.0, 10.0)):
    """Cycle counts at or above each peak-to-valley threshold, after a noise filter of 2 x resolution."""
    cycles = rainflow(turning_points(noise_filter(temp_c, 2 * resolution_c)))
    return {th: float(sum(c for r, c in cycles if r >= th)) for th in thresholds}
