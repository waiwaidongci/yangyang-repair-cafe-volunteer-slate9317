"""Track time-bounded holds and release notices without losing their delivery order."""
from dataclasses import dataclass

from ..errors import ServiceError
from .catalog import exact, identifier, integer

LAST_SECOND = 4102444799  # 2099-12-31T23:59:59Z
MAX_WINDOW = 90 * 24 * 3600


@dataclass(frozen=True)
class Window:
    start: int
    end: int

    def overlaps(self, other):
        return self.start < other.end and other.start < self.end


def clock(value, name):
    return integer(value, name, 0, LAST_SECOND)


def window(start, end):
    first = clock(start, "start_at")
    last = clock(end, "end_at")
    if not 0 < last - first <= MAX_WINDOW:
        raise ValueError("The end must follow the start by at most 90 days")
    return Window(first, last)


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS availability_notices (
            watermark INTEGER PRIMARY KEY,
            target TEXT NOT NULL,
            sequence INTEGER NOT NULL,
            disposition TEXT NOT NULL CHECK (disposition IN ('blocked', 'clear')),
            reason TEXT NOT NULL,
            noticed_at INTEGER NOT NULL,
            start_at INTEGER NOT NULL,
            end_at INTEGER NOT NULL CHECK (start_at < end_at),
            UNIQUE (target, sequence)
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS availability_window
        ON availability_notices(target, start_at, end_at, noticed_at)
    """)


def watermark(db):
    return db.execute("SELECT COALESCE(MAX(watermark), 0) FROM availability_notices").fetchone()[0]


def post(db, data):
    exact(data, ("target", "sequence", "disposition", "reason", "noticed_at", "start_at", "end_at"))
    target = identifier(data["target"], "target")
    sequence = integer(data["sequence"], "sequence", 1, 2 ** 62)
    interval = window(data["start_at"], data["end_at"])
    noticed_at = clock(data["noticed_at"], "noticed_at")
    disposition = data["disposition"]
    if disposition not in ("blocked", "clear"):
        raise ValueError("disposition must be blocked or clear")
    reason = data["reason"]
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 180 or len(reason) > 180:
        raise ValueError("reason must be a nonempty string of up to 180 characters")
    previous = db.execute("""
        SELECT * FROM availability_notices WHERE target=? AND sequence=?
    """, (target, sequence)).fetchone()
    if previous:
        stored = dict(previous)
        marker = stored.pop("watermark")
        if stored != data:
            raise ServiceError(409, "notice_conflict", "The same target and sequence contain differing facts")
        return {"watermark": marker, "target": target, "sequence": sequence}
    latest = db.execute("""
        SELECT sequence, noticed_at FROM availability_notices WHERE target=? ORDER BY sequence DESC LIMIT 1
    """, (target,)).fetchone()
    if sequence != (latest["sequence"] + 1 if latest else 1):
        raise ServiceError(409, "notice_gap", "Replay missing notices before moving this target forward")
    if latest and noticed_at < latest["noticed_at"]:
        raise ServiceError(409, "notice_clock", "Notice time moved backwards for this target")
    row = db.execute("""
        INSERT INTO availability_notices(target, sequence, disposition, reason, noticed_at, start_at, end_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (target, sequence, disposition, reason, noticed_at, interval.start, interval.end))
    return {"watermark": row.lastrowid, "target": target, "sequence": sequence}


def blockers(db, interval, as_of):
    rows = db.execute("""
        SELECT * FROM availability_notices WHERE noticed_at <= ? AND start_at < ? AND end_at > ?
        ORDER BY target, sequence DESC
    """, (as_of, interval.end, interval.start))
    by_target = {}
    for row in rows:
        by_target.setdefault(row["target"], []).append(row)
    output = {}
    for target, notices in by_target.items():
        cuts = {interval.start, interval.end}
        for notice in notices:
            cuts.add(max(interval.start, notice["start_at"]))
            cuts.add(min(interval.end, notice["end_at"]))
        segments = sorted(cuts)
        for start, end in zip(segments, segments[1:]):
            winner = next((notice for notice in notices if notice["start_at"] <= start < notice["end_at"]), None)
            if winner and winner["disposition"] == "blocked":
                output.setdefault(target, []).append({"start_at": start, "end_at": end,
                                                      "reason": winner["reason"], "sequence": winner["sequence"]})
    return output


def history(db, data):
    exact(data, ("target",), ("limit",))
    target = identifier(data["target"], "target")
    limit = integer(data.get("limit", 20), "limit", 1, 80)
    rows = db.execute("""
        SELECT * FROM availability_notices WHERE target=? ORDER BY sequence DESC LIMIT ?
    """, (target, limit))
    return {"target": target, "watermark": watermark(db), "notices": [dict(row) for row in rows]}


def impact(db, data):
    exact(data, ("as_of", "start_at", "end_at"), ("targets",))
    at = clock(data["as_of"], "as_of")
    interval = window(data["start_at"], data["end_at"])
    matches = blockers(db, interval, at)
    targets = data.get("targets")
    if targets is not None:
        if not isinstance(targets, list) or not 1 <= len(targets) <= 80:
            raise ValueError("targets must be an array of 1 to 80 resource identifiers")
        wanted = {identifier(value, "target") for value in targets}
        if len(wanted) != len(targets):
            raise ValueError("targets must have no duplicates")
        matches = {name: fragments for name, fragments in matches.items() if name in wanted}
    active_sequences = db.execute("""
        SELECT target, MAX(sequence) FROM availability_notices
        WHERE noticed_at <= ? GROUP BY target ORDER BY target
    """, (at,))
    return {"as_of": at, "start_at": interval.start, "end_at": interval.end,
            "blocked": matches, "blocked_targets": len(matches),
            "sequences": dict(active_sequences), "watermark": watermark(db)}
