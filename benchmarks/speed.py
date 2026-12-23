"""Time of one check in a company with 200,000 relationships.

uv run python benchmarks/speed.py
"""

from __future__ import annotations

import random
import statistics
import tempfile
import time
from pathlib import Path

from permitree import Engine, Store, Tuple

SCHEMA = Path(__file__).parent.parent / "examples" / "wiki.perm"
USERS, TEAMS, FOLDERS, DOCUMENTS = 10_000, 500, 5_000, 80_000


def build(store: Store, rng: random.Random) -> int:
    user = lambda: f"u{rng.randrange(USERS)}"  # noqa: E731
    items = [Tuple("team", f"t{n % TEAMS}", "member", "user", f"u{n}") for n in range(USERS)]
    items += [
        Tuple("team", f"t{(n - 1) // 5}", "member", "team", f"t{n}", "member")
        for n in range(1, TEAMS)
    ]
    for n in range(FOLDERS):
        if n:
            items.append(Tuple("folder", f"f{n}", "parent", "folder", f"f{(n - 1) // 6}"))
        items.append(Tuple("folder", f"f{n}", "owner", "user", user()))
        team = f"t{rng.randrange(TEAMS)}"
        items.append(Tuple("folder", f"f{n}", "viewer", "team", team, "member"))
    for n in range(DOCUMENTS):
        items.append(Tuple("document", f"d{n}", "folder", "folder", f"f{rng.randrange(FOLDERS)}"))
        items.append(Tuple("document", f"d{n}", "author", "user", user()))
    items += [
        Tuple("document", f"d{rng.randrange(DOCUMENTS)}", "blocked", "user", user())
        for _ in range(20_000)
    ]
    store.write("benchmark", add=items)
    return len(set(items))


def main() -> None:
    rng = random.Random(5)
    with tempfile.TemporaryDirectory() as folder:
        store = Store(Path(folder) / "speed.db")
        store.set_schema(SCHEMA.read_text(), "benchmark")
        print(f"{build(store, rng):,} relationships")
        engine = Engine(store)
        spent: dict[str, list[float]] = {"yes": [], "no": [], "list": []}
        for _ in range(4000):
            who, what = f"user:u{rng.randrange(USERS)}", f"document:d{rng.randrange(DOCUMENTS)}"
            started = time.perf_counter()
            answer = engine.check(who, "view", what)
            spent["yes" if answer.allowed else "no"].append(1000 * (time.perf_counter() - started))
        for _ in range(20):
            started = time.perf_counter()
            engine.objects(f"user:u{rng.randrange(USERS)}", "edit", "document")
            spent["list"].append(1000 * (time.perf_counter() - started))
    for name, times in spent.items():
        times.sort()
        high = times[int(len(times) * 0.99)]
        print(
            f"{name:5} {len(times):5} median {statistics.median(times):.2f} ms, 99% {high:.2f} ms"
        )


if __name__ == "__main__":
    main()
