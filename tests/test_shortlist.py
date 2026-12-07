"""Validate reproducibility, expiry and diagnostics of online recommendation offers."""
from service.domain import shortlist
from service.errors import ServiceError
from tests.test_domain_workflow import Workbench


class ShortlistTests(Workbench):
    def test_catalog_must_be_published_before_an_offer(self):
        self.call(0)
        with self.assertRaises(ServiceError) as failure:
            self.call(3)
        self.assertEqual(failure.exception.code, "catalog_unavailable")

    def test_repeated_offer_keeps_its_snapshot_and_accepts_same_request(self):
        self.live()
        initial = self.call(3)
        self.assertEqual(self.call(3), initial)
        self.assertGreater(initial["expires_at"], self.at)
        with self.app.storage.connection() as db:
            row = shortlist.load(db, self.request["offer_id"])
            self.assertEqual(shortlist.present(row), initial)
            self.assertEqual(shortlist.status(db, row, self.at), "current")

    def test_offer_identifier_cannot_overwrite_a_different_request(self):
        self.live()
        self.call(3)
        with self.assertRaises(ServiceError) as failure:
            self.call(3, end_at=self.request["end_at"] - 60)
        self.assertEqual(failure.exception.code, "offer_conflict")

    def test_expiry_includes_boundary_second_and_history_retains_result(self):
        self.live()
        response = self.call(3)
        end = response["expires_at"]
        with self.app.storage.connection() as db:
            row = shortlist.load(db, self.request["offer_id"])
            self.assertEqual(shortlist.status(db, row, end - 1), "current")
            self.assertEqual(shortlist.status(db, row, end), "expired")
            history = shortlist.recent(db, {"as_of": end, "limit": 1})["offers"]
        self.assertEqual(history[0]["validity"], "expired")
        self.assertGreater(history[0]["option_count"], 0)

    def test_notice_update_makes_cached_offer_ineligible_for_retry(self):
        self.live()
        self.call(3)
        self.call(5)
        with self.assertRaises(ServiceError) as failure:
            self.call(3)
        self.assertEqual(failure.exception.code, "offer_stale")

    def test_option_requires_unique_nonempty_resources(self):
        for resources in ([], ["duplicate", "duplicate"]):
            with self.subTest(resources=resources), self.assertRaises(ValueError):
                shortlist.option("x", resources, 5, {})
