# Semantic Analytics Agent

[![CI](https://github.com/srinivasdasari2023/semantic-analytics-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/srinivasdasari2023/semantic-analytics-agent/actions/workflows/ci.yml)

A chatbot for business data it has never seen. Give it files or a database. It works out what the
tables mean and how they link, then answers questions in plain English and shows how it got each
figure.

![Chat with bar charts explaining why revenue fell, beside the list of detected tables and links](docs/images/chat.png)

## The problem

Chatbots over data usually need someone to describe the tables first, or they let a language model
write SQL. Wrong SQL often runs without an error, so nobody notices the wrong figure:

| Common mistake | What this project does |
|---|---|
| Freight is stored per order, but split by product, so it is counted several times | Refuses, and says why |
| Stock levels of twelve months are added up | Takes the last level in each period |
| Unit prices are summed | Averages them, and refuses a sum |
| Rupees and dollars are added together | Gives one figure per currency |
| "Region" can mean the customer's or the sales rep's | Asks which one |
| A word in the question matches nothing in the data | Says so instead of ignoring it |

## Results

Measured on four public data sets: Chinook, Northwind, Sakila and Jaffle Shop.
[Method, failures and limits](docs/EVALUATION.md).

| Measure | Result |
|---|---|
| Links between tables: found and used | 47 of 48, with no wrong link. The other one is offered as a suggestion |
| New questions, first run, round 1 | 34 of 55 right, 13 wrong, 8 asked back |
| New questions, first run, round 2, after fixing the faults of round 1 | 21 of 31 right, 5 wrong, 5 asked back |
| All 102 questions now, after fixing the faults of both rounds | 100 right, 0 wrong, 2 asked back |

The second and third rows are the honest guide to new questions. The last row only shows that
known faults stay fixed. The questions and the reference SQL were written for this project, not by
independent users. These results are for the built-in rules, without a language model.

## Run it

You need [uv](https://docs.astral.sh/uv/). No account or API key is needed.

```bash
git clone https://github.com/srinivasdasari2023/semantic-analytics-agent.git
cd semantic-analytics-agent
uv sync
uv run semantic-agent serve            # http://127.0.0.1:8000
```

Choose **Use example data** or open your own files. The example is a made-up company, Northlight
Cooling, with seven deliberately untidy files.

From the command line:

```bash
uv run semantic-agent demo-data demo
uv run semantic-agent detect demo --output model.yaml
uv run semantic-agent ask demo -q "Why did revenue fall in September 2025?"
uv run semantic-agent chat demo --model model.yaml
```

With Docker:

```bash
docker build -t semantic-agent .
docker run -p 127.0.0.1:8000:8000 -e SEMANTIC_AGENT_TOKEN=choose-a-long-random-token semantic-agent
```

## What you can ask

- Totals, averages, medians and counts: *average order value by segment*
- Rankings, also inside groups: *top 3 products in each category*
- Time: *revenue by month in 2025*, *last 3 months*, *year to date*
- Comparisons: *revenue vs last year*, *fastest growing products*
- Shares and running totals: *what percentage of revenue comes from Chillers*
- Limits: *customers with more than 40 orders*
- Missing links: *which customers have never ordered*
- Causes: *why did revenue fall in September 2025?* It finds the group in which the change
  happened. It does not claim to know the reason.
- Follow-ups: *what about 2024*, *only hospitals*, *by month*

## How it works

```mermaid
flowchart LR
  F[Files] --> I[Read and clean]
  I --> D[Detect the semantic model]
  D --> M[(Tables, links, metrics)]
  Q[Question] --> P[Planner: rules or Claude]
  M --> P
  P -->|structured query| C[Compiler: checks it, writes SQL]
  M --> C
  C --> E[DuckDB]
  E --> A[Answer written by code]
```

1. **Read.** CSV, TSV, Excel, JSON, Parquet, SQLite and DuckDB. It finds the header, drops total
   rows, turns month columns into rows, and reads Indian, US and European number formats. Every
   change is listed.
2. **Detect.** It finds keys and links by comparing values and names, decides which numbers may be
   added up, and builds metrics such as revenue and gross margin. The result is a YAML file that
   you can correct.
3. **Plan.** A question becomes a structured query on that model, never SQL.
4. **Check and run.** The compiler accepts only links that can't repeat rows, writes the SQL and
   runs it read-only.
5. **Answer.** Code writes every figure in the text, not a language model.

More in [the architecture](docs/ARCHITECTURE.md) and the [decisions](docs/adr).

### Use Claude to read the questions

The built-in rules understand common phrasings. Claude can read freer ones, and its queries pass the
same checks.

```bash
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
uv run semantic-agent serve --planner claude
```

**This path has only been tested against a stand-in for the API, not against Claude itself, and has
not been measured.** Your questions and the model (table and column names, date ranges, and the values
of short lists such as categories) are sent to Anthropic. Result rows are not. If a request fails,
the rules answer and a note says so. The default is Claude Opus 5.6, which needs 30-day data
retention. Set `SEMANTIC_AGENT_CLAUDE_MODEL` to use another model. If a safety check declines a
request, the API may pass it to another Claude model.

### API

| Request | Purpose |
|---|---|
| `POST /datasets` | Upload files. Returns the detected model |
| `POST /datasets/{id}/ask` | Ask. Send the same `conversation` for follow-up questions |
| `POST /datasets/{id}/links` | Accept a suggested link |
| `GET /datasets/{id}/model.yaml` | Download the model |

Set `SEMANTIC_AGENT_TOKEN` to require a bearer token. Interactive documentation is at `/docs`.

## Limits

- Tables only. It does not read PDFs, images, free text, old `.xls` files or live databases such as
  PostgreSQL.
- English questions only.
- The rules miss unusual phrasings. They ask back when a word is left over, but can still
  misread a question that uses known words in an unexpected way. Check the "How this was worked out"
  section before you rely on a figure.
- Links that need two columns are not detected, nor is a link whose name and values give little
  evidence. Those are offered as suggestions or missed.
- Column names must mean something. `col_17` is read, but nobody can ask for it by its meaning.
- No forecasts, statistical tests, or one figure divided by another beyond the detected metrics.
- Data is held in memory for one server process and is gone when it stops. An upload is limited to
  200 MB. A million-row CSV of 32 MB took 12 seconds to open on a 4-core machine, and each question
  then took under 0.1 seconds.

## Project

[Status](PROJECT_STATUS.md) · [Roadmap](ROADMAP.md) · [Changelog](CHANGELOG.md) · [Security](SECURITY.md)

Built with AI assistance (Claude). [MIT licence](LICENSE).
