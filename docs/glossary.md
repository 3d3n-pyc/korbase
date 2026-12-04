# Glossary

Short meanings for the words the guide uses. Each one ends with where korbase covers it.

## Advisory lock

A lock that the database offers but does not tie to any table. Programs agree to take it, and then only one holder runs at a time. The others wait.

In korbase: each `apply` takes one, so two runs at once apply each file once. See [Advisory lock](migrations.md#in-depth).

## Aggregate

A function that turns many rows into one value: how many (`count`), the total (`sum`), the average (`avg`), the smallest or largest (`min`, `max`).

In korbase: `count()` and `T.points.sum()` inside `.columns(...)`, often with `group_by()`. See [Aggregates and grouping](queries.md#aggregates-and-grouping).

## Async and await

Some work, like waiting for the database, takes time. An `async def` function can pause at an `await` and let other work run meanwhile. This is how one Python process serves many requests at once.

In korbase: every query method is async, so you write `await db.run(...)`. See [Transactions and queries](transactions.md).

## Backend

The part that talks to the database. korbase does not speak to Postgres itself. It asks a driver to do it, and the driver is the backend. The default is asyncpg for Postgres, and a `postgresql+korpg://` DSN picks korpg instead. A `sqlite:` DSN uses a backend built on the standard library `sqlite3` module.

In korbase: the DSN picks the backend, and `Database.connect(dsn, backend=...)` overrides it. See [Connect and close](transactions.md#connect-and-close).

## Checksum

A short fingerprint of a file. If one byte of the file changes, the fingerprint changes too. It is a quick way to tell that a file was edited.

In korbase: `apply` stores the SHA-256 of each migration file it runs. `status` shows `changed` when a file no longer matches. See [Checksums and the version table](migrations.md#in-depth).

## Column

One named piece of data in a table, with a type, like `name` (text) or `age` (integer). Each row has a value for every column.

In korbase: a field of a model is a column, and `cols(User).name` is that column in a query. See [Columns and parameters](queries.md#run-a-query).

## Commit

Making the changes of a transaction permanent. Until the commit, other connections do not see them.

In korbase: `async with db.transaction()` commits when the block ends without an error. See [Transactions](transactions.md#transactions).

## Compiled query

SQL text built from your query code, with placeholders where the values go. It is built once, and then reused for every run, which is faster than building it each time.

In korbase: a builder compiles itself the first time it runs. See [Compiled once](queries.md#parameters-queries-built-once).

## Composite key

A primary key made of several columns, which together identify one row. Each column alone may repeat, but the pair may not.

In korbase: several `PK()` fields on one model. A composite key has no identity column, and a relation on it takes a tuple of field names. See [Composite keys](relations.md#composite-keys).

## Connection pool

Opening a connection to the database is slow, so a pool opens a few and lends them out. A query borrows one, uses it, and gives it back.

In korbase: `Database` holds a pool. Its size is set with `min_size` and `max_size` on Postgres, and with `size=` on SQLite. See [Pool size](korvex.md#pool-size) and [SQLite](sqlite.md).

## Constraint

A rule that the database enforces on a table: a primary key, a unique value, a foreign key, a `NOT NULL`, or a check. A change that breaks one is refused.

In korbase: a refused change raises a `KorbaseError` subclass, and `error.constraint` names the rule that was broken. See [The constraint](errors.md#the-constraint).

## CTE

A common table expression: a named query, written after `WITH`, that the main query reads like a table. A recursive one reads itself, which is how you walk a tree.

In korbase: `cte()` and `recursive()`. See [Recursive queries](queries.md#recursive-queries-with-recursive).

## Deadlock

Two transactions that each wait for a lock the other holds, so neither can go on. Postgres stops one of them.

In korbase: the stopped one raises `DatabaseBusy`, and you retry the whole transaction. See [Retry when the database is busy](errors.md#retry-when-the-database-is-busy).

## Driver

The library that speaks a database's own network protocol. Your code calls the driver, and the driver talks to the server.

In korbase: asyncpg or korpg for Postgres, and the standard library `sqlite3` module for SQLite. See [Connect and close](transactions.md#connect-and-close).

## DSN

A "data source name": one text that says where the database is and how to log in, like `postgresql://user:password@host/dbname`. For SQLite it is `sqlite:` followed by a file path, or `sqlite::memory:`.

In korbase: the text you give to `Database.connect(dsn)`. The migration commands read it from `KORBASE_DSN` or `--dsn`. See [Connect and close](transactions.md#connect-and-close).

## Event loop

The part of an async Python program that runs the paused functions and picks the next one that is ready. One loop serves all the requests of a process, so a slow call that does not `await` holds up every other request.

In korbase: a `Database` belongs to the event loop that opened it. See [Cancelled queries and the event loop](sqlite.md#cancelled-queries-and-the-event-loop).

## Expression index

An index built on a computed value, like `lower(email)`, instead of on the column itself. It speeds up searches that use the same expression.

In korbase: an `Index` over `lower()` or `upper()` of one column. See [Expression indexes](models.md#expression-indexes).

## Foreign key

A column whose values must exist in another table. A `posts.author_id` that points to `users.id` cannot name a user who does not exist. You also choose what happens to the posts when the user is deleted.

In korbase: the `FK("users.id", on_delete=...)` marker. See [Foreign keys](models.md#foreign-keys).

## Identity column

An integer column that the database numbers for you: 1, 2, 3, and so on, one new number for each new row.

In korbase: a single `int` primary key is one by default. See [Primary keys](models.md#primary-keys).

## In-memory database

A database that lives in RAM and is gone when it closes. It is fast and needs no file, which suits tests.

In korbase: the `sqlite::memory:` DSN. It uses one connection. See [Connect](sqlite.md#connect).

## Index

A side structure that lets the database find rows by some columns without reading the whole table. It makes reads faster and writes a little slower.

In korbase: `Index("author_id", "created_at")` in `@table(..., indexes=(...))`. See [Markers](models.md#markers).

## Join

A query that puts columns of two tables side by side, matching rows by a shared value, such as a post and its author. An inner join keeps only the rows that match. A left join keeps every row of the first table, with nothing on the other side when no row matches.

In korbase: `.join(Model)` and `.left_join(Model)`. See [Joins](relations.md#joins).

## Migration

A saved, numbered change to the database structure, like "create the users table". Applied in order, migrations bring any database to the same shape, and they stay in version control.

In korbase: a `0001_name.sql` file, written by `make` and run by `apply`. For local work, `dev` does both in one step. See [Migrations](migrations.md).

## Model

A Python class that describes one table. Its fields are the columns. Rows come back from queries as instances of it.

In korbase: a msgspec Struct, a dataclass or a TypedDict under `@table("name")`. See [Models](models.md).

## N+1 queries

A slow pattern: one query gets 100 users, then 100 more queries get each user's posts. That is 101 round trips to the database when 2 would do.

In korbase: `.load(...)` fills a relation for all the rows with one extra query. See [One query per relation](relations.md#one-query-per-relation).

## NULL

The database's value for "no value". It is not zero and not an empty string. A column that allows it is nullable.

In korbase: a field typed `Optional[T]` is nullable. Any other field is `NOT NULL`. In a query, `.where(note=None)` or `.is_null()` tests for it, because `== NULL` never matches. See [Nullability](models.md#nullability).

## Overhead

The time a tool adds on top of the bare driver for the same job.

In korbase: the `overhead µs` column of the benchmark, which is the korbase time minus the raw time. See [What is measured](benchmarks.md#what-is-measured).

## Parameter

A value sent to the database separately from the SQL text. The SQL holds a placeholder (`$1` on Postgres, `?1` on SQLite), and the value travels on its own.

In korbase: `param("name")` marks a value that you give when the query runs. A plain value, as in `.where(name="Ada")`, is sent the same way. A `param` compared with `==` cannot be `None`. See [Columns and parameters](queries.md#run-a-query).

## Partial index

An index that covers only the rows matching a condition, such as the rows where `active` is true. It is smaller and faster to keep up to date.

In korbase: `Index(..., where=...)`. See [Partial indexes](models.md#partial-indexes).

## PRAGMA

A SQLite command that changes a setting of the connection or the database file, such as `PRAGMA foreign_keys=ON`.

In korbase: korbase sets `journal_mode`, `foreign_keys` and `busy_timeout` for you. See [What korbase sets](sqlite.md#what-korbase-sets).

## Primary key

The column, or columns, that identify one row. No two rows share the same key, and it is never NULL.

In korbase: the `PK()` marker. A single `int` key is an identity column, which the database numbers for you. See [Primary keys](models.md#primary-keys).

## Ratio

How many times slower one thing is than another. 1.0 means equal.

In korbase: the `ratio` column of the benchmark is the korbase time divided by the raw driver time. See [Results](benchmarks.md#results).

## Raw SQL

SQL text that you write yourself and send as it is, instead of building it with korbase's query builders.

In korbase: `db.execute`, `db.fetch` and `db.fetchrow`. Only the values are sent as parameters, and the text is not checked. See [Raw SQL](transactions.md#raw-sql).

## Relation

A link between two tables, like a user and their posts, usually built on a foreign key. It lets you load the related rows together.

In korbase: `Rel(fk="author_id")` on a field that is not a column. See [Relations](relations.md).

## Review marker

A comment in a migration file that says "a person must check this statement", for example one that drops a column and loses its data.

In korbase: the line `-- korbase:review`. `apply` refuses to run while one is left in a pending file. See [Review markers](migrations.md#reviewing-a-file).

## Rollback

Undoing every change made in a transaction, as if it never happened. It runs by itself when an error leaves the block.

In korbase: an exception inside `async with db.transaction()` rolls back. Tests use this to leave no data behind. See [Testing](testing.md).

## Row

One record of a table: one user, one post. It holds a value for each column.

In korbase: a query returns each row as an instance of its model. See [The idea](models.md#the-idea).

## Row lock

A lock on the rows a query reads (`SELECT ... FOR UPDATE`). Other transactions cannot change or lock them until yours ends.

In korbase: `.for_update()` on a `select`, with `skip_locked` and `nowait`. See [Locking rows](transactions.md#locking-rows).

## Savepoint

A bookmark inside a transaction. You can roll back to it and undo only what came after, while the earlier work stays.

In korbase: a nested `tx.transaction()` is a savepoint. See [Transactions](transactions.md#transactions).

## Schema

Two meanings. The shape of a database: its tables, columns, keys and indexes. Also, in Postgres, a named folder of tables inside a database. Tables go in `public` by default.

In korbase: `make` compares your models with their tables in the `public` schema, and leaves other tables alone unless you pass `--all-tables`. See [How `make` works](migrations.md#in-depth).

## Scratch schema

A temporary schema made only to be thrown away. It gives a safe place to build something and compare it, without touching your real tables.

In korbase: `make` builds your models in `korbase_scratch_<pid>_<random>`, compares, and rolls it back. See [How `make` works](migrations.md#in-depth).

## SQL injection

An attack where a user types SQL into a form field, and the program pastes it into a query as text. The database then runs the attacker's commands. Sending values as parameters stops it.

In korbase: every value is a parameter (`$n` on Postgres, `?n` on SQLite), and names are checked and quoted. Raw SQL text is not checked, so never build it from user input. See [Raw SQL](transactions.md#raw-sql).

## SQLSTATE

A five-character code that Postgres sends with each error, such as `23505` for a unique violation. It says what kind of error it is, whatever the language of the message.

In korbase: on Postgres, the error class is chosen from the SQLSTATE. See [What the database did, what korbase raises](errors.md#what-the-database-did-what-korbase-raises).

## Subquery

A `select` written inside another query, for example to keep the authors who have at least one book.

In korbase: `exists()`, `col.in_(query)` and `query.scalar()`. See [Subqueries](queries.md#subqueries).

## Table

A grid that holds one kind of thing. Each row is one thing, and each column is one fact about it.

In korbase: a model describes one table. See [The idea](models.md#the-idea).

## Table rebuild

SQLite cannot change some parts of a table in place. The way around it: create a new table, copy the rows, drop the old one, and rename the new one.

In korbase: `make` writes the rebuild for you on SQLite. See [Table rebuilds](sqlite.md#table-rebuilds).

## Transaction

A group of changes that succeed together or not at all. If anything fails, the database goes back to how it was before.

In korbase: `async with db.transaction() as tx:`. It commits at the end of the block and rolls back on error. See [Transactions](transactions.md#transactions).

## Unique constraint

A rule that no two rows may have the same value in a column, like an email. The database refuses a second row with the same value.

In korbase: the `Unique()` marker. See [Markers](models.md#markers).

## Upsert

An insert that updates the existing row instead when the new one clashes with it on a unique value. The word joins "update" and "insert".

In korbase: `upsert(Model).values(...).on_conflict(...)`. See [Upsert](queries.md#upsert).

## Version table

A table where the tool records what it has already done, so it does not do it twice.

In korbase: `korbase_migrations` holds one row per applied migration: name, checksum and time. See [Checksums and the version table](migrations.md#in-depth).

## WAL

Write-ahead log, a SQLite mode. Changes go to a separate log file first, so readers do not block the writer and the writer does not block readers.

In korbase: korbase turns it on for file databases. See [What korbase sets](sqlite.md#what-korbase-sets).
