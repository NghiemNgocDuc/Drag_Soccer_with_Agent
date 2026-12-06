"""Static content versions must invalidate cleanly without caching stale errors."""
from flask import Flask, url_for
from services.static_assets import asset_version, install_static_versions
import hashlib


def fixture(tmp_path):
    folder = tmp_path / 'static'
    folder.mkdir()
    (folder / 'theme.css').write_text('body{color:blue}', encoding='utf-8')
    app = Flask(__name__, static_folder=str(folder), static_url_path='/static')
    install_static_versions(app)
    return app, folder


def test_content_version_and_conditional_cache(tmp_path):
    app, folder = fixture(tmp_path)
    with app.test_request_context():
        url = url_for('static', filename='theme.css')
    assert '?v=' in url
    client = app.test_client()
    response = client.get(url)
    assert response.status_code == 200
    assert response.headers['Cache-Control'] == 'public, max-age=31536000, immutable'
    cached = client.get(url, headers={'If-None-Match': response.headers['ETag']})
    assert cached.status_code == 304 and not cached.data
    bare = client.get('/static/theme.css')
    assert bare.headers['Cache-Control'] == 'public, max-age=0, must-revalidate'
    (folder / 'theme.css').write_text('body{color:midnightblue}', encoding='utf-8')
    with app.test_request_context():
        changed = url_for('static', filename='theme.css')
    assert changed != url
    stale = client.get(url)
    assert 'immutable' not in stale.headers['Cache-Control']
    assert stale.data == b'body{color:midnightblue}'


def test_missing_and_unsafe_paths_are_not_immutable(tmp_path):
    app, folder = fixture(tmp_path)
    (tmp_path / 'secret.txt').write_text('outside', encoding='utf-8')
    assert asset_version(str(folder), '../secret.txt') is None
    assert asset_version(str(folder), 'missing.png') is None
    response = app.test_client().get('/static/missing.png?v=anything')
    assert response.status_code == 404
    assert response.headers['Cache-Control'] == 'no-store'


def test_non_static_responses_keep_their_policy(tmp_path):
    app, _ = fixture(tmp_path)
    @app.route('/private')
    def private():
        return 'private', 200, {'Cache-Control':'private, no-store'}
    assert app.test_client().get('/private').headers['Cache-Control'] == 'private, no-store'


def test_hashed_font_is_immutable_only_if_its_content_matches(tmp_path):
    app, folder = fixture(tmp_path)
    data = b'font fixture'
    name = 'font.' + hashlib.sha256(data).hexdigest()[:16] + '.woff2'
    (folder / name).write_bytes(data)
    response = app.test_client().get('/static/' + name)
    assert 'immutable' in response.headers['Cache-Control']
    (folder / name).write_bytes(b'changed font fixture')
    assert 'immutable' not in app.test_client().get('/static/' + name).headers['Cache-Control']
