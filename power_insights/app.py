"""Read-only idea catalog and private SQLite-backed bookmarks."""

import base64
import binascii
from contextlib import closing
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
from urllib.parse import parse_qsl, urlencode, urlsplit

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import ClientDisconnect, Request
from starlette.responses import FileResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Route
from starlette.templating import Jinja2Templates
from starlette.types import ASGIApp, Receive, Scope, Send


PACKAGE_DIR = Path(__file__).resolve().parent
CARD_FIELDS = (
    'id', 'title', 'topic', 'author', 'book', 'reference', 'source_url',
    'idea', 'observation', 'interpretation', 'alternative', 'response',
)
SEARCH_FIELDS = tuple(field for field in CARD_FIELDS if field not in {'id', 'source_url'})
LOCAL_HOST = re.compile(r'(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?', re.ASCII)
FORM_LIMIT = 8192
PASSWORD_ENV = 'POWER_INSIGHTS_PASSWORD'


def _https_link(value: str) -> bool:
    if '\\' in value or any(char.isspace() or ord(char) < 33 or ord(char) == 127 for char in value):
        return False
    try:
        url = urlsplit(value)
        return (url.scheme == 'https' and bool(url.hostname) and url.username is None
                and (url.port is None or url.port > 0))
    except ValueError:
        return False


def _load_catalog(path: Path) -> list[dict[str, str]]:
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise ValueError(f'Catalog must be readable UTF-8 JSON: {path}') from exc
    if not isinstance(data, list) or not data:
        raise ValueError('Catalog must be a non-empty list of cards')
    cards = []
    seen = set()
    for index, item in enumerate(data, start=1):
        if not isinstance(item, dict):
            raise ValueError(f'Catalog card {index} must be an object')
        card = {}
        for field in CARD_FIELDS:
            value = item.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f'Catalog card {index}: {field} must be a non-blank string')
            try:
                value.encode('utf-8')
            except UnicodeEncodeError as exc:
                raise ValueError(f'Catalog card {index}: {field} must be valid Unicode') from exc
            card[field] = value.strip()
        if card['id'] in seen:
            raise ValueError(f'Catalog card {index}: duplicate id')
        if not _https_link(card['source_url']):
            raise ValueError(f'Catalog card {index}: source_url must be an absolute HTTPS link without credentials')
        seen.add(card['id'])
        cards.append(card)
    return cards


class Bookmarks:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Ensure a new database starts private without changing the caller's umask.
        try:
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(descriptor)
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute('CREATE TABLE IF NOT EXISTS bookmarks (card_id TEXT PRIMARY KEY NOT NULL)')

    def ids(self) -> set[str]:
        with closing(sqlite3.connect(self.path)) as connection:
            return {row[0] for row in connection.execute('SELECT card_id FROM bookmarks')}

    def set(self, card_id: str, saved: bool) -> None:
        with closing(sqlite3.connect(self.path)) as connection, connection:
            if saved:
                connection.execute('INSERT OR IGNORE INTO bookmarks (card_id) VALUES (?)', (card_id,))
            else:
                connection.execute('DELETE FROM bookmarks WHERE card_id = ?', (card_id,))


class PrivatePreview:
    def __init__(self, app: ASGIApp, password: bytes):
        self.app = app
        self.password = password

    def _authenticated(self, headers: Headers) -> bool:
        values = headers.getlist('authorization')
        if len(values) != 1:
            return False
        scheme, _, encoded = values[0].partition(' ')
        if scheme.lower() != 'basic':
            return False
        try:
            username, separator, password = base64.b64decode(encoded, validate=True).partition(b':')
        except (ValueError, binascii.Error):
            return False
        password_ok = secrets.compare_digest(password, self.password)
        return password_ok and bool(separator) and secrets.compare_digest(username, b'soran')

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope['type'] == 'websocket':
            await send({'type': 'websocket.close', 'code': 1008})
            return
        if scope['type'] != 'http':
            await self.app(scope, receive, send)
            return

        async def send_private(message):
            if message['type'] == 'http.response.start':
                headers = MutableHeaders(scope=message)
                headers['Cache-Control'] = 'no-store'
                headers['X-Content-Type-Options'] = 'nosniff'
                headers['Referrer-Policy'] = 'no-referrer'
                headers['Content-Security-Policy'] = (
                    "default-src 'none'; style-src 'self'; base-uri 'none'; "
                    "form-action 'self'; frame-ancestors 'none'"
                )
            await send(message)

        headers = Headers(scope=scope)
        peer = scope.get('client')
        try:
            loopback = bool(peer) and ipaddress.ip_address(peer[0]).is_loopback
        except ValueError:
            loopback = False
        hosts = headers.getlist('host')
        if not loopback:
            response = PlainTextResponse('Loopback only.', status_code=403)
        elif len(hosts) != 1 or not LOCAL_HOST.fullmatch(hosts[0].lower()):
            response = PlainTextResponse('Untrusted host.', status_code=400)
        elif not self._authenticated(headers):
            response = PlainTextResponse('Authentication required.', status_code=401, headers={
                'WWW-Authenticate': 'Basic realm="Power Insights", charset="UTF-8"',
            })
        else:
            await self.app(scope, receive, send_private)
            return
        await response(scope, receive, send_private)


