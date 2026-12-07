"""Check ordering and intersection of operational time-window notices."""
from service.domain import availability
from service.errors import ServiceError
from tests.test_domain_workflow import Workbench


class AvailabilityTests(Workbench):
    def test_repeat_delivery_is_idempotent_and_payload_conflicts_fail(self):
        self.assertEqual(self.call(5), self.call(5))
        with self.assertRaises(ServiceError) as failure:
            self.call(5, reason="描述发生变化")
        self.assertEqual(failure.exception.code, "notice_conflict")
        with self.app.storage.connection() as db:
            self.assertEqual(availability.watermark(db), 1)

    def test_missing_sequence_does_not_move_blockers(self):
        with self.assertRaises(ServiceError) as failure:
            self.call(5, sequence=2)
        self.assertEqual(failure.exception.code, "notice_gap")
        with self.app.storage.connection() as db:
            self.assertEqual(availability.watermark(db), 0)

    def test_notice_excluded_until_known_and_half_open_end(self):
        self.call(5)
        start, end = self.notice["start_at"], self.notice["end_at"]
        with self.app.storage.connection() as db:
            self.assertEqual(availability.blockers(db, availability.Window(start, end), self.at), {})
            self.assertFalse(availability.blockers(db, availability.Window(end, end + 60), self.at + 30))
            self.assertTrue(availability.blockers(db, availability.Window(start, end), self.at + 30))
            self.assertFalse(availability.Window(start, end).overlaps(availability.Window(end, end + 60)))

    def test_middle_clear_split_preserves_both_blocked_edges(self):
        self.call(5)
        start, end = self.notice["start_at"], self.notice["end_at"]
        self.call(10, start_at=start + 1, end_at=end - 1)
        with self.app.storage.connection() as db:
            windows = availability.blockers(db, availability.Window(start, end), self.at + 40)[self.notice["target"]]
        self.assertEqual([(item["start_at"], item["end_at"]) for item in windows], [(start, start + 1), (end - 1, end)])

    def test_targeted_impact_explains_blocked_window(self):
        self.call(5)
        data = {"as_of": self.at + 20, "start_at": self.notice["start_at"], "end_at": self.notice["end_at"],
                "targets": [self.notice["target"]]}
        with self.app.storage.connection() as db:
            impact = availability.impact(db, data)
            ignored = availability.impact(db, data | {"targets": ["other"]})
        self.assertEqual(impact["blocked_targets"], 1)
        self.assertEqual(ignored["blocked"], {})

    def test_clock_cannot_revert_for_new_sequence(self):
        self.call(5)
        with self.assertRaises(ServiceError) as failure:
            self.call(10, noticed_at=self.at)
        self.assertEqual(failure.exception.code, "notice_clock")
