# Evaluation

Run it with `uv run semantic-agent evaluate --all`. It downloads four public data sets (46 MB),
checks their SHA-256, and prints every question with its answer. CI runs it on every push and fails
when fewer than 100 questions are right.

## Links between tables

The three databases declare their foreign keys. The files are read without those declarations, and
the detected links are compared with them. Jaffle Shop is plain CSV, so its five links were listed by
hand.

| Data | Real links | Links used | Correct | Only suggested | Missed |
|---|---|---|---|---|---|
| Chinook | 11 | 11 | 11 | 0 | 0 |
| Northwind | 11 | 10 | 10 | 1 | 0 |
| Sakila | 21 | 21 | 21 | 0 | 0 |
| Jaffle Shop | 5 | 5 | 5 | 0 | 0 |

- The link that is only suggested is `Orders.ShipVia` to `Shippers`. Three numbers that exist in
  many tables and a name that doesn't match are weak evidence.
- Keys in empty columns are left out, because nothing in the data shows them (one in Sakila).
- Detection was developed on Chinook, Northwind and Sakila, so those results are not independent.
  Jaffle Shop was new, and right on the first run, but it is small and tidy.

## Questions

Each question has reference SQL that runs on the original file with SQLite, outside this project's
reading, detection and compiler. An answer is right when all the reference values are in its table,
row by row. Eleven questions can't be answered from the data, and any figure for them counts as wrong.

| Set | When written | Questions |
|---|---|---|
| tuned | While the planner was being written | 16 on Northwind |
| round 1 | Before the planner had seen a question on these data sets | 55 on Chinook, Sakila and Jaffle Shop |
| round 2 | After fixing round 1, before the first run | 31 on the same three |

### First runs

| Set | Right | Wrong | Asked back |
|---|---|---|---|
| round 1 | 34 (62 %) | 13 | 8 |
| round 2 | 21 (68 %) | 5 | 5 |

"Asked back" means a question or a refusal where an answer was possible. It costs time but misleads
nobody.

Two of the 13 wrong answers in round 1 were mistakes in the scoring: two playlists called "Music"
are shown as "Music (1)" and "Music (8)", which the comparison didn't expect. One reference query, for
revenue by film category, was also changed after the run, because it dropped payments without a
rental.

### After the fixes

| Set | Right | Wrong | Asked back |
|---|---|---|---|
| tuned | 16 | 0 | 0 |
| round 1 | 54 | 0 | 1 |
| round 2 | 30 | 0 | 1 |

The faults were fixed after each round, so this table is a regression check. For new questions,
expect results closer to the first runs.

## What went wrong

| Fault | Example | Fix |
|---|---|---|
| A word was "corrected" to a value in the data | "marketing spend" was read as customer Martin | Only near-identical words are corrected |
| A verb that names the event was ignored | "which customers rented the most films" gave payments | The verb picks the table |
| Two tables with related names were mixed up | "how many products are beverages" counted items | Names that mean the same are kept apart when the data has both |
| Subtotal was used as the order's value | "average order value by store" | The total is preferred |
| A long list was cut at 1,000 and that was given as the count | "tracks never sold" | The full count is calculated |
| A superlative hid the figure | "which country has the most customers" gave revenue | "Has the most ..." counts |

Still not right:

- "how many copies of ACADEMY DINOSAUR are in stock": it doesn't connect copies with inventory, and
  says that it doesn't know the word.
- "top 5 cities by revenue": it asks whether the customer's or the staff member's city is meant. A
  person would assume the customer.

## Limits of this evaluation

- The author of the questions knew the project. Real users phrase things in more ways.
- 86 new questions are few. A different set could give a clearly different share.
- The data sets are tidy samples. Reading untidy files is covered by tests and the example data.
- Answers were scored on their tables. The wording was read by eye.
- The Claude planner was not measured.
