"""
Exposure analysis of recorded sessions: writes te_session_result, te_goal_result, te_bootstrap.

Inputs: the snapshot (sessions, idle windows, samples, goal_slot labels) and the latest finished
calibration run in the analysis store for this machine profile (R per sensor and channel, model case).
Window of a session: end of the pre-idle window to the end of the recording (cooling tail included).
"""
import json
import logging

import numpy as np

from . import exposure as X
from . import series as S
from . import store as ST

log = logging.getLogger(__name__)


def calibration_values(con_out, machine_profile, sensor, channels):
    """R (C/W) per channel from the latest finished calibration run, and its model case."""
    r = con_out.execute("SELECT MAX(analysis_run_id) FROM te_analysis_run WHERE step='calibration' AND status='done'"
                        ).fetchone()[0]
    if r is None:
        return {}, "association_only", None
    out, case = {}, "association_only"
    for ch in channels:
        row = con_out.execute(
            "SELECT r_c_per_w, model_case FROM te_calibration WHERE analysis_run_id=? AND machine_profile=? AND "
            "sensor_name=? AND channel_name=? AND scope='all' AND fit_input='constant_step' AND note LIKE 'selected%'",
            (r, machine_profile, sensor, ch)).fetchone()
        if row:
            out[ch] = row[0]
            case = row[1]
    return out, case, r


def idle_median(con, session_id, key):
    r = con.execute("SELECT median_value FROM te_idle_window WHERE session_id=? AND phase='pre' AND "
                    "(sensor_name=? OR channel_name=?)", (session_id, key, key)).fetchone()
    return r[0] if r else None


def idle_reference(cfg):
    """The idle reference block, checked: mode per_session (pre window of each session) or fixed."""
    ref = dict(cfg.get("idle_reference") or {"mode": "per_session"})
    ref["mode"] = ref.get("mode", "per_session")
    if ref["mode"] not in ("per_session", "fixed"):
        raise ValueError("idle_reference.mode must be per_session or fixed")
    if ref["mode"] == "fixed" and (ref.get("temperature_c") is None or not isinstance(ref.get("power_mw"), dict)):
        raise ValueError("idle_reference fixed needs temperature_c and power_mw")
    return ref


def idle_value(con, session_id, key, ref, channel=None):
    """T_idle (channel None) or P_idle of a channel in mW: fixed reference, or the session's pre-window median."""
    if ref["mode"] == "fixed":
        return ref["temperature_c"] if channel is None else ref["power_mw"].get(channel)
    return idle_median(con, session_id, key)


def _goal_slots(con, w):
    out = []
    for sp in S.spans(con, "goal_slot", w["start_ns"], w["end_ns"] or 2 ** 62):
        a = S.span_attributes(con, sp["span_id"])
        out.append(dict(sp, **a))
    return out


