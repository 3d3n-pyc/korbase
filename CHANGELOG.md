# Changelog

## Unreleased

### Docs

- The documentation site is built with Zensical instead of MkDocs Material. Build it with `uv run --group docs zensical build --strict --clean` (output in `target/site`).

## 0.1.0

First stable release. Since the last alpha, korbase adds subqueries, CASE expressions, CTEs (including recursive ones), DISTINCT, SQL functions, expression indexes, row locks, upsert, loading by composite key, date arithmetic and the korpg driver for Postgres, and fixes the issues found by the security review. Details below.

### Added

- korpg driver: `postgresql+korpg://` (or `postgres+korpg://`) DSNs use korpg instead of asyncpg, installed with `pip install "korbase[korpg]"`. It uses korpg's pool (`max_size=` as with asyncpg), and its transactions and errors map to the same korbase errors. `postgresql://` DSNs keep asyncpg. Without korpg installed, `connect` raises `KorbaseError` telling you to install `korbase[korpg]`. No upgrade needed. See `docs/transactions.md`.
- SQL functions and CASE: `lower()`, `upper()`, `length()`, `coalesce()`, `now()`, `func("name", *args, type=...)` for any other function, and `case((cond, value), ..., else_=...)`, usable in `columns()`, `where()`, `order_by()` and `update().set()`. `.distinct()` gives `SELECT DISTINCT`, and `like()` and `ilike()` take `escape=`. `KorbaseError` for a function alone in `where()`, an expression in insert or upsert values, and a function in `group_by()`. No upgrade needed. See `docs/queries.md`.
- Aliases and self-joins: `alias(Model, "name")`, `cols(alias)` and `join(alias, on=...)`. A self-join without an alias raises `KorbaseError`. Subqueries: `col.in_(query)`, `exists(query)`, `~exists(query)` and `query.scalar()`, correlated with the outer query, usable in `columns()`, `where()`, `order_by()`, `update().set()` and `delete().where()`. Parameters inside a subquery are numbered with the others. No upgrade needed. See `docs/queries.md`.
- Dates and times: `c.created + timedelta(days=7)` and `c.at - timedelta(hours=1)` on `datetime` and `date` columns, also with the `timedelta` on the left or in `param()`, usable in `where()`, `columns()`, `order_by()` and `update().set()`. A `date` takes whole days only. Time columns, `date - date`, `datetime - datetime`, `timedelta - column` and any operand that is not a `timedelta` raise `KorbaseError`. No upgrade needed. See `docs/queries.md`.
- Upsert clashes: `upsert(M).on_conflict(...).set(n=c.n + excluded(M).n)` chooses the columns a clash updates, with `excluded(M)` for the row that failed to insert, and `.do_nothing()` keeps the existing row (the replacement for `INSERT OR IGNORE`). `KorbaseError` for `set()` with no columns, a column of another table or an unknown column, and for `do_nothing()` with `set()`. No upgrade needed. See `docs/queries.md`.
- Expression indexes: `Index("lower(username)", unique=True)` or `Index("org_id", "lower(email)")` index `lower()` or `upper()` of one column, for case-insensitive uniqueness. Other expressions raise `KorbaseError`. On SQLite, a table rebuild does not keep a hand-made expression index: `make` flags it for review so you recreate it. No upgrade needed. See `docs/models.md` and `docs/migrations.md`.
- Row locks: `select(M).where(...).for_update()` locks the rows it reads until the transaction ends. `skip_locked=True` skips rows another transaction holds (for job queues), and `nowait=True` raises `DatabaseBusy` at once. `KorbaseError` with `distinct()`, aggregates or `group_by()`. On SQLite the clause is left out. See `docs/transactions.md`.
- `.load()` on composite primary keys: `Rel(fk=("org_id", "user_id"))` matches a key of several columns, for one-to-many and many-to-one relations. A tuple of the wrong length raises `KorbaseError`. No upgrade needed. See `docs/relations.md`.
- Recursive queries: `recursive(Model, "tree", base=select(M).where(...), step=lambda t: select(M).join(t, on=...))` makes a `WITH RECURSIVE` CTE, and `cte(Model, "name", select(M).where(...))` a plain `WITH`. `select(tree)`, `cols(tree)`, `join(tree, on=...)` and `in_()` work with them. `KorbaseError` for a base or step that is not a plain `select(Model)`, and for a step that does not read its own CTE. No upgrade needed. See `docs/queries.md`.

### Changed

