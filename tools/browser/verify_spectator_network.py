"""Isolated spectator/review checks with slow, failed and out-of-order reads.

No online rooms, messages, or production account data are used. Held fetches
deliberately ignore AbortSignal to verify stale work cannot update the page.
"""
from __future__ import annotations

import copy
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

NETWORK = """(() => {
  const original = window.fetch.bind(window);
  const nativeTimeout = window.setTimeout.bind(window);
  window.setTimeout = (fn, ms, ...args) => nativeTimeout(fn, [12000,15000].includes(ms) ? 1200 : ms, ...args);
  window.net = {held:['/api/customization'], pending:[], counts:{}, hidden:false, online:true};
  Object.defineProperty(document, 'hidden', {get:()=>net.hidden});
  Object.defineProperty(navigator, 'onLine', {get:()=>net.online});
  net.visibility = value => {net.hidden=value; document.dispatchEvent(new Event('visibilitychange'));};
  net.connection = value => {net.online=value; window.dispatchEvent(new Event(value?'online':'offline'));};
  net.answer = (index, data, status=200) => net.pending[index].resolve(new Response(JSON.stringify(data),
    {status,headers:{'Content-Type':'application/json'}}));
  window.fetch = (url, options={}) => {
    const path = String(url); net.counts[path]=(net.counts[path]||0)+1;
    return net.held.some(prefix=>path.startsWith(prefix))
      ? new Promise(resolve=>net.pending.push({url:path, options, resolve})) : original(url, options);
  };
})();"""


