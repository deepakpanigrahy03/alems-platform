"""46.22c doctor setup checks."""
import json
from pathlib import Path

from core.cli.setup_checks import check_data_root_agree, check_detection_fresh, check_shell_function


def test_shell_function_found_and_clean(tmp_path):
    (tmp_path / ".bashrc").write_text("export A=1\nfunction alems() {\n  echo x\n}\n")
    assert check_shell_function(home=tmp_path, engine=tmp_path)[0] == "WARN"
    (tmp_path / ".bashrc").write_text("export A=1\n")
    assert check_shell_function(home=tmp_path, engine=tmp_path)[0] == "OK"


def test_data_root_agree_and_differ(tmp_path):
    eng = tmp_path / "eng"; eng.mkdir()
    (eng / ".alems-env").write_text("ALEMS_ENV=dev\nALEMS_DATA_ROOT=/mnt/alems-data\n")
    (tmp_path / ".alemsrc").write_text("export ALEMS_DATA_ROOT=/mnt/alems-data\n")
    assert [c[0] for c in check_data_root_agree(home=tmp_path, engine=eng)] == ["OK"]
    (tmp_path / ".alemsrc").write_text("export ALEMS_DATA_ROOT=$HOME//repo/data\n")
    levels = [c[0] for c in check_data_root_agree(home=tmp_path, engine=eng)]
    assert levels == ["WARN", "WARN"]  # double slash, and differs


def test_urls_are_not_double_slash(tmp_path):
    eng = tmp_path / "eng"; eng.mkdir()
    (tmp_path / ".alemsrc").write_text("export ALEMS_VLLM_API_URL=http://1.2.3.4:8000/v1\n")
    assert check_data_root_agree(home=tmp_path, engine=eng) == []


def test_detection_stale(tmp_path):
    hw = tmp_path / "hw.json"
    sysfs = tmp_path / "sys"
    (sysfs / "class" / "hwmon" / "hwmon3").mkdir(parents=True)
    (sysfs / "class" / "hwmon" / "hwmon3" / "name").write_text("spbm\n")
    hw.write_text(json.dumps({"energy_measurement": "modeled"}))
    assert check_detection_fresh(hw, sysfs)[0] == "WARN"
    hw.write_text(json.dumps({"energy_measurement": "direct"}))
    assert check_detection_fresh(hw, sysfs)[0] == "OK"
    (sysfs / "class" / "hwmon" / "hwmon3" / "name").write_text("acpitz\n")
    hw.write_text(json.dumps({"energy_measurement": "modeled"}))
    assert check_detection_fresh(hw, sysfs)[0] == "OK"
