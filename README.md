# Lakeside

<img src="static/logo.svg" width="72" align="right" alt="Lakeside logo">

Query CSV, TSV, TXT, Parquet, JSON, NDJSON and Excel files with SQL, in the browser, on a local lakehouse (Bronze, Silver and Gold layers). Runs on DuckDB or the Polars SQL engine.
Join files, save queries as views, page and sort results, profile columns, chart and export.

```
pip install -r requirements.txt
python app.py          # http://127.0.0.1:8765
```

- Everything is local: the server binds to 127.0.0.1 and rejects non-local Host/Origin headers.
- Drop files in the page (copied into `workspace/uploads`) or "open a path" to read a file in place.
- Excel workbooks register one table per sheet (`book_sheet1`, ...).
- Tables and views are remembered in `workspace/manifest.json`.
- SQL is Polars' dialect (https://docs.pola.rs/api/python/stable/reference/sql/index.html): one statement
  per `;`, `CREATE TABLE ... AS`, joins, CTEs, window functions.
- Chart tab uses Chart.js from a CDN (needs internet for that one script).

Limits: no query cancellation, results are held in memory (last 20), only the first 5000 rows are charted.

## Ask mode (local models)

Type a question in the bar above the editor; the model writes a single read-only Polars SQL query, which is put in
the editor and run. If it fails, the error is sent back once so the model can repair it.
Open **Settings** to choose the provider, base URL and model:

| Provider | Default base URL |
| --- | --- |
| LM Studio | `http://localhost:1234/v1` (start its local server, load a model) |
| Ollama | `http://localhost:11434/v1` (`ollama pull qwen2.5-coder`) |
| llama.cpp server | `http://localhost:8080/v1` (`llama-server -m model.gguf`) |
| Custom | any OpenAI-compatible endpoint |

"Fetch models" lists what the server has; "Test connection" sends a one-word prompt. Settings live in
`workspace/settings.json` (the API key, if any, is stored there in plain text and never sent back to the browser).
Only table schemas and a few sample rows are sent (set "Sample rows" to 0 for schema only). The page warns when the
base URL is not a local address. Qwen3 "thinking" output is stripped; tick `/no_think` for faster answers.
Ask mode refuses anything but a single SELECT/WITH and queries that read other files.

## Ask tab: conversation, checks and analysis

- **Chat:** the model can run up to four read-only queries per question, shows each query and result, then answers in plain English (with an optional chart).
- **Number check:** every figure in an answer is traced back to the query results (cells, totals, shares, ratios). Untraceable numbers are flagged, and so are numbers that match a different column than the sentence names.
- **Glossary** (Settings): business definitions, one per line, added to every prompt ("revenue = SUM(SalesAmount)").
- **Ask next:** clickable follow-up questions after each answer.
- **Full EDA** (🔬 next to a table, or "run a full exploratory analysis of X"): exact overview, data-quality checks (nulls, duplicates, constants, text-that-is-numeric, ...), numeric summary with outliers, histograms, top values, time trend and correlations, followed by the model's written briefing.
- If a reply is cut off (context window full), the app says so; raise the context length in LM Studio or tick `/no_think`.

## Visuals and dashboards

