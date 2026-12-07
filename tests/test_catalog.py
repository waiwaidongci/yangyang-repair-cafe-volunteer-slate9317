"""Verify source quarantine, immutability and catalog activation history."""
from copy import deepcopy

from service.domain import catalog
from service.errors import ServiceError
from tests.test_domain_workflow import Workbench


class CatalogTests(Workbench):
    def test_empty_pointer_is_forward_compatible_with_first_release(self):
        with self.app.storage.connection() as db:
            self.assertEqual(catalog.current(db, required=False), {"epoch": 0, "revision": None})
            with self.assertRaises(ServiceError) as failure:
                catalog.current(db)
        self.assertEqual(failure.exception.code, "catalog_unavailable")

    def test_seed_retries_preserve_the_stored_digest_and_row_count(self):
        first, repeated = self.call(0), self.call(0)
        self.assertEqual(first, repeated)
        self.assertEqual(first["quarantined"], 1)
        self.assertEqual(first["issues"][0]["row"], len(self.feed["records"]) - 1)
        with self.app.storage.connection() as db:
            self.assertEqual(len(catalog.records(db, "feed-a")), first["accepted"])
            self.assertEqual(len(catalog.overview(db, {})["revisions"]), 1)

    def test_duplicate_source_ids_are_rejected_atomically(self):
        duplicated = deepcopy(self.feed["records"])
        duplicated.append(duplicated[0])
        with self.assertRaises(ServiceError) as failure:
            self.call(0, records=duplicated)
        self.assertEqual(failure.exception.code, "duplicate_record")
        self.assertEqual(self.app.dispatch("catalog-history", {})[0]["revisions"], [])

    def test_revision_id_cannot_be_reused_for_a_different_source(self):
        self.call(0)
        with self.assertRaises(ServiceError) as failure:
            self.call(0, records=list(reversed(self.feed["records"])))
        self.assertEqual(failure.exception.code, "catalog_revision_conflict")

    def test_restore_creates_new_epoch_and_same_release_can_be_retried(self):
        self.live()
        self.assertEqual(self.call(1, expected_epoch=1)["epoch"], 1)
        self.call(0, revision="feed-b")
        self.call(1, revision="feed-b", expected_epoch=1)
        restored = self.call(1, expected_epoch=2)
        self.assertEqual((restored["revision"], restored["epoch"]), ("feed-a", 3))
        with self.assertRaises(ServiceError) as stale:
            self.call(1, revision="feed-b", expected_epoch=1)
        self.assertEqual(stale.exception.code, "epoch_conflict")

    def test_payload_helpers_reject_case_collisions_and_boolean_numeric_aliases(self):
        with self.assertRaisesRegex(ValueError, "duplicate"):
            catalog.words(["A", "a"], "classes")
        with self.assertRaisesRegex(ValueError, "integer"):
            catalog.integer(True, "expected_epoch", 0, 5)
        with self.assertRaisesRegex(ValueError, "unexpected fields"):
            catalog.exact({"region": "CA", "junk": 1}, ("region",))
