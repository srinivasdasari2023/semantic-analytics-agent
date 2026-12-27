# Security

## Reporting

Please report a vulnerability privately through **Security > Report a vulnerability** on GitHub,
not in a public issue.

## What is in place

- The server listens only on the local computer unless a token is set, and then checks it on every
  data request.
- Planners can't write SQL. Names are checked against the model and values are bound.
- After loading, DuckDB can't read files, use the network or load extensions.
- Uploaded files are deleted once they are read. File names can't leave the upload folder.
- The web page inserts data as text, and its content security policy blocks foreign scripts.
- Dependencies are locked with hashes. CI runs `pip-audit`, and GitHub Actions are pinned to commits.

## What is not in place

- One token for everyone: no user accounts, and no rules on who sees which rows.
- No rate limiting or TLS. Put a gateway in front that provides them.
- Files are limited in size, but a compressed workbook can still need much more memory once open.
- With `--planner claude`, questions, table and column names, date ranges and the values of short
  lists are sent to Anthropic. Columns that look like names of people are left out by their name,
  which is not a guarantee.
