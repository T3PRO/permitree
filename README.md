# permitree

Answers "may this person do this?", tells you **why**, and can answer the same question for any day
in the past.

```
$ permitree check user:ada view document:budget
yes
   document:budget#folder@folder:2027
   folder:2027#parent@folder:plans
   folder:plans#viewer@team:company#member
   team:company#member@team:sales#member
   team:sales#member@user:ada

$ permitree check user:eve view document:budget
no
  taken away by document:budget#blocked@user:eve
```

Roles such as "admin" and "editor" stop working when rights depend on relationships: Ada may read
this document because it is in a folder, that is in a folder, that her team may read. permitree
stores the relationships and follows them. The idea comes from Google's Zanzibar paper.

## Describe your rules

```
type folder {
  relation parent: folder
  relation owner: user
  relation viewer: user | team#member | user:*
  permission edit = owner or parent->edit
  permission view = viewer or edit or parent->view
}

type document {
  relation folder: folder
  relation author: user
  relation reviewer: user | team#member
  relation blocked: user
  permission edit = (author or folder->edit) and not blocked
  permission approve = reviewer and view and not author
  ...
}
```

`parent->view` means "may view the parent folder". The last rule says that nobody approves their own
document.

And test them like code, for example in CI:

```yaml
relationships:
  - document:budget#author@user:cleo
  - document:budget#reviewer@user:cleo
refused:
  - user:cleo approve document:budget   # nobody approves their own document
```

```bash
uv sync
uv run permitree test examples/wiki.perm examples/wiki.tests.yaml
```

## Use it

```bash
uv run permitree schema examples/wiki.perm
uv run permitree write --add folder:plans#viewer@team:sales#member team:sales#member@user:ada
uv run permitree check user:ada view folder:plans
uv run permitree check user:ada view folder:plans --at 2026-03-01T12:00:00+00:00
uv run permitree list user:ada view folder          # everything that Ada may view
uv run permitree history user:ada                   # who changed what, when, with a note
PERMITREE_TOKEN=... uv run permitree serve          # the same over HTTP, see /docs
```

## The past

"Could Eve open the salary list in March?" is a normal question in an audit. Nothing is overwritten
here. A removed relationship gets an end, and every change has a revision, a time, a person and a
note. The rules have a history too, so an old question is answered with the old rules.

## Details that matter

- **Circles.** Team A is in team B, and B is in A. The search must end, but there is a second
  problem: a "no" that was found inside an unfinished circle is only provisional. If you cache it,
  the answers depend on the order of the questions. The engine remembers only final results.
- **Contradictions.** `permission p = x and not p` has no answer. The schema is refused.
- **A chain that is too long is an error**, never a silent "no".
- **Two implementations.** The tests build 60 random worlds with circles and compare every answer
  with a second, slow and simple algorithm. They also check that the given reason alone is enough
  for a "yes".
- **All or nothing.** A write is one transaction. With `expected_revision` it fails if somebody
  else was faster.

## Speed

With 205,000 relationships, 4,000 random checks on a laptop:

| | Median | 99% |
|---|---|---|
| Answer "yes" | 9.0 ms | 57 ms |
| Answer "no" | 1.7 ms | 8.8 ms |
| List all documents that a user may edit | 263 ms | 1.3 s |

A "yes" is slower because long chains of folders and teams are followed one step at a time.

## Limits

- The data is in one SQLite file, so one server. The [Zanzibar paper](https://research.google/pubs/zanzibar-googles-consistent-global-authorization-system/)
  shows what it takes to do this for a whole company.
- No cache between questions. For many checks per second, that would be the next step.
- One API token: every application that has it can ask and write everything.
- Conditions such as "only during office hours" are not possible.

## Development

```bash
uv run pytest
```

85 tests, 99% line coverage of the engine, `mypy --strict`. MIT license.
