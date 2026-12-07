"""Verify mentor qualification, cooperative language and capacity constraints."""
from service.domain import mentor_roster
from service.domain.availability import Window
from tests.test_domain_workflow import Workbench


class MentorRosterTests(Workbench):
    def setUp(self):
        super().setUp()
        self.members = [mentor_roster.normalize(row) for row in self.feed["records"][:4]]
        self.query = mentor_roster.query({name: self.request[name] for name in (*mentor_roster.REQUIRED, "allow_mentor_only")})
        self.span = Window(self.request["start_at"], self.request["end_at"])

    def test_training_match_reports_mentor_topics_and_shared_language(self):
        mentor, novice, _, _ = self.members
        joint = mentor_roster.partnership(mentor, novice, self.query)
        self.assertEqual(joint["resources"], ["lin-mentor", "vale-novice"])
        self.assertEqual(joint["evidence"]["communicate_in"], "en")
        self.assertEqual(joint["evidence"]["supervised_topics"], ["slider"])

    def test_shared_language_and_mentorship_topic_are_independent_gates(self):
        mentor, novice, _, isolated = self.members
        self.assertIsNone(mentor_roster.partnership(mentor, isolated, self.query))
        self.assertIsNone(mentor_roster.partnership(mentor, novice | {"trainee_for": ["hinge"]}, self.query))

    def test_absent_and_maxed_out_members_are_filtered(self):
        mentor, novice, stale, _ = self.members
        self.assertEqual(mentor_roster.exclude(stale, self.query, self.span, self.at), "presence_unconfirmed")
        self.assertEqual(mentor_roster.exclude(mentor | {"load": mentor["max_load"]}, self.query, self.span, self.at),
                         "volunteer_at_capacity")

    def test_exact_window_boundary_covers_visit_but_one_second_short_does_not(self):
        mentor = self.members[0]
        self.assertIsNone(mentor_roster.exclude(mentor | {"available_to": self.span.end}, self.query, self.span, self.at))
        self.assertEqual(mentor_roster.exclude(mentor | {"available_to": self.span.end - 1}, self.query, self.span, self.at),
                         "shift_overlap")

    def test_fallback_requires_opt_in_and_only_runs_without_a_pair(self):
        mentor, novice, _, _ = self.members
        self.assertFalse(mentor_roster.rank([mentor], self.query, self.span, self.at))
        mode = self.query | {"allow_mentor_only": True}
        self.assertEqual(mentor_roster.rank([mentor], mode, self.span, self.at)[0]["evidence"]["mode"], "mentor_only")
        self.assertEqual(len(mentor_roster.rank([mentor, novice], mode, self.span, self.at)), 1)
        self.assertEqual(mentor_roster.rank([mentor, novice], mode, self.span, self.at)[0]["evidence"]["mode"], "paired")

    def test_mentor_must_alone_be_qualified_for_the_entire_job(self):
        mentor = self.members[0] | {"tasks": ["patch"]}
        self.assertEqual(mentor_roster.exclude(mentor, self.query, self.span, self.at), "mentor_cannot_cover_all_tasks")
        with self.assertRaisesRegex(ValueError, "certification"):
            mentor_roster.normalize(self.feed["records"][-1])
