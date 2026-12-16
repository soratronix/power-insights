# Power Insights

Private, single-user web library for short English cards on power dynamics and interpreting observable behavior.

## Local preview

From this directory, with Python 3.11 or later:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
read -rsp "Library password (12+ characters): " POWER_INSIGHTS_PASSWORD; printf "\n"
export POWER_INSIGHTS_PASSWORD
python -m power_insights
```

Open `http://127.0.0.1:12000` on the same machine and sign in as `soran`. Use a unique password. Stop the preview with Ctrl+C and run `unset POWER_INSIGHTS_PASSWORD` afterward. The app binds only to loopback; do not expose this preview directly or put it behind a public proxy. On a VPS, the loopback address is not directly accessible from your phone.

SQLite stores bookmarked card IDs in `~/.local/share/power-insights/bookmarks.sqlite3` by default. If setting `POWER_INSIGHTS_DB`, use a private directory and database readable only by your user. The app does not fetch or archive Telegram deliveries.

## Starter catalog and tests

The [six starter cards](power_insights/cards.json) contain the source links and precise references. The Machiavelli chapter anchors were checked against the W. K. Marriott translation (Project Gutenberg ebook 1232, mirror); the Greene law titles and numbers were checked against public publisher pages. The scenarios and responses are original applications, not quotations or factual findings about anyone’s motives.

Run `python -m pytest -q -W error`. Tests exercise the ASGI app in-process; no server or Telegram connection is required.
