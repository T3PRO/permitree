"""The permission language.

    type folder {
      relation parent: folder
      relation viewer: user | team#member | user:*
      permission view = viewer or parent->view
    }

`parent->view` means: may view the folder that `parent` points to. `a and not b` takes people away.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field

_TOKEN = re.compile(r"\s+|//[^\n]*|(?P<word>[a-z][a-z0-9_]*)|(?P<mark>->|[{}():|#*=])")
_KEYWORDS = {"type", "relation", "permission", "or", "and", "not"}


class SchemaError(ValueError):
    """The text is not a valid schema. The message says where."""


@dataclass(frozen=True)
class Name:
    name: str


@dataclass(frozen=True)
class Arrow:
    relation: str
    name: str


@dataclass(frozen=True)
class Or:
    parts: tuple[Expression, ...]


@dataclass(frozen=True)
class And:
    parts: tuple[Expression, ...]


@dataclass(frozen=True)
class Minus:
    base: Expression
    without: Expression


Expression = Name | Arrow | Or | And | Minus


@dataclass(frozen=True)
class Subject:
    """What a relation may point to: `user`, `team#member` or `user:*`."""

    type: str
    relation: str = ""
    everyone: bool = False

    def __str__(self) -> str:
        return self.type + (f"#{self.relation}" if self.relation else ":*" * self.everyone)


@dataclass
class Type:
    relations: dict[str, tuple[Subject, ...]] = field(default_factory=dict)
    permissions: dict[str, Expression] = field(default_factory=dict)

    def __contains__(self, name: str) -> bool:
        return name in self.relations or name in self.permissions


class _Parser:
    def __init__(self, text: str) -> None:
        self.tokens: list[tuple[str, int]] = []
        position, line = 0, 1
        while position < len(text):
            match = _TOKEN.match(text, position)
            if match is None:
                raise SchemaError(f"line {line}: unexpected {text[position]!r}")
            if match.lastgroup:
                self.tokens.append((match[0], line))
            line += match[0].count("\n")
            position = match.end()
        self.tokens.append(("", line))
        self.at = 0

    def next(self) -> str:
        return self.tokens[self.at][0]

    def fail(self, wanted: str) -> SchemaError:
        found, line = self.tokens[self.at]
        return SchemaError(f"line {line}: expected {wanted}, found {found or 'the end'!r}")

    def take(self, wanted: str) -> None:
        if self.next() != wanted:
            raise self.fail(repr(wanted))
        self.at += 1

    def accept(self, wanted: str) -> bool:
        found = self.next() == wanted
        self.at += found
        return found

    def word(self) -> str:
        found = self.next()
        if not found or not found[0].isalpha() or found in _KEYWORDS:
            raise self.fail("a name")
        self.at += 1
        return found

    def types(self) -> dict[str, Type]:
        types: dict[str, Type] = {}
        while self.next():
            self.take("type")
            name = self.word()
            if name in types:
                raise SchemaError(f"type {name} is defined twice")
            types[name] = made = Type()
            self.take("{")
            while not self.accept("}"):
                if self.accept("relation"):
                    member = self._new(name, made)
                    self.take(":")
                    subjects = [self._subject()]
                    while self.accept("|"):
                        subjects.append(self._subject())
                    made.relations[member] = tuple(subjects)
                else:
                    self.take("permission")
                    member = self._new(name, made)
                    self.take("=")
                    made.permissions[member] = self._any()
        return types

    def _new(self, type: str, made: Type) -> str:
        member = self.word()
        if member in made:
            raise SchemaError(f"{type}.{member} is defined twice")
        return member

    def _subject(self) -> Subject:
        type = self.word()
        if self.accept("#"):
            return Subject(type, self.word())
        if self.accept(":"):
            self.take("*")
            return Subject(type, everyone=True)
        return Subject(type)

    def _any(self) -> Expression:
        parts = [self._all()]
        while self.accept("or"):
            parts.append(self._all())
        return parts[0] if len(parts) == 1 else Or(tuple(parts))

    def _all(self) -> Expression:
        found = self._one()
        while self.accept("and"):
            negative = self.accept("not")
            other = self._one()
            found = Minus(found, other) if negative else And((found, other))
        return found

    def _one(self) -> Expression:
        if self.accept("("):
            found = self._any()
            self.take(")")
            return found
        name = self.word()
        return Arrow(name, self.word()) if self.accept("->") else Name(name)


class Schema:
    def __init__(self, text: str) -> None:
        self.text = text
        self.types = _Parser(text).types()
        if not self.types:
            raise SchemaError("the schema is empty")
        for type, made in self.types.items():
            for relation, subjects in made.relations.items():
                for subject in subjects:
                    where = f"{type}.{relation}"
                    if subject.type not in self.types:
                        raise SchemaError(f"{where}: there is no type {subject.type}")
                    if subject.relation and subject.relation not in self.types[subject.type]:
                        raise SchemaError(f"{where}: there is no {subject}")
            for permission, expression in made.permissions.items():
                list(self._needs(type, f"{type}.{permission}", expression))
        self._forbid_paradoxes()

    def _needs(
        self, type: str, where: str, expression: Expression, negative: bool = False
    ) -> Iterator[tuple[str, str, bool]]:
        """Every (type, name) that an expression looks at, and whether it is behind a `not`."""
        match expression:
            case Name(name):
                if name not in self.types[type]:
                    raise SchemaError(f"{where}: {type} has no {name}")
                yield type, name, negative
            case Arrow(relation, name):
                subjects = self.types[type].relations.get(relation)
                if subjects is None:
                    raise SchemaError(f"{where}: {type} has no relation {relation}")
                targets = [s.type for s in subjects if name in self.types[s.type]]
                if any(s.relation or s.everyone for s in subjects):
                    raise SchemaError(f"{where}: {relation}-> needs a relation to plain objects")
                if not targets:
                    raise SchemaError(f"{where}: nothing behind {relation} has {name}")
                for target in targets:
                    yield target, name, negative
            case Or(parts) | And(parts):
                for part in parts:
                    yield from self._needs(type, where, part, negative)
            case Minus(base, without):
                yield from self._needs(type, where, base, negative)
                yield from self._needs(type, where, without, True)

    def _forbid_paradoxes(self) -> None:
        """`permission a = b and not a` has no answer. A `not` may never lead back to itself."""
        edges: dict[tuple[str, str], list[tuple[str, str, bool]]] = {}
        for type, made in self.types.items():
            for relation, subjects in made.relations.items():
                edges[type, relation] = [
                    (s.type, s.relation, False) for s in subjects if s.relation
                ]
            for permission, expression in made.permissions.items():
                edges[type, permission] = list(self._needs(type, "", expression))
        for start, targets in edges.items():
            for type, name, negative in targets:
                if not negative:
                    continue
                seen, todo = set(), [(type, name)]
                while todo:
                    node = todo.pop()
                    if node == start:
                        raise SchemaError(f"{'.'.join(start)}: a 'not' depends on itself")
                    if node not in seen:
                        seen.add(node)
                        todo += [(t, n) for t, n, _ in edges[node]]