- `select().where()` raises `KorbaseError` for a condition that uses a column of a table that is not in the query, such as `cols(Account).id` in `select(Follow)`. Before, it built invalid SQL. To update: add the table with `join()` (with `on=`), or move the condition into `exists()` or `in_()`.
- Faster SQLite queries. Each connection now has its own worker thread, and a query no longer goes through a thread pool. Row builders are cached per query, and parameters are encoded in one pass. korbase's time over raw `sqlite3` drops by about half for a primary-key lookup, about a quarter for a single insert or a 100-row select, about 15% for an aggregate and about 10% for a 1000-row bulk insert (median of 3 runs, Python 3.14; 3.14t is similar). Postgres is unchanged or slightly faster. No upgrade needed.
- `Rel(fk_field=...)` is now `Rel(fk=...)`. The value is a string, or a tuple of field names for a composite key. To update: rename `fk_field=` to `fk=` (a positional `Rel("post_id")` keeps working).

### Fixed

- `update().where()` and `delete().where()` raise `KorbaseError` for a column of a table that is not the one changed, as `select()` does. Before, the database rejected the query. Subqueries can still use their own tables.
- `Database.connect(dsn, max_size=1)` (or any `max_size` below 10) works on asyncpg. Before, it raised a raw `ValueError` because asyncpg's `min_size` defaults to 10.
- On SQLite, a query cancelled inside a transaction (by a timeout, for example) now rolls back the whole transaction. Later statements and the commit raise `DatabaseError("the transaction was rolled back after a cancelled query")`. Before, the rollback left the block running, and its later writes went through outside any transaction.
- On SQLite, a cancelled `Database.close()` re-raises the cancellation, and two concurrent `close()` calls both wait for the database to be closed. A connection whose setup fails is closed. Using a closed `Database` raises `DatabaseError`.
- A `Database` belongs to the event loop that opened it (see `docs/sqlite.md`).

## 0.1.0a6

### Added

- Arithmetic on columns: `+`, `-`, `*`, `/` and `%` in `update().set()`, `where()`, `select().columns()` and `order_by()`, such as `update(Account).set(balance=c.balance - 10)` and `.where(c.qty * c.price > 100)`. Operands are columns, plain values, `param()` and reversed values (`10 - c.x`). The SQL is always in parentheses and values are always bound (on Postgres a float is sent as `$n::float8` and a `Decimal` as `$n::numeric`). Types follow the operands (`int` with `int` is `int`, a float gives `float`, `Decimal` with `int` or `Decimal` gives `Decimal`, `%` is `int` only, `None` is carried), and pyright rejects `str + int`. Integer division follows SQL (`7 / 2` is `3`); dividing by zero raises `DatabaseError` on Postgres and gives `NULL` on SQLite. `KorbaseError` for arithmetic on a `str`, `bool`, date, `UUID` or JSON column, `%` with a float or `Decimal`, a `Decimal` column or value on SQLite, an expression in `insert` or `upsert` values, a column of another table in `update().set()`, a bare expression in `where()`, and an expression in `group_by()`. No `date` plus `timedelta` yet. No upgrade needed. See `docs/queries.md`.
- A benchmark of korbase against raw asyncpg and raw sqlite3 (`benches/perf_check.py`), run on every pull request against its base and reported in the job summary. See `docs/benchmarks.md`. No upgrade needed.

## 0.1.0a5

### Fixed

- A msgspec `Struct` with `kw_only=True` and a default before a required field no longer hides that field: a missing column is reported. Required fields come from `msgspec.structs.fields`.
- An error while the Postgres pool takes a connection back is raised as a korbase error, and never hides the exception that left the `async with` block.
- `Database.close()` on Postgres waits at most 10 seconds for connections still in use, then closes them, as asyncpg advises.
- A closing pool or a released connection raises `ConnectionFailed` on Postgres.

### Changed

- SQLite connections use `autocommit=True` on Python 3.12 and later, the setting Python documents for code that runs its own `BEGIN`. Python 3.10 and 3.11 keep `isolation_level=None`. To update: nothing.

## 0.1.0a4

### Changed (breaking)

- Errors from the database are now korbase exceptions, the same on Postgres and SQLite, where they used to be the driver's own (`asyncpg.UniqueViolationError`, `sqlite3.IntegrityError`, `sqlite3.OperationalError`). To update: catch `korbase.UniqueViolation`, `ForeignKeyViolation`, `NotNullViolation`, `CheckViolation` (or their parent `IntegrityError`), `DatabaseBusy` and `ConnectionFailed` instead of the driver classes. The original error stays on `__cause__`. The message holds no row values, so a code that read them from `str(error)` must read `__cause__` (and not show it to users). See `docs/errors.md`.

