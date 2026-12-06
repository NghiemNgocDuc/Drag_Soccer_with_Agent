"""Bounded match boot and catalog recovery against an isolated Flask server.

The test-only fetch shim stalls response bodies, loses committed responses and
holds cosmetics. No network fixture or testing hook is shipped in the app.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
import re
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from tools.browser.verify_game_performance import isolated_environment

DIAGNOSTICS = """
window.__bootQA={
 state:()=>gameState,
 colors:()=>[CUST_TEAM_A,CUST_TEAM_B],
 enterOnline:state=>{ONLINE.active=true;ONLINE.generation++;commitOnlineGame(state);},
};
"""
FETCH_FIXTURE = r"""
({faults})=>{
  const original=window.fetch.bind(window);
  window.__networkFixture={faults,counts:{},aborted:{},releases:{}};
  window.fetch=async(input,options={})=>{
    const path=new URL(typeof input==='string'?input:input.url,location.href).pathname;
    const qa=window.__networkFixture;
    qa.counts[path]=(qa.counts[path]||0)+1;
    const fault=qa.faults[path];
    if(!fault)return original(input,options);
    options.signal?.addEventListener('abort',()=>qa.aborted[path]=true,{once:true});
    if(fault==='body')return {ok:true,json:()=>new Promise(()=>{})};
    const response=fault==='custom'?new Response(JSON.stringify({team_a_color:'#b8229e',team_b_color:'#ffb900',bg_scene:'day'}),{headers:{'Content-Type':'application/json'}}):await original(input,options);
    if(fault==='lost')throw new TypeError('Fixture: response lost after commit');
    return new Promise((resolve,reject)=>{
      qa.releases[path]=()=>resolve(response);
      options.signal?.addEventListener('abort',()=>reject(new DOMException('Request aborted','AbortError')),{once:true});
    });
  };
}
"""


def run():
    isolated_environment()
    from flask import redirect, request, session
    from jinja2 import ChoiceLoader, DictLoader
    from playwright.sync_api import sync_playwright
    from werkzeug.serving import make_server
    import app as application
    from game.session import save_game
    from models.soccer_logic import new_soccer_state

    source = (ROOT / 'templates/game/index_2d.html').read_text(encoding='utf-8')
    source = re.sub(r'(<script type="module">)(.*?)(</script>)',
                    lambda match: match[1] + match[2] + DIAGNOSTICS + match[3], source, flags=re.S)
    application.app.jinja_loader = ChoiceLoader([
        DictLoader({'game/index_2d.html': source}), application.app.jinja_loader])

    @application.app.route('/__network-boot/login/<name>')
    def login(name):
        session.update(user_id='dev:network-boot-' + name, username=name)
        state = new_soccer_state(mode='hvai', player_count=5, half_length=0)
        state['match_started'] = False
        save_game(session['user_id'], state)
        return redirect('/play2d' + ('?new=1' if request.args.get('new') else ''))

    output = Path(tempfile.mkdtemp(prefix='agent-soccer-network-boot-'))
    report = {'checks': [], 'errors': [], 'artifacts': str(output)}
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    server = make_server('127.0.0.1', 0, application.app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}'

    def check(name, passed, evidence=None):
        report['checks'].append({'name': name, 'passed': bool(passed), 'evidence': evidence})
        print(('PASS ' if passed else 'FAIL ') + name, flush=True)
        if not passed:
            raise AssertionError(f'{name}: {evidence}')

    def page_for(browser, name, faults, *, new=False):
        context = browser.new_context(viewport={'width': 390, 'height': 844}, reduced_motion='reduce')
        context.add_init_script('(' + FETCH_FIXTURE + ')(' + json.dumps({'faults': faults}) + ')')
        page = context.new_page()
        page.on('pageerror', lambda error: report['errors'].append(name + ': ' + str(error)))
        page.goto(base + '/__network-boot/login/' + name + ('?new=1' if new else ''))
        page.wait_for_function('!!window.__bootQA')
        return page

    def ready(page):
        page.wait_for_function("!!window.__bootQA?.state() && !document.querySelector('#match-start-btn').disabled")

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=['--disable-webgl'])
            late = page_for(browser, 'late-custom', {'/api/customization': 'custom'})
            ready(late)
            check('Formation setup is usable while cosmetics are pending', late.evaluate("!!__networkFixture.releases['/api/customization'] && !__networkFixture.aborted['/api/customization']"))
            before = late.evaluate('JSON.stringify(__bootQA.state())')
            late.evaluate("__networkFixture.releases['/api/customization']()")
            late.wait_for_function("__bootQA.colors()[0]==='#b8229e'")
            check('Late cosmetics update colors without replacing match state', late.evaluate('JSON.stringify(__bootQA.state())') == before)
            check('Boot requests each catalog and cosmetics only once', late.evaluate("['/api/customization','/models','/match_setup'].every(path=>__networkFixture.counts[path]===1)"))

            stalled = page_for(browser, 'stalled-custom', {'/api/customization': 'custom'})
            ready(stalled)
            stalled.locator('#match-start-btn').click()
            stalled.locator('#fs-wrap').wait_for(state='visible')
            check('Kickoff completes without a cosmetic response', stalled.evaluate("__bootQA.state().match_started===true && !__networkFixture.aborted['/api/customization']"))
            stalled.wait_for_function("__networkFixture.aborted['/api/customization']", timeout=8000)
            check('Stalled cosmetics are aborted and default colors remain usable', stalled.evaluate("__bootQA.colors()[0]==='#3b82f6' && __bootQA.state().match_started===true"))

            catalogs = page_for(browser, 'catalog-timeouts', {'/match_setup': 'body', '/models': 'body'})
            catalogs.wait_for_function('!!__bootQA.state()')
            catalogs.locator('#browse-models-btn').click()
            catalogs.wait_for_function("__networkFixture.aborted['/match_setup'] && __networkFixture.aborted['/models']", timeout=13000)
            check('Formation body timeout reveals an enabled retry', catalogs.locator('#match-setup-retry').is_enabled() and not catalogs.locator('#match-setup-retry').evaluate('element=>element.hidden'))
            check('Model body timeout reveals an enabled retry', catalogs.locator('#model-picker-retry').is_visible() and catalogs.locator('#model-picker-retry').is_enabled())
            catalogs.evaluate('__networkFixture.faults={}')
            catalogs.locator('#model-picker-retry').click()
            catalogs.wait_for_function("document.querySelectorAll('input[name=\"opponent-model\"]').length>=15")
            check('Model retry recovers without reloading the page', catalogs.locator('#model-picker-retry').is_hidden() and catalogs.evaluate("__networkFixture.counts['/models']===2"))
            catalogs.keyboard.press('Escape')
            catalogs.locator('#match-setup-retry').click()
            ready(catalogs)
            check('Formation retry recovers without losing match state', catalogs.evaluate("__bootQA.state().match_started===false && __networkFixture.counts['/match_setup']===2"))

            state = page_for(browser, 'state-timeout', {'/state': 'body'})
            check('Loading state hides recovery until the request settles', state.locator('#match-load-retry').is_hidden())
            state.wait_for_function("!document.querySelector('#match-load-retry').hidden", timeout=15000)
            check('Stalled match state exposes a bounded recovery action', state.evaluate("__networkFixture.aborted['/state'] && __networkFixture.counts['/state']===1 && !__bootQA.state()"), state.evaluate("({counts:__networkFixture.counts,aborted:__networkFixture.aborted,ready:!!__bootQA.state(),text:document.querySelector('#match-load-status').textContent})"))
            state.evaluate('__networkFixture.faults={}')
            state.locator('#match-load-retry').click()
            ready(state)
            check('Match recovery reads state without resetting the game', state.evaluate("__networkFixture.counts['/state']===2 && !__networkFixture.counts['/reset'] && document.querySelector('#match-load-notice').hidden"))

            reset = page_for(browser, 'lost-reset', {'/reset': 'lost'}, new=True)
            reset.wait_for_function("!document.querySelector('#match-load-retry').hidden")
            check('Lost reset response clears the reset URL flag', 'new=' not in reset.url)
            reset.locator('#match-load-retry').click()
            ready(reset)
            check('Lost reset response is reconciled without repeating the mutation', reset.evaluate("__networkFixture.counts['/reset']===1 && __networkFixture.counts['/state']===1 && __bootQA.state().player_count===5"))

            online = page_for(browser, 'late-online', {'/api/customization': 'custom', '/state': 'held'})
            online.wait_for_function("!!__networkFixture.releases['/state'] && !!__networkFixture.releases['/api/customization']")
            game = online.context.request.get(base + '/state').json()
            game.update(team_a_color='#123abc', team_b_color='#abc123', match_started=True)
            online.evaluate('state=>__bootQA.enterOnline(state)', game)
            online.evaluate("__networkFixture.releases['/api/customization']();__networkFixture.releases['/state']()")
            online.wait_for_function("document.querySelector('#match-load-notice').hidden")
            check('Late local boot and cosmetics preserve the newer online match', online.evaluate("__bootQA.state().team_a_color==='#123abc' && __bootQA.colors().join(',')==='#123abc,#abc123' && __bootQA.state().match_started===true"))
            check('Network boot recovery produces no browser exceptions', not report['errors'], report['errors'])
            browser.close()
    finally:
        server.shutdown()
        (output / 'report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    return report


if __name__ == '__main__':
    results = run()
    print(json.dumps({'passed': sum(check['passed'] for check in results['checks']), 'artifacts': results['artifacts']}, indent=2))
