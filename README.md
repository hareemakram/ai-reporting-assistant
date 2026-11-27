# Pulse: AI Reporting Assistant

**Ask questions about monthly KPIs in plain English. An LLM agent writes SQL, runs it safely against a SQL database, and explains the results with charts.**

`Python` · `SQL (SQLite)` · `Claude API (tool use)` · `FastAPI` · `Chart.js`

![Overview dashboard](docs/screenshots/01-overview-dark.png)

## What it does

- **Natural-language analytics.** Ask "Which region grew revenue the most last month?" or "Show churn rate by region over time". The agent inspects the schema, writes SQLite queries, reads the results and answers with a headline number plus the drivers behind it.
- **Agentic tool use with self-correction.** Claude calls four tools (`list_tables`, `describe_table`, `run_sql`, `present_results`). When a query fails, the database error goes back to the model as a tool error and it fixes the query and retries.
- **Safe by construction.** Every query passes three independent guards: a static validator (one `SELECT`/`WITH` statement, no DDL/DML/PRAGMA/ATTACH), a read-only SQLite connection (`mode=ro`), and an SQLite authorizer that denies anything except reads. Queries also have a time limit and a row cap.
- **Answers you can verify.** Every answer shows the chart, the result table, the exact SQL, and a step-by-step trace of what the agent did. You can **edit the SQL and re-run it**, copy it, or **export the result to CSV**.
- **Auto-generated charts.** Line, area, bar, horizontal bar, stacked bar and doughnut charts are chosen from the shape of the result (or requested by the model), with consistent per-entity colors.
- **KPI dashboard.** Eight KPI tiles with month-over-month deltas and sparklines (revenue, orders, AOV, active customers, new customers, churn, CAC, revenue vs target), revenue by region, category mix, trends, top products and a regional scorecard. Click any tile to ask about it.
- **Conversation history.** Multi-turn chats ("now break that down by product") are persisted in SQLite, listed in the sidebar, and can be reopened or deleted. Answers can be rated 👍/👎.
- **Streaming UX.** Progress events (each tool call, each query) stream to the browser as NDJSON while the agent works.
- **Offline demo mode.** With no API key, a built-in deterministic engine parses common KPI question shapes into real SQL, runs it through the same guarded executor, and writes the answer from the results. The whole app works out of the box.
- **Extras.** Data dictionary view, light/dark themes, mobile layout, a terminal CLI, Docker image, and a CI workflow.

## Screenshots

| Answer with chart | SQL view (editable) |
|---|---|
| ![Chart answer](docs/screenshots/03-answer-chart.png) | ![SQL tab](docs/screenshots/04-answer-sql.png) |

| Executive summary | Suggested questions |
|---|---|
| ![Summary](docs/screenshots/05-summary-table.png) | ![Empty state](docs/screenshots/02-analyst-empty.png) |

| Light theme | Data dictionary | Mobile |
|---|---|---|
| ![Light](docs/screenshots/06-overview-light.png) | ![Dictionary](docs/screenshots/07-data-dictionary.png) | ![Mobile](docs/screenshots/08-mobile.png) |

## Quick start

Requires Python 3.10+.

```bash
git clone <your-repo-url> ai-reporting-assistant
cd ai-reporting-assistant
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt

# Optional: enable Claude. Without a key the app runs in offline demo mode.
cp .env.example .env        # then set ANTHROPIC_API_KEY=sk-ant-...

python -m uvicorn app.main:app --reload --port 8000
```

Open http://localhost:8000. The KPI database is generated automatically on first start (about one second). To regenerate it: `python -m app.seed --force`.

Other ways to run it:

```bash
python -m app.cli "What was revenue by region this year?"   # one-off question in the terminal
python -m app.cli                                            # interactive REPL
python -m pytest -q                                          # 74 tests, no network or API key needed
docker build -t pulse . && docker run -p 8000:8000 --env-file .env pulse
```

## How the agent works

```
 question ─▶ Claude (system prompt with schema + business rules)
               │
               ├─ describe_table("sales")        ─▶ columns, definitions, sample rows, valid values
               ├─ run_sql("SELECT ... revenu ...") ─▶ ✗ "no such column: revenu"  (is_error tool result)
               ├─ run_sql("SELECT ... revenue ...") ─▶ ✓ result_id + first 60 rows
               ├─ present_results(result_id, chart_type="line", x="month", y=["revenue"], follow_ups=[...])
               └─ final answer: headline number + 2-4 bullet insights
```

- `app/agent/claude_agent.py` runs a manual tool-use loop on the Messages API (`claude-opus-5-5`, adaptive thinking, configurable effort, automatic prompt caching). All tool results for one assistant turn go back in a single message, and the full transcript (thinking blocks included) is kept append-only per conversation so follow-up questions have context.
- Tool schemas use `strict: true`, so arguments always match the schema.
- The loop handles `refusal`, `pause_turn` and `max_tokens` stop reasons, caps the number of steps (the last step disables tools so the model must answer), and maps API errors (auth, rate limit, connection) to friendly messages.
- Server-side refusal fallbacks are enabled by default (`CLAUDE_FALLBACKS=default`, beta `server-side-fallback-2026-07-01`); set it to `off` to disable.
- The system prompt teaches the business rules that text-to-SQL usually gets wrong, e.g. **never average churn rates across regions, recompute them from components**, treat the latest month in the data as "this month", and only state numbers that came from a query.