### Added

- Bulk insert: `insert(M).rows([{...}, {...}])` and `upsert(M).rows([...]).on_conflict("id")` write many rows in one statement and return them in input order, with server defaults filled. Each dict takes the keys of `.values(**kw)`; every row needs the same keys; `.rows()` and `.values()` replace each other. `KorbaseError` for an empty list, different keys, an unknown column, more than 32766 bound values (split into batches), and an upsert with the same conflict key twice. No upgrade needed.
- Aggregates: `count()` and the column methods `.count()`, `.sum()`, `.avg()`, `.min()` and `.max()`, on Postgres and SQLite. `avg` is always a `float`, and `sum`, `min` and `max` are `None` when there are no rows. Values keep the column type, so dates and UUIDs are decoded on SQLite too. Postgres has no `min` or `max` on `uuid` columns.
- `select(M).columns(*items)` returns tuples instead of models, with `.group_by(...)`, `.having(...)`, and `.desc()` on an aggregate in `order_by`. It raises `KorbaseError` for an empty `columns()`, a plain column that is not in `group_by` next to an aggregate, and `having` with no aggregate or `group_by`. `.load()` is not available on these queries.
- `db.value(q)` (and `tx.value(q)`) returns the single value of a query with one column, or `None`: `n = await db.value(select(Task).columns(count()).where(done=False)) or 0`. `db.run` gives a list of tuples and `db.first` a tuple or `None`. No upgrade needed.
- Joins: `select(A).join(B)` and `.left_join(B)` return tuples of models, `tuple[A, B]`, and `B | None` for a left join with no match (all its primary key columns are NULL). Without `on=`, the one foreign key between the tables is used, in either direction; otherwise pass `on=cols(A).x == cols(B).y`. At most two joins. `where`, `order_by`, `.columns()` and `group_by` accept columns of any joined table, and keyword filters refer to the first model. `run` and `first` work, `value` does not. `KorbaseError` for no foreign key or several without `on=`, the same table twice, a third join, and `.load()` with a join. No upgrade needed.
- `korbase.KorbaseError` (already raised for misuse) now has a database branch: `DatabaseError`, with `IntegrityError` (`UniqueViolation`, `ForeignKeyViolation`, `NotNullViolation`, `CheckViolation`), `DatabaseBusy` and `ConnectionFailed`. `.constraint` gives the constraint name on Postgres, and `table.column` text or `None` on SQLite.
- `DatabaseBusy` marks a failure that a retry of the transaction can fix: a SQLite lock after `busy_timeout_ms`, a Postgres lock not available, or a deadlock.
- A guide page, `docs/errors.md`, and a section in the agent skill.

### Changed

- On SQLite, `make` writes the full table rebuild for a change SQLite cannot `ALTER` (type, nullability, default, primary key, unique constraint, foreign key), where it used to write a review block to fill in by hand. The file starts with `-- korbase:no-transaction`, runs with `PRAGMA foreign_keys=OFF` inside `BEGIN IMMEDIATE ... COMMIT`, and ends with `PRAGMA foreign_key_check`. A `-- korbase:review` line stays where data can be lost (type change copied with `CAST`, `NULL` to `NOT NULL`, dropped column, new `NOT NULL` column without a default, and each hand-made index, trigger or `CHECK` constraint the rebuild drops). `apply` fails and rolls back when `foreign_key_check` finds broken rows, always turns foreign keys back on, and records nothing on failure. To update: nothing; files written by earlier versions still apply.

## 0.1.0a3

Documentation release: no code change.

### Changed

- The docs, README, package description and agent skill present korbase as an ORM for Postgres and SQLite, and every install command uses `--pre` (only alphas are published).
- Guide pages show what SQLite generates (`?n`, `LIKE`, `json_each`), its column types and how migrations behave without schemas.

## 0.1.0a2

### Added

- Partial indexes, `Index(..., where=...)`, on Postgres and SQLite, with migrations.

## 0.1.0a1

First alpha: models, typed queries, relations, transactions, migrations, Postgres and SQLite, Korvex integration.

