# korbase

korbase lets you use a Postgres or SQLite database from Python without
writing SQL by hand. A [model](glossary.md#model) is a Python class that
describes one table of the database. You build queries in Python, and rows
come back as instances of your classes. Its SQL
[migrations](glossary.md#migration) are files you read before they run.

It is async: it works with `async` and `await`, so a web app can serve other
requests while it waits for the database (see
[async and await](glossary.md#async-and-await)). It is for everyone who needs
a Postgres or SQLite database in Python: people who have never used a
database, and experienced developers who want a small, typed and fast layer
with no surprises.

## Example

This is the simplest program. It adds one row to a table and reads it back.
Install korbase first (see [Install](#install)). It runs on a scratch
database that already has an `authors` table. The [tutorial](tutorial.md)
creates tables with a migration.

```python
from __future__ import annotations
import asyncio
from typing import Annotated

import msgspec
from korbase import PK, Database, insert, select, table


@table("authors")
class Author(msgspec.Struct):
    id: Annotated[int, PK()]
    name: str


async def main() -> None:
    async with await Database.connect("postgresql://user:password@localhost/scratch") as db:
        [ada] = await db.run(insert(Author).values(name="Ada"))  # the new row, as an Author
        found = await db.run(select(Author).where(name="Ada"))  # list[Author]
        print(ada, found)  # Author(id=1, name='Ada') [Author(id=1, name='Ada')]


asyncio.run(main())
```

It prints the row that was inserted, then the list of authors named Ada
that `select` finds.

- `@table("authors")` says that the class `Author` describes the table
  `authors`. Each field is a [column](glossary.md#column).
- `PK()` marks `id` as the [primary key](glossary.md#primary-key), the column
  that tells rows apart. The database numbers it for you.
- `Database.connect(...)` opens the connection. `db.run(...)` sends one query
  and gives back the result.
- `insert(...)` returns the new row, and `select(...)` returns a list of rows.
  Both are `Author` objects, not tuples.

New to all of this? The [tutorial](tutorial.md) starts from zero.

## Status

Alpha. The API may change before 1.0, with no deprecation step. Each
change is in the changelog, with how to update.

## Install

Python 3.10 and later. Only alphas exist for now, so pass `--pre`. For
Postgres, with the asyncpg driver:

```sh
pip install --pre "korbase[asyncpg]" msgspec
```

For SQLite, which needs no driver:

```sh
pip install --pre korbase msgspec
```

## Key ideas

- **Plain models.** msgspec Structs, dataclasses and TypedDicts work with
  `@table("name")`. Markers such as `PK()`, `FK(...)` and `Rel(...)` go
  inside `Annotated[...]`.
- **Typed results.** `run(select(Post))` is a `list[Post]` and `first(...)`
  is `Post | None`, so your editor knows every field. An insert returns its
  row; an update or delete returns the number of rows changed.
- **Plain queries.** `.where(author_id=1)`, `.where(cols(Post).title.like("H%"))`.
  Every value is sent as a `$n` [parameter](glossary.md#parameter), never
  pasted into the SQL. A write with no `where()` is refused.
- **Queries compile once.** Build one at module level with `param("name")`
  for the values that change, and reuse it. See
  [compiled query](glossary.md#compiled-query).
- **Relations load on request.** `.load(...)` adds one query per relation.
- **Reviewed SQL migrations.** `make` writes the SQL, you read it, `apply`
  runs it. A change that drops data is refused until you review it.

## Where to start

**New to databases or to korbase?** Follow the [tutorial](tutorial.md). You
build a small blog database from zero. The [glossary](glossary.md) explains
each word.

**Experienced developer?** Read the guide pages you need:

- [Models](models.md): the three model kinds, keys, defaults, indexes.
- [Queries](queries.md): select, insert, update, delete and upsert.
- [Relations](relations.md): `Rel` and `.load`.
- [Transactions](transactions.md): commit, rollback, savepoints, raw SQL.
- [Migrations](migrations.md): `make`, `apply`, `status` and review.
- [Korvex](korvex.md): use korbase in a web app.
- [SQLite](sqlite.md): the SQLite backend, its DSN and its differences.
- [Testing](testing.md): run your tests on a real Postgres.

## In depth

Each guide page ends with an "In depth" section: limits, internals and edge
cases. The [reference](reference/korbase.md) lists every public name, built
from the docstrings. [AI](ai.md) covers `llms.txt` and the agent skill. To
work on korbase itself, read
[AGENTS.md](https://github.com/3d3n-pyc/korbase/blob/main/AGENTS.md).