async def _read_form(request: Request) -> dict[str, str] | Response:
    media_type = request.headers.get('content-type', '').split(';', 1)[0].strip().lower()
    if media_type != 'application/x-www-form-urlencoded':
        return PlainTextResponse('Expected an HTML form.', status_code=415)
    body = bytearray()
    try:
        async for chunk in request.stream():
            if len(body) + len(chunk) > FORM_LIMIT:
                return PlainTextResponse('Form too large.', status_code=413)
            body.extend(chunk)
        fields = parse_qsl(body.decode('utf-8'), keep_blank_values=True,
                           strict_parsing=True, errors='strict', max_num_fields=6)
    except (ValueError, ClientDisconnect):
        return PlainTextResponse('Invalid form.', status_code=400)
    result = dict(fields)
    if len(result) != len(fields):
        return PlainTextResponse('Duplicate form fields.', status_code=400)
    return result


def create_app(*, catalog_path: str | Path | None = None,
               db_path: str | Path | None = None) -> ASGIApp:
    """Build the app only after validating required credentials and the catalog."""
    password = os.environ.get(PASSWORD_ENV, '')
    if len(password.strip()) < 12:
        raise ValueError(f'{PASSWORD_ENV} must contain at least 12 characters after trimming whitespace')
    try:
        password_bytes = password.encode('utf-8')
    except UnicodeEncodeError as exc:
        raise ValueError(f'{PASSWORD_ENV} must be valid UTF-8') from exc

    cards = _load_catalog(PACKAGE_DIR / 'cards.json' if catalog_path is None else Path(catalog_path))
    card_ids = {card['id'] for card in cards}
    topics = sorted({card['topic'] for card in cards}, key=str.casefold)
    searchable = [(card, ' '.join(card[field] for field in SEARCH_FIELDS).casefold()) for card in cards]
    if db_path is None:
        db_path = os.environ.get('POWER_INSIGHTS_DB') or '~/.local/share/power-insights/bookmarks.sqlite3'
    bookmarks = Bookmarks(Path(db_path).expanduser())
    csrf_token = secrets.token_urlsafe(32)
    templates = Jinja2Templates(directory=PACKAGE_DIR / 'templates')

    def browse(request: Request) -> Response:
        saved_view = request.url.path == '/saved'
        saved = bookmarks.ids() & card_ids
        query = request.query_params.get('q', '').strip()
        topic = request.query_params.get('topic', '')
        terms = query.casefold().split()
        matches = [card for card, text in searchable
                   if (not saved_view or card['id'] in saved)
                   and (not topic or card['topic'] == topic)
                   and all(term in text for term in terms)]
        return templates.TemplateResponse(request, 'library.html', {
            'cards': matches, 'saved': saved, 'saved_view': saved_view,
            'topics': topics, 'query': query, 'topic': topic, 'csrf_token': csrf_token,
        })

    async def change_bookmark(request: Request) -> Response:
        form = await _read_form(request)
        if isinstance(form, Response):
            return form
        if not secrets.compare_digest(form.get('csrf_token', '').encode('utf-8'), csrf_token.encode('ascii')):
            return PlainTextResponse('Invalid form token. Reload the library and try again.', status_code=403)
        action = form.get('action')
        if action not in {'save', 'remove'}:
            return PlainTextResponse('Unknown bookmark action.', status_code=400)
        card_id = form.get('card_id', '')
        if card_id not in card_ids:
            return PlainTextResponse('Card not found.', status_code=404)
        await run_in_threadpool(bookmarks.set, card_id, action == 'save')
        target = '/saved' if form.get('view') == 'saved' else '/'
        filters = urlencode({key: form[key] for key in ('q', 'topic') if form.get(key)})
        return RedirectResponse(target + ('?' + filters if filters else ''), status_code=303)

    def stylesheet(request: Request) -> Response:
        return FileResponse(PACKAGE_DIR / 'static' / 'library.css', media_type='text/css')

    app = Starlette(routes=[
        Route('/', browse), Route('/saved', browse),
        Route('/bookmarks', change_bookmark, methods=['POST']),
        Route('/static/library.css', stylesheet),
    ])
    app.router.redirect_slashes = False
    return PrivatePreview(app, password_bytes)
