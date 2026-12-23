"""Relationships in SQLite. Nothing is ever overwritten: a removed one gets an end revision.

So every question can also be asked for a moment in the past.
"""

from __future__ import annotations

import re
import sqlite3
import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .schema import Schema, SchemaError, Subject

_TUPLE = re.compile(
    r"(?P<type>[a-z][a-z0-9_]*):(?P<id>[\w.@=-]+)#(?P<relation>[a-z][a-z0-9_]*)"
    r"@(?P<stype>[a-z][a-z0-9_]*):(?P<sid>[\w.@=-]+|\*)(?:#(?P<srel>[a-z][a-z0-9_]*))?"
)
_OBJECT = re.compile(r"([a-z][a-z0-9_]*):([\w.@=-]+)")
_SCHEMA = """
PRAGMA journal_mode = WAL;
CREATE TABLE IF NOT EXISTS revision (
    number INTEGER PRIMARY KEY, at TEXT NOT NULL, actor TEXT NOT NULL, note TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS schema (number INTEGER PRIMARY KEY, text TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS relationship (
    type TEXT NOT NULL, id TEXT NOT NULL, relation TEXT NOT NULL,
    stype TEXT NOT NULL, sid TEXT NOT NULL, srel TEXT NOT NULL,
    since INTEGER NOT NULL, until INTEGER);
CREATE UNIQUE INDEX IF NOT EXISTS relationship_active
    ON relationship (type, id, relation, stype, sid, srel) WHERE until IS NULL;
CREATE INDEX IF NOT EXISTS relationship_object
    ON relationship (type, id, relation, stype, sid, srel, since, until);
CREATE INDEX IF NOT EXISTS relationship_subject
    ON relationship (stype, sid, type, id, since, until);
"""
_VALID = "since <= ? AND (until IS NULL OR until > ?)"


class Conflict(RuntimeError):
    """Somebody else changed the relationships in the meantime."""


@dataclass(frozen=True, order=True)
class Tuple:
    """One relationship, written as document:plan#viewer@team:sales#member."""

    type: str
    id: str
    relation: str
    stype: str
    sid: str
    srel: str = ""

    @classmethod
    def parse(cls, text: str) -> Tuple:
        match = _TUPLE.fullmatch(text)
        if match is None:
            raise ValueError(f"{text!r} is not type:id#relation@type:id")
        return cls(**{**match.groupdict(), "srel": match["srel"] or ""})

    @property
    def subject(self) -> str:
        return f"{self.stype}:{self.sid}" + (f"#{self.srel}" if self.srel else "")

    def __str__(self) -> str:
        return f"{self.type}:{self.id}#{self.relation}@{self.subject}"


def parse_object(text: str) -> tuple[str, str]:
    match = _OBJECT.fullmatch(text)
    if match is None:
        raise ValueError(f"{text!r} is not type:id")
    return match[1], match[2]


@dataclass(frozen=True)
class Change:
    revision: int
    at: str
    actor: str
    note: str
    added: tuple[str, ...]
    removed: tuple[str, ...]


def _fits(schema: Schema, item: Tuple) -> None:
    made = schema.types.get(item.type)
    allowed = made.relations.get(item.relation) if made else None
    if allowed is None:
        raise ValueError(f"{item}: there is no relation {item.type}.{item.relation}")
    everyone = item.sid == "*"
    if Subject(item.stype, item.srel, everyone) not in allowed:
        names = " or ".join(map(str, allowed))
        raise ValueError(f"{item}: {item.type}.{item.relation} accepts only {names}")


