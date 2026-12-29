# Lakeside

<p align="center">
  <a href="https://github.com/hnawaz007/Lakeside/releases/latest"><img alt="release" src="https://img.shields.io/github/v/release/hnawaz007/Lakeside?label=release"></a>
  <a href="https://github.com/hnawaz007/Lakeside/releases"><img alt="downloads" src="https://img.shields.io/github/downloads/hnawaz007/Lakeside/total"></a>
  <img alt="platforms" src="https://img.shields.io/badge/platforms-Windows%20%C2%B7%20macOS%20%C2%B7%20Linux-informational">
</p>

<img src="static/logo.svg" width="72" align="right" alt="Lakeside logo">

**One desktop app for your local data.** Query files with SQL, ask questions in
plain English, model your data into Bronze, Silver and Gold layers, and build
dashboards, all on your own machine. Works with a model running on your
computer, so your data never has to leave it. You can also download the source code and run the web app.

<p align="center">
  <a href="https://github.com/hnawaz007/Lakeside/releases/latest"><b>Download Lakeside</b></a> for Windows, macOS and Linux
  &nbsp;·&nbsp;
  <a href="https://hnawaz007.github.io/lakeside.html"><b>Website</b></a>
</p>

<p align="center">
  <a href="https://hnawaz007.github.io/lakeside.html#demo" title="Watch the 3-minute demo">
    <img src="assets/demo-thumbnail.jpg" width="800" alt="Watch the Lakeside demo: ask a question, chart the answer and build a dashboard">
  </a>
  <br>
  <sub>Watch the 3-minute demo on the <a href="https://hnawaz007.github.io/lakeside.html#demo">website</a>, or open the <a href="https://hnawaz007.github.io/videos/lakeside-demo.mp4">video file</a> directly.</sub>
</p>

## Query your data

Add CSV, TSV, Parquet, JSON, NDJSON and Excel files and query them with SQL.
Files are read where they are or dropped in, and Excel workbooks become one
table per sheet. Choose DuckDB or the Polars SQL engine in Settings.

The editor is built for real work:

- **Syntax highlighting and line numbers**, with autocomplete, one-click
  formatting, and light and dark themes.
- **Run the statement you are in.** With several queries in one script,
  **Ctrl+Enter** runs just the one under the cursor (split on semicolons).
  Select text to run only that.
