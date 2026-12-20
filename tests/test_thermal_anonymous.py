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

def _excluded_docs(text):
        """Pages listed under exclude_docs in mkdocs.yml (private only, never published)."""
        out, inside = set(), False
        for line in text.splitlines():
                if line.startswith("exclude_docs:"):
                        inside = True
                        continue
                if inside and line.startswith("  ") and line.strip() and not line.strip().startswith("#"):
                        out.add(line.strip())
                elif inside and line.strip() and not line.startswith(" "):
                        break
        return out


def test_no_private_name_on_public_pages():
        """No published doc source page names the external thermal watchdog (patent rule)."""
        import pathlib
        root = pathlib.Path(__file__).resolve().parents[1] / "docs-src" / "mkdocs"
        private = _excluded_docs((root / "mkdocs.yml").read_text())
        src = root / "source"
        hits = [str(p.relative_to(src)) for p in src.rglob("*.md")
                if str(p.relative_to(src)) not in private and "/compliance/" not in "/" + str(p.relative_to(src))
                and "heatguard" in p.read_text(errors="ignore").lower()]
        assert not hits, hits

def test_page_code_has_no_private_name():
        """No string the HTML page code can print names the external watchdog (pages are public)."""
        import pathlib
        import re
        root = pathlib.Path(__file__).resolve().parents[1]
        quoted = re.compile(r"[\"'][^\"'\n]*heatguard[^\"'\n]*[\"']", re.I)
        hits = []
        for rel in ("core/validation/thermal_show_html.py", "core/cli/show_thermal_page.py"):
                for n, line in enumerate((root / rel).read_text().splitlines(), 1):
                        if not line.lstrip().startswith("#") and quoted.search(line.split("  #")[0]):
                                hits.append("%s:%d" % (rel, n))
        assert not hits, hits
