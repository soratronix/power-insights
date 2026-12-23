# Power Insights

Private, single-user web library for short English cards on power dynamics and interpreting observable behavior.

## Local preview

From this directory, with Python 3.11 or later:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
printf 'Library password (12+ characters): '; read -rs POWER_INSIGHTS_PASSWORD; printf '\n'
export POWER_INSIGHTS_PASSWORD
python -m power_insights
```

Open `http://127.0.0.1:12000` on the same machine and sign in as `soran`. Use a unique password. Stop the preview with Ctrl+C and run `unset POWER_INSIGHTS_PASSWORD` afterward. The app binds only to loopback and never trusts proxy headers; to reach it from other devices, put a reverse proxy on the same machine in front of it (see below).

SQLite stores bookmarked card IDs in `~/.local/share/power-insights/bookmarks.sqlite3` by default. If setting `POWER_INSIGHTS_DB`, use a private directory and database readable only by your user.

## Behind a reverse proxy

The app answers only loopback peers, and only when the `Host` header is `localhost`, `127.0.0.1` or `[::1]`. A reverse proxy must therefore run on the same machine, connect through `127.0.0.1` (use host networking if the proxy runs in a container) and send the upstream `Host`, not the public name. Serve the site over HTTPS only: HTTP Basic authentication sends the password with every request. With Caddy, which handles HTTPS automatically for a public hostname:

```
insights.example.com {
	reverse_proxy 127.0.0.1:12000 {
		header_up Host {upstream_hostport}
	}
}
```

The app does not limit login attempts, so choose a random password of 24 or more characters, and run the app under a dedicated unprivileged user. The app reads the password from `POWER_INSIGHTS_PASSWORD`; with systemd `LoadCredential=`, have the service read the credential file and export it into that variable in `ExecStart`, so the password does not sit in a file inside the project.

## Starter catalog and tests

The [six starter cards](power_insights/cards.json) contain the source links and precise references. The Machiavelli chapter anchors were checked against the W. K. Marriott translation (Project Gutenberg ebook 1232, mirror); the Greene law titles and numbers were checked against public publisher pages. The scenarios and responses are original applications, not quotations or factual findings about anyone’s motives.

Run `python -m pytest -q -W error`. Tests exercise the ASGI app in-process; no running server is required.
