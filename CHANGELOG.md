# Changelog

## 0.1.0 - 2026-12-27

First version.

- Reads CSV, TSV, Excel, JSON, Parquet, SQLite and DuckDB, and notes what it changed.
- Detects keys, links, roles and metrics, and writes them to a YAML file that can be corrected.
- Answers questions with built-in rules, or with Claude as an option.
- Refuses totals that would be wrong, and asks when a question can be read in two ways.
- Web page, HTTP API, command line and container image.
- Evaluation on four public data sets with reference SQL.
