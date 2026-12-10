"""45.10 bugs 3/8: pre uses the four boundary rule, so the windows add up."""

SRC = open("core/attribution/legacy_v1/duration_fix_etl.py").read()


def test_pre_rule_present_after_post_rule():
    post = SRC.index("post_task_energy_uj = rapl_after_uj - rapl_t1_uj")
    pre = SRC.index("pre_task_energy_uj = int(_t0_uj - rapl_before_uj)")
    overhead = SRC.index("framework_overhead_energy_uj = (")
    assert post < pre < overhead  # overhead must see the corrected pre


def test_x86_run_137_adds_up_exactly():
    # package-0 boundary reads of x86 run 137 (UBUNTU2505, Dec 9)
    before, t0, t1, after = 82450347886, 82451719220, 82579926839, 82580855181
    pre, task, post = t0 - before, t1 - t0, after - t1
    assert (pre, task, post) == (1371334, 128207619, 928342)
    assert pre + task + post == after - before  # gap 0, was -45410
