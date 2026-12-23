import itertools
import random
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from permitree import Conflict, Engine, Schema, SchemaError, Store, Tuple
from permitree.api import create_app
from permitree.cli import main, run_tests
from permitree.engine import TooDeep
from permitree.schema import And, Arrow, Minus, Name, Or

EXAMPLES = Path(__file__).parent.parent / "examples"
WIKI = (EXAMPLES / "wiki.perm").read_text()


def make(schema: str, *relationships: str) -> Engine:
    store = Store()
    store.set_schema(schema, "test")
    store.write("test", add=relationships)
    return Engine(store)


def test_the_example_file() -> None:
    assert run_tests(EXAMPLES / "wiki.perm", EXAMPLES / "wiki.tests.yaml") == (7, [])


def test_the_reason_is_the_chain() -> None:
    engine = make(
        WIKI,
        "team:sales#member@user:ada",
        "folder:plans#viewer@team:sales#member",
        "folder:2027#parent@folder:plans",
        "document:budget#folder@folder:2027",
    )
    answer = engine.check("user:ada", "view", "document:budget")
    assert answer.why == (
        "document:budget#folder@folder:2027",
        "folder:2027#parent@folder:plans",
        "folder:plans#viewer@team:sales#member",
        "team:sales#member@user:ada",
    )
    assert engine.check("user:bo", "view", "document:budget").why == ()
    engine.store.write("test", add=["document:budget#blocked@user:ada"])
    refused = engine.check("user:ada", "view", "document:budget")
    assert (refused.allowed, refused.why) == (False, ("document:budget#blocked@user:ada",))


def test_everyone() -> None:
    engine = make(WIKI, "folder:news#viewer@user:*")
    assert engine.check("user:anybody", "view", "folder:news").allowed
    assert not engine.check("user:anybody", "edit", "folder:news").allowed
    assert engine.objects("user:anybody", "view", "folder") == ["folder:news"]


def test_circles_end_and_do_not_hide_an_answer() -> None:
    circle = ["team:a#member@team:b#member", "team:b#member@team:c#member"]
    engine = make(WIKI, *circle, "team:c#member@team:a#member")
    assert not engine.check("user:ada", "member", "team:a").allowed
    engine.store.write("test", add=["team:b#member@user:ada"])
    assert engine.objects("user:ada", "member", "team") == ["team:a", "team:b", "team:c"]


def test_history_answers_for_the_past() -> None:
    store = Store()
    store.set_schema(WIKI, "test")
    engine = Engine(store)
    hired = store.write("hr", add=["folder:pay#viewer@user:ada"], note="new job")
    during = datetime.now(UTC)
    left = store.write("hr", remove=["folder:pay#viewer@user:ada"], note="left the team")
    back = store.write("hr", add=["folder:pay#viewer@user:ada"])
    seen = [engine.check("user:ada", "view", "folder:pay", r).allowed for r in (hired, left, back)]
    assert seen == [True, False, True]
    assert store.revision_at(during) == hired
    assert engine.objects("user:ada", "view", "folder", left) == []
    changes = store.history("user:ada")
    assert [(c.revision, c.actor, c.note) for c in changes][1:] == [
        (left, "hr", "left the team"),
        (hired, "hr", "new job"),
    ]
    assert changes[1].removed == ("folder:pay#viewer@user:ada",)
    assert store.history("user:bo") == []
    with pytest.raises(ValueError, match="time zone"):
        store.revision_at(datetime(2026, 1, 1))
    with pytest.raises(SchemaError, match="no schema"):
        engine.check(
            "user:ada", "view", "folder:pay", store.revision_at(during - timedelta(days=1))
        )


def test_the_schema_has_a_history_too() -> None:
    engine = make("type user {} type a { relation x: user permission p = x }", "a:1#x@user:ada")
    before = engine.store.revision
    engine.store.set_schema("type user {} type a { relation x: user permission q = x }", "test")
    assert engine.check("user:ada", "p", "a:1", before).allowed
    with pytest.raises(ValueError, match=r"no permission a\.p"):
        engine.check("user:ada", "p", "a:1")
    with pytest.raises(ValueError, match=r"no relation a\.x"):
        engine.store.set_schema("type user {} type a { relation y: user }", "test")