def run_exposure(con_src, con_out, run_id, sessions, cfg, profile):
    mp = cfg["machine_profile"]
    sensor = cfg["sensor"]
    s_key = S.resolve_key(con_src, sensor, profile)
    res_c = cfg["resolution_c"].get(sensor, cfg["resolution_c"]["default"])
    roles = {c["name"]: c for c in profile["channels"]}
    channels = [c for c in cfg["channels"] if roles[c]["channel_role"] == "component" and roles[c].get("boundary")]
    dropped = [c for c in cfg["channels"] if c not in channels]
    r_vals, case, cal_run = calibration_values(con_out, mp, sensor, channels)
    for mid, desc in ((X.METHOD_EXPOSURE, "TAE terms, hold-last integration, exact edges, gaps never bridged"),
                      (X.METHOD_ENERGY, "Energy above idle: trapezoid for power, wrap-corrected difference for counters"),
                      (X.METHOD_BOOTSTRAP, "Two-level paired block bootstrap"),
                      (X.METHOD_RAINFLOW, "ASTM E1049 rainflow, descriptive, noise filter 2 x resolution")):
        ST.register_method(con_out, mid, "1", desc, {"t_ref_k": X.T_REF_K, "calibration_run": cal_run,
                                                     "coverage_min": cfg["coverage_min"]})
    ST.register_method(con_out, S.METHOD_FILL, S.FILL_VERSION,
                       "Recorder gaps filled from per-run samples after a clock-anchor offset check; "
                       "never where the recorder has a sample; remaining gaps never bridged",
                       {"fill_gap_s": S.FILL_GAP_S, "max_spread_ms": S.FILL_MAX_SPREAD_MS})
    unit_label = cfg.get("success_label", "per_completed_goal")
    if unit_label not in ("per_completed_goal", "per_successful_goal"):
        raise ValueError("success_label must be per_completed_goal or per_successful_goal")
    ref = idle_reference(cfg)
    ST.register_method(con_out, "idle_reference_" + ref["mode"], "1",
                       "T_idle and P_idle: a fixed reference from a settled calibration idle window, "
                       "or the pre window of each session", ref)
    per_goal = {}
    session_rows = {}
    for sid in sessions:
        w = S.session_window(con_src, sid)
        if w["end_ns"] is None:
            log.info("session %s open, skipped", sid)
            continue
        start = w["start_ns"] + (w["pre_window_ns"] or 0)
        end = w["end_ns"]
        t_idle = idle_value(con_src, sid, s_key, ref)
        temp = S.load(con_src, sid, s_key)
        energies, e_cov, fill_info = {}, [], {}
        for ch in channels:
            key = S.resolve_key(con_src, ch, profile)
            p_idle = idle_value(con_src, sid, key, ref, ch)
            ser = S.load(con_src, sid, key)
            fill_info[ch] = dict(S.source_cols(ser, start, end, cfg["max_interval_s"]["power"], "power"),
                                 status=ser.fill["status"])
            if p_idle is None or not len(ser):
                energies[ch] = None
                continue
            if ser.kind == "power_mw":
                e, cov, gap = X.energy_above_idle_power(ser.t_ns, ser.value / 1e3, ser.valid, p_idle / 1e3, start,
                                                       end, cfg["max_interval_s"]["power"])
            else:
                e, cov, gap, _ = X.energy_above_idle_counter(ser.t_ns, ser.value, ser.valid, p_idle / 1e3, start,
                                                            end, cfg["max_interval_s"]["power"], cfg.get("wrap_uj"))
            energies[ch] = e
            e_cov.append(cov / ((end - start) / 1e9))
        slots = _goal_slots(con_src, w)
        primary = next((c for c in r_vals if c in fill_info), next(iter(fill_info), None))
        pc = fill_info.get(primary) or {}
        fill_cols = dict(S.source_cols(temp, start, end, cfg["max_interval_s"]["temperature"], "temp"),
                         power_from_session_s=pc.get("power_from_session_s"),
                         power_from_run_s=pc.get("power_from_run_s"),
                         power_missing_s=pc.get("power_missing_s"),
                         fill_status=S.combine_status([temp.fill["status"]] +
                                                      [v["status"] for v in fill_info.values()]),
                         fill_offset_ms=temp.fill.get("offset_ms"))
        succ = sum(1 for s in slots if s.get("success"))
        for ea in cfg["ea_ev"]:
            if t_idle is None:
                break
            r_e = None
            if case in ("single_input_candidate", "single_input", "several_inputs") and r_vals and \
                    all(energies.get(c) is not None for c in r_vals):
                r_e = sum(r_vals[c] * energies[c] for c in r_vals)
            t = X.tae_terms(temp.t_ns, temp.value, temp.valid, t_idle, start, end,
                            cfg["max_interval_s"]["temperature"], ea, r_e)
            coverage = min([t["coverage"]] + e_cov)
            complete = int(coverage >= cfg["coverage_min"])
            ST.insert(con_out, "te_session_result", dict(
                analysis_run_id=run_id, session_id=sid, sensor_name=sensor, ea_ev=ea,
                channel_set=json.dumps({"used": list(r_vals), "eligible": channels, "dropped": dropped, "fill": fill_info}),
                energy_above_idle_j=json.dumps(energies), t_idle_c=t_idle, integral_rise_c_s=t["integral_rise_c_s"],
                tae_exact_s=t["tae_exact_s"], tae_exact_trapz_s=t["tae_exact_trapz_s"], tae_energy_s=t["tae_energy_s"],
                tae_2nd_s=t["tae_2nd_s"], tae_rest_s=t["tae_rest_s"], coverage=coverage, gap_s=t["gap_s"], **fill_cols,
                complete=complete, successful_goals=succ, goals=len(slots), model_case=case,
                method_id=X.METHOD_EXPOSURE, note=None if complete else "incomplete: coverage below limit"))
            session_rows[(sid, ea)] = (t, complete)
            psg = X.per_successful_goal(t["tae_exact_s"], succ)
            ST.insert(con_out, "te_goal_result", dict(
                analysis_run_id=run_id, session_id=sid, goal_id=None, workflow=None, level="session",
                goal_group=None, unit=unit_label, sensor_name=sensor, ea_ev=ea, tae_exact_s=psg,
                energy_above_idle_j=X.per_successful_goal(sum(v for v in energies.values() if v is not None), succ)
                if any(v is not None for v in energies.values()) else None,
                success=None, available=int(psg is not None and complete == 1),
                reason=None if psg is not None else "no successful goal", method_id=X.METHOD_EXPOSURE))
            # goal slots: integrals over the slot (all attempts), split by time at the slot edges
            ordered = sorted(slots, key=lambda s: s["start_ns"])
            overlap = {i for i in range(1, len(ordered)) if ordered[i]["start_ns"] < ordered[i - 1]["end_ns"]}
            overlap |= {i - 1 for i in overlap}
            for i, sl in enumerate(ordered):
                gt = X.tae_terms(temp.t_ns, temp.value, temp.valid, t_idle, sl["start_ns"], sl["end_ns"],
                                 cfg["max_interval_s"]["temperature"], ea)
                per_goal.setdefault(sl.get("goal_id"), {})[sl.get("workflow")] = bool(sl.get("success"))
                ST.insert(con_out, "te_goal_result", dict(
                    analysis_run_id=run_id, session_id=sid, goal_id=sl.get("goal_id"), workflow=sl.get("workflow"),
                    level="isolated_goal", goal_group=None, unit="per_goal_slot", sensor_name=sensor, ea_ev=ea,
                    tae_exact_s=None, energy_above_idle_j=None, success=int(bool(sl.get("success"))), available=0,
                    reason="overlapping attempts" if i in overlap else
                    "isolated-goal value needs a dedicated experiment with complete cooling after each goal "
                    "(slot integral %.4g s kept in the session total only)" % gt["tae_exact_s"],
                    method_id=X.METHOD_EXPOSURE,
                    **S.source_cols(temp, sl["start_ns"], sl["end_ns"], cfg["max_interval_s"]["temperature"],
                                    "temp")))
    # groups need both workflows of the same goal
    for g, wf in per_goal.items():
        grp = X.goal_group(wf.get("linear"), wf.get("agentic"))
        con_out.execute("UPDATE te_goal_result SET goal_group=? WHERE analysis_run_id=? AND goal_id=?",
                        (grp, run_id, g))
    blocks_cfg = cfg.get("bootstrap_blocks") or {}
    if blocks_cfg:
        for ea in cfg["ea_ev"]:
            blocks = {}
            for bid, pair in blocks_cfg.items():
                lin = session_rows.get((pair["linear"], ea))
                agt = session_rows.get((pair["agentic"], ea))
                blocks[bid] = [(bid, lin[0]["tae_exact_s"] if lin and lin[1] else None,
                                agt[0]["tae_exact_s"] if agt and agt[1] else None)]
            bs = X.paired_block_bootstrap(blocks, X.ratio_of_means, cfg["bootstrap_b"], cfg["seed"])
            ST.insert(con_out, "te_bootstrap", dict(
                analysis_run_id=run_id, name="tae_exact_ratio_agentic_over_linear_ea%.1f" % ea, point=bs["point"],
                lower95=bs["lower95"], upper95=bs["upper95"], b=cfg["bootstrap_b"], seed=cfg["seed"],
                resampling_unit="paired session block, then goal pair", eligible_blocks=bs["eligible_blocks"],
                eligible_goals=bs["eligible_goals"], excluded=json.dumps(bs["excluded"]),
                method_id=X.METHOD_BOOTSTRAP))
    if cfg.get("block_windows"):
        ST.register_method(con_out, METHOD_BLOCK, "1",
                           "Energy above idle and TAE terms over a whole block of back-to-back sessions "
                           "(heat carried between sessions stays inside the window)",
                           {"blocks": cfg["block_windows"]})
        block_results(con_src, con_out, run_id, cfg, profile, ref, r_vals, case, channels, s_key, sensor)
    con_out.commit()


