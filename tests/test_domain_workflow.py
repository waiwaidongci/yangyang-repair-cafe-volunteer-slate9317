"""Exercise the operational scenario against the transaction boundary."""
from copy import deepcopy
from json import loads
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from service.application import Application
from service.domain.workflow import ACTIONS, REPLAY_ACTIONS, configure
from service.errors import ServiceError

EXCLUSIVE = True
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


class Workbench(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "operations.sqlite3"
        self.app = Application(self.path, configure, ACTIONS, REPLAY_ACTIONS)
        self.demo = loads((FIXTURES / "demo.json").read_text())
        self.feed = deepcopy(self.demo[0]["data"])
        self.request = deepcopy(self.demo[3]["data"])
        self.selection = deepcopy(self.demo[4]["data"])
        self.notice = deepcopy(self.demo[5]["data"])
        self.at = self.request["as_of"]

    def call(self, index, **changes):
        step = self.demo[index]
        return self.app.dispatch(step["action"], step["data"] | changes)[0]

    def live(self):
        self.call(0)
        self.call(1)


class RecommendationWorkflow(Workbench):
    def test_selected_resources_reach_persistent_decision(self):
        self.live()
        offered = self.call(3)
        issued = self.call(4)
        self.assertEqual(issued["option"], offered["options"][0])
        self.assertEqual(issued["epoch"], offered["epoch"])
        restored = Application(self.path, configure, ACTIONS, REPLAY_ACTIONS)
        self.assertEqual(restored.dispatch(self.demo[6]["action"], self.demo[6]["data"])[0]["option"], issued["option"])

    def test_notice_propagates_to_preview_and_active_commitment(self):
        self.live()
        self.call(3)
        self.call(4)
        self.call(5)
        self.assertTrue(self.call(6)["review_required"])
        new = self.call(3, offer_id="another", as_of=self.at + 20)
        self.assertEqual(new["status"], "no_match")
        self.assertEqual(new["watermark"], 1)
        self.assertIn(self.notice["target"], [entry["id"] for entry in new["dropped"]])

    def test_old_epoch_requires_a_new_business_decision(self):
        self.live()
        self.call(3)
        self.call(0, revision="feed-b")
        self.call(1, revision="feed-b", expected_epoch=1)
        with self.assertRaises(ServiceError) as failure:
            self.call(4)
        self.assertEqual(failure.exception.code, "catalog_moved")
        self.assertEqual(self.app.dispatch("inspect-offer", {"offer_id": "offerA", "as_of": self.at})[0]["validity"],
                         "catalog_moved")

    def test_two_live_offers_are_checked_at_issue_time(self):
        self.live()
        self.call(3)
        self.call(3, offer_id="offerC")
        self.call(4)
        if EXCLUSIVE:
            with self.assertRaises(ServiceError) as failure:
                self.call(4, offer_id="offerC", commitment_id="decisionC")
            self.assertEqual(failure.exception.code, "resource_reserved")
            self.call(9)
            outcome = self.call(4, offer_id="offerC", commitment_id="decisionC", as_of=self.at + 30)
        else:
            outcome = self.call(4, offer_id="offerC", commitment_id="decisionC")
        self.assertTrue(outcome["active"])

    def test_failed_issue_leaves_no_commitment_or_business_audit(self):
        self.live()
        self.call(3)
        before = self.app.recent_actions()
        with self.assertRaises(ServiceError) as failure:
            self.call(4, option_id="not-offered")
        self.assertEqual(failure.exception.code, "option_unknown")
        self.assertEqual(self.app.recent_actions(), before)
        self.assertTrue(self.call(4)["active"])

    def test_later_clear_drives_recommendation_without_republishing_catalog(self):
        self.live()
        self.call(5)
        self.call(10)
        outcome = self.call(11)
        self.assertEqual((outcome["status"], outcome["watermark"], outcome["epoch"]), ("offered", 2, 1))