def test_writes_are_all_or_nothing() -> None:
    engine = make(WIKI)
    store, start = engine.store, engine.store.revision
    good = "folder:a#owner@user:ada"
    for bad in (
        "folder:a#owner@team:sales#member",
        "folder:a#viewer@team:sales",
        "folder:a#edit@user:ada",
        "folder:a#owner@user:*",
        "nope:a#owner@user:ada",
        "folder:a#owner",
        "folder:a b#owner@user:ada",
    ):
        with pytest.raises(ValueError):
            store.write("test", add=[good, bad])
    assert store.revision == start
    assert not store.has(Tuple.parse(good), start)
    number = store.write("test", add=[good])
    assert store.write("test", add=[good], remove=["folder:a#owner@user:bo"]) == number
    with pytest.raises(Conflict):
        store.write("test", remove=[good], expected_revision=number - 1)
    moved = store.write("test", ["folder:a#owner@user:bo"], [good], expected_revision=number)
    assert moved == number + 1


def test_parallel_writers_lose_nothing(tmp_path: Path) -> None:
    Store(tmp_path / "p.db").set_schema(WIKI, "test")

    def work(number: int) -> None:
        own = Store(tmp_path / "p.db")
        for n in range(10):
            own.write(f"w{number}", add=[f"folder:f{number}x{n}#owner@user:ada"])

    threads = [threading.Thread(target=work, args=(n,)) for n in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    store = Store(tmp_path / "p.db")
    assert store.revision == 61
    assert len(Engine(store).objects("user:ada", "edit", "folder")) == 60


def test_depth_is_an_error_and_not_a_no() -> None:
    chain = [f"folder:f{n}#parent@folder:f{n + 1}" for n in range(300)]
    engine = make(WIKI, *chain, "folder:f300#viewer@user:ada")
    with pytest.raises(TooDeep):
        engine.check("user:ada", "view", "folder:f0")
    assert Engine(engine.store, max_depth=400).check("user:ada", "view", "folder:f0").allowed


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "empty"),
        ("type a { relation x: b }", "no type b"),
        ("type a { relation x: a#y }", "no a#y"),
        ("type a { permission p = q }", "a has no q"),
        ("type a { relation x: a permission p = x->q }", "nothing behind x has q"),
        ("type a { relation x: a:* permission p = x->x }", "plain objects"),
        ("type a { relation x: a relation x: a }", "defined twice"),
        ("type a {} type a {}", "defined twice"),
        ("type a {\n relation x a }", "line 2: expected ':', found 'a'"),
        ("type a { relation x: a permission p = (x }", "expected '\\)'"),
        ("type a {\n\n $ }", "line 3: unexpected"),
        ("type a { relation or: a }", "expected a name"),
        ("type a { relation x: a permission p = x and not p }", "depends on itself"),
        (
            "type a { relation x: a permission p = x and not q permission q = x or x->p }",
            "depends on itself",
        ),
    ],
)
def test_bad_schemas(text: str, message: str) -> None:
    with pytest.raises(SchemaError, match=message):
        Schema(text)


RANDOM = """
type user {}
type team { relation member: user | team#member | user:* }
type box {
  relation parent: box
  relation a: user | team#member | box#b
  relation b: user | box#a | box#open
  relation banned: user | team#member
  permission open = (a and b) or parent->open
  permission safe = (open or a or parent->safe) and not banned
}
"""
# Names in an order in which each `not` looks only at names that are finished.
STAGES = [[("team", "member")], [("box", "banned")], [("box", "a"), ("box", "b"), ("box", "open")],
          [("box", "safe")]]  # fmt: skip


def slow_but_simple(tuples: list[Tuple], user: str, ids: dict[str, list[str]]) -> set[Any]:
    """Another way to compute all answers: start with nothing and add until nothing changes."""
    schema, true = Schema(RANDOM), set()

    def holds(type: str, id: str, expression: Any) -> bool:
        match expression:
            case Name(name):
                return (type, id, name) in true
            case Arrow(relation, name):
                return any(
                    (t.stype, t.sid, name) in true
                    for t in tuples
                    if (t.type, t.id, t.relation) == (type, id, relation)
                )
            case Or(parts):
                return any(holds(type, id, p) for p in parts)
            case And(parts):
                return all(holds(type, id, p) for p in parts)
            case Minus(base, without):
                return holds(type, id, base) and not holds(type, id, without)
        raise AssertionError

    for stage in STAGES:
        size = -1
        while size != len(true):
            size = len(true)
            for (type, name), id in itertools.product(stage, itertools.chain(*ids.values())):
                if id not in ids[type]:
                    continue
                permission = schema.types[type].permissions.get(name)
                if permission is not None:
                    found = holds(type, id, permission)
                else:
                    found = any(
                        (t.stype == "user" and t.sid in (user, "*"))
                        or (t.srel != "" and (t.stype, t.sid, t.srel) in true)
                        for t in tuples
                        if (t.type, t.id, t.relation) == (type, id, name)
                    )
                if found:
                    true.add((type, id, name))
    return true


