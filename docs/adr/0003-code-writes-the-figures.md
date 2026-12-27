# 3. Code writes the answer text

**Status:** accepted, 27 December 2026

**Context.** A language model that rewrites results in prose can change a figure or add a reason that
the data doesn't show.

**Decision.** Templates in `answer.py` write the text from the result. Result rows are never sent to a
language model.

**Consequences.** Figures in the text always match the table. The wording is plainer than a language
model's.
