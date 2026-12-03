"""Isolated failure/race checks for account, competition and community pages."""
from __future__ import annotations

import json
import logging
from pathlib import Path
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from tools.browser.verify_game_performance import isolated_environment

HOLD = """prefix => {
  const original = window.fetch.bind(window);
  window.pending = [];
  window.fetch = (url, options) => String(url).startsWith(prefix)
    ? new Promise(resolve => pending.push({url, options, resolve})) : original(url, options);
  window.answer = (index, body, status=200) => pending[index].resolve(new Response(JSON.stringify(body),
    {status, headers:{'Content-Type':'application/json'}}));
}"""


def run():
    isolated_environment()
    from flask import redirect, render_template, session
    from playwright.sync_api import sync_playwright
    from werkzeug.serving import make_server
    import app as application
    from db.profiles import _MEM_USERS
    from db.user_models import create_model, update_model
    from user_models.runner import TEMPLATE

    user = 'dev:side-features-qa'
    _MEM_USERS[user] = 'Side QA'
    model = create_model(user, 'Side feature test', 'Local fixture', TEMPLATE)
    update_model(model['id'], user, is_public=True)

    @application.app.route('/__side/login')
    def login():
        session.update(user_id=user, username='Side QA')
        return redirect('/profile')

    @application.app.route('/__side/tournament')
    def tournament():
        return render_template('competition/tournament_view.html', username='Side QA',
            t={'id':'side-qa', 'name':'Test cup', 'status':'pending', 'participants':[], 'matches':[]},
            models=[{'id':'greedy', 'name':'Greedy'}], friends=[])

    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    server = make_server('127.0.0.1', 0, application.app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}'
    checks, errors = [], []
    out = Path(tempfile.mkdtemp(prefix='agent-soccer-side-features-'))

    def check(name, passed):
        checks.append({'name': name, 'passed': bool(passed)})
        print(('PASS ' if passed else 'FAIL ') + name, flush=True)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={'width':1280, 'height':900})
            page = context.new_page()
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.on('dialog', lambda dialog: dialog.accept('Test tournament') if dialog.type == 'prompt' else dialog.accept())
            page.goto(base + '/__side/login', wait_until='networkidle')
            page.locator('#photo-choose-btn').focus()
            with page.expect_file_chooser():
                page.keyboard.press('Enter')
            check('photo chooser is keyboard accessible', page.locator('#photo-choose-btn').is_enabled())
            page.evaluate("""() => {window.readers=[]; window.FileReader=class {
              readAsDataURL(file){readers.push(this)};
            };}""")
            for name in ('first.png', 'second.png'):
                page.locator('#photo-input').set_input_files({'name':name, 'mimeType':'image/png', 'buffer':b'fake-for-reader'})
            page.evaluate("() => {readers[1].result='data:image/png;base64,Ag==';readers[1].onload();readers[0].result='data:image/png;base64,AQ==';readers[0].onload();}")
            check('latest selected photo wins out-of-order file reads', page.locator('#photo-preview img').get_attribute('src').endswith('Ag=='))
            page.evaluate(HOLD, '/api/profile/photo')
            page.locator('#photo-upload-btn').click()
            page.wait_for_function('pending.length===1')
            check('upload locks removal and file selection', page.locator('#photo-remove-btn').is_disabled() and page.locator('#photo-input').is_disabled())
            page.evaluate("() => answer(0,{avatar_url:'/static/images/workflow.png'})")
            page.wait_for_function("document.querySelector('#photo-status').textContent==='Photo updated.'")
            page.locator('#photo-input').set_input_files({'name':'invalid.txt', 'mimeType':'text/plain', 'buffer':b'bad'})
            check('invalid selection restores newly saved photo', page.locator('#photo-preview img').get_attribute('src') == '/static/images/workflow.png')
            page.locator('#photo-remove-btn').click()
            page.wait_for_function('pending.length===2')
            check('removal locks upload', page.locator('#photo-upload-btn').is_disabled())
            page.evaluate("() => answer(1,{error:'Remove failed'},503)")
            page.wait_for_function("document.querySelector('#photo-status').textContent==='Remove failed'")
            check('photo failure preserves saved photo and allows retry', page.locator('#photo-upload-btn').is_enabled() and page.locator('#photo-preview img').count() == 1)

            page.goto(base + '/leaderboard/ranked', wait_until='networkidle')
            page.evaluate(HOLD, '/api/leaderboard/ranked')
            page.evaluate('switchSeason()')
            page.locator('#season-select').select_option('all')
            page.evaluate("() => {loadRanked(); loadRanked();}")
            check('standings suppress duplicate pagination requests', page.evaluate('pending.length') == 2)
            entry = {'rank':1, 'username':'<img src=x onerror="window.bad=true">', 'avatar_url':'" onerror="window.bad=true',
                     'rating':1200, 'wins':1, 'losses':0, 'games_played':1, 'win_rate':100, 'peak_rating':1200}
            page.evaluate('(data)=>answer(1,data)', {'viewing':'all','season':None,'entries':[entry],'total':1})
            page.wait_for_function("document.querySelectorAll('#ranked-tbody tr').length===1")
            page.evaluate("() => answer(0,{viewing:1,season:{number:1},entries:[],total:0})")
            page.wait_for_timeout(50)
            check('old season cannot replace current rows', page.locator('#ranked-tbody tr').count() == 1)
            check('standings escape names and avatar attributes', page.evaluate("!window.bad && !document.querySelector('#ranked-tbody [onerror]')") and '<img' in page.locator('#ranked-tbody').inner_text())
            page.evaluate('switchSeason()')
            page.evaluate("() => answer(2,{error:'Standings offline'},503)")
            page.wait_for_function("document.querySelector('#ranked-more').textContent.includes('Retry')")
            check('standings failure stops spinner and offers retry', page.locator('#ranked-spinner').is_hidden() and page.locator('#ranked-more').is_enabled())
            page.locator('#ranked-more').click()
            page.evaluate("() => answer(3,{viewing:'all',season:null,entries:[],total:0})")
            page.wait_for_function("document.querySelector('#ranked-empty').style.display==='block'")

            page.goto(base + '/community/' + model['id'], wait_until='networkidle')
            page.evaluate(HOLD, '/api/community/')
            page.evaluate('() => {toggleLike();toggleLike();}')
            check('like sends only one mutation while pending', page.evaluate('pending.length') == 1 and page.locator('#like-btn').is_disabled())
            page.evaluate("() => answer(0,{error:'Like failed'},503)")
            page.wait_for_function("!document.querySelector('#like-btn').disabled")
            check('like failure preserves original count', page.locator('#like-count').inner_text() == '0')
            page.locator('#comment-input').fill('Keep this draft')
            page.evaluate('() => {postComment();postComment();}')
            check('comment sends one request and protects draft', page.evaluate('pending.length') == 2 and page.locator('#comment-input').is_disabled())
            page.evaluate("() => answer(1,{error:'Comment failed'},503)")
            page.wait_for_function("!document.querySelector('#comment-input').disabled")
            check('comment failure retains draft and shows error', page.locator('#comment-input').input_value() == 'Keep this draft' and page.locator('#community-status').inner_text() == 'Comment failed')

            for path, action in [('/tournaments','createTournament()'), ('/__side/tournament',"addParticipant('model')")]:
                page.goto(base + path, wait_until='networkidle')
                page.evaluate(HOLD, '/tournaments/')
                if path.endswith('tournament'): page.locator('#modelSelect').select_option('greedy')
                page.evaluate('() => {' + action + ';' + action + ';}')
                check(path + ' suppresses duplicate writes', page.evaluate('pending.length') == 1)
                page.evaluate("() => answer(0,{error:'Tournament unavailable'},503)")
                page.wait_for_function("document.querySelector('#tournament-status').textContent==='Tournament unavailable'")
                check(path + ' restores controls on failure', page.locator('main button[onclick]').first.is_enabled())

            page.goto(base + '/customize', wait_until='networkidle')
            page.evaluate(HOLD, '/customize/save')
            page.evaluate('() => {saveSettings();saveSettings();}')
            check('settings suppress duplicate saves', page.evaluate('pending.length') == 1)
            page.locator('#team_a_color').fill('#112233')
            page.evaluate('() => answer(0,{ok:true})')
            page.wait_for_function("document.querySelector('#flash-msg').textContent.includes('newer edits')")
            check('settings preserve and identify edits made during save', page.locator('#team_a_color').input_value() == '#112233' and page.locator('#save-btn').is_enabled())
            page.evaluate('saveSettings()')
            page.evaluate("() => answer(1,{ok:true},500)")
            page.wait_for_function("document.querySelector('#flash-msg').classList.contains('error')")
            check('HTTP failure cannot report settings saved', page.locator('#save-btn').is_enabled())

            page.goto(base + '/tournaments', wait_until='networkidle')
            page.evaluate("() => AW.handle({achievements:[{name:'First win',description:'Won a match',emoji:'<img onerror=alert(1)>'}]})")
            toast = page.locator('#ach-toasts .ach-toast')
            toast.focus()
            check('achievement is a safe keyboard link', toast.get_attribute('href') == '/achievements' and toast.locator('img').count() == 0)
            page.wait_for_timeout(5600)
            check('focused achievement remains available', toast.count() == 1)
            page.emulate_media(reduced_motion='reduce')
            check('achievement honors reduced motion', toast.evaluate("el=>getComputedStyle(el).animationName") == 'none')
            page.evaluate("document.getElementById('ach-toasts').remove()")
            await_status = page.locator('#tournament-status')
            await_status.evaluate("el=>{el.hidden=false;el.textContent='Connection failed. Check your connection and try again.'}")
            for width in (1280, 375):
                page.set_viewport_size({'width':width, 'height':900})
                check(f'status fits viewport {width}', page.evaluate('document.documentElement.scrollWidth<=innerWidth'))
                page.screenshot(path=str(out / f'tournament-{width}.png'), full_page=True)
            check('zero JavaScript exceptions', not errors)
            browser.close()
    finally:
        server.shutdown()
        report = {'checks':checks, 'errors':errors, 'artifacts':str(out)}
        (out / 'report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
        print(json.dumps({'passed':sum(c['passed'] for c in checks), 'total':len(checks), 'errors':errors, 'artifacts':str(out)}))
    if errors or any(not c['passed'] for c in checks): raise SystemExit(1)


if __name__ == '__main__':
    run()
