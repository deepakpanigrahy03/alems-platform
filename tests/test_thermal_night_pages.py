"""Thermal pages in the night look: one palette and temperature map, glossary words, public names from the command line.
Author: Deepak Panigrahy. Date: 2027-01-01. Version 1."""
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
    assert "measurement notes" in low and "failed checks" not in low and "law rows failing" not in low and "checks not met" not in low and ">correct<" not in low and "failed midway" not in low


def test_failed_checks_count_each_check_once():
    class TL:
        FAIL = "fail"

        @staticmethod
        def summary(law, rows):
            nb = sum(1 for r in rows if r[3] == "fail")
            return ("x" if nb else "ok"), len(rows) - nb, nb, 0, ""
    fail_rows = [(k, 1, 0, "fail", 1) for k in range(38)]           # one check failing on 38 runs
    res = [({"id": "a", "plain": "Recording gaps"}, fail_rows, None), ({"id": "b"}, [(1, 0, 0, "hold", 0)], None),
           ({"id": "c"}, [], "no table")]
    bad, total = page.failed_checks(res, TL)
    assert bad == ["Recording gaps"] and total == 2
    assert ">1 of 2<" in page._failed_cell(bad, total) and "Recording gaps" in page._failed_cell(bad, total)
    assert ">none<" in page._failed_cell([], 2)
    cell = page._board_checks_cell({"sessions": 40, "sessions_with_failed_check": 3, "checks_failed": {"Cooldown": 1, "Recording gaps": 3}})
    assert ">3 of 40<" in cell and "Recording gaps (3), Cooldown (1)" in cell
    assert page._board_checks_cell({"sessions": 4}) == "n/a"


def test_measurement_notes_name_the_failure_and_its_effect():
    class TL:
        @staticmethod
        def summary(law, rows):
            nb = sum(1 for r in rows if r[3] == "fail")
            return ("x" if nb else "ok"), len(rows) - nb, nb, 0, ("run 7: 1 vs 0" if nb else "")
    law = {"id": "cooldown_reached", "plain": "Cooldown", "says": "Cooldown finished in time", "failed": "cooldown timed out",
           "effect": "None on the start rule", "rule": "r"}
    res = [(law, [(7, 1, 0, "fail", 1)] * 38, None), ({"id": "b"}, [(1, 0, 0, "hold", 0)], None)]
    cell = page._notes_cell(page.failed_laws(res, TL), "thermal_session_5.html")
    assert "cooldown timed out" in cell and "thermal_session_5.html#notes" in cell and " of " not in cell
    assert ">none<" in page._notes_cell([], "x.html")
    box = lambda h, why, body: h + why + body
    html = page.notes_box(res, TL, box)
    assert "id='notes'" in html and "Effect on results: None on the start rule" in html and "run 7: 1 vs 0" in html
    assert "1 other check held" in html and "not an external standard" in html


def test_one_page_has_both_themes_and_a_switch():
    dark = page.render_board([("m", {"header": "h", "machines": ["m"]})], "dark")
    white = page.render_board([("m", {"header": "h", "machines": ["m"]})], "white")
    for html in (dark, white):
        assert ":root.light body" in html and "th-theme" in html and "localStorage.theme" in html
        assert html.count("<style>") == html.count("</style>")
    assert "d='dark'" in dark and "d='light'" in white
    assert ":root.light [fill='#7ee2a8']{fill:#0b6b3a}" in page.LIGHT_CSS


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


def test_crumbs_definitions_cursor_and_designer_note():
    c = page.crumbs([("machine index", "index.html"), ("session 5", "thermal_session_5.html"), ("goal 7", None)])
    assert "href='index.html'" in c and "href='thermal_session_5.html'" in c and "<b>goal 7</b>" in c
    assert "title=" in page._kpi("peak C", "70") and "title=" not in page._kpi("unknown label", "1")
    assert "not a map of the die" in page.designer_note() and "lifetime" in page.designer_note()
    assert "th-cur" in page._cursor_attr(0, 0, 10, 10, 0, 1, 0, 1, [0, 1], [50, 60])
    assert "data-sw='1'" in page._table_rows(("a",), [("x",), ("y",)], "sw")
    assert "CURSOR_JS" not in page._shell("t", "b") and "th-cur" in page.CURSOR_JS


def test_page_text_names_no_platform():
    """Pages are public: no rendered text names the platform or its commands."""
    html = (page.render_index([ROW], None, "dark", "release store", profiles=[("1", [50.0, 60.0])]) + page.designer_note()
            + page.verify_line("x", "y") + page.CURSOR_JS + page.NIGHT_CSS + page.scale_bar())
    assert "alems" not in html.lower()
