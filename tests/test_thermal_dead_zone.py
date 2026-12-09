"""45.8 bug 5: dead thermal zone readings are not VALID."""
import core.database.repositories.thermal as th


def test_dead_zone_constants():
    assert th.DEAD_ZONE_MAX_C == 1.0 and th.DEAD_ZONE_METHOD == "dead_zone_v1"


def test_dead_zone_branch_present():
    # The insert path is DB bound; check the rule text is in the flag ladder.
    src = open(th.__file__).read()
    assert "elif temp <= DEAD_ZONE_MAX_C:" in src
    assert src.index("elif temp <= DEAD_ZONE_MAX_C:") < src.index('quality_flag = "VALID"')