- **Comment lines** with **Shift+/** on a selection, or **Ctrl/Cmd+/** anywhere.
- **Tab and Shift+Tab** indent or outdent every selected line, and Enter keeps
  the indent.
- **Auto-closing brackets and quotes**, with the matching bracket highlighted.
- **Find and replace** with **Ctrl+F** and **Ctrl+H**, with match counts.
- **A warning for a missing comma.** `SELECT name id` is read as
  `name AS id`, so Lakeside flags it when both words are real columns and offers
  to add the comma.

Results come with row numbers, resizable columns, column profiles, charts and
export.

<p align="center">
  <img src="assets/features/sql.jpg" alt="Lakeside SQL editor with syntax highlighting, line numbers, and the statement under the cursor run on its own" width="820">
</p>

### Fix errors with the assistant

When a query fails, the error is underlined in the editor with the message on
hover, and the full text appears once in the Results area. Click **Fix with
assistant** and the model gets the failed query and its error, then rewrites just
that statement and runs it. Nothing runs until you click.

<p align="center">
  <img src="assets/features/fix.jpg" alt="A failed query underlined in the editor, with the error and a Fix with assistant button in the results" width="820">
</p>

## Analyze with an AI assistant

Ask a question in the Ask tab. The assistant writes read-only SQL, runs it,
shows each query and result, and answers in plain English with an optional
chart. Every number in an answer is traced back to the query results, and
anything it cannot trace is flagged. Add business definitions in a glossary,
follow up with suggested questions, or ask for a full exploratory analysis of a
table. Conversations are saved and can be reopened.

You can check an answer before you trust it. **Joins used** shows each join the
query made, and a chip opens the relationship on the ERD. **Was this answer
right?** lets you save a good question and its SQL as an example, and the
assistant learns from your saved examples (open them with **★ Examples**).

Bring your own model: LM Studio, Ollama, a llama.cpp server, or any
OpenAI-compatible endpoint. Only table schemas and a few sample rows are sent,
and the app warns when the endpoint is not a local address.

<p align="center">
  <img src="assets/features/ask.jpg" alt="Lakeside Ask tab: a plain-English answer with a chart, the joins used, and a was-this-right check" width="820">
</p>

## Build dashboards

Say "build me a dashboard" and the assistant designs four to six charts, runs
and checks each one, and drops any that fail. Each dashboard has a summary, KPI
cards and numbered sections with key insights computed from the data. Keep
several dashboards, refresh them from live data, and export one as a single
HTML file. There are ten chart types, including histogram, Pareto, box plot and
heat map.

<p align="center">
  <img src="assets/features/dashboards.jpg" alt="Lakeside dashboard with an area chart and a donut chart and key insights" width="820">
</p>

## Model your data

Save a query as a model and it builds a Parquet table in the Silver or Gold
layer. Run one model, a layer, or everything in dependency order. Models have
tests (`not_null`, `unique`), and a model is marked stale when something it
reads has changed.

<p align="center">
  <img src="assets/features/layers.jpg" alt="Lakeside Models tab showing Silver and Gold models with their tests" width="820">
</p>

- **Lineage** shows how tables and columns feed each other, with the SQL, tests
  and an export.
- **ERD** draws relationships and lets you mark **primary and foreign keys**
  yourself, or import them from dbt YAML. Your keys win over guessed
  relationships, carry across the layers, and can be checked and exported as
  dbt YAML or DBML. It has a star layout and zoom.
- **Executions** logs every model run with its status, rows, time and error.

<p align="center">
  <img src="assets/features/erd.jpg" alt="Lakeside lineage graph by layer with the star-layout ERD, showing primary and foreign keys, overlapping it" width="820">
</p>

## Document your data

The Docs tab is where you describe your tables and columns once, in dbt style.
Ask the assistant to draft the descriptions, then review, edit and approve them.
Descriptions you approve on a Bronze column carry down to the Silver and Gold
columns built from it, so cryptic names such as `cust_nm` are explained
everywhere. Import them from dbt YAML or export them, with your keys.

<p align="center">
  <img src="assets/features/docs.jpg" alt="Lakeside Docs tab: column descriptions, approved or carried down from the layer below" width="820">
</p>

On a Gold model you can go further and define the language of the business:

- **Measures** are named calculations such as *Revenue* or *Average order
  value*. Each one is test-run before it is saved, and the assistant can suggest
  measures for you to review.
- **Business names and synonyms** map the words people use ("sales",
  "turnover") to the right column or measure.

<p align="center">
  <img src="assets/features/measures.jpg" alt="Lakeside Docs tab on a Gold model with measures such as Revenue and Average order value, and business names" width="820">
</p>

The assistant reads everything you have approved: descriptions, keys and
relationships you defined, measures and synonyms. It uses your definition of
"revenue" exactly as written, instead of guessing. Drafts are never used until
you approve them.

## Private by design

- Everything runs locally. The server listens only on `127.0.0.1` and rejects
  other hosts.
- Your data, models, chats and dashboards live in a folder on your computer.
  In the desktop app that is `%APPDATA%\Lakeside\workspace` on Windows, so
  updating or reinstalling does not touch it.
- Queries from the assistant are read-only and cannot read other files.

<p align="center">
  <img src="assets/features/private.jpg" alt="Lakeside model settings pointing at a local LM Studio server" width="820">
</p>

**Download:** get the installers from the
[latest release](https://github.com/hnawaz007/Lakeside/releases/latest). They
are unsigned, so the first launch shows a warning:

| System | File | First launch |
|---|---|---|
| Windows | `Lakeside-Setup-*.exe` | SmartScreen: More info, then Run anyway |
| macOS | `Lakeside-*-arm64.dmg` (Apple Silicon) or `-x64.dmg` (Intel) | Right-click the app, Open |
| Linux | `Lakeside-*.AppImage` | `chmod +x` it, install `libfuse2t64` (Ubuntu 24.04+; `libfuse2` on older), then run it |

The Windows build is tested. The macOS and Linux builds are produced by the
same pipeline but have not been tested yet; please open an issue if one fails.

## Run from source

Requirements: Python 3.11 or later.

```bash
git clone https://github.com/hnawaz007/Lakeside.git
cd Lakeside
pip install -r requirements.txt
python app.py          # http://127.0.0.1:8765
```

Set `LAKESIDE_PORT` and `LAKESIDE_DATA` to change the port or the data folder.

## Build the desktop app

Requirements: Python, Node.js 22 or later, and `pip install pyinstaller`.

```bash
cd desktop
npm install
npm run dist:win       # or dist:mac, dist:linux (build on that system)
```

Output goes to `dist-installer/`. PyInstaller cannot build for another system,
so the GitHub workflow in `.github/workflows/desktop.yml` builds all four
installers on their own runners. Pushing a tag such as `v1.0.1` publishes a
release with them attached.

## Project layout

| Path | What it is |
|---|---|
| `app.py` | FastAPI server: API, files, models, dashboards, chat |
| `engine.py` | DuckDB and Polars SQL engines behind one interface |
| `llm.py`, `verify.py` | Model client, prompts, and the number checker |
| `dash.py`, `charts.py`, `eda.py` | Dashboards, chart data, exploratory analysis |
| `models.py`, `lineage.py`, `erd.py`, `execlog.py` | Models, lineage, ERD, run log |
| `docs.py`, `semantic.py`, `trust.py` | Descriptions, measures and business names, saved examples and join checks |
| `static/` | The web interface |
| `desktop/` | Electron shell and PyInstaller recipe |
| `docs/reference.md` | Full reference for every feature and setting |

## License

[Apache License 2.0](LICENSE). See [NOTICE](NOTICE). The Lakeside name and logo
are not covered by that license; see [TRADEMARKS.md](TRADEMARKS.md).
