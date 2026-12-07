"""Bind catalog publication, live recommendations and downstream decisions."""
from . import availability, catalog, commitments, shortlist
from . import mentor_roster as rules


def configure(db):
    catalog.configure(db)
    availability.configure(db)
    shortlist.configure(db)
    commitments.configure(db)


def stage(db, data):
    return catalog.stage(db, data, rules.normalize)


def recommend(db, data):
    return shortlist.assemble(db, data, rules, commitments.occupied)


def issue(db, data):
    return commitments.issue(db, data, rules)


ACTIONS = {
    "stage-volunteer-roster": stage,
    "publish-volunteer-roster": catalog.activate,
    "catalog-history": catalog.overview,
    "post-volunteer-absence": availability.post,
    "notice-history": availability.history,
    "inspect-availability": availability.impact,
    "recommend-repair-team": recommend,
    "inspect-offer": shortlist.inspect,
    "list-recent-offers": shortlist.recent,
    "dispatch-repair-team": issue,
    "inspect-repair-dispatch": commitments.inspect,
    "cancel-repair-dispatch": commitments.withdraw,
    "list-occupied-resources": commitments.schedule,
    **rules.ACTIONS,
}
# Mutable recommendations and live decisions always recheck upstream state.
REPLAY_ACTIONS = set()
