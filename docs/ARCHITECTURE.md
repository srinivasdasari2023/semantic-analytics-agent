# Architecture

| Step | Module | Input and output |
|---|---|---|
| Read | `ingest.py`, `typing_rules.py` | Files to typed DuckDB tables, with notes on every change |
| Detect | `detect/` | Tables to a `SemanticModel` |
| Plan | `planning/` | Question and earlier turns to a `SemanticQuery`, or a question back |
| Compile | `compiler.py` | `SemanticQuery` to checked SQL with bound values |
| Run | `engine.py` | SQL to rows, with a 30-second limit and at most 1,000 rows |
| Answer | `answer.py`, `agent.py` | Rows to text, notes and a chart type |
| Serve | `api.py`, `cli.py`, `static/` | Web page, HTTP API and command line |

## Detection

**Types.** Every value of a column is tested, not a sample. A column gets a type when at least 90 % of
its values fit, and the rest are counted in a note. Codes with leading zeros stay text.

**Keys.** The smallest set of columns, by sensible names first, that is unique and complete.

**Links.** For each candidate column the share of its values that exist in another table's key is
measured. Shared values alone prove little, since most keys are 1, 2, 3, so names must agree as well.
Links with a confidence of 0.7 or more are used. From 0.4 they are shown as suggestions that a person
can accept.

**Flat files.** When an order amount repeats on every line of the order, the file is split into two
tables so that the amount is counted once.

**Roles.** Each column is a key, link, date, group, measure or detail. Measures are additive, a level
at a date, or not additive.

**Metrics.** Besides one metric per measure, it builds counts, revenue (quantity × price × (1 −
discount)), cost, gross profit, gross margin and the rate of yes/no columns. If the file already has
a total, the formula is checked against it.

## Why a total can't be counted twice

The compiler calculates each metric in its own table and only follows links from many rows to one
row. Such a join never repeats a row of the metric's table. Metrics from different tables are
calculated separately and then matched by group. If the group can't be reached that way, the
query is refused with the reason. If it can be reached in two ways, the person is asked.

## Planning

The rule planner takes out time phrases, limits and comparisons, matches the remaining words to the
names and values of the model, and checks that no meaningful word is left over. The Claude planner
returns the same `SemanticQuery` through structured output. Both go through the same compiler.

## Safety

- The planner can't write SQL. Names are looked up in the model and quoted, and values are bound.
- DuckDB is locked after loading: no access to files, network or extensions.
- Without a token, the server accepts only requests addressed to the local computer.
- The web page inserts all data as text and allows no inline or foreign scripts.
