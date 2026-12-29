## What's new

* **SQL editor:** syntax highlighting, line numbers, comment toggle (Shift+/), find and replace, auto-closing brackets and quotes, and Tab / Shift+Tab to indent whole selections.
* **Run the statement under the cursor:** with several queries in one script, Ctrl+Enter runs just the one you are in.
* **Errors in the editor:** a failed query is underlined with the message on hover, and **Fix with assistant** rewrites just that statement.
* **Missing-comma warning:** `SELECT name id` is read as `name AS id`, so Lakeside flags it and offers to add the comma.
* **Docs tab:** describe tables and columns once, with AI drafts you approve, carry-down through the layers, and dbt YAML import and export.
* **Measures and business names** on Gold models, with synonyms the assistant uses exactly as written.
* **ERD keys:** mark primary and foreign keys or import them from dbt. Your keys win over guessed relationships.
* **Trust in Ask:** "Joins used" chips that link to the ERD, a "Was this answer right?" check, and saved examples.
* The release version now shows at the bottom of the sidebar.

## Install

Desktop installers for Lakeside (unsigned builds).

* Windows: `Lakeside-Setup-*.exe`. SmartScreen may warn: More info, then Run anyway.
* macOS: `Lakeside-*-arm64.dmg` (Apple Silicon) or `Lakeside-*-x64.dmg` (Intel). Right-click the app, Open, the first time.
* Linux: `Lakeside-*.AppImage`. In a terminal:

```
chmod +x Lakeside-1.1.0-x86_64.AppImage
sudo apt install libfuse2t64    # Ubuntu 24.04 and newer (libfuse2 on older releases)
./Lakeside-1.1.0-x86_64.AppImage
```

* Web: run it from source in your browser, no installer. Needs Python 3.11 or later:

```
git clone https://github.com/hnawaz007/Lakeside.git
cd Lakeside
pip install -r requirements.txt
python app.py
```

Then open http://127.0.0.1:8765. Set `LAKESIDE_PORT` to change the port, and `LAKESIDE_DATA` to change where your data is kept. The server listens only on 127.0.0.1.
