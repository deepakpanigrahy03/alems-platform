"""Thermal pages in the night look: one palette and temperature map, glossary words, public names from the command line.
Author: Deepak Panigrahy. Date: 2027-01-01. Version 2."""
from core.cli import show_thermal as st
from core.validation import thermal_show_html as page

ROW = ["<a href='s.html'>1</a>", "m", "model", "30", "12", "12", "11", "0", "0", "500.1", "20.1", "45.0", "1.8", "90.1", "12", "3"]


def test_temperature_map_ends_and_ink():
    assert page.tcolor(10) == page.tcolor(page.T_LO) and page.tcolor(200) == page.tcolor(page.T_HI)
    assert page.ink_on(80) == "#07111d" and page.ink_on(40) == "#ffffff"


def test_index_has_landscape_and_glossary_words():
    prof = [("1", [50.0, 60.0, None, 80.0]), ("2", [45.0, 70.0, 90.0, 85.0])]
    html = page.render_index([ROW, ROW], None, "dark", "release store", profiles=prof)
    assert "#07111d" in html and "one ridge per session" in html
    low = html.lower()
    assert "checks not met" in low and "law rows failing" not in low and ">correct<" not in low and "failed midway" not in low


def test_white_theme_keeps_white():
    assert "background:#fff" in page.render_board([("m", {"header": "h", "machines": ["m"]})], "white").replace(" ", "")


def test_profile_bins_keep_the_maximum():
    p = page.profile({"trace_t": [0, 1, 2, 3], "trace_y": [50, 70, 60, 65]}, bins=2)
    assert p == [70.0, 65.0]


def test_public_names_from_the_command_line():
    st._PUBLIC.update(store="release store", machine="Desktop NVIDIA GB10")
    try:
        assert st.store_label("/any/where/store-folder/experiments.db") == "release store"
        plat = {1: {"label": "internal label"}}
        assert st.public_names(plat)[1]["label"] == "Desktop NVIDIA GB10"
    finally:
        st._PUBLIC.update(store=None, machine=None)
    assert st.store_label("/a/b/folder/experiments.db") == "folder"


def test_landscape_has_2d_and_3d_and_goal_profiles():
    from types import SimpleNamespace as NS
    d = {"trace_t": [float(i) for i in range(100)], "trace_y": [50.0 + i % 30 for i in range(100)],
         "windows": [NS(kind="goal", start=10.0, end=40.0, id="goal:7"), NS(kind="goal", start=50.0, end=90.0, id="goal:8")]}
    gp, span = page.goal_profiles(d, bins=20)
    assert [g for g, _ in gp] == ["7", "8"] and span == 40.0 and len(gp[0][1]) == 20
    html = page.landscape(gp, "t", link="thermal_goal_%s.html", what="goal")
    assert "<canvas" in html and "<svg" in html and "data-v='3d'" in html and "thermal_goal_7.html" in html
    assert page.landscape([], "t") == ""
