import base64
import json
from html.parser import HTMLParser

import pytest
from starlette.testclient import TestClient

from power_insights.app import create_app


PASSWORD = 'a local test password'
AUTH = ('soran', PASSWORD)
BASE_URL = 'http://127.0.0.1:12000'


def sample_card(**overrides):
    return {
        'id': 'quiet-meeting',
        'title': 'A Quiet Meeting',
        'topic': 'Alliances',
        'author': 'An Example Author',
        'book': 'An Example Book',
        'reference': 'Chapter one',
        'source_url': 'https://example.com/book',
        'idea': 'Group settings can change participation.',
        'observation': 'A colleague talks in private but stays quiet in meetings.',
        'interpretation': 'They may be unsure about speaking up.',
        'alternative': 'They might already agree.',
        'response': 'Ask privately for input without assuming intent.',
    } | overrides


@pytest.fixture
def catalog(tmp_path):
    path = tmp_path / 'cards.json'
    path.write_text(json.dumps([
        sample_card(),
        sample_card(id='clear-deal', title='A Clear Deal', topic='Boundaries',
                    idea='Make agreements explicit.', observation='Two teams give different deadlines.',
                    interpretation='They may have different priorities.', alternative='One email may be out of date.',
                    response='Confirm the deadline in writing.'),
    ]), encoding='utf-8')
    return path


@pytest.fixture
def db(tmp_path):
    return tmp_path / 'bookmarks.sqlite3'


def browser(app, **kwargs):
    return TestClient(app, base_url=BASE_URL, client=('127.0.0.1', 50000),
                      follow_redirects=False, **kwargs)


@pytest.fixture
def app(catalog, db, monkeypatch):
    monkeypatch.setenv('POWER_INSIGHTS_PASSWORD', PASSWORD)
    return create_app(catalog_path=catalog, db_path=db)


@pytest.fixture
def client(app):
    with browser(app) as session:
        session.auth = AUTH
        yield session


class HiddenFields(HTMLParser):
    def __init__(self):
        super().__init__()
        self.fields = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'input' and attrs.get('type') == 'hidden':
            self.fields[attrs['name']] = attrs.get('value')


def csrf_token(client, path='/'):
    parser = HiddenFields()
    parser.feed(client.get(path).text)
    return parser.fields['csrf_token']


@pytest.mark.parametrize('password', [None, '', 'short', ' ' * 20])
def test_configuration_fails_closed(password, catalog, db, monkeypatch):
    if password is None:
        monkeypatch.delenv('POWER_INSIGHTS_PASSWORD', raising=False)
    else:
        monkeypatch.setenv('POWER_INSIGHTS_PASSWORD', password)
    with pytest.raises(ValueError, match='POWER_INSIGHTS_PASSWORD'):
        create_app(catalog_path=catalog, db_path=db)
    assert not db.exists()


def test_every_page_requires_authentication(app):
    with browser(app) as session:
        for path in ('/', '/saved', '/static/library.css', '/missing'):
            response = session.get(path)
            assert response.status_code == 401
            assert response.headers['www-authenticate'].startswith('Basic ')
            assert response.headers['cache-control'] == 'no-store'
            assert 'A Quiet Meeting' not in response.text
        assert session.post('/bookmarks').status_code == 401
        assert session.get('/', auth=('someone-else', PASSWORD)).status_code == 401
        assert session.get('/', auth=('soran', 'wrong')).status_code == 401
        assert session.get('/', headers={'Authorization': 'Basic !'}).status_code == 401
        auth = base64.b64encode(b'soran').decode('ascii')
        assert session.get('/', headers={'Authorization': 'Basic ' + auth}).status_code == 401


def test_host_and_peer_must_both_be_local(app, client):
    assert client.get('/', headers={'Host': 'example.org'}).status_code == 400
    assert client.get('/', headers={'Host': 'localhost.example.org'}).status_code == 400
    assert client.get('/', headers={'Host': 'localhost:12000'}).status_code == 200
    with TestClient(app, base_url=BASE_URL, client=('192.0.2.1', 50000)) as remote:
        assert remote.get('/', auth=AUTH, headers={'X-Forwarded-For': '127.0.0.1'}).status_code == 403


def test_browse_and_source_attribution(client):
    response = client.get('/')
    assert response.status_code == 200
    assert response.headers['cache-control'] == 'no-store'
    for value in ('A Quiet Meeting', 'A Clear Deal', 'Alliances', 'Boundaries',
                  'Observation', 'Possible interpretation', 'Alternative explanation',
                  'Practical response', 'An Example Author', 'An Example Book',
                  'Chapter one', 'https://example.com/book'):
        assert value in response.text
    assert client.get('/static/library.css').status_code == 200


@pytest.mark.parametrize(('params', 'expected', 'excluded'), [
    ({'q': ' QUIET  colleague '}, 'A Quiet Meeting', 'A Clear Deal'),
    ({'q': 'AGREEMENTS', 'topic': 'Boundaries'}, 'A Clear Deal', 'A Quiet Meeting'),
    ({'topic': 'Alliances'}, 'A Quiet Meeting', 'A Clear Deal'),
    ({'q': 'quiet', 'topic': 'Boundaries'}, 'No matching cards', 'A Quiet Meeting'),
    ({'topic': 'Unlisted'}, 'No matching cards', 'A Quiet Meeting'),
])
def test_search_and_filter(client, params, expected, excluded):
    response = client.get('/', params=params)
    assert response.status_code == 200
    assert expected in response.text
    assert excluded not in response.text


