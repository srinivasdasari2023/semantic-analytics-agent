# 1. The planner returns a structured query, not SQL

**Status:** accepted, 27 December 2026

**Context.** A language model can write SQL that runs and is still wrong: a join that repeats rows, a
sum of prices, a forgotten filter. Such errors are hard to detect in SQL text.

**Decision.** Planners return a `SemanticQuery`: metrics, groups, filters and periods by name. The
compiler checks it against the semantic model and is the only place that writes SQL.

**Consequences.** Double counting is refused by construction, and the rules and Claude share one set of
checks. Questions that the query format can't express, such as cohort analysis, can't be answered
until the format is extended.
