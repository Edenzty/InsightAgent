from pathlib import Path
import hashlib
import json


def test_browser_distributions_and_licenses_match_the_pinned_releases():
    root = Path(__file__).parents[1] / "insight_agent/web/vendor"
    packages = json.loads((root / "sources.json").read_text(encoding="utf-8"))
    assert {name: info["version"] for name, info in packages.items()} == {
        "chart.js": "4.6.4",
        "@kurkle/color": "0.6.6",
        "pdfjs-dist": "6.5.438",
        "diff": "10.0.1",
    }
    maps = {p.name for p in (root / "cmaps").glob("*.bcmap")}
    assert len(maps) == 168
    assert {
        Path(f).name for f in packages["pdfjs-dist"]["files"] if f.endswith(".bcmap")
    } == maps
    for package in packages.values():
        for name, item in package["files"].items():
            assert (
                hashlib.sha256((root / name).read_bytes()).hexdigest() == item["sha256"]
            )
    page = (root.parent / "index.html").read_text(encoding="utf-8")
    assert page.index("/static/vendor/diff.min.js") < page.index("/static/editor.js")
    assert page.index("/static/vendor/chart.umd.min.js") < page.index("/static/app.js")
