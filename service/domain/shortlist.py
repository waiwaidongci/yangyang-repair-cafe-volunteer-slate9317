"""Produce a reproducible, version-pinned list of recommendation options for a request."""
import json

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import availability, catalog


COMMON_FIELDS = ("offer_id", "as_of", "start_at", "end_at")
OFFER_SECONDS = 900


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS recommendation_offers (
            offer_id TEXT PRIMARY KEY,
            revision TEXT NOT NULL REFERENCES catalog_versions(revision),
            epoch INTEGER NOT NULL REFERENCES catalog_epochs(epoch),
            watermark INTEGER NOT NULL,
            created_at INTEGER NOT NULL,
            expires_at INTEGER NOT NULL,
            start_at INTEGER NOT NULL,
            end_at INTEGER NOT NULL,
            request_hash TEXT NOT NULL,
            details TEXT NOT NULL,
            options TEXT NOT NULL,
            dropped TEXT NOT NULL
        )
    """)


def load(db, identity):
    row = db.execute("SELECT * FROM recommendation_offers WHERE offer_id=?", (identity,)).fetchone()
    if not row:
        raise ServiceError(404, "offer_unknown", "No recommendation offer with this identifier")
    return row


def option(identity, resources, score, evidence, *, expiry=None):
    selected = list(resources)
    if not selected or len(selected) != len(set(selected)):
        raise ValueError("Recommendation options require distinct catalog resources")
    return {"id": identity, "resources": selected, "score": score, "evidence": evidence, "expiry": expiry}


def present(row):
    return {
        "offer_id": row["offer_id"], "revision": row["revision"], "epoch": row["epoch"],
        "watermark": row["watermark"], "as_of": row["created_at"], "expires_at": row["expires_at"],
        "start_at": row["start_at"], "end_at": row["end_at"],
        "options": json.loads(row["options"]), "dropped": json.loads(row["dropped"]),
        "status": "offered" if row["options"] != "[]" else "no_match",
    }


def status(db, row, at):
    if at < row["created_at"]:
        raise ValueError("Inspection cannot predate offer creation")
    if at >= row["expires_at"]:
        return "expired"
    active = catalog.current(db)
    if active["epoch"] != row["epoch"]:
        return "catalog_moved"
    if availability.watermark(db) != row["watermark"]:
        return "notices_changed"
    return "current"


def assemble(db, data, rules, occupied):
    catalog.exact(data, (*COMMON_FIELDS, *rules.REQUIRED), rules.OPTIONAL)
    identity = catalog.identifier(data["offer_id"], "offer_id")
    as_of = availability.clock(data["as_of"], "as_of")
    interval = availability.window(data["start_at"], data["end_at"])
    if as_of > interval.start:
        raise ValueError("The requested window starts before the recommendation time")
    query = rules.query({key: value for key, value in data.items() if key not in COMMON_FIELDS})
    context = catalog.current(db)
    watermark = availability.watermark(db)
    checksum = payload_hash(data)
    previous = db.execute("SELECT * FROM recommendation_offers WHERE offer_id=?", (identity,)).fetchone()
    if previous:
        if previous["request_hash"] != checksum:
            raise ServiceError(409, "offer_conflict", "Offer identifier already names a different request")
        if status(db, previous, as_of) != "current":
            raise ServiceError(409, "offer_stale", "Use a new identifier to request a live recommendation")
        # Issuance state also participates when a matching retry can still display the saved options.
        busy = occupied(db, interval) if rules.EXCLUSIVE else set()
        if any(busy.intersection(item["resources"]) for item in json.loads(previous["options"])):
            raise ServiceError(409, "offer_stale", "Availability changed for an option in this offer")
        return present(previous)

    blocks = availability.blockers(db, interval, as_of)
    busy = occupied(db, interval) if rules.EXCLUSIVE else set()
    candidates, dropped = [], []
    for item in catalog.records(db, context["revision"]):
        if item["id"] in blocks:
            dropped.append({"id": item["id"], "reason": "notice", "windows": blocks[item["id"]]})
        elif item["id"] in busy:
            dropped.append({"id": item["id"], "reason": "reserved"})
        else:
            rejection = rules.exclude(item, query, interval, as_of)
            if rejection:
                dropped.append({"id": item["id"], "reason": rejection})
            else:
                candidates.append(item)
    options = rules.rank(candidates, query, interval, as_of)
    valid = {candidate["id"] for candidate in candidates}
    for item in options:
        if not valid.issuperset(item["resources"]):
            raise RuntimeError("Ranking emitted an unknown or excluded resource")
    ids = {item["id"] for item in options}
    if len(ids) != len(options):
        raise RuntimeError("Ranking emitted duplicate option identifiers")
    expiry = min(as_of + OFFER_SECONDS, interval.start + 1)
    db.execute("""
        INSERT INTO recommendation_offers VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (identity, context["revision"], context["epoch"], watermark, as_of, expiry, interval.start,
          interval.end, checksum, encode(query), encode(options), encode(dropped)))
    return present(load(db, identity))


def inspect(db, data):
    catalog.exact(data, ("offer_id", "as_of"))
    identity = catalog.identifier(data["offer_id"], "offer_id")
    row = load(db, identity)
    as_of = availability.clock(data["as_of"], "as_of")
    return present(row) | {"validity": status(db, row, as_of), "query": json.loads(row["details"])}


def recent(db, data):
    catalog.exact(data, ("as_of",), ("limit", "before"))
    as_of = availability.clock(data["as_of"], "as_of")
    before = availability.clock(data.get("before", as_of), "before")
    limit = catalog.integer(data.get("limit", 15), "limit", 1, 50)
    rows = db.execute("""
        SELECT * FROM recommendation_offers WHERE created_at <= ? AND created_at <= ?
        ORDER BY created_at DESC, offer_id LIMIT ?
    """, (as_of, before, limit))
    return {"as_of": as_of, "offers": [
        {"offer_id": row["offer_id"], "epoch": row["epoch"], "revision": row["revision"],
         "validity": status(db, row, as_of), "option_count": len(json.loads(row["options"])),
         "start_at": row["start_at"], "end_at": row["end_at"], "created_at": row["created_at"]}
        for row in rows
    ]}