@pytest.mark.parametrize("seed", range(60))
def test_random_graphs_against_another_algorithm(seed: int) -> None:
    rng = random.Random(seed)
    ids = {"user": ["u1", "u2"], "team": ["t1", "t2", "t3"], "box": ["b1", "b2", "b3", "b4"]}
    schema = Schema(RANDOM)
    tuples = set()
    for _ in range(rng.randint(4, 26)):
        type = rng.choice(["team", "box", "box"])
        relation = rng.choice(list(schema.types[type].relations))
        subject = rng.choice(schema.types[type].relations[relation])
        sid = "*" if subject.everyone else rng.choice(ids[subject.type])
        tuples.add(
            Tuple(type, rng.choice(ids[type]), relation, subject.type, sid, subject.relation)
        )
    engine = make(RANDOM, *map(str, tuples))
    for user in ids["user"]:
        expected = slow_but_simple(sorted(tuples), user, ids)
        for type, name in itertools.chain(*STAGES):
            wanted = [f"{type}:{id}" for id in ids[type] if (type, id, name) in expected]
            assert engine.objects(f"user:{user}", name, type) == wanted
            for id in ids[type]:
                answer = engine.check(f"user:{user}", name, f"{type}:{id}")
                assert answer.allowed == ((type, id, name) in expected)
                if answer.allowed:
                    # The reason alone must be enough, except where a `not` looks at more.
                    small = make(RANDOM, *answer.why)
                    assert small.check(f"user:{user}", name, f"{type}:{id}").allowed


def test_api() -> None:
    token = "a-long-enough-token"
    engine = make(WIKI, "folder:a#owner@user:ada")
    client = TestClient(create_app(engine, token))
    question = {"subject": "user:ada", "permission": "edit", "object": "folder:a"}
    assert client.post("/check", json=question).status_code == 401
    client.headers["Authorization"] = f"Bearer {token}"
    answer = client.post("/check", json=question).json()
    assert (answer["allowed"], answer["why"]) == (True, ["folder:a#owner@user:ada"])
    change = {"actor": "bo", "remove": ["folder:a#owner@user:ada"], "note": "moved"}
    assert client.post("/relationships", json=change).json() == {"revision": 3}
    assert not client.post("/check", json=question).json()["allowed"]
    assert client.post("/check", json={**question, "revision": 2}).json()["allowed"]
    at = datetime.now(UTC).isoformat()
    assert not client.post("/check", json={**question, "at": at}).json()["allowed"]
    listing = {"subject": "user:ada", "permission": "edit", "type": "folder"}
    assert client.post("/objects", json={**listing, "revision": 2}).json()["objects"] == [
        "folder:a"
    ]
    assert client.get("/history", params={"about": "folder:a"}).json()[0]["note"] == "moved"
    assert client.post("/check", json={**question, "object": "x"}).status_code == 422
    stale = {"actor": "bo", "add": ["folder:a#owner@user:bo"], "expected_revision": 1}
    assert client.post("/relationships", json=stale).status_code == 409
    with pytest.raises(ValueError, match="16"):
        create_app(engine, "")


def test_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = ["--db", str(tmp_path / "x.db")]
    assert main([*db, "schema", str(EXAMPLES / "wiki.perm")]) == 0
    assert main([*db, "write", "--add", "folder:a#owner@user:ada", "--note", "start"]) == 0
    capsys.readouterr()
    assert main([*db, "check", "user:ada", "view", "folder:a"]) == 0
    assert capsys.readouterr().out == "yes\n   folder:a#owner@user:ada\n"
    assert main([*db, "check", "user:bo", "view", "folder:a"]) == 1
    assert main([*db, "list", "user:ada", "view", "folder", "--at", "2090-01-01T00:00+00:00"]) == 0
    assert "folder:a" in capsys.readouterr().out
    assert main([*db, "history"]) == 0
    assert "+ folder:a#owner@user:ada" in capsys.readouterr().out
    assert main([*db, "check", "ada", "view", "folder:a"]) == 2
    tests = tmp_path / "t.yaml"
    tests.write_text("allowed: [user:ada view folder:a]\nrefused: [user:ada edit folder:a]")
    assert main(["test", str(EXAMPLES / "wiki.perm"), str(tests)]) == 1
    assert "expected yes, got no" in capsys.readouterr().out
    tests.write_text("relationships: []")
    assert main(["test", str(EXAMPLES / "wiki.perm"), str(tests)]) == 2