## The data

`app/seed.py` generates a deterministic warehouse covering **Nov 2024 to Oct 2026** (24 months): 5 regions, 12 products in 4 categories, about 3,800 customers in 3 segments, about 60,000 orders and 100,000 line items, marketing spend by channel and revenue targets. The pre-aggregated `monthly_kpis` table is derived from the raw tables, and tests verify the two agree.

The data has stories to find:

- holiday peaks in Nov/Dec and a January dip,
- Asia Pacific is the fastest-growing region,
- Europe's churn spiked in Jun-Aug 2025 after a price increase (and it missed target),
- the **Insight AI** product launched in Sep 2025 and became the top seller,
- SMB customers churn far more than Enterprise customers.

| Table / view | Grain |
|---|---|
| `monthly_kpis` | month × region: revenue, orders, AOV, new/churned/active customers, churn rate, marketing spend, CAC, target |
| `sales` (view) | one row per order line, joined to customer, region and product, with net revenue |
| `orders`, `order_items`, `customers`, `products`, `regions` | raw transactional tables |
| `marketing_spend`, `revenue_targets` | month × region (× channel) |

## API

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/chat` | Ask a question; streams NDJSON events (`conversation`, `status`, `tool_call`, `tool_result`, `answer`, `final`, `error`) |
| `POST` | `/api/chat/sync` | Same, returns only the final turn as JSON |
| `GET` | `/api/dashboard` | KPI tiles, sparklines and overview charts |
| `GET` | `/api/suggestions` | Suggested questions |
| `GET` | `/api/schema` | Tables, columns and definitions |
| `POST` | `/api/sql` | Run an edited read-only query (same guardrails) |
| `GET` | `/api/results/{id}.csv` | Export a result as CSV |
| `GET/DELETE` | `/api/conversations[/{id}]` | Conversation history |
| `POST` | `/api/turns/{id}/feedback` | Rate an answer (+1 / -1) |
| `GET` | `/api/health` | Mode, model and data range |

Interactive docs: http://localhost:8000/docs

## Configuration

All settings are environment variables (see `.env.example`):

| Variable | Default | Meaning |
|---|---|---|
| `ANTHROPIC_API_KEY` | (unset) | Enables Claude |
| `AGENT_MODE` | `auto` | `auto` (Claude if a key is set), `claude`, or `mock` |
| `CLAUDE_MODEL` | `claude-opus-5-5` | Model id |
| `CLAUDE_EFFORT` | `medium` | `low` to `max`: reasoning depth vs cost/latency |
| `CLAUDE_FALLBACKS` | `default` | Server-side refusal fallbacks, or `off` |
| `MAX_AGENT_STEPS` | `10` | Max model calls per question |
| `SQL_TIMEOUT_SECONDS` | `5` | Per-query time limit |
| `MAX_RESULT_ROWS` | `5000` | Row cap per query |
| `ROWS_SHOWN_TO_MODEL` | `60` | Rows of each result sent back to the model |

## Project layout

```
app/
  main.py            FastAPI app: chat streaming, dashboard, SQL, CSV, history
  agent/
    claude_agent.py  Claude tool-use loop
    mock_agent.py    offline engine (question parser -> SQL -> narrative)
    tools.py         tool schemas + guarded executor
    prompts.py       system prompt with live schema
  db.py              read-only warehouse access, schema introspection
  sql_guard.py       static SQL validation
  charts.py          chart inference from result shape
  dashboard.py       KPI tile and overview queries
  store.py           conversation history (SQLite)
  seed.py            synthetic data generator
  cli.py             terminal interface
  static/            web UI (vanilla JS, Chart.js vendored)
tests/               74 tests: SQL safety, data integrity, charts, both agents, API
scripts/screenshots.js  Playwright screenshot capture
```

## Testing

```bash
python -m pytest -q
```

The suite needs no network or API key. The Claude agent is tested two ways: with a scripted fake client (retry after a SQL error, history across turns, step limit, refusals), and through the real Anthropic SDK over a mocked HTTP transport to check the exact request body and that thinking blocks are passed back unchanged.

## Resume line

> **AI Reporting Assistant** | Python, SQL, LLM API
> Developed an AI agent that answers natural-language questions about monthly KPIs by generating and executing SQL against a database and summarizing the results; built tool-use orchestration with self-correcting queries, three-layer read-only SQL guardrails, auto-generated charts, CSV export and a FastAPI + Chart.js dashboard, covered by 74 automated tests.

## License

MIT
