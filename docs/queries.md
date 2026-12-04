# Queries

**Use this when** you want to read, add, change or delete rows from Python,
without writing SQL by hand.

A query is a request to the database: "give me the users older than 18", or
"add this user". Databases read these requests in a language called SQL.
Korbase builds the SQL for you: you call `select`, `insert`, `update`,
`delete` or `upsert` on a [model](glossary.md#model), and nothing touches the
database until you pass the result to `db.run()` or `db.first()`.

## Run a query

This finds the users named Ada and prints them as a list of `User`. The
examples on this page use this model and run inside an `async` function, with
a `db` opened like this. The `users` table must exist: see
[Migrations](migrations.md).

```python
import asyncio
import dataclasses
import os
from typing import Annotated, Optional

from korbase import PK, Database, cols, delete, insert, select, table, update, upsert


@table("users")
@dataclasses.dataclass
class User:
    id: Annotated[int, PK()]
    name: str
    age: Optional[int] = None


async def main() -> None:
    async with await Database.connect(os.environ["KORBASE_DSN"]) as db:
        U = cols(User)
        users = await db.run(select(User).where(name="Ada"))
        print(users)  # a list[User]


asyncio.run(main())
```

`cols(User)` gives you the [columns](glossary.md#column) of a model as
attributes: `cols(User).name`. An unknown name raises `KorbaseError`.

## Safe and typed

Most requests contain values that change: the age, the name typed by a user.
You write them as plain Python values: `.where(name="Ada")`. Korbase sends
the SQL text and the values to the database separately, and never pastes a
value into the text. This is what stops
[SQL injection](glossary.md#sql-injection): a name like
`x'; DROP TABLE users; --` is only ever data, so the database never reads it
as a command.

The results are typed. `db.run(select(User))` is a `list[User]` for your
editor and for pyright or mypy, so `user.name` autocompletes and a typo is
flagged before you run anything.

The SQL shown on this page is for Postgres, which numbers the values `$1`,
`$2`. SQLite writes `?1`, `?2` instead.

## What a query returns

Your editor knows the type of the result from the builder you pass:

```python
users = await db.run(select(User))                      # list[User]
user = await db.first(select(User).where(id=1))         # User | None
changed = await db.run(update(User).set(age=37).where(id=1))   # int
```

| Builder | `db.run()` gives | `db.first()` gives |
|---|---|---|
| `select`, `insert`, `upsert` | `list[User]` | `User \| None` |
| `select(...).columns(...)` | `list[tuple]` | `tuple \| None` |
| `update`, `delete` | `int`, the number of rows changed | not allowed |
| `update` or `delete` with `.returning()` | `list[User]` | `User \| None` |

`db.first()` returns `None` when no row matches, and the type says so: your
editor reminds you to check. On an `update` or `delete` without
`.returning()`, `db.first()` raises `KorbaseError`.

## Select

`select` reads rows. Filtering with `where()` is explained in the next
section.

```python
q = (
    select(User)
    .where(U.age > 18, name="bob")
    .order_by(U.name.asc(), U.id.desc())
    .limit(10)
    .offset(20)
)
rows = await db.run(q)
```

- `order_by()` takes `col.asc()`, `col.desc()` or a plain column (ascending).
- `limit()` and `offset()` take an `int` or a `param(...)`.

## Filter with where()

`where()` takes conditions, `column=value` pairs, or both. Everything you
give it is joined with AND.

```python
await db.run(select(User).where(id=1))                           # id = 1
await db.run(select(User).where(U.age > 18, U.name.like("A%")))  # both conditions
await db.run(select(User).where(U.age > 18, name="Ada"))         # a condition and a keyword
await db.run(select(User).where(age=None))                       # age IS NULL
```

- A keyword such as `name="Ada"` means "equals". With `None` it means
  `IS NULL`. An unknown column name raises `KorbaseError`.
- A condition is an expression built from a column: `U.age > 18`. A boolean
  column is a condition by itself: `.where(P.published)`, with `P = cols(Post)`
  for a `Post` model that has a `published` field.
- `where()` can be called several times. The conditions are joined with AND.
  `where()` with nothing in it raises `TypeError`.

## Operators

| Python | SQL |
|---|---|
| `col == x`, `col != x` | `=`, `<>` |
| `col == None`, `col != None` | `IS NULL`, `IS NOT NULL` |
| `<`, `<=`, `>`, `>=` | the same operator |
| `col.like(x)`, `col.ilike(x)` | `LIKE`, `ILIKE` (SQLite: `LIKE` for both) |
| `col.is_null()`, `col.is_not_null()` | `IS NULL`, `IS NOT NULL` |
| `col.in_(values)` | `= ANY($n)`, with a list or a `param(...)` (SQLite: `IN (SELECT value FROM json_each(?n))`) |
| `a & b`, `a \| b`, `~a` | `AND`, `OR`, `NOT`, in parentheses |

To say AND, put the conditions side by side in `where()`. You need `&`, `|`
and `~` only for OR, NOT, or a mix: each side goes in parentheses.

```python
adults_or_named = select(User).where((U.age >= 18) | (U.name == "Ada"))
```

`like()` and `ilike()` take `escape=`, one character that makes the `%` and
`_` after it literal. Korbase does not escape the pattern for you: you write
the escaped text.

```python
await db.run(select(User).where(U.name.like("art\\_1\\%", escape="\\")))   # matches "art_1%" only
```

```sql
SELECT ... FROM "users" WHERE "users"."name" LIKE $1 ESCAPE '\'
```

Never `and`, `or` or `not`: see [In depth](#why-and-and-or-raise).
For `+`, `-`, `*`, `/` and `%` on columns, see [Arithmetic](#arithmetic).

## Insert

```python
[user] = await db.run(insert(User).values(name="Ada", age=36))
```

- `values()` lists the columns to write. A column left out gets its default.
- An insert always returns the written row, with all its columns, so you
  get the `id` the database chose. There is no `.returning()` on `insert`.
  `db.run()` gives a list with one row, and `[user] =` takes it out of the
  list. `db.first()` gives the row directly.

### Insert many rows

To write several rows at once, pass a list of dicts to `rows()`. Korbase
sends one statement, not one per row.

```python
users = await db.run(insert(User).rows([
    {"name": "Ada", "age": 36},
    {"name": "Alan", "age": 41},
]))
# [User(id=1, name='Ada', age=36), User(id=2, name='Alan', age=41)]
```

Each dict uses the same keys as `values()`. A column left out of every dict
gets its default. The rows come back in the order you gave them, with the
values the database chose (such as `id`). The SQL for these two rows is in
[The SQL Korbase sends](#the-sql-korbase-sends).

Korbase raises `KorbaseError` when:

- the list is empty;
- the dicts do not all have the same keys (a column cannot be set for one
  row and left to its default for another: use two inserts);
- a key is not a column of the model;
- the statement would bind more than 32766 values (rows times columns).
  Split the list into batches:

```python
rows = [{"name": f"user{i}", "age": i} for i in range(20_000)]
for start in range(0, len(rows), 5_000):
    await db.run(insert(User).rows(rows[start : start + 5_000]))
```

`rows()` and `values()` replace each other: the last one you call wins.
`rows()` also works on `upsert`, see [Upsert](#upsert).

## Update and delete

```python
changed = await db.run(update(User).set(name="Ada", age=37).where(id=1))
removed = await db.run(delete(User).where(id=1))
```

- `update` and `delete` need a `where()`, or the query raises `KorbaseError`.
  To change or remove every row on purpose, call `.all_rows()`.
- `db.run()` returns the number of rows changed, as an `int`: `1` if the
  row existed, `0` if no row matched.
- To get the rows back instead, add `.returning()`. `db.run()` then returns a
  list of models, `db.first()` the first:

```python
[old] = await db.run(delete(User).where(id=1).returning())
```

## Parameters: queries built once

A plain value is part of the builder: `.where(name="Ada")` is a query about
Ada, and nothing else. Builders are immutable: `where()` or `limit()`
returns a new builder and leaves the old one as it was. The first time a
builder is needed, it [compiles](glossary.md#compiled-query) to SQL text and
a tuple of slots, and it keeps the result. A builder made inside a function is
compiled again on every call.

For a query that runs many times with different values, build it once at
module level, with [parameters](glossary.md#parameter). A parameter is a
named blank, such as `param("min")`, that you fill in when the query runs.
Pass the values to `db.run()` by name:

```python
from korbase import param

ADULTS = select(User).where(U.age > param("min")).order_by(U.name.asc()).limit(param("n"))

rows = await db.run(ADULTS, min=18, n=10)
rows = await db.run(ADULTS, min=21, n=50)
```

This compiles once and runs as often as you like, which is the fast way.
`param()` works in `where()` conditions, `values()`, `set()`, `limit()` and
`offset()`. A keyword takes one too: `.where(id=param("id"))`.

`db.run(q, **params)` builds the argument list from the slots of the compiled
query. A missing or an unexpected parameter name raises `KorbaseError`. To see
the SQL and the slots, see [How a query compiles](#how-a-query-compiles).

## Aggregates and grouping

An aggregate turns many rows into one value: how many, the total, the
average. Say you keep a to-do list, and you want the number of open tasks and
their points for each list, biggest first:

```python
from korbase import cols, count, select

T = cols(Task)

per_list = (
    select(Task)
    .columns(T.list_id, count(), T.points.sum())
    .where(done=False)
    .group_by(T.list_id)
    .having(count() > 1)
    .order_by(count().desc())
    .limit(3)
)

rows = await db.run(per_list)   # [(1, 3, 9)]: list 1 has 3 open tasks worth 9 points
```

This example uses a `Task` model with the fields `id`, `list_id`, `done` and
`points`. Its SQL is in [The SQL Korbase sends](#the-sql-korbase-sends).

`columns()` replaces the whole row with the items you list, so each result
is a tuple, in the order you gave. `group_by()` makes one row per value of the
column. `having()` keeps only the groups that match, as `where()` keeps rows.
`where()` runs first, on rows, and `having()` runs after, on groups.

### The aggregates

| Python | SQL | Result |
|---|---|---|
| `count()` | `count(*)` | `int`, the rows in the group |
| `col.count()` | `count(col)` | `int`, the rows where `col` is not null |
| `col.sum()` | `sum(col)` | the column type, or `None` |
| `col.avg()` | `avg(col)` | always a `float`, or `None` |
| `col.min()`, `col.max()` | `min(col)`, `max(col)` | the column type, or `None` |

`sum`, `avg`, `min` and `max` give `None` when there is nothing to add up,
and `count` gives `0`. Values come back as the column type, not as raw
database values. `min()` of a `date` column is a `date`, also on SQLite,
which stores dates as text. `avg` is a `float` on both databases: see
[Differences between Postgres and SQLite](#differences-between-postgres-and-sqlite).

An aggregate can go in `having()`, with `>`, `<`, `==` and the other
operators, and in `order_by()`, with `.asc()` or `.desc()`.

### One value

`db.value()` runs a query that selects one column or aggregate, and returns
that single value. It returns `None` when there is no row. A query with
no `group_by()` always returns one row, so `count()` gives `0`, not `None`:

```python
open_tasks = await db.value(select(Task).columns(count()).where(done=False))
best = await db.value(select(Task).columns(T.points.max()))   # int | None
```

For a `sum()` that you want as a number, write `... or 0`. For a `count()`
you do not need it.

With no `group_by()` and no row, `db.first()` still returns a tuple, for
example `(0, None)`. With a `group_by()` and no row, there are no groups:
`db.run()` returns `[]` and `db.first()` returns `None`.

`db.value()` raises `KorbaseError` if the query does not select exactly one
item.

### What Korbase refuses

These raise `KorbaseError` when the query is compiled, which happens the
first time you run it:

- `columns()` with nothing in it.
- A plain column next to an aggregate, when the column is not in
  `group_by()`. The database could not tell which value to show.
- `having()` on a query with no aggregate and no `group_by()`.

More limits:

- `.load()` is not available on a `columns()` query. It has no rows of the
  model to fill.
- Postgres has no `min` or `max` for `uuid` columns, so `.min()` and `.max()`
  on one fail in the database. It has none for `bool` columns either
  (SQLite has).
- SQLite sums `Decimal` columns as floating point, so round the result if you
  need an exact amount.

Aggregates also work over a join: see [Joins](relations.md#joins).

The editor knows the type of each tuple for up to six items in `columns()`.
Calling `columns()` again replaces the list, and clears `group_by()` and
`having()`.

## Arithmetic

You can add, subtract, multiply, divide and take the remainder of columns
with `+`, `-`, `*`, `/` and `%`. The classic case is a balance that goes
down by 10, which the database must do in one step so that two requests
cannot overwrite each other:

```python
from korbase import cols, param, select, update

A = cols(Account)

await db.run(update(Account).set(balance=A.balance - 10).where(id=1))
```

This example uses an `Account` model with the fields `id` and `balance`, and
a `Line` model with `id`, `qty` and `price`. The `10` is a bound value,
like any other value in Korbase: it is never pasted into the SQL text. Each
operation is wrapped in parentheses, so the order you wrote is the order the
database uses. The SQL for this page's arithmetic examples is in
[The SQL Korbase sends](#the-sql-korbase-sends).

An arithmetic expression can go in four places:

```python
L = cols(Line)

# a condition, in where(): compare it with something
big = await db.run(select(Line).where(L.qty * L.price > 100))

# a result column, in columns(): each row is a tuple
totals = await db.run(select(Line).columns(L.id, L.qty * L.price))   # [(1, 60), (2, 150)]

# a sort key, in order_by()
by_size = await db.run(select(Line).order_by((L.qty + L.price).desc()))

# the new value of a column, in update().set()
await db.run(update(Account).set(balance=A.balance * param("rate")).where(id=1), rate=2)
```

A `param()` in arithmetic takes the type of the column beside it, and korbase checks the value you pass when the query runs. Here `balance` is an `int`, so `rate=2` works and `rate=1.5` raises `KorbaseError`: Postgres would round the result and SQLite would store a float in an integer column.

An operand is a column, a plain value, or a `param(...)`. The value can be on
the left too: `100 - L.qty` gives `($1 - "lines"."qty")`. Put parentheses
around an expression before you call a method on it: `(L.qty + L.price).desc()`.

### Types

The result type follows the operands, and your editor knows it:

| Operands | Result |
|---|---|
| `int` and `int` | `int` |
| `float` with anything | `float` |
| `Decimal` with `int` or `Decimal` | `Decimal` |
| `%` | `int` only |

A column that may be `None` gives a result that may be `None`: in SQL, NULL
plus anything is NULL. A `str` column plus an `int` is an error in pyright
before you run anything.

Division follows the database. Two integers give an integer, and the
fraction is dropped: `7 / 2` is `3` on both Postgres and SQLite. To get a
fraction, use a float: `L.qty / 2.0`. Dividing by zero is different on the two
databases: see [Differences between Postgres and SQLite](#differences-between-postgres-and-sqlite).

### What Korbase refuses

These raise `KorbaseError`:

- Arithmetic on a column that is not a number: `str`, `bool`, `UUID` and JSON
  columns. Dates and times take only `timedelta`, see below.
- `%` with a float or a `Decimal`.
- A `Decimal` column or value on SQLite. SQLite stores a `Decimal` as text and
  would compute in floating point, so the result could be off by a cent.
  Use Postgres, or store whole cents in an `int` field.
- An expression in `insert()` or `upsert()` values. They take plain values
  and `param(...)`. To compute from the old value, use `update()`.
- A column of another table in `update().set()`. The new value can use only
  the columns of the table you update.
- An expression alone in `where()`. Compare it: `.where(L.qty + 1 > 3)`.
- An expression in `group_by()`. It takes columns only.

### Dates and times

Add or subtract a `timedelta` on a `datetime` or `date` column. The result has
the type of the column, and it works in `where()`, `columns()`, `order_by()`
and `update().set()`. This example uses a `Comment` model with a `created`
field of type `datetime`:

```python
from datetime import datetime, timedelta, timezone
from korbase import cols, param, select, update

C = cols(Comment)

week_later = await db.run(select(Comment).columns(C.id, C.created + timedelta(days=7)))
await db.run(select(Comment).where(C.created - timedelta(hours=1) > datetime.now(timezone.utc)))
await db.run(update(Comment).set(created=C.created + param("shift")).where(id=1), shift=timedelta(minutes=5))
```

- The `timedelta` can be on the left: `timedelta(days=1) + C.created`.
- A `date` column takes whole days only. `timedelta(hours=12)`, as a literal
  or as the value of a `param()`, raises `KorbaseError`.
- These raise `KorbaseError`: a time column (its value wraps at midnight),
  `date - date` and `datetime - datetime`, `timedelta - column`, and any
  operand that is not a `timedelta`, such as `C.created + 1`.
- SQLite computes the shift in its own way, and it depends on the text format
  of the stored dates: see
  [Differences between Postgres and SQLite](#differences-between-postgres-and-sqlite).

To find the rows older than 30 days, compute the bound in Python. It is the
simplest form, and a comparison with a value can use an index on the column:

```python
await db.run(select(Comment).where(C.created < datetime.now(timezone.utc) - timedelta(days=30)))
```

## Functions

`lower()`, `upper()`, `length()`, `coalesce()` and `now()` are SQL functions
you can use in a query. `func()` calls any other SQL function by name.

```python
from korbase import cols, coalesce, length, lower, select, update

U = cols(User)

rows = await db.run(select(User).columns(lower(U.name), length(U.name)))  # [("ada", 3), ...]
ada = await db.run(select(User).where(lower(U.name) == "ada"))
await db.run(update(User).set(age=coalesce(U.age, 0)).where(id=1))
```

```sql
SELECT lower("users"."name"), length("users"."name") FROM "users"
SELECT ... FROM "users" WHERE lower("users"."name") = $1
UPDATE "users" SET "age" = coalesce("users"."age", $1) WHERE "users"."id" = $2
```

- `lower(x)` and `upper(x)` change the case of text. `length(x)` is the number
  of characters in text.
- `coalesce(a, b, ...)` gives the first value that is not `NULL`. Its type is
  the type of the first argument that has one.
- `now()` is the current UTC time, from the database clock. What it returns on
  SQLite is described in
  [Differences between Postgres and SQLite](#differences-between-postgres-and-sqlite).
- `func("name", *args, type=int)` calls `name(...)`. The name may hold only
  letters, digits and underscores, otherwise `KorbaseError` is raised.
  Korbase does not check that the function exists: the database reports an
  unknown name when the query runs. `type=` gives the Python type of the
  result, which your editor uses. Plain values are bound, as always.
- `count()` is an aggregate, see [Aggregates and grouping](#aggregates-and-grouping).

### Where a function can go

A function can be used in the same places as arithmetic: in `columns()`, in
`where()` (compared with an operator, as above), in `order_by()`, and as the
new value in `update().set()`. It can use columns of the tables in the query,
and `update().set()` takes only columns of the table being updated.

Korbase refuses, with `KorbaseError`:

- a function alone in `where()`: compare it, `lower(U.name) == "ada"`;
- a function in `insert()` or `upsert()` values, or in `rows()`. These take
  plain values and `param(...)`. To compute from the old value, use `update()`;
- a function in `group_by()`, which takes columns only.

A function that returns a number can take part in arithmetic, such as
`length(U.name) + 1`.

## CASE

`case()` gives one value out of several, depending on conditions. It is
`CASE WHEN ... THEN ... ELSE ... END` in SQL:

```python
from korbase import case, cols, select

U = cols(User)
label = case((U.age < 18, "minor"), else_="adult")

rows = await db.run(select(User).columns(U.name, label))   # [("Ada", "adult"), ...]
```

```sql
SELECT "users"."name", CASE WHEN "users"."age" < $1 THEN $2 ELSE $3 END FROM "users"
```

- Each branch is a `(condition, value)` pair. The first condition that holds
  gives its value. Without `else_`, the result is `NULL` when none holds.
- A condition is a comparison, `is_null()`, `in_()`, or `&`, `|`, `~` of
  them. Anything else raises `KorbaseError`, and so does `case()` with no branch.
- The value can be a column, a function, a `param(...)` or a plain value.
- `case()` can be used wherever a function can, including `update().set()`.

## DISTINCT

`.distinct()` removes duplicate rows from the result (`SELECT DISTINCT`):

```python
statuses = await db.run(select(User).columns(U.age).distinct().order_by(U.age))
```

```sql
SELECT DISTINCT "users"."age" FROM "users" ORDER BY "users"."age"
```

It works with `columns()`, `order_by()`, `limit()` and joins. On a full model,
it removes rows that are identical in every column.

## Joins

To read columns of two or three tables side by side, in one query, use
`join()`. It is explained in [Relations](relations.md#joins). The next section
covers the case of a table joined to itself.

## Aliases and self-joins

A table can join to itself: a follow link points from one account to another
account in the same table. Give the second copy of the model a name with
`alias()`:

```python
from korbase import alias, cols, param, select

F = cols(Follow)
back = alias(Follow, "back")   # a second copy of Follow, named "back" in the SQL
B = cols(back)                 # its columns: "back"."user_id", "back"."follows_id"

# The ids of the mutual follows of account 1: 1 follows them and they follow 1.
friends = (
    select(Follow)
    .join(back, on=(F.user_id == B.follows_id) & (F.follows_id == B.user_id))
    .columns(F.follows_id)
    .where(F.user_id == param("me"))
)
rows = await db.run(friends, me=1)   # a list of one-item tuples
```

- `alias(Model, "name")` gives a second copy of a model under that name.
  Use letters, digits and `_` in the name.
- `cols(alias)` gives the columns of that copy, written with its name:
  `"back"."user_id"`.
- `join(alias, on=...)` needs `on=`. Leaving it out raises `KorbaseError`.
- A self-join without an alias is refused: `select(Follow).join(Follow)`
  raises `KorbaseError`. Two aliases with the same name in one query are
  refused too.
- A column of a table that is not in the query is refused. For example,
  `select(Follow).where(cols(Account).id == 1)` raises `KorbaseError`. Without
  this check, Korbase would build SQL that the database rejects. Add the table
  with `join()`, or move the condition into a subquery.

## Subqueries

A subquery is a `select` written inside another query. Four forms:

| Python | SQL | Used as |
|---|---|---|
| `col.in_(query)` | `col IN (SELECT ...)` | a condition |
| `exists(query)` | `EXISTS (SELECT ...)` | a condition, true when the query gives a row |
| `~exists(query)` | `NOT EXISTS (SELECT ...)` | a condition |
| `query.scalar()` | `(SELECT ...)` | one value: a column, a condition, a sort key or a new value in `set()` |

`in_()` and `scalar()` need a query that selects one column. Otherwise
`KorbaseError` is raised.

```python
from korbase import cols, count, exists, select

a = cols(Author)
b = cols(Book)

# Authors who have at least one book. The subquery uses a.id of the outer query.
with_books = select(Author).where(exists(select(Book).where(b.author_id == a.id)))

# Books of the authors named Ada.
ada_books = select(Book).where(b.author_id.in_(select(Author).columns(a.id).where(a.name == "Ada")))

# Each author with the number of books: one value per row.
books = select(Book).columns(count()).where(b.author_id == a.id).scalar()
per_author = await db.run(select(Author).columns(a.name, books))   # [("Ada", 3), ...]
```

```sql
SELECT "authors"."name", (SELECT count(*) FROM "books" WHERE "books"."author_id" = "authors"."id") FROM "authors"
```

A subquery that uses a column of the outer query is correlated, as `a.id`
above. It can go in `columns()`, `where()`, `order_by()`, `update().set()`
and `delete().where()`. A `param()` inside a subquery is numbered with the
other parameters, and you pass it to `db.run()` as usual.

!!! warning "Correlated subquery on the same table: use alias()"
    A subquery on the same table as the outer query reads every column as its
    own. `select(Emp).where(exists(select(Emp).where(e.manager_id == e.id)))`
    compares the inner row with itself and finds nothing, with no error. Give
    the inner copy a name with `alias()` and use its columns:

    ```text
    boss = alias(Emp, "boss")
    B = cols(boss)
    select(Emp).where(exists(select(boss).where(B.id == e.manager_id)))
    ```

    A subquery that does not use a column of the outer query is fine on the
    same table.

### Keep the newest N rows

Delete every notification except the five newest:

```python
from korbase import cols, delete, select

N = cols(Notification)
newest = select(Notification).columns(N.id).order_by(N.created.desc(), N.id.desc()).limit(5)
removed = await db.run(delete(Notification).where(~N.id.in_(newest)))   # a count
```

This is safe because `id` is a primary key and is never NULL. For a column
that can be NULL, read the warning below first.

### Care with NULL

- `~col.in_(query)` is `NOT IN`. If the subquery gives one NULL, `NOT IN` is
  never true, so the query returns no row at all. Prefer `~exists(...)` with a
  condition that links the tables, which has no such trap.
- `scalar()` gives `None` when the subquery returns no row or a NULL, such as
  `max()` of an empty table. Use `coalesce()` for a default:
  `coalesce(books, 0)`.

## Recursive queries (WITH RECURSIVE)

A common table expression, or CTE, is a named query that the main query reads,
written after `WITH`. A recursive CTE reads itself, which is how you walk a
tree such as invitations: each account was invited by one other account.
`recursive()` makes that CTE, and `cte()` makes a plain one. Both return a
CTE that you use like an [alias](#aliases-and-self-joins): `select(tree)`,
`cols(tree)` and `join(tree, on=...)`.

```python
from korbase import cols, cte, param, recursive, select

c = cols(Invite)   # an invitation: id, inviter_id and level

# The account with id param("root"), then everyone it invited, and their invitees.
tree = recursive(
    Invite,
    "tree",
    base=select(Invite).where(c.id == param("root")),
    step=lambda t: select(Invite).join(t, on=c.inviter_id == cols(t).id).where(c.level <= param("max_level")),
)

invited = await db.run(select(tree).order_by(cols(tree).id), root=1, max_level=3)   # a list[Invite]
```

- `select(tree)` returns rows of the model, like `select(Invite)` does.
- `join(tree, on=...)` joins the tree to another table. Each row is a tuple:
  `select(Account).join(tree, on=cols(Account).invite_id == cols(tree).id)`
  gives `(Account, Invite)` pairs.
- `in_()` takes the tree as a subquery:
  `select(Account).where(cols(Account).invite_id.in_(select(tree).columns(cols(tree).id)))`.
- `cte(Invite, "old", select(Invite).where(c.level >= 1))` is a plain `WITH`,
  with no recursion. Read it with `select(old)`.

Put a stop condition in the step's `where()`, such as a limit on `level` as
above. Without one, a recursive query over cyclic data never ends. The base
and the step are joined with `UNION ALL`, so a loop of invitations keeps
producing rows.

The parts are checked when you build them. `KorbaseError` is raised for:

- a `base` or `step` that is not a plain `select(Model)`. It cannot use
  `columns()`, `order_by()`, `limit()`, `offset()`, `distinct()`, `load()` or
  `for_update()`.
- a `base` that joins, or that reads another CTE.
- a `step` that does not read its own CTE. Join it or select from it.
- a `step` that reads another CTE.

A plain `cte()` query may filter with `where()`, but it cannot join or use
`columns()`.

## Upsert

An upsert inserts a row, or updates the existing one on a conflict. Like an
insert, it always returns the written row.

```python
[user] = await db.run(upsert(User).values(id=1, name="Ada", age=1).on_conflict("id"))
```

- `on_conflict()` names the columns that must clash. It is required.
- The columns in the `SET` list are the inserted columns, minus the conflict
  columns and the primary key. The primary key is never rewritten.
- If nothing is left to set, the upsert does nothing on conflict (`DO NOTHING`).

To upsert many rows in one statement, use `rows()` as in
[Insert many rows](#insert-many-rows):

```python
users = await db.run(
    upsert(User)
    .rows([{"id": 1, "name": "Ada", "age": 37}, {"id": 2, "name": "Alan", "age": 42}])
    .on_conflict("id")
)
```

The same rules apply. One more: two rows with the same conflict key (here,
the same `id`) raise `KorbaseError`, because the database could not tell
which one should win. The SQL is in
[The SQL Korbase sends](#the-sql-korbase-sends).

### Set the columns a clash updates

By default a clash writes every inserted column. `.set(...)` names the columns
that a clash updates instead, and the others keep their stored value. A value
can be a plain value, `param()`, a column of this table, or arithmetic or a
function of those. `excluded(User)` is the row that failed to insert:
`excluded(User).age` is the new age, and `cols(User).age` is the stored one.

```python
from korbase import coalesce, excluded

c, e = cols(User), excluded(User)
# Update only age, and keep the stored age when the new one is NULL
[user] = await db.run(upsert(User).values(id=1, name="Ada").on_conflict("id").set(age=coalesce(e.age, c.age)))
```

A counter adds the new value to the stored one. For a `Page` model with a
`views` column:

```python
c, e = cols(Page), excluded(Page)
await db.run(upsert(Page).values(id=1, views=1).on_conflict("id").set(views=c.views + e.views))
```

- `.set(...)` needs `.on_conflict(...)`, as an upsert does.
- `set()` with no columns, a column of another table, or an unknown column
  raises `KorbaseError`.

### Do nothing on a clash

`.do_nothing()` keeps the existing row on a clash. It is the replacement for
SQLite's `INSERT OR IGNORE`, and it works on Postgres too.

```python
# Any unique clash is ignored and the existing row stays
await db.run(upsert(User).values(id=1, name="Ada").do_nothing())

# Only a clash on id is ignored; a clash on another unique column still raises
await db.run(upsert(User).values(id=1, name="Ada").on_conflict("id").do_nothing())
```

- Without `.on_conflict(...)`, a clash on any unique column is ignored. With
  it, only a clash on those columns is.
- An ignored row is not returned. A single ignored insert gives `[]`, and with
  `rows()` only the rows that were inserted come back.
- `do_nothing()` and `set()` cannot be combined. Doing so raises `KorbaseError`.

### No INSERT OR REPLACE

korbase has no `INSERT OR REPLACE`. On SQLite it deletes the existing row and
inserts a new one, so delete cascades can run and the row gets a new rowid.
Use an upsert instead, with `.set(...)` to choose the columns a clash writes.
The row is updated in place.

## Row locks

`for_update()` locks the rows that a `select` reads, until your transaction
ends. Use it to read a row and write it back without someone else changing it
in between. It only makes sense inside `db.transaction()`. How to use it,
including `skip_locked` and `nowait`, is in
[Locking rows](transactions.md#locking-rows).

## Typed columns

`cols(Post).titel` is a typo, and by default nothing tells you until the
query runs. Korbase can generate a small module that tells your editor which
columns each model has and what type each one holds. Then `cols(Post).title`
is a `Column[str]`, and `cols(Post).titel` is an error in pyright or mypy
before you run anything. Comparing a column with the wrong type is an error
too: `cols(Post).id == "3"` when `id` is an `int`, or `like()` on a column
that is not a `str`.

Run the command once, with the module that holds your models and the file to
write:

```sh
python -m korbase.stubs app.models -o app/columns.py
```

Then import `cols` from the generated module instead of from `korbase`:

```python
from app.columns import cols
from app.models import Post
from korbase import select

P = cols(Post)
recent = select(Post).where(P.title.like("A%")).order_by(P.id.desc())
```

At runtime it is the same object as `korbase.cols(Post)`: the generated
module only adds the types. Do not edit it by hand. Rerun the command after
you add, rename or retype a field, and commit the file with your models. To
make sure nobody forgets, add `--check` to your CI:

```sh
python -m korbase.stubs app.models -o app/columns.py --check
```

`--check` writes nothing. It exits with 1 and a message if the file is out of
date.

The generated module has one class per model, found by the names the models
module gives them. It stops with an error if the module has no model, or if
two models share a name. A field type it cannot show, such as a class of your
own, becomes `Any`, so it is never wrongly rejected.

Two limits. Keyword filters, as in `.where(title="x")`, are still checked
only when the query is built: a typo there raises at runtime, not in the
editor. Use `.where(P.title == "x")` when you want the editor to check it.
And `@table` keeps the class type, so `db.run(select(Post))` is a
`list[Post]` even without the generated module.

## In depth

### How a query compiles

Postgres takes positional arguments: `$1`, `$2`. SQLite writes `?1`, `?2`
instead. `compile()` returns the SQL and one slot per `$n`, in order. A slot is
a `param(...)` or a fixed value.

```python
import dataclasses
from typing import Annotated, Optional

from korbase import PK, cols, param, select, table


@table("users")
@dataclasses.dataclass
class User:
    id: Annotated[int, PK()]
    name: str
    age: Optional[int] = None


ADULTS = select(User).where(cols(User).age >= param("min"), name="bob").limit(10)

c = ADULTS.compile()
print(c.sql)
print([s.name if hasattr(s, "name") else s.value for s in c.slots])
```

It prints the SQL, then the slots `['min', 'bob', 10]`:

```sql
SELECT "users"."id", "users"."name", "users"."age" FROM "users" WHERE ("users"."age" >= $1 AND "users"."name" = $2) LIMIT $3
```

The same named parameter used twice gets the same `$n`.

### The SQL Korbase sends

A plain value and a `param(...)` give the same SQL: each one is a `$n`. The
SQL below is for Postgres. On SQLite it is the same, with `?1`, `?2` and so on
in place of `$1`, `$2`.

The basic builders:

```sql
SELECT "users"."id", "users"."name", "users"."age" FROM "users" WHERE ("users"."age" > $1 AND "users"."name" = $2) ORDER BY "users"."name" ASC, "users"."id" DESC LIMIT $3 OFFSET $4
INSERT INTO "users" ("name", "age") VALUES ($1, $2) RETURNING "id", "name", "age"
UPDATE "users" SET "name" = $1, "age" = $2 WHERE "users"."id" = $3
DELETE FROM "users" WHERE "users"."id" = $1
INSERT INTO "users" ("id", "name", "age") VALUES ($1, $2, $3) ON CONFLICT ("id") DO UPDATE SET "name" = EXCLUDED."name", "age" = EXCLUDED."age" RETURNING "id", "name", "age"
```

The aggregate query of [Aggregates and grouping](#aggregates-and-grouping):

```sql
SELECT "tasks"."list_id", count(*), sum("tasks"."points") FROM "tasks" WHERE "tasks"."done" = $1 GROUP BY "tasks"."list_id" HAVING count(*) > $2 ORDER BY count(*) DESC LIMIT $3
```

The two rows of [Insert many rows](#insert-many-rows):

```sql
-- Postgres
INSERT INTO "users" ("name", "age") VALUES ($1, $2), ($3, $4) RETURNING "id", "name", "age"
-- SQLite
INSERT INTO "users" ("name", "age") VALUES (?1, ?2), (?3, ?4) RETURNING "id", "name", "age"
```

The first example of [Arithmetic](#arithmetic):

```sql
UPDATE "accounts" SET "balance" = ("accounts"."balance" - $1) WHERE "accounts"."id" = $2
```

The four places an arithmetic expression can go, in the order of the example:

```sql
SELECT "lines"."id", "lines"."qty", "lines"."price" FROM "lines" WHERE ("lines"."qty" * "lines"."price") > $1
SELECT "lines"."id", ("lines"."qty" * "lines"."price") FROM "lines"
SELECT "lines"."id", "lines"."qty", "lines"."price" FROM "lines" ORDER BY ("lines"."qty" + "lines"."price") DESC
UPDATE "accounts" SET "balance" = ("accounts"."balance" * $1) WHERE "accounts"."id" = $2
```

The upsert of many rows, from [Upsert](#upsert):

```sql
-- Postgres
INSERT INTO "users" ("id", "name", "age") VALUES ($1, $2, $3), ($4, $5, $6) ON CONFLICT ("id") DO UPDATE SET "name" = EXCLUDED."name", "age" = EXCLUDED."age" RETURNING "id", "name", "age"
-- SQLite
INSERT INTO "users" ("id", "name", "age") VALUES (?1, ?2, ?3), (?4, ?5, ?6) ON CONFLICT ("id") DO UPDATE SET "name" = EXCLUDED."name", "age" = EXCLUDED."age" RETURNING "id", "name", "age"
```

### Differences between Postgres and SQLite

**Average.** `avg` is a `float` on both databases. Postgres would otherwise
return a `Decimal`, so Korbase casts it (`CAST(avg(col) AS DOUBLE PRECISION)`).
SQLite already returns a float.

**Typed values in arithmetic.** On Postgres, a float value is sent with a
cast, `$1::float8`, and a `Decimal` with `$1::numeric`, so the database never
has to guess the type.

**Dividing by zero.** Postgres stops the query, and `db.run()` raises
`korbase.DatabaseError`. SQLite does not fail: the result is `NULL`, which
comes back as `None`. If the divisor can be zero, check for it in `where()`,
or test the value in Python.

**`now()`.** It is the current UTC time, from the database clock. On Postgres
it is `now()`. SQLite has no clock type, so `now()` gives text in the form
Korbase writes for timezone-aware datetimes, such as
`2026-12-03T10:00:00.123000+00:00`. On SQLite the precision is milliseconds,
and the last three digits are zeros.

**Date shifts.** On SQLite, the shift is computed to the microsecond, in the
text format Korbase writes, so comparisons and `order_by()` stay correct. This
depends on that format. A row written by another tool in a different format,
such as `YYYY-MM-DD HH:MM:SS` without microseconds, gives wrong or `NULL`
results. Rewrite such rows in Korbase's format first.

A shift whose result is out of range (before year 1 or after year 9999) gives
`NULL` on SQLite, where Postgres raises an error.

**Decimals.** Arithmetic on `Decimal` is refused on SQLite, and `sum()` of a
`Decimal` column is computed in floating point there: see
[What Korbase refuses](#what-korbase-refuses).

**Operators.** `ilike()` is `LIKE` on SQLite, and `in_()` compiles to
`IN (SELECT value FROM json_each(?n))`. See [Operators](#operators).

### NULL: `None`, `== None` and `is_null()`

In SQL, `= NULL` never matches anything. So Korbase handles `None` for you
where it can, and refuses where it cannot:

- A literal `None` becomes `IS NULL`: `.where(age=None)`, `U.age == None` and
  `U.age.is_null()` mean the same. A variable that may be `None` works too:
  `.where(age=maybe_age)`, because the choice is made when you build the query.
- A `param(...)` always compiles to `=`, and its value is only known later. If
  you run the query with `None` for a parameter compared by `==`, `!=` or
  `in_()`, `db.run()` raises `KorbaseError` instead of silently matching no
  row. For a value that may be `None`, use a plain value or `.is_null()`.

### Why `and` and `or` raise

Python decides `a and b` by turning `a` into `True` or `False`. A Korbase
condition is a piece of SQL, not a boolean, so it cannot answer. It raises
`TypeError` instead of silently dropping half of your condition. Use `&`, `|`
and `~`, or several conditions in `where()`. This also stops `1 < U.age < 5`,
which Python reads as an `and`.

**Next:** [Relations](relations.md)
