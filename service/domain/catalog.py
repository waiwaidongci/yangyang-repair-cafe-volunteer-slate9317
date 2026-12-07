"""Stage immutable source revisions and switch the online catalog with compare-and-swap."""
import json
import re

from ..codec import encode, payload_hash
from ..errors import ServiceError

IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,47}\Z")


def identifier(value, label):
    if not isinstance(value, str) or IDENTIFIER.fullmatch(value) is None:
        raise ValueError(f"{label} must be a 1–48 character identifier")
    return value


def integer(value, name, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be an integer in [{minimum}, {maximum}]")
    return value


def words(value, label, maximum=16):
    if not isinstance(value, list) or not value or len(value) > maximum:
        raise ValueError(f"{label} must be a nonempty list of at most {maximum} identifiers")
    normalized = [identifier(item, label).casefold() for item in value]
    if len(set(normalized)) != len(normalized):
        raise ValueError(f"{label} includes duplicate values")
    return sorted(normalized)


def exact(data, required, optional=()):
    if not isinstance(data, dict):
        raise ValueError("Expected an object")
    missing = set(required).difference(data)
    extra = set(data).difference(required, optional)
    if missing or extra:
        raise ValueError(f"Missing fields {sorted(missing)}; unexpected fields {sorted(extra)}")


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS catalog_versions (
            revision TEXT PRIMARY KEY,
            checksum TEXT NOT NULL,
            issues TEXT NOT NULL,
            row_count INTEGER NOT NULL CHECK (row_count > 0)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS catalog_records (
            revision TEXT NOT NULL REFERENCES catalog_versions(revision),
            record_id TEXT NOT NULL,
            payload TEXT NOT NULL,
            PRIMARY KEY(revision, record_id)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS catalog_epochs (
            epoch INTEGER PRIMARY KEY,
            revision TEXT NOT NULL REFERENCES catalog_versions(revision),
            previous TEXT REFERENCES catalog_versions(revision)
        )
    """)


def current(db, *, required=True):
    row = db.execute("SELECT epoch, revision FROM catalog_epochs ORDER BY epoch DESC LIMIT 1").fetchone()
    if row:
        return dict(row)
    if required:
        raise ServiceError(409, "catalog_unavailable", "Activate a catalog revision before requesting recommendations")
    return {"epoch": 0, "revision": None}


def stage(db, data, normalize):
    exact(data, ("revision", "records"))
    revision = identifier(data["revision"], "revision")
    raw = data["records"]
    if not isinstance(raw, list) or not 1 <= len(raw) <= 80:
        raise ValueError("records must be an array of 1 to 80 catalog rows")
    accepted = {}
    issues = []
    seen = set()
    for index, item in enumerate(raw):
        try:
            if not isinstance(item, dict):
                raise ValueError("record must be an object")
            record_id = identifier(item.get("id"), "id")
            if record_id in seen:
                raise ServiceError(422, "duplicate_record", f"Duplicate catalog identifier {record_id}")
            seen.add(record_id)
            record = normalize(item)
            accepted[record_id] = record
        except (ValueError, TypeError, KeyError) as exc:
            issues.append({"row": index, "reason": str(exc)})
    if not accepted:
        raise ServiceError(422, "empty_catalog", "No usable catalog records after validation")
    checksum = payload_hash(raw)
    old = db.execute("SELECT checksum FROM catalog_versions WHERE revision=?", (revision,)).fetchone()
    if old and old["checksum"] != checksum:
        raise ServiceError(409, "catalog_revision_conflict", "Revision already names different source rows")
    if not old:
        db.execute("INSERT INTO catalog_versions VALUES (?, ?, ?, ?)",
                   (revision, checksum, encode(issues), len(accepted)))
        db.executemany("INSERT INTO catalog_records VALUES (?, ?, ?)",
                       [(revision, identity, encode(payload)) for identity, payload in sorted(accepted.items())])
    return {"revision": revision, "accepted": len(accepted), "quarantined": len(issues), "issues": issues,
            "checksum": checksum}


def activate(db, data):
    exact(data, ("revision", "expected_epoch"))
    revision = identifier(data["revision"], "revision")
    expected = integer(data["expected_epoch"], "expected_epoch", 0, 2 ** 62)
    before = current(db, required=False)
    if before["epoch"] != expected:
        raise ServiceError(409, "epoch_conflict", "Catalog changed since the operator reviewed it")
    count = db.execute("SELECT row_count FROM catalog_versions WHERE revision=?", (revision,)).fetchone()
    if not count:
        raise ServiceError(404, "unknown_revision", "Stage the requested revision before activating it")
    if before["revision"] == revision:
        return before | {"records": count[0]}
    epoch = before["epoch"] + 1
    db.execute("INSERT INTO catalog_epochs VALUES (?, ?, ?)", (epoch, revision, before["revision"]))
    return {"epoch": epoch, "revision": revision, "records": count[0]}


def records(db, revision):
    rows = db.execute("SELECT payload FROM catalog_records WHERE revision=? ORDER BY record_id", (revision,))
    return [json.loads(row[0]) for row in rows]


def overview(db, data):
    exact(data, (), ("limit",))
    limit = integer(data.get("limit", 20), "limit", 1, 80)
    rows = db.execute("""
        SELECT v.revision, v.row_count AS accepted, v.issues, v.checksum, MAX(e.epoch) AS last_epoch
        FROM catalog_versions v LEFT JOIN catalog_epochs e ON e.revision = v.revision
        GROUP BY v.revision
        ORDER BY last_epoch IS NULL, last_epoch DESC, v.revision
        LIMIT ?
    """, (limit,))
    return {"active": current(db, required=False),
            "revisions": [dict(row) | {"issues": json.loads(row["issues"])} for row in rows]}
