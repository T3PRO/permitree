"""Answers questions, and gives the chain of relationships behind each answer."""

from __future__ import annotations

from dataclasses import dataclass, field

from .schema import And, Arrow, Expression, Minus, Name, Or, Schema
from .store import Store, Tuple, parse_object

Node = tuple[str, str, str]  # type, id, relation or permission
NEVER = 1 << 30


class TooDeep(RuntimeError):
    """The chain is longer than the limit. This is an error, not a no."""


@dataclass(frozen=True)
class Answer:
    allowed: bool
    revision: int
    why: tuple[str, ...]
    """For a yes: the relationships that lead to it. For a no: what took the right away, if any."""


@dataclass
class _Question:
    """One subject at one revision. Results are shared between the parts of a question."""

    store: Store
    schema: Schema
    revision: int
    stype: str
    sid: str
    max_depth: int
    known: dict[Node, tuple[str, ...] | None] = field(default_factory=dict)
    open: dict[Node, int] = field(default_factory=dict)
    taken_away: list[str] = field(default_factory=list)

    def node(self, node: Node) -> tuple[tuple[str, ...] | None, int]:
        """The proof or None, and the lowest open node that a None depends on.

        Relationships can form a circle: team a is in team b, and b is in a. Inside a circle, a
        "no" is only provisional, because it was found while a question above was still open. Only
        a final "no" may be remembered. Otherwise the order of questions would change the answers.
        """
        if node in self.known:
            return self.known[node], NEVER
        if node in self.open:
            return None, self.open[node]
        depth = len(self.open)
        if depth >= self.max_depth:
            raise TooDeep(f"more than {self.max_depth} steps for {node[0]}:{node[1]}#{node[2]}")
        self.open[node] = depth
        try:
            type, id, name = node
            made = self.schema.types[type]
            if name in made.relations:
                proof, depends = self._relation(type, id, name)
            else:
                proof, depends = self._expression(type, id, made.permissions[name])
        finally:
            del self.open[node]
        if proof is not None:
            self.known[node] = proof
            return proof, NEVER
        if depends >= depth:
            self.known[node] = None
            return None, NEVER
        return None, depends

    def _relation(self, type: str, id: str, name: str) -> tuple[tuple[str, ...] | None, int]:
        for sid in (self.sid, "*"):
            direct = Tuple(type, id, name, self.stype, sid)
            if self.store.has(direct, self.revision):
                return (str(direct),), NEVER
        depends = NEVER
        if any(subject.relation for subject in self.schema.types[type].relations[name]):
            for item in self.store.subjects(type, id, name, self.revision):
                if not item.srel or item.srel not in self.schema.types[item.stype]:
                    continue
                proof, lowest = self.node((item.stype, item.sid, item.srel))
                if proof is not None:
                    return (str(item), *proof), NEVER
                depends = min(depends, lowest)
        return None, depends

    def _expression(
        self, type: str, id: str, expression: Expression
    ) -> tuple[tuple[str, ...] | None, int]:
        depends = NEVER
        match expression:
            case Name(name):
                return self.node((type, id, name))
            case Arrow(relation, name):
                for item in self.store.subjects(type, id, relation, self.revision):
                    if name in self.schema.types[item.stype]:
                        proof, lowest = self.node((item.stype, item.sid, name))
                        if proof is not None:
                            return (str(item), *proof), NEVER
                        depends = min(depends, lowest)
                return None, depends
            case Or(parts):
                for part in parts:
                    proof, lowest = self._expression(type, id, part)
                    if proof is not None:
                        return proof, NEVER
                    depends = min(depends, lowest)
                return None, depends
            case And(parts):
                every: tuple[str, ...] = ()
                for part in parts:
                    proof, lowest = self._expression(type, id, part)
                    if proof is None:
                        return None, lowest
                    every += proof
                return tuple(dict.fromkeys(every)), NEVER
            case Minus(base, without):
                proof, lowest = self._expression(type, id, base)
                if proof is None:
                    return None, lowest
                # The schema makes sure that this part never leads back to an open node.
                against, _ = self._expression(type, id, without)
                if against is not None:
                    self.taken_away += [step for step in against if step not in self.taken_away]
                    return None, NEVER
                return proof, NEVER


class Engine:
    def __init__(self, store: Store, max_depth: int = 100) -> None:
        self.store = store
        self.max_depth = max_depth

    def _question(self, subject: str, revision: int | None) -> _Question:
        stype, sid = parse_object(subject)
        number = self.store.revision if revision is None else revision
        schema = self.store.schema(number)
        if stype not in schema.types:
            raise ValueError(f"there is no type {stype}")
        return _Question(self.store, schema, number, stype, sid, self.max_depth)

    @staticmethod
    def _exists(schema: Schema, type: str, name: str) -> None:
        if type not in schema.types or name not in schema.types[type]:
            raise ValueError(f"there is no permission {type}.{name}")

    def check(self, subject: str, name: str, object: str, revision: int | None = None) -> Answer:
        """May `subject` do `name` on `object`? For example user:ada, view, document:plan."""
        question = self._question(subject, revision)
        type, id = parse_object(object)
        self._exists(question.schema, type, name)
        proof, _ = question.node((type, id, name))
        why = proof if proof is not None else tuple(question.taken_away)
        return Answer(proof is not None, question.revision, why)

    def objects(self, subject: str, name: str, type: str, revision: int | None = None) -> list[str]:
        """Every object of a type on which `subject` may do `name`."""
        question = self._question(subject, revision)
        self._exists(question.schema, type, name)
        # A yes always needs a chain of relationships that starts at the subject. So only objects
        # at the end of such a chain have to be checked.
        todo = [(question.stype, question.sid), (question.stype, "*")]
        reached = set(todo)
        while todo:
            for found in self.store.pointing_to(*todo.pop(), question.revision):
                if found not in reached:
                    reached.add(found)
                    todo.append(found)
        ids = sorted(id for reached_type, id in reached if reached_type == type and id != "*")
        return [f"{type}:{id}" for id in ids if question.node((type, id, name))[0] is not None]
