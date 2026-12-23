"""Command line: schema, write, check, list, history, test, serve."""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

import yaml

from .engine import Engine, TooDeep
from .schema import SchemaError
from .store import Conflict, Store


def run_tests(schema: Path, tests: Path) -> tuple[int, list[str]]:
    """Check a policy file against its expectations. Returns the count and the failures."""
    wanted = yaml.safe_load(tests.read_text("utf-8"))
    if not isinstance(wanted, dict) or not (wanted.get("allowed") or wanted.get("refused")):
        raise ValueError(f"{tests} needs a list 'allowed' or 'refused'")
    store = Store()
    store.set_schema(schema.read_text("utf-8"), "test")
    store.write("test", add=wanted.get("relationships") or [])
    engine, failures, count = Engine(store), [], 0
    for expected in (True, False):
        for line in wanted.get("allowed" if expected else "refused") or []:
            count += 1
            parts = str(line).split()
            if len(parts) != 3:
                raise ValueError(f"{line!r} is not 'subject permission object'")
            answer = engine.check(parts[0], parts[1], parts[2])
            if answer.allowed != expected:
                found = "yes, because of " + ", ".join(answer.why) if answer.allowed else "no"
                failures.append(f"{line}: expected {'yes' if expected else 'no'}, got {found}")
    return count, failures


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="permitree", description=__doc__)
    parser.add_argument("--db", default="permitree.db")
    commands = parser.add_subparsers(dest="command", required=True)
    schema = commands.add_parser("schema", help="load a policy file")
    schema.add_argument("file", type=Path)
    write = commands.add_parser("write", help="add or remove relationships")
    write.add_argument("--add", nargs="*", default=[], metavar="TUPLE")
    write.add_argument("--remove", nargs="*", default=[], metavar="TUPLE")
    write.add_argument("--note", default="")
    for name, last in (("check", "object"), ("list", "type")):
        command = commands.add_parser(name, help=f"ask for one {last}")
        for argument in ("subject", "permission", last):
            command.add_argument(argument)
        command.add_argument("--at", type=datetime.fromisoformat, help="a time with time zone")
    history = commands.add_parser("history", help="show the latest changes")
    history.add_argument("about", nargs="?", help="for example user:ada")
    test = commands.add_parser("test", help="check a policy file against its expectations")
    test.add_argument("schema", type=Path)
    test.add_argument("tests", type=Path)
    commands.add_parser("serve", help="start the API").add_argument(
        "--port", type=int, default=8005
    )
    return parser


def _main(args: argparse.Namespace) -> int:
    if args.command == "test":
        count, failures = run_tests(args.schema, args.tests)
        print("\n".join([*failures, f"{count - len(failures)} of {count} as expected"]))
        return int(bool(failures))
    store = Store(args.db)
    engine = Engine(store)
    match args.command:
        case "schema":
            print("revision", store.set_schema(args.file.read_text("utf-8"), getpass.getuser()))
        case "write":
            number = store.write(getpass.getuser(), args.add, args.remove, args.note)
            print("revision", number)
        case "check":
            revision = store.revision_at(args.at) if args.at else None
            answer = engine.check(args.subject, args.permission, args.object, revision)
            print("yes" if answer.allowed else "no")
            for step in answer.why:
                print("  " if answer.allowed else "  taken away by", step)
            return int(not answer.allowed)
        case "list":
            revision = store.revision_at(args.at) if args.at else None
            print("\n".join(engine.objects(args.subject, args.permission, args.type, revision)))
        case "history":
            for change in store.history(args.about):
                print(f"{change.revision}  {change.at[:19]}  {change.actor}  {change.note}")
                for sign, items in (("+", change.added), ("-", change.removed)):
                    print("".join(f"    {sign} {item}\n" for item in items), end="")
        case "serve":
            import uvicorn

            from .api import create_app

            app = create_app(engine, os.environ.get("PERMITREE_TOKEN", ""))
            uvicorn.run(app, host="127.0.0.1", port=args.port)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    try:
        return _main(_parser().parse_args(argv))
    except (OSError, ValueError, SchemaError, Conflict, TooDeep, yaml.YAMLError) as error:
        print(f"permitree: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
