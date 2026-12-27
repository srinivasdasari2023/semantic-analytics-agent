# 2. Detection uses rules and measurements, not a language model

**Status:** accepted, 27 December 2026

**Context.** A language model could guess the meaning of tables from their names. The guess would vary
between runs, need an account, and send data to a provider.

**Decision.** Keys, links and formulas are measured on all values. A vocabulary of business terms
interprets the names. Uncertain links are suggestions, not facts.

**Consequences.** Detection is repeatable, works offline and gives its evidence. It depends on
meaningful English column names, and new business fields need new vocabulary.
