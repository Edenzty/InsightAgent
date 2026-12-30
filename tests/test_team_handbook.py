"""Check the guide examples used for development, keeping the extra probes separate."""

import pytest

from scripts.guide_audit import DEV, check_case, setup_guide


@pytest.mark.parametrize("case", DEV, ids=[row[0] for row in DEV])
def test_guide_quote_coverage(tmp_path, case):
    db, agent = setup_guide(tmp_path / "guide.db")
    passed, decision, quotes = check_case(db, agent, "bm25", case)
    assert db.budget()["used"] == 0
    assert passed, (case[1], decision, quotes)
