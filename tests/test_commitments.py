"""Check durable handoffs, their event history and allocated resource windows."""
from service.domain import commitments
from service.errors import ServiceError
from tests.test_domain_workflow import EXCLUSIVE, Workbench


class CommitmentTests(Workbench):
    def setUp(self):
        super().setUp()
        self.live()
        self.offered = self.call(3)

    def test_repeated_commit_is_one_transition(self):
        issued = self.call(4)
        self.assertEqual(self.call(4), issued)
        inspected = self.call(6)
        self.assertEqual([event["kind"] for event in inspected["events"]], ["issued"])
        self.assertFalse(inspected["review_required"])

    def test_consumer_cannot_reissue_same_offer_under_different_decision(self):
        self.call(4)
        with self.assertRaises(ServiceError) as failure:
            self.call(4, commitment_id="unrelated")
        self.assertEqual(failure.exception.code, "offer_consumed")

    def test_withdrawals_release_every_resource_and_preserve_first_reason(self):
        self.call(4)
        self.call(9)
        self.call(9, as_of=self.at + 25, reason="重复撤销不覆盖原说明")
        checked = self.call(6, as_of=self.at + 26)
        self.assertFalse(checked["active"])
        self.assertEqual([event["kind"] for event in checked["events"]], ["issued", "withdrawn"])
        self.assertEqual(checked["events"][-1]["reason"], self.demo[9]["data"]["reason"])
        with self.app.storage.connection() as db:
            after = commitments.schedule(db, {"start_at": self.request["start_at"], "end_at": self.request["end_at"]})
        self.assertEqual(after["allocations"], [])

    def test_issue_window_has_no_allocations_after_its_exclusive_end(self):
        self.call(4)
        start, end = self.request["start_at"], self.request["end_at"]
        with self.app.storage.connection() as db:
            adjacent = commitments.schedule(db, {"start_at": end, "end_at": end + 100})
            inside = commitments.schedule(db, {"start_at": start, "end_at": end})
        self.assertEqual(adjacent["allocations"], [])
        resources = {item["resource"] for item in inside["allocations"]}
        self.assertEqual(resources, set(self.offered["options"][0]["resources"]) if EXCLUSIVE else set())

    def test_offer_expiry_boundary_rolls_back_rejected_write(self):
        exp = self.offered["expires_at"]
        with self.assertRaises(ServiceError) as failure:
            self.call(4, as_of=exp)
        self.assertEqual(failure.exception.code, "expired")
        with self.app.storage.connection() as db, self.assertRaises(ServiceError) as missing:
            commitments.get(db, self.selection["commitment_id"])
        self.assertEqual(missing.exception.code, "commitment_unknown")

    def test_inspection_checks_epoch_drift_for_an_existing_decision(self):
        self.call(4)
        self.call(0, revision="feed-b")
        self.call(1, revision="feed-b", expected_epoch=1)
        self.assertTrue(self.call(6)["review_required"])
