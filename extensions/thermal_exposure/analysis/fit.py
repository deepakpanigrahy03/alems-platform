"""
Step-response fits with numpy only (no SciPy needed on the analysis machine).

Models (t in s from the step start, dP in W above the baseline, rise in C above the baseline):
  one term   rise = R dP (1 - exp(-t/tau))
  two terms  rise = dP [R1 (1 - exp(-t/tau1)) + R2 (1 - exp(-t/tau2))],  R = R1 + R2
  power trace: the same responses driven by the measured power, piecewise constant on the
             temperature grid (exact discretisation of the linear model)
  cooling    T = T_end + A exp(-t/tau)  (tau only; the tail may not reach the baseline)

Positive parameters are fitted on a log scale (Levenberg-Marquardt), so the 95 %
interval exp(log p +- 1.96 se) is never negative. se comes from the fit's covariance
s^2 (J^T J)^-1 with s^2 = residual sum of squares / (n - k).
"""
import numpy as np


class FitResult:
    def __init__(self, params, lo, hi, rmse, residuals, n, converged):
        self.params, self.lo, self.hi = params, lo, hi
        self.rmse, self.residuals, self.n, self.converged = rmse, residuals, n, converged

    def __repr__(self):
        return "FitResult(%s, rmse=%.4g)" % (np.round(self.params, 5), self.rmse)


def levenberg_marquardt(residual_fn, q0, max_iter=200, tol=1e-10, log_mask=None):
    """Minimise sum(residual_fn(q)^2); returns (q, covariance of q, residuals, converged)."""
    mask = np.ones(len(q0), dtype=bool) if log_mask is None else np.asarray(log_mask, dtype=bool)
    clip = lambda q: np.where(mask, np.clip(q, -40.0, 40.0), q)      # log-scale parameters cannot overflow
    raw = residual_fn
    residual_fn = lambda q: raw(clip(q))
    q = np.asarray(q0, dtype=float)
    lam = 1e-3
    r = residual_fn(q)
    cost = float(r @ r)
    converged = False
    for _ in range(max_iter):
        J = np.empty((len(r), len(q)))
        for j in range(len(q)):
            h = 1e-6 * max(1.0, abs(q[j]))
            dq = q.copy()
            dq[j] += h
            J[:, j] = (residual_fn(dq) - r) / h
        A = J.T @ J
        g = J.T @ r
        improved = False
        for _ in range(30):
            try:
                step = -np.linalg.solve(A + lam * np.diag(np.diag(A) + 1e-12), g)
            except np.linalg.LinAlgError:
                lam *= 10
                continue
            qn = q + step
            rn = residual_fn(qn)
            cn = float(rn @ rn)
            if np.isfinite(cn) and cn < cost:
                rel = (cost - cn) / max(cost, 1e-300)
                q, r, cost = qn, rn, cn
                lam = max(lam / 10, 1e-12)
                improved = True
                if rel < tol or np.max(np.abs(step)) < tol:
                    converged = True
                break
            lam *= 10
        if not improved or converged:
            converged = converged or not improved
            break
    n, k = len(r), len(q)
    J = np.empty((n, k))
    for j in range(k):
        h = 1e-6 * max(1.0, abs(q[j]))
        dq = q.copy()
        dq[j] += h
        J[:, j] = (residual_fn(dq) - r) / h
    s2 = cost / max(n - k, 1)
    try:
        cov = np.linalg.pinv(J.T @ J) * s2
    except np.linalg.LinAlgError:
        cov = np.full((k, k), np.nan)
    return clip(q), cov, r, converged


def _finish(q, cov, r, positive, converged):
    se = np.minimum(np.sqrt(np.maximum(np.diag(cov), 0)), 20.0)
    p = np.where(positive, np.exp(q), q)
    lo = np.where(positive, np.exp(q - 1.96 * se), q - 1.96 * se)
    hi = np.where(positive, np.exp(q + 1.96 * se), q + 1.96 * se)
    return FitResult(p, lo, hi, float(np.sqrt(np.mean(r ** 2))) if len(r) else np.nan, r, len(r), converged)


def one_term(t, dp, r, tau):
    return r * dp * (1 - np.exp(-t / tau))


def two_term(t, dp, r1, tau1, r2, tau2):
    return dp * (r1 * (1 - np.exp(-t / tau1)) + r2 * (1 - np.exp(-t / tau2)))


def TWO_TERM_STARTS(r0):
    """Starting points for two-term fits: a fast die term and a slow package/heatsink term.

    A single start converged to a vanishing fast term on GB10 data (residual lag-1 ACF 1.0); several
    starts spanning fast 10-60 s and slow 300-1200 s let the slow term be found."""
    return [np.log([r0 * a, t1, r0 * (1 - a), t2]) for t1 in (10.0, 30.0, 60.0) for t2 in (300.0, 600.0, 1200.0)
            for a in (0.3, 0.6)]


def _multistart(fn, starts):
    """Levenberg-Marquardt from every start; keep the lowest residual sum of squares."""
    best = None
    for q0 in starts:
        q, cov, r, ok = levenberg_marquardt(fn, q0)
        cost = float(r @ r)
        if np.isfinite(cost) and (best is None or cost < best[0]):
            best = (cost, q, cov, r, ok)
    return best[1:]


