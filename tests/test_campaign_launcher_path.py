"""Campaign children use the engine launcher by full path, never a shell function."""
import os

from core.campaign import completion as c


def test_launcher_is_engine_scripts_alems():
    p = c.engine_launcher()
    assert os.path.isabs(p) and p.endswith(os.path.join("scripts", "alems")) and os.path.isfile(p)


def test_sequence_command_uses_it():
    assert c.sequence_command("/x/plan.yaml", None, None)[0] == c.engine_launcher()
    assert c.sequence_command("/x/plan.yaml", 7, "running")[:3] == [c.engine_launcher(), "sequence", "--resume"]
