"""Issue durable decisions and guard exclusive allocations in the same SQLite transaction."""
import json

from ..codec import encode
from ..errors import ServiceError
from . import availability, catalog, shortlist


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS recommendation_commitments (
            commitment_id TEXT PRIMARY KEY,
            offer_id TEXT NOT NULL UNIQUE REFERENCES recommendation_offers(offer_id),
            option_id TEXT NOT NULL,
            payload TEXT NOT NULL,
            issued_at INTEGER NOT NULL,
            active INTEGER NOT NULL CHECK (active IN (0, 1)),
            last_at INTEGER NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS commitment_resources (
            commitment_id TEXT NOT NULL REFERENCES recommendation_commitments(commitment_id),
            resource TEXT NOT NULL,
            start_at INTEGER NOT NULL,
            end_at INTEGER NOT NULL CHECK (start_at < end_at),
            PRIMARY KEY (commitment_id, resource)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS commitment_events (
            sequence INTEGER PRIMARY KEY,
            commitment_id TEXT NOT NULL REFERENCES recommendation_commitments(commitment_id),
            occurred_at INTEGER NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('issued', 'withdrawn')),
            reason TEXT NOT NULL
        )
    """)


def occupied(db, window):
    rows = db.execute("""
        SELECT DISTINCT r.resource FROM commitment_resources r
        JOIN recommendation_commitments c ON c.commitment_id = r.commitment_id
        WHERE c.active = 1 AND r.start_at < ? AND r.end_at > ?
    """, (window.end, window.start))
    return {row[0] for row in rows}


def get(db, identity):
    row = db.execute("SELECT * FROM recommendation_commitments WHERE commitment_id=?", (identity,)).fetchone()
    if not row:
        raise ServiceError(404, "commitment_unknown", "No commitment with this identifier")
    return row


def present(row, offer):
    return {"commitment_id": row["commitment_id"], "offer_id": row["offer_id"],
            "active": bool(row["active"]), "option": json.loads(row["payload"]),
            "issued_at": row["issued_at"], "last_at": row["last_at"],
            "revision": offer["revision"], "epoch": offer["epoch"], "watermark": offer["watermark"]}


def issue(db, data, rules):
    catalog.exact(data, ("commitment_id", "offer_id", "option_id", "as_of"),
                  ("attestation",) if hasattr(rules, "attest") else ())
    identity = catalog.identifier(data["commitment_id"], "commitment_id")
    offer_id = catalog.identifier(data["offer_id"], "offer_id")
    as_of = availability.clock(data["as_of"], "as_of")
    selection = data["option_id"]
    if not isinstance(selection, str) or not 1 <= len(selection) <= 240:
        raise ValueError("option_id must identify a recommendation option")
    offer = shortlist.load(db, offer_id)
    validity = shortlist.status(db, offer, as_of)
    if validity != "current":
        raise ServiceError(409, validity, "Request a fresh offer before issuing a commitment")
    option = next((item for item in json.loads(offer["options"]) if item["id"] == selection), None)
    if option is None:
        raise ServiceError(422, "option_unknown", "The requested option was not offered")
    if option["expiry"] is not None and as_of >= option["expiry"]:
        raise ServiceError(409, "option_expired", "The supporting observation or license expired")
    if hasattr(rules, "attest"):
        option["evidence"].update(rules.attest(option, data))
    span = availability.Window(offer["start_at"], offer["end_at"])
    if set(option["resources"]).intersection(availability.blockers(db, span, as_of)):
        raise ServiceError(409, "resource_blocked", "The offer includes a resource with a now-effective notice")
    prior = db.execute("SELECT * FROM recommendation_commitments WHERE offer_id=?", (offer_id,)).fetchone()
    if prior:
        if (prior["commitment_id"], prior["option_id"], prior["issued_at"]) != (identity, selection, as_of):
            raise ServiceError(409, "offer_consumed", "The offer has already been used")
        if encode(option) != prior["payload"]:
            raise ServiceError(409, "attestation_conflict", "The prior decision was issued with different evidence")
        return present(prior, offer)
    if rules.EXCLUSIVE and occupied(db, span).intersection(option["resources"]):
        raise ServiceError(409, "resource_reserved", "Another live commitment overlaps the requested window")
    db.execute("INSERT INTO recommendation_commitments VALUES (?, ?, ?, ?, ?, 1, ?)",
               (identity, offer_id, selection, encode(option), as_of, as_of))
    if rules.EXCLUSIVE:
        db.executemany("INSERT INTO commitment_resources VALUES (?, ?, ?, ?)",
                       [(identity, item, span.start, span.end) for item in option["resources"]])
    db.execute("INSERT INTO commitment_events(commitment_id, occurred_at, kind, reason) VALUES (?, ?, 'issued', '')",
               (identity, as_of))
    return present(get(db, identity), offer)


def withdraw(db, data):
    catalog.exact(data, ("commitment_id", "as_of", "reason"))
    identity = catalog.identifier(data["commitment_id"], "commitment_id")
    as_of = availability.clock(data["as_of"], "as_of")
    reason = data["reason"]
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 180:
        raise ValueError("Cancellation reason must be a nonempty string up to 180 characters")
    commitment = get(db, identity)
    if as_of < commitment["last_at"]:
        raise ServiceError(409, "clock_conflict", "Cancellation predates the last commitment transition")
    if commitment["active"]:
        db.execute("UPDATE recommendation_commitments SET active=0, last_at=? WHERE commitment_id=?",
                   (as_of, identity))
        db.execute("""
            INSERT INTO commitment_events(commitment_id, occurred_at, kind, reason)
            VALUES (?, ?, 'withdrawn', ?)
        """, (identity, as_of, reason))
    return present(get(db, identity), shortlist.load(db, commitment["offer_id"]))


def inspect(db, data):
    catalog.exact(data, ("commitment_id", "as_of"))
    identity = catalog.identifier(data["commitment_id"], "commitment_id")
    as_of = availability.clock(data["as_of"], "as_of")
    row = get(db, identity)
    if as_of < row["last_at"]:
        raise ValueError("Inspection predates the most recent commitment transition")
    offer = shortlist.load(db, row["offer_id"])
    history = db.execute("""
        SELECT occurred_at, kind, reason FROM commitment_events WHERE commitment_id=? ORDER BY sequence
    """, (identity,))
    span = availability.Window(offer["start_at"], offer["end_at"])
    live_blocks = availability.blockers(db, span, as_of)
    selected = json.loads(row["payload"])
    impediments = sorted(set(selected["resources"]).intersection(live_blocks))
    current = catalog.current(db)
    return present(row, offer) | {"events": [dict(event) for event in history], "impediments": impediments,
                                  "review_required": bool(impediments) or current["epoch"] != offer["epoch"]}


def schedule(db, data):
    catalog.exact(data, ("start_at", "end_at"), ("resource",))
    span = availability.window(data["start_at"], data["end_at"])
    filter_value = data.get("resource")
    if filter_value is not None:
        filter_value = catalog.identifier(filter_value, "resource")
    rows = db.execute("""
        SELECT c.commitment_id, r.resource, r.start_at, r.end_at, c.issued_at
        FROM commitment_resources r JOIN recommendation_commitments c USING(commitment_id)
        WHERE c.active=1 AND r.start_at < ? AND r.end_at > ? AND (? IS NULL OR r.resource = ?)
        ORDER BY r.start_at, r.resource, c.commitment_id
    """, (span.end, span.start, filter_value, filter_value))
    return {"start_at": span.start, "end_at": span.end, "allocations": [dict(row) for row in rows]}