class Store:
    def __init__(self, path: str | Path = ":memory:") -> None:
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.executescript(_SCHEMA)
        self._lock = threading.RLock()
        self._schemas: dict[int, Schema] = {}

    def _rows(self, sql: str, values: Sequence[object] = ()) -> list[tuple[str, ...]]:
        with self._lock:
            return self._db.execute(sql, values).fetchall()

    @property
    def revision(self) -> int:
        return int(self._rows("SELECT coalesce(max(number), 0) FROM revision")[0][0])

    def revision_at(self, moment: datetime) -> int:
        """The last revision at or before a moment. The moment needs a time zone."""
        if moment.tzinfo is None:
            raise ValueError("the time needs a time zone, for example 2026-03-01T12:00:00+00:00")
        text = moment.astimezone(UTC).isoformat(timespec="microseconds")
        rows = self._rows("SELECT coalesce(max(number), 0) FROM revision WHERE at <= ?", (text,))
        return int(rows[0][0])

    def schema(self, revision: int) -> Schema:
        rows = self._rows(
            "SELECT number, text FROM schema WHERE number <= ? ORDER BY number DESC LIMIT 1",
            (revision,),
        )
        if not rows:
            raise SchemaError("there was no schema at that time")
        number, text = int(rows[0][0]), rows[0][1]
        if number not in self._schemas:
            self._schemas[number] = Schema(text)
        return self._schemas[number]

    def _begin(self, actor: str, note: str) -> int:
        self._db.execute("BEGIN IMMEDIATE")
        last, before = self._db.execute(
            "SELECT coalesce(max(number), 0), coalesce(max(at), '') FROM revision"
        ).fetchone()
        # A clock that goes back must not change the order of history.
        at = max(datetime.now(UTC).isoformat(timespec="microseconds"), before)
        self._db.execute("INSERT INTO revision VALUES (?, ?, ?, ?)", (last + 1, at, actor, note))
        return int(last) + 1

    def set_schema(self, text: str, actor: str, note: str = "new schema") -> int:
        """Refused when a relationship that exists now would no longer fit."""
        schema = Schema(text)
        with self._lock:
            number = self._begin(actor, note)
            try:
                for row in self._db.execute(
                    "SELECT type, id, relation, stype, sid, srel FROM relationship"
                    " WHERE until IS NULL"
                ):
                    _fits(schema, Tuple(*row))
                self._db.execute("INSERT INTO schema VALUES (?, ?)", (number, text))
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")
        return number

    def write(
        self,
        actor: str,
        add: Iterable[Tuple | str] = (),
        remove: Iterable[Tuple | str] = (),
        note: str = "",
        expected_revision: int | None = None,
    ) -> int:
        """All changes or none. Adding what exists or removing what does not is no error."""
        added = [Tuple.parse(t) if isinstance(t, str) else t for t in add]
        removed = [Tuple.parse(t) if isinstance(t, str) else t for t in remove]
        with self._lock:
            number = self._begin(actor, note)
            try:
                if expected_revision not in (None, number - 1):
                    raise Conflict(f"expected revision {expected_revision}, it is {number - 1}")
                changed = 0
                for item in removed:
                    changed += self._db.execute(
                        "UPDATE relationship SET until = ? WHERE type = ? AND id = ? AND"
                        " relation = ? AND stype = ? AND sid = ? AND srel = ? AND until IS NULL",
                        (number, *vars(item).values()),
                    ).rowcount
                schema = self.schema(number)
                for item in added:
                    _fits(schema, item)
                    changed += self._db.execute(
                        "INSERT INTO relationship (type, id, relation, stype, sid, srel, since)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                        (*vars(item).values(), number),
                    ).rowcount
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT" if changed else "ROLLBACK")
        return number if changed else number - 1

    def has(self, item: Tuple, revision: int) -> bool:
        return bool(
            self._rows(
                "SELECT 1 FROM relationship WHERE type = ? AND id = ? AND relation = ?"
                f" AND stype = ? AND sid = ? AND srel = ? AND {_VALID} LIMIT 1",
                (*vars(item).values(), revision, revision),
            )
        )

    def subjects(self, type: str, id: str, relation: str, revision: int) -> list[Tuple]:
        rows = self._rows(
            "SELECT stype, sid, srel FROM relationship WHERE type = ? AND id = ?"
            f" AND relation = ? AND {_VALID} ORDER BY 1, 2, 3",
            (type, id, relation, revision, revision),
        )
        return [Tuple(type, id, relation, *row) for row in rows]

    def pointing_to(self, stype: str, sid: str, revision: int) -> list[tuple[str, str]]:
        rows = self._rows(
            f"SELECT DISTINCT type, id FROM relationship WHERE stype = ? AND sid = ? AND {_VALID}",
            (stype, sid, revision, revision),
        )
        return [(type, id) for type, id in rows]

    def history(self, about: str | None = None, limit: int = 50) -> list[Change]:
        """The latest changes, newest first. `about` is an object such as user:ada."""
        where, values = "", []
        if about:
            type, id = parse_object(about)
            where = (
                " WHERE number IN (SELECT since FROM relationship r WHERE (type, id) = (?, ?)"
                " OR (stype, sid) = (?, ?) UNION SELECT until FROM relationship r"
                " WHERE (type, id) = (?, ?) OR (stype, sid) = (?, ?))"
            )
            values = [type, id] * 4
        revisions = self._rows(
            f"SELECT number, at, actor, note FROM revision{where} ORDER BY number DESC LIMIT ?",
            (*values, limit),
        )
        columns = "SELECT type, id, relation, stype, sid, srel FROM relationship WHERE"
        changes = []
        for number, at, actor, note in revisions:
            added, removed = (
                tuple(
                    sorted(str(Tuple(*row)) for row in self._rows(f"{columns} {c} = ?", (number,)))
                )
                for c in ("since", "until")
            )
            changes.append(Change(int(number), at, actor, note, added, removed))
        return changes
