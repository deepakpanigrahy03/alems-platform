"""45.8 bug 6: every plugin with entry points declares an sdk_range."""
import glob


def test_every_serving_plugin_declares_sdk_range():
    missing = []
    for d in sorted(glob.glob("alems-plugin-*")):
        srcs = "".join(open(f).read() for f in glob.glob(d + "/alems_plugin_*/*.py"))
        if "ServingEngineAdapter):" in srcs and "sdk_range" not in srcs:
            missing.append(d)
    assert not missing, "no sdk_range declared: %s" % missing
