from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from demo import Intake, RequestError


class IntakeTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.intake = Intake(self.temp.name)
        self.adapter = {
            "request_id": "test-adapter-01",
            "product": "adapter",
            "fields": {"interface": "USB-C", "brand": "Sample Maker"},
        }

    def test_review_does_not_update_guide_and_filing_adds_new_item(self):
        state_before = self.intake.state()["guide"]
        self.assertNotIn("adapter", state_before)
        self.assertTrue(self.intake.review({
            "product": "adapter", "fields": self.adapter["fields"],
        })["ready"])
        self.assertEqual(self.intake.state()["guide"], state_before)

        filing = self.intake.file(self.adapter)
        self.assertEqual(filing["before"], state_before)
        self.assertEqual(filing["after"]["adapter"], {"brand": 1, "interface": 1})
        expected = {"ready": False, "questions": [{"field": "brand", "text": "Which brand should purchasing use?"}]}
        self.assertEqual(self.intake.review({
            "product": "adapter", "fields": {"interface": "USB-C"},
        }), expected)
        exported = self.intake.guide_path.read_text(encoding="utf-8")
        self.assertNotIn("Sample Maker", exported)
        self.assertNotIn("USB-C", exported)
        self.assertEqual(json.loads(exported), filing["after"])

    def test_retries_do_not_increment_counts_and_cannot_change_payload(self):
        first = self.intake.file(self.adapter)
        repeated = self.intake.file(self.adapter)
        self.assertEqual(repeated, {**first, "repeat": True})
        with self.assertRaises(RequestError) as error:
            self.intake.file({**self.adapter, "fields": {"interface": "USB-A"}})
        self.assertEqual(error.exception.status, 409)
        self.assertEqual(self.intake.state()["guide"]["adapter"], {"brand": 1, "interface": 1})

    def test_concurrent_retries_only_file_once(self):
        with ThreadPoolExecutor(max_workers=4) as threads:
            results = list(threads.map(self.intake.file, [self.adapter] * 4))
        self.assertEqual({f["receipt"] for f in results}, {"REQ-0001"})
        self.assertEqual(sum(f["repeat"] for f in results), 3)
        self.assertEqual(self.intake.state()["guide"]["adapter"], {"brand": 1, "interface": 1})

    def test_guide_rebuild_and_independent_request(self):
        self.intake.file(self.adapter)
        self.intake.guide_path.unlink()
        fresh = Intake(Path(self.temp.name))
        second = fresh.file({**self.adapter, "request_id": "test-adapter-02"})
        self.assertEqual(second["after"]["adapter"], {"brand": 2, "interface": 2})
        self.assertEqual(second["after"]["keyboard"], {"brand": 1, "interface": 1})

    def test_missing_and_irrelevant_fields_fail_before_writing(self):
        for fields, status in (
            ({"interface": "TBD"}, 422),
            ({"size": "M", "interface": "USB-C"}, 400),
            ({"interface": "USB-C", "bad": "value"}, 400),
        ):
            with self.subTest(fields=fields):
                with self.assertRaises(RequestError) as error:
                    self.intake.file({**self.adapter, "fields": fields})
                self.assertEqual(error.exception.status, status)
        self.assertNotIn("adapter", self.intake.state()["guide"])


if __name__ == "__main__":
    unittest.main()

