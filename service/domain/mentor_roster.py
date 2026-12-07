"""Match a novice and one compatible mentor to a visit without overlapping commitments."""
from itertools import product

from . import availability, catalog, shortlist

REQUIRED = ("tasks", "site", "minimum_mentor_level", "visitor_language")
OPTIONAL = ("allow_mentor_only", "limit")
EXCLUSIVE = True
FIELDS = ("id", "site", "role", "tasks", "languages", "certification", "available_from", "available_to",
          "last_confirmed", "max_load", "load", "trainee_for")
MAX_CONFIRM_AGE = 4 * 3600


def normalize(row):
    catalog.exact(row, FIELDS)
    role = row["role"]
    if role not in ("mentor", "novice"):
        raise ValueError("role must be mentor or novice")
    certified = catalog.integer(row["certification"], "certification", 0, 5)
    if (role == "mentor" and certified < 2) or (role == "novice" and certified >= 2):
        raise ValueError("certification must agree with role")
    maximum = catalog.integer(row["max_load"], "max_load", 1, 12)
    trainees = row["trainee_for"]
    if role == "mentor" and trainees != []:
        raise ValueError("Only novices declare current training topics")
    if role == "novice":
        trainees = catalog.words(trainees, "trainee_for")
    slot = availability.window(row["available_from"], row["available_to"])
    return {"id": catalog.identifier(row["id"], "id"), "site": catalog.identifier(row["site"], "site").lower(),
            "role": role, "tasks": catalog.words(row["tasks"], "tasks"), "certification": certified,
            "languages": catalog.words(row["languages"], "languages"), "trainee_for": trainees,
            "available_from": slot.start, "available_to": slot.end,
            "last_confirmed": availability.clock(row["last_confirmed"], "last_confirmed"),
            "max_load": maximum, "load": catalog.integer(row["load"], "load", 0, maximum)}


def query(data):
    mentor_only = data.get("allow_mentor_only", False)
    if type(mentor_only) is not bool:
        raise ValueError("allow_mentor_only must be a boolean")
    return {"tasks": catalog.words(data["tasks"], "tasks", 6), "allow_mentor_only": mentor_only,
            "site": catalog.identifier(data["site"], "site").lower(),
            "visitor_language": catalog.identifier(data["visitor_language"], "visitor_language").lower(),
            "minimum_mentor_level": catalog.integer(data["minimum_mentor_level"], "minimum_mentor_level", 2, 5),
            "limit": catalog.integer(data.get("limit", 4), "limit", 1, 10)}


def exclude(row, request, span, as_of):
    if row["site"] != request["site"]:
        return "different_clinic"
    if not row["available_from"] <= span.start < span.end <= row["available_to"]:
        return "shift_overlap"
    if row["load"] == row["max_load"]:
        return "volunteer_at_capacity"
    age = as_of - row["last_confirmed"]
    if not 0 <= age <= MAX_CONFIRM_AGE:
        return "presence_unconfirmed"
    if row["role"] == "mentor":
        if row["certification"] < request["minimum_mentor_level"]:
            return "mentor_level"
        if request["visitor_language"] not in row["languages"]:
            return "visitor_language"
        if not set(row["tasks"]).issuperset(request["tasks"]):
            return "mentor_cannot_cover_all_tasks"
    if not set(row["tasks"]).intersection(request["tasks"]):
        return "unrelated_skills"
    return None


def partnership(mentor, novice, request):
    common_language = sorted(set(mentor["languages"]).intersection(novice["languages"]))
    training = sorted(set(mentor["tasks"]).intersection(novice["trainee_for"], request["tasks"]))
    if not common_language or not training:
        return None
    skill_coverage = sorted(set(novice["tasks"]).intersection(request["tasks"]))
    extra = max(0, mentor["certification"] - request["minimum_mentor_level"])
    slack = mentor["max_load"] - mentor["load"] + novice["max_load"] - novice["load"]
    options = {"mentor_id": mentor["id"], "novice_id": novice["id"], "supervised_topics": training,
               "communicate_in": common_language[0], "novice_tasks": skill_coverage, "mode": "paired"}
    expiry = min(person["last_confirmed"] for person in (mentor, novice)) + MAX_CONFIRM_AGE + 1
    score = 100 + len(training) * 30 + len(skill_coverage) * 10 + extra * 3 + slack
    identity = f"{mentor['id']}+{novice['id']}"
    return shortlist.option(identity, [mentor["id"], novice["id"]], score, options, expiry=expiry)


def rank(rows, request, span, as_of):
    mentors = [row for row in rows if row["role"] == "mentor"]
    novices = [row for row in rows if row["role"] == "novice"]
    options = [pair for mentor, novice in product(mentors, novices)
               if (pair := partnership(mentor, novice, request)) is not None]
    if not options and request["allow_mentor_only"]:
        for row in mentors:
            evidence = {"mentor_id": row["id"], "novice_id": None, "supervised_topics": [],
                        "mode": "mentor_only", "covered_tasks": request["tasks"]}
            score = row["certification"] * 8 + row["max_load"] - row["load"]
            options.append(shortlist.option(row["id"], [row["id"]], score, evidence,
                                           expiry=row["last_confirmed"] + MAX_CONFIRM_AGE + 1))
    return sorted(options, key=lambda pair: (-pair["score"], pair["id"]))[:request["limit"]]


def capacity_report(db, data):
    catalog.exact(data, ("site", "as_of"))
    site = catalog.identifier(data["site"], "site").lower()
    as_of = availability.clock(data["as_of"], "as_of")
    active = catalog.current(db)
    by_role = {}
    for row in catalog.records(db, active["revision"]):
        if row["site"] != site or not row["available_from"] <= as_of < row["available_to"]:
            continue
        remaining = by_role.setdefault(row["role"], {"confirmed": 0, "unconfirmed": 0, "capacity_left": 0})
        if 0 <= as_of - row["last_confirmed"] <= MAX_CONFIRM_AGE:
            remaining["confirmed"] += 1
            remaining["capacity_left"] += row["max_load"] - row["load"]
        else:
            remaining["unconfirmed"] += 1
    return active | {"site": site, "by_role": by_role}


ACTIONS = {"inspect-repair-roster-capacity": capacity_report}


def training_coverage(db, data):
    catalog.exact(data, (*REQUIRED, "start_at", "end_at", "as_of"), OPTIONAL)
    request = query({key: data[key] for key in (*REQUIRED, *OPTIONAL) if key in data})
    as_of = availability.clock(data["as_of"], "as_of")
    span = availability.window(data["start_at"], data["end_at"])
    active = catalog.current(db)
    blocked = availability.blockers(db, span, as_of)
    from .commitments import occupied
    taken = occupied(db, span)
    rows = [row for row in catalog.records(db, active["revision"])
            if row["id"] not in blocked and row["id"] not in taken and not exclude(row, request, span, as_of)]
    mentors = [row for row in rows if row["role"] == "mentor"]
    novices = [row for row in rows if row["role"] == "novice"]
    by_topic = {name: [] for name in request["tasks"]}
    for mentor, novice in product(mentors, novices):
        team = partnership(mentor, novice, request)
        if team is None:
            continue
        for topic in team["evidence"]["supervised_topics"]:
            by_topic[topic].append({"mentor": mentor["id"], "novice": novice["id"]})
    return active | {"by_topic": by_topic, "uncovered": [topic for topic, pairs in by_topic.items() if not pairs]}


ACTIONS["inspect-mentorship-coverage"] = training_coverage