- Project skeleton.
- Models: `@table` on msgspec Structs, dataclasses and TypedDicts, with `PK`, `FK`, `Unique`, `Default`, `Index` and `Rel` markers. No upgrade needed, since there was no API before.
- Queries: `select`, `insert`, `update`, `delete` and `upsert` builders, compiled to SQL with `$n` placeholders. Columns come from `cols(Model).field`.
- `Database` and `Transaction` with `run`, `first`, `fetch`, `fetchrow`, `execute` and `transaction()` (a nested transaction is a savepoint). The asyncpg backend is installed with `korbase[asyncpg]`.
- `.load(...)` for one-to-many and many-to-one relations, one extra query per relation.
- Korvex integration: `korbase.korvex.install(app, dsn)`, with `Depends(kdb.database)` and `Depends(kdb.transaction)`.
- Migrations: `python -m korbase.migrate make|apply|status` and `korbase.migrate.make/apply/status/create_all`. `make` diffs the models against the live schema and writes a numbered SQL file to review; risky statements carry `-- korbase:review`, which `apply` refuses until removed. `apply` checks checksums and order, takes an advisory lock and runs each file in its own transaction.
- New markers for migrations: `SqlType`, `PK(identity=...)`, `FK(..., on_delete=...)`, `Default(sql=...)`.
- Documentation site (MkDocs): tutorial, guide, glossary, API reference, and an agent skill shipped in the package.

### Changed (breaking)

- `insert` and `upsert` always return the rows they wrote, and have no `.returning()`. To update: delete `.returning()` from every `insert(...)` and `upsert(...)`; `run` gives a list and `first` gives the row.
- `run` on an `update` or a `delete` returns the number of rows changed, an `int`, not the command tag such as `"UPDATE 1"`. To update: use the number, for example `if await db.run(q) == 0`, or add `.returning()` to get the rows as a list. `first` on an `update` or `delete` still needs `.returning()`.
- A `None` given to a `param` that is compared with `==`, `!=` or `in_()` now raises `KorbaseError`, where it used to match nothing. To update: use `.where(column=None)` or `column.is_null()` when you mean NULL, and check the value before you run the query when it may be absent.
- `make` only compares the tables of the models you pass, so other tables in `public` are no longer reported as drops. To update: nothing, unless you relied on `make` to drop the table of a removed model. Run `make --all-tables` (or `make(..., all_tables=True)`) for that, then keep only the `DROP TABLE` lines you want.

### Added

- `.where(*conditions, **equals)` on `select`, `update` and `delete`: several conditions in one call, and `column=value` pairs, which accept a plain value or a `param`. A keyword set to `None` means `IS NULL`.
- `python -m korbase.migrate dev` and `korbase.migrate.dev(db, models, directory, message)`: `make` then `apply` in one step, for local work. It stops and applies nothing when the new file holds a `-- korbase:review` line.
- Typed results: `select`, `insert`, `upsert`, `update` and `delete` are generic over the model, so `run` is typed as `list[Model]` or `int`, and `first` as `Model | None`. `fetch` and `fetchrow` with `model=` are typed the same way.
- `python -m korbase.stubs <models.module> -o <file>` generates a module with a typed `cols()`: `cols(Post).title` is a `Column[str]` and `cols(Post).titel` is a type error. At runtime it is the same object as `korbase.cols`. Rerun it after changing models; `--check` exits 1 if the file is out of date, for CI.
- Column operators are typed: `like` and `ilike` only on `str` columns, and `<`, `==` and `in_()` take values of the column type. Keyword filters such as `.where(title=...)` are still checked at runtime only.
- `@table` keeps the class type, so `run(select(Post))` is `list[Post]` for the type checker.
- SQLite backend on the standard library `sqlite3` (SQLite 3.35 or later): `Database.connect("sqlite:///app.db")` or `"sqlite::memory:"`, with `size=` and `busy_timeout_ms=`. WAL, foreign keys and a busy timeout are set on each connection; transactions use `BEGIN IMMEDIATE`, so one process writes at a time. Migrations work on SQLite, but it cannot alter a column type, nullability, default, primary key, unique constraint or foreign key in place: `make` writes a `-- korbase:review` block with the intended change, and you write the table rebuild by hand (see `docs/sqlite.md`). Limits: `sqlite::memory:` uses one connection; `ilike` only ignores case for ASCII letters; raw SQL uses `?` placeholders and returns stored values (`1` for `True`, text for dates and decimals); partial indexes and aggregates are not in the builder yet. No upgrade needed.

### Changed (typing only)

- Comparing a typed column with a value of another type, such as `Column[int] == "3"`, is now a type error. Nothing changes at runtime. To update: fix the value or the column, or add `# type: ignore` where it is on purpose.