def run():
    isolated_environment()
    from flask import render_template
    from jinja2 import ChoiceLoader, DictLoader
    from playwright.sync_api import sync_playwright
    from werkzeug.serving import make_server
    import app as application
    from models.soccer_logic import new_soccer_state

    source = (ROOT / 'templates/game/replay_2d.html').read_text(encoding='utf-8')
    diagnostics = "window.netQA={live:()=>LIVE.pollTimer.run(),chat:()=>LIVE.chatTimer.run(),load:loadLossMatch,select:selectLossTurn};"
    source = re.sub(r'(<script type="module">)(.*?)(</script>)',
                    lambda match: match[1]+match[2]+diagnostics+match[3], source, flags=re.S)
    application.app.jinja_loader = ChoiceLoader([DictLoader({'game/replay_2d.html': source}), application.app.jinja_loader])
    seed = new_soccer_state(mode='hvh', player_count=5, half_length=0)
    seed['move_count'] = 3
    live = {'game':seed, 'move_count':3, 'status':'active', 'name_a':'Home', 'name_b':'Away'}
    trace = {'turn':0, 'mover':'a', 'outcome_tag':'neutral', 'state':seed,
             'decision':{'player_idx':4, 'angle':0, 'power':100}}
    match = {'match_id':'one', 'opponent':'Away', 'score_for':0, 'score_against':1, 'result':'loss', 'turn_count':1}

    @application.app.route('/__network/replay/<mode>')
    def replay(mode):
        return render_template('game/replay_2d.html', username='Network QA', t=None, match=None,
            live_room='networkqa' if mode=='live' else None, highlights=[], highlight=None,
            loss_model='qa' if mode=='loss' else None, loss_model_name='QA',
            loss_tag_meta={'neutral':{'cls':'','emoji':'','label':'Neutral','description':'Test decision'}})

    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    server = make_server('127.0.0.1', 0, application.app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}'
    out = Path(tempfile.mkdtemp(prefix='agent-soccer-spectator-network-'))
    checks, errors = [], []

    def check(name, passed):
        checks.append({'name':name,'passed':bool(passed)})
        print(('PASS ' if passed else 'FAIL ')+name, flush=True)

    def pending(page, suffix):
        return page.evaluate('(suffix)=>net.pending.findIndex(p=>p.url.includes(suffix))', suffix)

    def answer(page, index, body, status=200):
        page.evaluate('([i,data,status])=>net.answer(i,data,status)', [index,body,status])

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context(viewport={'width':1000,'height':800})
            context.add_init_script(NETWORK)
            context.route('https://**', lambda route: route.abort())
            context.route('**/api/customization', lambda route: route.fulfill(json={}))
            context.route('**/online/networkqa/state?*', lambda route: route.fulfill(json=live))
            context.route('**/chat/messages?*', lambda route: route.fulfill(json={'messages':[],'next_after':0}))
            def loss_data(route):
                path = route.request.url.split('/api/loss/models/qa')[-1]
                body = {'matches':[match,{**match,'match_id':'two'}]} if path=='/matches' else {'n_matches':0}
                if path in ['/matches/one','/matches/two']:
                    body = {'match':match, 'traces':[trace]}
                route.fulfill(json=body)
            context.route('**/api/loss/models/qa/**', loss_data)
            context.on('page', lambda page: page.on('pageerror', lambda error: errors.append(str(error))))
            page = context.new_page()
            page.goto(base+'/__network/replay/live', wait_until='domcontentloaded')
            page.wait_for_function('window.__liveState?.().lastKick===3')
            check('Spectator starts while cosmetic settings are stalled', page.evaluate("net.pending.some(p=>p.url==='/api/customization') && __pitch2D().players_a.length===5"))
            check('Initial spectator join uses one state request', page.evaluate("Object.entries(net.counts).filter(([k])=>k.startsWith('/online/')).reduce((n,[,v])=>n+v,0)===1"))

            page.evaluate("net.held.push('/online/'); void netQA.live();")
            page.wait_for_function("net.pending.some(p=>p.url.startsWith('/online/'))")
            held = pending(page, '/online/')
            page.evaluate('void netQA.live(); void netQA.live();')
            check('Slow state read never overlaps another poll', page.evaluate("net.pending.filter(p=>p.url.startsWith('/online/')).length===1"))
            page.evaluate('net.visibility(true)')
            check('Hidden spectator aborts its state read', page.evaluate('(i)=>net.pending[i].options.signal.aborted', held))
            old = copy.deepcopy(live); old['game']['score_a'] = 9
            answer(page, held, old)
            page.wait_for_timeout(80)
            check('Aborted state response cannot change the score', page.evaluate('__liveState().scoreA==="0"'))
            page.evaluate("net.held=net.held.filter(p=>p!=='/online/'); net.visibility(false)")
            page.wait_for_function('!__renderStats().isAnimating && __liveState().lastKick===3')
            page.evaluate('net.connection(false)')
            requests = page.evaluate('JSON.stringify(net.counts)')
            page.wait_for_timeout(1700)
            check('Offline spectator makes no polling requests', page.evaluate('JSON.stringify(net.counts)')==requests)
            page.evaluate('net.connection(true)')
            page.wait_for_function("Object.entries(net.counts).some(([k,v])=>k.startsWith('/online/')&&v>1)")
            check('Reconnect keeps spectator usable', not page.evaluate('__liveState().over'))

            page.evaluate("net.pending=[]; net.held.push('/chat/messages'); void netQA.chat();")
            page.wait_for_function("net.pending.some(p=>p.url.startsWith('/chat/messages'))")
            answer(page, pending(page,'/chat/messages'), {'error':'Chat unavailable'}, 503)
            page.wait_for_function('document.querySelector("#live-chat-status").textContent.includes("Reconnecting")')
            check('Chat failure does not interrupt match state', not page.evaluate('__liveState().over'))
            for batch in range(4):
                page.evaluate('net.pending=[]; void netQA.chat();')
                page.wait_for_function("net.pending.some(p=>p.url.startsWith('/chat/messages'))")
                answer(page, pending(page,'/chat/messages'), {'messages':[{'body':f'Batch {batch}', 'sender_name':'Player'} for _ in range(60)], 'next_after':batch+1})
                page.wait_for_function('(cursor)=>__liveState().chatAfter===cursor', arg=batch+1)
            check('Long spectator chat retains at most 180 rows', page.evaluate('__liveState().chatRows===180'))
            page.evaluate("net.held=net.held.filter(p=>p!=='/chat/messages')")

            page.evaluate("net.pending=[]; net.held.push('/online/'); void netQA.live();")
            page.wait_for_function("net.pending.some(p=>p.url.startsWith('/online/'))")
            moving = copy.deepcopy(live)
            moving['move_count'] = moving['game']['move_count'] = 4
            moving['moves'] = [{'kick_count':4, 'mover':'a','player_idx':4,'trajectory':[
                {'x':700,'y':437,'t':0,'a':seed['players_a'],'b':seed['players_b']},
                {'x':800,'y':437,'t':3,'a':seed['players_a'],'b':seed['players_b']}]}]
            answer(page, pending(page,'/online/'), moving)
            page.wait_for_function('__renderStats().isAnimating')
            page.evaluate('net.visibility(true)')
            page.wait_for_function('!__renderStats().isAnimating')
            check('Hiding spectator cancels in-progress trajectory work', page.evaluate('__liveState().lastKick===4'))
            live['move_count'] = live['game']['move_count'] = 5
            live['game']['ball']['x'] = 805
            page.evaluate("net.held=net.held.filter(p=>p!=='/online/'); net.visibility(false)")
            page.wait_for_function('__liveState().lastKick===5')
            page.wait_for_timeout(120)
            check('Resuming snaps to latest state without old animation rollback', page.evaluate('__pitch2D().ball.x===805 && !__renderStats().isAnimating'))

            page.evaluate("net.pending=[]; net.held.push('/online/'); void netQA.live();")
            page.wait_for_function("net.pending.some(p=>p.url.startsWith('/online/'))")
            page.wait_for_function('__liveState().status.includes("Reconnecting")')
            check('Stalled state body has a visible timeout', not page.evaluate('__liveState().over'))
            page.evaluate("net.held=net.held.filter(p=>p!=='/online/'); void netQA.live();")
            page.wait_for_function('__liveState().status.startsWith("Watching")')
            check('Manual next poll recovers after timeout', page.evaluate('__liveState().lastKick===5'))
            page.evaluate("net.pending=[]; net.held.push('/online/'); void netQA.live();")
            page.wait_for_function("net.pending.some(p=>p.url.startsWith('/online/'))")
            answer(page, pending(page,'/online/'), {'error':'Unavailable'}, 404)
            page.wait_for_function('__liveState().over')
            check('Removed room stops state and chat polling', page.evaluate('__liveState().status.includes("no longer available")'))
            page.close()

            loss = context.new_page()
            loss.add_init_script("net.held.push('/api/loss/models/qa/patterns')")
            loss.goto(base+'/__network/replay/loss', wait_until='domcontentloaded')
            loss.wait_for_function('window.__lossState?.().tracedTurns===1')
            check('Loss decisions load without waiting for patterns or cosmetics', pending(loss,'/patterns')>=0 and pending(loss,'/api/customization')>=0)
            loss.evaluate("net.pending=[]; net.held.push('/api/loss/models/qa/matches/'); void netQA.load('one'); void netQA.load('two');")
            loss.wait_for_function('net.pending.length===2')
            check('Changing matches aborts prior detail request', loss.evaluate('net.pending[0].options.signal.aborted'))
            second = copy.deepcopy(trace); second['turn']=7
            answer(loss, 1, {'match':match,'traces':[second]})
            loss.wait_for_function('__lossState().tracedTurns===1 && __lossState().match==="two"')
            answer(loss, 0, {'match':match,'traces':[trace,trace]})
            loss.wait_for_timeout(60)
            check('Out-of-order match detail cannot replace current match', loss.evaluate('__lossState().match==="two" && __lossState().tracedTurns===1'))

            loss.evaluate('net.pending=[]; void compareLossTurn("first"); void compareLossTurn("second");')
            loss.wait_for_function('net.pending.length===2')
            check('Latest comparison cancels older computation request', loss.evaluate('net.pending[0].options.signal.aborted'))
            comparison = {'yours':{'player_idx':4}, 'theirs':{'name':'Latest','player_idx':3,'angle':0,'power':100}, 'diff':{}}
            answer(loss, 1, comparison)
            loss.wait_for_function('document.querySelector("#loss-compare-box").textContent.includes("Latest")')
            answer(loss, 0, {**comparison,'theirs':{**comparison['theirs'],'name':'Stale'}})
            loss.wait_for_timeout(60)
            check('Stale comparison cannot overwrite newer choice', 'Stale' not in loss.locator('#loss-compare-box').inner_text())

            loss.evaluate('net.pending=[]; void playLossTurn(); void playLossTurn();')
            loss.wait_for_function('net.pending.length===1')
            check('Duplicate playback click sends one simulation', loss.evaluate('net.pending.length===1'))
            loss.evaluate('netQA.select(0)')
            check('Changing turn cancels in-flight simulation', loss.evaluate('net.pending[0].options.signal.aborted'))
            answer(loss, 0, {'trajectory':[{'x':123,'y':123}], 'desc':'Stale kick'})
            loss.wait_for_timeout(60)
            check('Late playback cannot move new turn or replace its detail', 'Stale kick' not in loss.locator('#loss-compare-box').inner_text() and loss.evaluate('__pitch2D().ball.x')==seed['ball']['x'])
            loss.evaluate('net.pending=[]; void playLossTurn();')
            loss.wait_for_function('net.pending.length===1')
            loss.wait_for_function('document.querySelector("#loss-compare-box").textContent.includes("timed out")')
            check('Playback timeout reports failure without automatic resubmission', loss.evaluate('net.pending.length===1'))
            loss.close()

            context.route('**/api/spectate/active', lambda route: route.fulfill(json={'matches':[]}))
            listing = context.new_page()
            listing.goto(base+'/spectate', wait_until='domcontentloaded')
            listing.wait_for_selector('#match-empty', state='visible')
            listing.evaluate('net.visibility(true)')
            before = listing.evaluate("net.counts['/api/spectate/active']")
            listing.wait_for_timeout(5100)
            check('Hidden live directory makes no refresh requests', listing.evaluate("net.counts['/api/spectate/active']")==before)
            listing.evaluate("net.held.push('/api/spectate/active'); net.visibility(false)")
            listing.wait_for_function("net.pending.some(p=>p.url==='/api/spectate/active')")
            answer(listing, pending(listing,'/api/spectate/active'), {'error':'Temporary outage'}, 503)
            listing.wait_for_selector('#live-error', state='visible')
            check('Live directory exposes network failure while preserving the page', 'Reconnecting' in listing.locator('#live-error').inner_text())
            check('No JavaScript exceptions', not errors)
            browser.close()
    finally:
        server.shutdown()
        (out/'report.json').write_text(json.dumps({'checks':checks,'errors':errors},indent=2),encoding='utf-8')
        print(str(out),flush=True)
    if errors or not all(check['passed'] for check in checks):
        raise SystemExit(1)


if __name__=='__main__':
    run()
