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
table per sheet. The editor has autocomplete, formatting and light and dark
themes. Run the whole editor, or highlight one statement and run just that.
Results come with row numbers, resizable columns, column profiles, charts and
export. Choose DuckDB or the Polars SQL engine in Settings.

<p align="center">
  <img src="assets/features/sql.jpg" alt="Lakeside SQL editor with autocomplete and a result table" width="820">
</p>

## Analyze with an AI assistant

Ask a question in the Ask tab. The assistant writes read-only SQL, runs it,
shows each query and result, and answers in plain English with an optional
chart. Every number in an answer is traced back to the query results, and
anything it cannot trace is flagged. Add business definitions in a glossary,
follow up with suggested questions, or ask for a full exploratory analysis of a
table. Conversations are saved and can be reopened.

Bring your own model: LM Studio, Ollama, a llama.cpp server, or any
OpenAI-compatible endpoint. Only table schemas and a few sample rows are sent,
and the app warns when the endpoint is not a local address.

<p align="center">
  <img src="assets/features/ask.jpg" alt="Lakeside Ask tab: a plain-English question, the generated SQL and the result" width="820">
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
- **ERD** draws relationships with matching columns, you can edit. It has a
  star layout, zoom, and DBML export.
- **Executions** logs every model run with its status, rows, time and error.

<p align="center">
  <img src="assets/features/erd.jpg" alt="Lakeside lineage graph by layer with the star-layout ERD overlapping it" width="820">
</p>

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
| Linux | `Lakeside-*.AppImage` | `chmod +x` it, install `libfuse2t64` (Ubuntu 24.04+; `libfuse2` on older), then run it. If Browse does not open, install `python3-tk` |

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
| `static/` | The web interface |
| `desktop/` | Electron shell and PyInstaller recipe |
| `docs/reference.md` | Full reference for every feature and setting |

## License

[Apache License 2.0](LICENSE). See [NOTICE](NOTICE). The Lakeside name and logo
are not covered by that license; see [TRADEMARKS.md](TRADEMARKS.md).