def test_bookmark_lifecycle_and_persistence(client, catalog, db):
    assert 'No saved cards' in client.get('/saved').text
    form = {'card_id': 'quiet-meeting', 'csrf_token': csrf_token(client), 'action': 'save'}
    for _ in range(2):
        result = client.post('/bookmarks', data=form | {'view': '//example.org'})
        assert result.status_code == 303
        assert result.headers['location'] == '/'
    saved = client.get('/saved')
    assert saved.text.count('<h2>A Quiet Meeting</h2>') == 1
    assert 'A Clear Deal' not in saved.text
    assert 'No matching cards' in client.get('/saved', params={'topic': 'Boundaries'}).text

    with browser(create_app(catalog_path=catalog, db_path=db)) as restarted:
        restarted.auth = AUTH
        assert 'A Quiet Meeting' in restarted.get('/saved').text
        stale = restarted.post('/bookmarks', data=form | {'action': 'remove'})
        assert stale.status_code == 403
        assert 'A Quiet Meeting' in restarted.get('/saved').text
        removal = form | {'csrf_token': csrf_token(restarted, '/saved'),
                          'action': 'remove', 'view': 'saved'}
        for _ in range(2):
            response = restarted.post('/bookmarks', data=removal)
            assert response.status_code == 303
            assert response.headers['location'] == '/saved'
        assert 'No saved cards' in restarted.get('/saved').text


def test_bookmarks_reject_bad_requests_without_mutating(client):
    form = {'card_id': 'quiet-meeting', 'action': 'save'}
    assert client.post('/bookmarks', data=form).status_code == 403
    assert client.post('/bookmarks', data=form | {'csrf_token': 'bogus'}).status_code == 403
    assert client.get('/bookmarks').status_code == 405
    assert client.post('/bookmarks', json=form).status_code == 415
    token = csrf_token(client)
    assert client.post('/bookmarks', data=form | {'csrf_token': token, 'card_id': 'missing'}).status_code == 404
    assert client.post('/bookmarks', data=form | {'csrf_token': token, 'action': 'toggle'}).status_code == 400
    headers = {'Content-Type': 'application/x-www-form-urlencoded'}
    assert client.post('/bookmarks', content='a=' + 'x' * 8192, headers=headers).status_code == 413
    duplicate = f'csrf_token={token}&card_id=quiet-meeting&action=save&action=remove'
    assert client.post('/bookmarks', content=duplicate, headers=headers).status_code == 400
    assert 'No saved cards' in client.get('/saved').text


def test_rendered_form_keeps_filters_on_save(client):
    parser = HiddenFields()
    parser.feed(client.get('/', params={'q': 'QUIET colleague', 'topic': 'Alliances'}).text)
    result = client.post('/bookmarks', data=parser.fields)
    assert result.status_code == 303
    assert result.headers['location'] == '/?q=QUIET+colleague&topic=Alliances'
    assert 'Remove bookmark' in client.get(result.headers['location']).text


def test_launcher_only_binds_to_loopback(monkeypatch, app):
    from power_insights import __main__ as launcher

    server = {}

    def fake_run(asgi, **kwargs):
        server.update(kwargs)
        assert asgi is app

    monkeypatch.setattr(launcher, 'create_app', lambda: app)
    monkeypatch.setattr(launcher.uvicorn, 'run', fake_run)
    launcher.main()
    assert server['host'] == '127.0.0.1'
    assert server['proxy_headers'] is False
    assert server['access_log'] is False


def test_templates_escape_catalog_and_query(catalog, db, monkeypatch):
    monkeypatch.setenv('POWER_INSIGHTS_PASSWORD', PASSWORD)
    catalog.write_text(json.dumps([sample_card(title='<b>not HTML</b>')]), encoding='utf-8')
    with browser(create_app(catalog_path=catalog, db_path=db)) as session:
        session.auth = AUTH
        assert '&lt;b&gt;not HTML&lt;/b&gt;' in session.get('/').text
        assert '&lt;b&gt;' in session.get('/', params={'q': '<b>'}).text
        assert '<b>' not in session.get('/', params={'q': '<b>'}).text


@pytest.mark.parametrize('cards', [
    {'not': 'a list'}, [], [None], [sample_card(), sample_card()],
    [sample_card(title=' ')], [sample_card(idea=42)],
    [{k: v for k, v in sample_card().items() if k != 'alternative'}],
    [sample_card(source_url='http://example.com')],
    [sample_card(source_url='https:///relative')],
    [sample_card(source_url='https://user@example.com')],
    [sample_card(source_url='javascript:alert(1)')],
])
def test_invalid_catalog_rejected_at_startup(cards, catalog, db, monkeypatch):
    monkeypatch.setenv('POWER_INSIGHTS_PASSWORD', PASSWORD)
    catalog.write_text(json.dumps(cards), encoding='utf-8')
    with pytest.raises(ValueError, match='[Cc]atalog'):
        create_app(catalog_path=catalog, db_path=db)
    assert not db.exists()