# ── block level (method exposure_block_window, v1) ───────────────────────────
METHOD_BLOCK = "exposure_block_window"


def _concat(series_list, key, kind):
    """One time line from the series of consecutive sessions (sorted; exact duplicate times dropped)."""
    import numpy as np
    if not series_list or not any(len(s) for s in series_list):
        out = S.Series(key, [], [], [], [], kind)
    else:
        out = S.Series(key, np.concatenate([s.t_ns for s in series_list]),
                       np.concatenate([s.value for s in series_list]),
                       np.concatenate([s.valid for s in series_list]),
                       np.concatenate([s.inside_run for s in series_list]), kind)
    out.fill = dict(out.fill, status=S.combine_status([s.fill["status"] for s in series_list]))
    return out


def block_results(con_src, con_out, run_id, cfg, profile, ref, r_vals, case, channels, s_key, sensor):
    """te_block_result rows: one window per block, first session start (after its pre window) to last session end."""
    for name, sids in cfg["block_windows"].items():
        ws = [S.session_window(con_src, s) for s in sids]
        if any(w["end_ns"] is None for w in ws):
            log.info("block %s has an open session, skipped", name)
            continue
        order = sorted(range(len(sids)), key=lambda i: ws[i]["start_ns"])
        sids, ws = [sids[i] for i in order], [ws[i] for i in order]
        start = ws[0]["start_ns"] + (ws[0]["pre_window_ns"] or 0)
        end = ws[-1]["end_ns"]
        temp = _concat([S.load(con_src, s, s_key) for s in sids], s_key, "temperature_c")
        t_idle = idle_value(con_src, sids[0], s_key, ref)
        energies, e_cov = {}, []
        for ch in channels:
            key = S.resolve_key(con_src, ch, profile)
            p_idle = idle_value(con_src, sids[0], key, ref, ch)
            parts = [S.load(con_src, s, key) for s in sids]
            if p_idle is None or not any(len(x) for x in parts):
                energies[ch] = None
                continue
            ser = _concat(parts, key, parts[0].kind)
            if ser.kind == "power_mw":
                e, cov, gap = X.energy_above_idle_power(ser.t_ns, ser.value / 1e3, ser.valid, p_idle / 1e3, start,
                                                       end, cfg["max_interval_s"]["power"])
            else:
                e, cov, gap, _ = X.energy_above_idle_counter(ser.t_ns, ser.value, ser.valid, p_idle / 1e3, start,
                                                            end, cfg["max_interval_s"]["power"], cfg.get("wrap_uj"))
            energies[ch] = e
            e_cov.append(cov / ((end - start) / 1e9))
        goals = completed = 0
        for w in ws:
            slots = _goal_slots(con_src, w)
            goals += len(slots)
            completed += sum(1 for s in slots if s.get("success"))
        tc = S.source_cols(temp, start, end, cfg["max_interval_s"]["temperature"], "temp")
        for ea in cfg["ea_ev"]:
            if t_idle is None:
                break
            r_e = None
            if case in ("single_input_candidate", "single_input", "several_inputs") and r_vals and \
                    all(energies.get(c) is not None for c in r_vals):
                r_e = sum(r_vals[c] * energies[c] for c in r_vals)
            t = X.tae_terms(temp.t_ns, temp.value, temp.valid, t_idle, start, end,
                            cfg["max_interval_s"]["temperature"], ea, r_e)
            coverage = min([t["coverage"]] + e_cov)
            complete = int(coverage >= cfg["coverage_min"])
            ST.insert(con_out, "te_block_result", dict(
                analysis_run_id=run_id, block_name=name, session_ids=json.dumps(sids), start_ns=int(start),
                end_ns=int(end), sensor_name=sensor, ea_ev=ea, t_idle_c=t_idle, idle_mode=ref["mode"],
                energy_above_idle_j=json.dumps(energies), r_e_c_s=r_e, integral_rise_c_s=t["integral_rise_c_s"],
                tae_exact_s=t["tae_exact_s"], tae_exact_trapz_s=t["tae_exact_trapz_s"], tae_energy_s=t["tae_energy_s"],
                tae_2nd_s=t["tae_2nd_s"], tae_rest_s=t["tae_rest_s"], coverage=coverage, gap_s=t["gap_s"],
                fill_status=temp.fill["status"], complete=complete, goals=goals, completed_goals=completed,
                method_id=METHOD_BLOCK, note=None if complete else "incomplete: coverage below limit", **tc))
        log.info("block %s: sessions %s, %.0f s, done", name, sids, (end - start) / 1e9)
