# Project status

**Version 0.1.0, 27 December 2026.** A working portfolio project. It is not deployed anywhere.

| Area | State |
|---|---|
| Reading files | Working and tested for CSV, TSV, Excel, JSON, Parquet, SQLite and DuckDB |
| Semantic model detection | Working, tested, and measured on four public data sets |
| Questions with the built-in rules | Working, tested and measured. New phrasings often need work: 62 to 68 % right on first runs |
| Questions with Claude | Built. Tested only against a stand-in for the API, and not measured |
| API and command line | Working and tested |
| Web page | Working. Checked by hand in Chromium, in light and dark mode |
| Container image | Built and run locally. CI builds it and asks it a question |
| Many users at once | Not tested |
| Use with real company data | Not tried |

203 automated tests cover 91 % of the code, counting branches.

Known failures are in the [evaluation](docs/EVALUATION.md#what-went-wrong), and planned work in the
[roadmap](ROADMAP.md).
