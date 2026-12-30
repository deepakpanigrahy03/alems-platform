"""46.31 campaign fixes. Author: Deepak Panigrahy. Run: python3 tests/test_campaign_46_31.py"""
import importlib.util, json, os, sys, tempfile
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from core.campaign import boot_check as bc         # noqa: E402
from core.campaign import server as sv             # noqa: E402

spec = importlib.util.spec_from_file_location("cve", os.path.join(HERE, "scripts", "tools", "check_vllm_env.py"))
cve = importlib.util.module_from_spec(spec); spec.loader.exec_module(cve)


class _Probe(object):
    def __init__(self, reach):
        self.reach = reach

    def running_requests(self):
        return None

    def reachable(self):
        return self.reach


def main():
    # A. drain: nothing listening is a clear stop; an engine without the metric keeps the old answer
    lc = sv.NoLifecycle(_Probe(False), sleep=lambda s: None)
    ok, why = lc.drain(1)
    assert not ok and why.startswith("no server is running"), why
    ok, why = sv.NoLifecycle(_Probe(None), sleep=lambda s: None).drain(1)
    assert not ok and "cannot drain safely" in why, why
    assert sv.HttpServerProbe("http://127.0.0.1:1", timeout_s=2).reachable() is False
    # B. boot checks
    t = tempfile.NamedTemporaryFile("w", delete=False)
    t.write("cpu 1 2 3\nbtime 1767000000\n"); t.close()
    assert bc.boot_time_s(t.name) == 1767000000 and bc.boot_time_s("/nonexistent") is None
    old, new = {"wall_ns": 1766999999 * 10**9}, {"wall_ns": 1767000001 * 10**9}
    assert bc.before_boot(old, 1767000000) and not bc.before_boot(new, 1767000000)
    assert not bc.before_boot(old, None) and not bc.before_boot({}, 1767000000)
    steps = [{"step_id": "server", "kind": "server"}, {"step_id": "gate", "kind": "calibrate_gate"},
             {"step_id": "p1", "kind": "plan"}, {"step_id": "server2", "kind": "server"}]
    recs = [dict(old, kind="step_done", step_id="server"), dict(old, kind="step_done", step_id="gate"),
            dict(old, kind="step_done", step_id="p1"), dict(new, kind="step_done", step_id="server2")]
    done = {"server", "gate", "p1", "server2"}
    assert bc.steps_to_redo(recs, steps, done, 1767000000) == ["server", "gate"]   # plans stay done
    assert bc.steps_to_redo(recs, steps, done, None) == []
    # C. env check against a fake env that is this python
    d = tempfile.mkdtemp(); os.makedirs(os.path.join(d, "bin"))
    os.symlink(sys.executable, os.path.join(d, "bin", "python3"))
    pins = os.path.join(d, "pins.json")
    v = cve.versions(d, ["pip"])["pip"]
    json.dump({"packages": {"pip": v}}, open(pins, "w"))
    assert cve.main(["--env", d, "--pins", pins]) == 0
    json.dump({"packages": {"pip": v + ".x", "no_such_pkg_4631": "1"}}, open(pins, "w"))
    assert cve.main(["--env", d, "--pins", pins]) == 1
    assert cve.main(["--env", "/nonexistent", "--pins", pins]) == 2
    assert cve.main(["--env", d, "--pins", pins, "--write"]) == 2                # refuses to replace
    print("test_campaign_46_31: ok")


if __name__ == "__main__":
    main()