- **Chart types** (SQL editor → Chart tab, and the Ask tab's charts): bar, line, area, stacked bar, scatter, pie, **histogram**, **Pareto** (ranked bars plus cumulative %), **box plot** and **heat map**. Histogram bins, box-plot quartiles and heat-map totals are computed exactly with Polars on the whole result, not on the 5,000 rows the browser receives (`charts.py`).
- **Dashboard tab:** a board of tiles; each tile is a saved query plus a chart setup, and **↻ Refresh** re-runs them all.
  - **Add tiles:** 📌 *Pin to dashboard* on the Chart tab or under any chart in Ask; **＋ Add tile** to build one from the editor's SQL, a view or a table (with live preview); or **✨ Build with AI**.
  - **Edit tiles:** reorder with ◀ ▶, switch between normal and wide with ↔, edit with ✎, and remove with 🗑.
  - **Storage:** the board is stored in `workspace/dashboard.json`. Tile queries run read-only (a single SELECT, no file-reading functions).
- **"Build me a dashboard"** (typed in Ask, or the ✨ button): the model designs 4–6 charts with their SQL; each one is run and checked, failures are dropped, and the set is topped up with automatic charts if fewer than four survive. Every chart keeps its SQL.
- **Export HTML:** ⬇ downloads the whole board as one file with the data embedded. It loads Chart.js from the CDN, so viewing it needs an internet connection.

### Look and colours
The UI, charts and exported dashboards use the design tokens from the *Portfolio Dashboard* artifact: indigo accent, an 8-colour series palette (`--s1`..`--s8`, first four taken from that design), green/red kept for gain/loss, 12px cards, thin gridlines and card-style tooltips, in light and dark. Change the colours in the `:root` blocks of `static/index.html` and `_PAGE_CSS` in `dash.py`; `static/charts.js` reads them.

### Dashboard layout
A board opens with a title, subtitle, three chips, an executive summary and four KPI cards, followed by numbered chart sections. Every section has a headline and up to three "key insights" computed exactly from the query result (`dash.insights`). KPIs are SQL queries (`dash.auto_kpis` picks them) and the summary is written from those numbers: **✨ Write summary** (and **Build & replace board**) ask the model to phrase them, and the text is discarded for a plain summary if it contains a figure that is not in the data. All charts share one height; bars are at most 22px thick, ranking bars run horizontally, donuts use a 72% cut-out. The exported HTML has the same layout.

### Several dashboards
The Dashboard tab lists every dashboard as a collapsed card (title, subtitle, three KPIs, last refreshed, section count). Click a card to open it in place, click it again to collapse; **＋ New dashboard** adds one. Each is a file in `workspace/boards/`; a deleted dashboard is moved to `workspace/boards/_trash/`. Charts pinned from the Chart tab or from Ask go to the dashboard you opened last.

## SQL engine (Polars or DuckDB)

Settings → SQL engine picks Polars SQL (default) or DuckDB; the choice applies after a server restart (or start with the environment variable PQ_ENGINE=duckdb). Both sit behind engine.py and return Polars frames, so charts, EDA, dashboards and the number checker work on either. DuckDB adds QUALIFY, PIVOT, DESCRIBE, SUMMARIZE and case-insensitive column names; Ask mode's read-only check is stricter under DuckDB (no file paths, glob, getenv, DDL or COPY). Needs `pip install duckdb pyarrow`. Excel sheets are still read with Polars.

## Models (Silver and Gold)

A model is a saved SELECT kept as a file in `workspace/models/<layer>/<name>.sql`. Add one from Ask (the *Add this as a model?* card) or with *Save as model* in the SQL editor. Each model builds a Parquet file in `workspace/silver/` or `workspace/gold/` and is registered as a table, so it is queried like any other (`silver.sales_enriched`). The Models tab lists them with what each one reads, build status and checks (not_null, unique); *Run all* rebuilds everything in dependency order, and *Run + downstream* rebuilds one model and what reads it. A model is marked stale when a source file or an upstream model changed after it was built. Deleting a model keeps its Parquet file. Later: an option to run the same models with real dbt.

## Desktop app (Windows)

Lakeside can be packaged as a normal Windows app: an Electron window around the Python server, built with PyInstaller and electron-builder (the same approach as Ternlux).

```powershell
cd desktop
npm install
npm run dist        # builds the server (PyInstaller), then dist-installer\Lakeside-Setup-<version>.exe
npm start           # run the desktop shell without installing (after `npm run backend` once)
```

- The installed app keeps your data in `%APPDATA%\Lakeside\workspace` (models, chats, dashboards, settings), separate from the program files, so updating or reinstalling does not touch it.
- The server picks a free local port each time; set `LAKESIDE_PORT` / `LAKESIDE_DATA` to override when running `python app.py`.
- Publish the installer as a GitHub release asset rather than committing it (it is about 200 MB; GitHub rejects files over 100 MB).
