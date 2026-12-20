"""Every thermal page is public: no path, user, host or tool name may reach the output."""
from core.cli.show_thermal import store_label
from core.validation.thermal_show_html import render_board

BANNED = ("/home", "/mnt", "dpani", "gn100-2b96", "alems")


def test_store_label_is_name_only():
        """A full store path becomes its sandbox folder name."""
        p = "/mnt/alems-data/gn100-2b96/users/dpani/sandboxes/gb10-papers-1130c/experiments.db"
        assert store_label(p) == "gb10-papers-1130c"


def test_board_has_no_private_strings():
        """The board renders only the public header it is given."""
        html = render_board([("gn100", {"header": "store gb10-papers-1130c · schema 148", "machines": ["GB10"]})])
        low = html.lower()
        assert not [b for b in BANNED if b in low]
