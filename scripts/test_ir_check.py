"""Optional conformance tests. Run with python -m unittest scripts.test_ir_check."""

import json
import unittest

import ir_measures
from ir_measures import R, RR, nDCG

from scripts.verify_ranking import DEFAULT_REPORTS, ranking, verify


def archived():
    return json.loads(DEFAULT_REPORTS[-1].read_bytes())


class ReferenceTest(unittest.TestCase):
    def test_frozen_run(self):
        result = verify(archived())
        self.assertEqual((result["ranking_questions"], result["not_ranked"]), (35, 5))
        self.assertEqual(
            result["methods"]["bm25"]["incomplete_at_5"], ["IR-041", "IR-055"]
        )

    def test_duplicate_hit_keeps_its_slot(self):
        results = [
            {"rank": i, "document_id": "doc", "section": s}
            for i, s in enumerate(["a", "a", "b"], 1)
        ]
        run = ranking(results)
        keys = list(run)
        self.assertEqual(len(keys), 3)
        measured = ir_measures.calc_aggregate(
            [R @ 5, RR @ 5, nDCG @ 5],
            {"test": {keys[0]: 1, keys[-1]: 1}},
            {"test": run},
        )
        self.assertEqual(measured[R @ 5], 1)
        self.assertLess(measured[nDCG @ 5], 1)
        self.assertEqual(measured[RR @ 5], 1)

    def test_wrong_position_rejected(self):
        with self.assertRaisesRegex(ValueError, "rank order"):
            ranking([{"document_id": "d", "section": "s", "rank": 2}])

    def test_missing_or_duplicated_question_rejected(self):
        for duplicate in (True, False):
            report = archived()
            if duplicate:
                report["rows"].append(report["rows"][0])
            else:
                report["rows"].pop()
            with self.assertRaisesRegex(ValueError, "missing or repeated"):
                verify(report)

    def test_wrong_labels_rejected(self):
        report = archived()
        report["rows"][0]["gold"] = []
        with self.assertRaisesRegex(ValueError, "labels"):
            verify(report)

    def test_saved_score_and_summary_checked_independently(self):
        report = archived()
        next(row for row in report["rows"] if row["id"] == "IR-055")["methods"]["bm25"][
            "recall_at_5"
        ] = 1
        with self.assertRaisesRegex(ValueError, "bm25/IR-055/recall_at_5"):
            verify(report)
        report = archived()
        report["summary"]["bm25"]["mrr"] = 1
        with self.assertRaisesRegex(ValueError, "bm25/mrr"):
            verify(report)
