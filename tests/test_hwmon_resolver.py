"""hwmon devices and channels found by name and label after a renumbering reboot."""
import logging
import os

import core.readers.hwmon_resolver as R


def _dev(root, idx, name, chans):
    """Fake hwmon device: chans = {kind: [labels in index order]}."""
    d = os.path.join(root, "hwmon%d" % idx)
    os.makedirs(d)
    open(os.path.join(d, "name"), "w").write(name + "\n")
    for kind, labels in chans.items():
        for i, lab in enumerate(labels, 1):
            open(os.path.join(d, "%s%d_label" % (kind, i)), "w").write(lab + "\n")
            open(os.path.join(d, "%s%d_input" % (kind, i)), "w").write("1\n")
    return d + "/"


def test_find_by_name_after_renumber(tmp_path):
    root = str(tmp_path)
    _dev(root, 0, "acpitz", {})
    spbm = _dev(root, 6, "spbm", {"energy": ["pkg", "cpu_e", "cpu_p", "gpu"]})
    assert R.find_hwmon(root=root) == spbm
    assert R.is_device(spbm) and not R.is_device(os.path.join(root, "hwmon7"))


def test_labels_not_indices(tmp_path):
    spbm = _dev(str(tmp_path), 6, "spbm", {"energy": ["pkg", "cpu_e", "cpu_p", "gpu"]})
    m = R.label_paths(spbm, "energy")
    assert m["cpu_p"].endswith("hwmon6/energy3_input") and m["cpu_e"].endswith("hwmon6/energy2_input")


def test_remap_stale_paths_warns_once(tmp_path, caplog):
    root = str(tmp_path)
    _dev(root, 6, "spbm", {"power": ["sys_total", "soc_pkg", "dc_input"]})
    stale = {"sys_total": "/sys/class/hwmon/hwmon7/power1_input",
             "dc_input": "/sys/class/hwmon/hwmon7/power7_input",
             "not_on_device": "/x"}
    with caplog.at_level(logging.WARNING):
        out = R.remap_paths(stale, "power", root=root)
    assert out["sys_total"].endswith("hwmon6/power1_input")
    assert out["dc_input"].endswith("hwmon6/power3_input")
    assert out["not_on_device"] == "/x"
    assert caplog.text.count("hwmon paths moved") == 1


def test_remap_keeps_good_paths_and_absent_device(tmp_path, caplog):
    root = str(tmp_path)
    d = _dev(root, 6, "spbm", {"power": ["sys_total"]})
    good = {"sys_total": d + "power1_input"}
    assert R.remap_paths(good, "power", root=root) == good
    assert "moved" not in caplog.text
    assert R.remap_paths({"a": "/b"}, "power", root=str(tmp_path / "none")) == {"a": "/b"}