def fit_steps(holds, terms=1, tau_guess=300.0):
    """Joint fit of constant steps: holds = [(t_s, rise_c, dp_w), ...] sharing R and tau."""
    t = np.concatenate([h[0] for h in holds])
    y = np.concatenate([h[1] for h in holds])
    dp = np.concatenate([np.full(len(h[0]), h[2]) for h in holds])
    r0 = max(np.percentile(y, 95) / max(np.median(dp), 1e-9), 1e-4)
    if terms == 1:
        fn = lambda q: one_term(t, dp, np.exp(q[0]), np.exp(q[1])) - y
        q, cov, r, ok = _multistart(fn, [np.log([r0, tg]) for tg in (tau_guess, 60.0, 600.0)])
    else:
        fn = lambda q: two_term(t, dp, *np.exp(q)) - y
        q, cov, r, ok = _multistart(fn, TWO_TERM_STARTS(r0))
    res = _finish(q, cov, r, np.ones(len(q), dtype=bool), ok)
    if terms == 2 and res.params[1] > res.params[3]:      # order: tau1 fast, tau2 slow
        res.params = res.params[[2, 3, 0, 1]]
        res.lo, res.hi = res.lo[[2, 3, 0, 1]], res.hi[[2, 3, 0, 1]]
    return res


def predict_step(t, dp, params, terms):
    return one_term(t, dp, *params[:2]) if terms == 1 else two_term(t, dp, *params)


def first_order_trace(t, dp_grid, r, tau, x0=0.0):
    """Response of R/tau to power dp_grid[k] held over [t[k], t[k+1]); exact for piecewise-constant input."""
    x = np.empty(len(t))
    x[0] = x0
    for k in range(len(t) - 1):
        a = np.exp(-(t[k + 1] - t[k]) / tau)
        x[k + 1] = x[k] * a + r * dp_grid[k] * (1 - a)
    return x


def predict_trace(t, dp_grid, params, terms):
    if terms == 1:
        return first_order_trace(t, dp_grid, params[0], params[1])
    return first_order_trace(t, dp_grid, params[0], params[1]) + first_order_trace(t, dp_grid, params[2], params[3])


def fit_traces(holds, terms=1, tau_guess=300.0):
    """Joint fit driven by measured power: holds = [(t_s, rise_c, dp_grid_w), ...]."""
    y = np.concatenate([h[1] for h in holds])
    r0 = max(np.percentile(y, 95) / max(np.median(np.concatenate([h[2] for h in holds])), 1e-9), 1e-4)
    starts = [np.log([r0, tg]) for tg in (tau_guess, 60.0, 600.0)] if terms == 1 else TWO_TERM_STARTS(r0)
    fn = lambda q: np.concatenate([predict_trace(h[0], h[2], np.exp(q), terms) for h in holds]) - y
    q, cov, r, ok = _multistart(fn, starts)
    res = _finish(q, cov, r, np.ones(len(q), dtype=bool), ok)
    if terms == 2 and res.params[1] > res.params[3]:
        res.params = res.params[[2, 3, 0, 1]]
        res.lo, res.hi = res.lo[[2, 3, 0, 1]], res.hi[[2, 3, 0, 1]]
    return res


def fit_cooling(t, temp, tau_guess=300.0):
    """T = T_end + A exp(-t/tau); returns params (A, tau, T_end)."""
    a0 = max(temp[0] - temp[-1], 0.1)
    q0 = np.array([np.log(a0), np.log(tau_guess), temp[-1]])
    fn = lambda q: (q[2] + np.exp(q[0]) * np.exp(-t / np.exp(q[1]))) - temp
    q, cov, r, ok = levenberg_marquardt(fn, q0, log_mask=[True, True, False])
    return _finish(q, cov, r, np.array([True, True, False]), ok)


def average_power_on_grid(t_grid, t_pow, p_pow):
    """Mean power over each interval [t_grid[k], t_grid[k+1]) from the power samples (trapezoid energy)."""
    if len(t_pow) < 2:
        return np.full(len(t_grid), np.nan)
    e = np.concatenate([[0.0], np.cumsum(np.diff(t_pow) * (p_pow[1:] + p_pow[:-1]) / 2)])
    eg = np.interp(t_grid, t_pow, e)
    out = np.empty(len(t_grid))
    dt = np.diff(t_grid)
    out[:-1] = np.where(dt > 0, np.diff(eg) / np.where(dt > 0, dt, 1), np.nan)
    out[-1] = out[-2] if len(out) > 1 else np.nan
    return out


def residual_diagnostics(t, residuals):
    """Lag-1 autocorrelation and linear trend (C per minute) of the residuals."""
    r = np.asarray(residuals, dtype=float)
    if len(r) < 3:
        return np.nan, np.nan
    rc = r - r.mean()
    den = float(rc @ rc)
    acf = float(rc[1:] @ rc[:-1]) / den if den > 0 else np.nan
    slope = np.polyfit(np.asarray(t, dtype=float) / 60.0, r, 1)[0]
    return acf, float(slope)


def sliding_slope(t, y, window_s):
    """Least-squares slope (units per s) over the trailing window ending at each sample."""
    t = np.asarray(t, dtype=float)
    y = np.asarray(y, dtype=float)
    out = np.full(len(t), np.nan)
    j = 0
    st = sy = stt = sty = 0.0
    n = 0
    for i in range(len(t)):
        st += t[i]; sy += y[i]; stt += t[i] * t[i]; sty += t[i] * y[i]; n += 1
        while t[i] - t[j] > window_s:
            st -= t[j]; sy -= y[j]; stt -= t[j] * t[j]; sty -= t[j] * y[j]; n -= 1; j += 1
        if t[i] - t[j] >= 0.9 * window_s and n >= 3:
            den = n * stt - st * st
            if den > 0:
                out[i] = (n * sty - st * sy) / den
    return out
