"""Isolated friend-list, player standings and roster edit regressions.

Uses loopback-only accounts and in-memory storage. No real invitations or
messages are delivered. Reports and screenshots are written to a temp folder.
"""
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
from tools.browser.verify_side_features import HOLD


def run():
    isolated_environment()
    from flask import redirect, render_template, session
    from playwright.sync_api import sync_playwright
    from werkzeug.serving import make_server
    import app as application
    from db import friends as fdb
    from db.customization import save_customization, get_customization
    from db.profiles import _MEM_USERS

    user = 'dev:player-lists-qa'
    names = {user:'Lists QA', 'dev:alpha':'Alpha Player', 'dev:beta':'Beta Player',
             'dev:incoming':'Incoming Player', 'dev:declined':'Declined Player',
             'dev:new-player':'New Player'}
    _MEM_USERS.update(names)
    for uid in ('dev:alpha', 'dev:beta'):
        fdb.add_friend_pair(user, names[user], uid, names[uid])
    for uid in ('dev:incoming', 'dev:declined'):
        fdb.create_request(uid, names[uid], user)
    literal_name = 'A &quot; B'
    save_customization(user, {'player_names':{'a':[literal_name], 'b':['Visitor']}})
    entries = [dict(username=name, wins=3, losses=1, draws=0, games_played=4, win_rate=75)
               for name in ('Alpha Player', 'Beta Player', '<img src=x>')]

    @application.app.route('/__lists/login')
    def login():
        session.update(user_id=user, username=names[user])
        return redirect('/messages')

    @application.app.route('/__lists/standings')
    def standings():
        return render_template('competition/leaderboard.html', entries=entries, username=names[user])

    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    server = make_server('127.0.0.1', 0, application.app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}'
    folder = Path(tempfile.mkdtemp(prefix='agent-soccer-player-lists-'))
    checks, errors = [], []

    def check(name, passed):
        checks.append({'name':name, 'passed':bool(passed)})
        print(('PASS ' if passed else 'FAIL ') + name, flush=True)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={'width':1280, 'height':900})
            context.route('https://**', lambda route: route.abort())
            # Chat requires an external store; fixture only its reads, never send.
            context.route('**/chat/**', lambda route: route.fulfill(status=200,
                content_type='application/json', body=json.dumps({'conversations':[], 'messages':[], 'next_after':-1})))
            # Expose registered polls for deterministic refresh/race tests.
            context.add_init_script("""window.listPolls=[];
                Object.defineProperty(window,'AgentSoccerRequests',{configurable:true,
                  set(api){const poll=api.poll;api.poll=(fn,opts)=>{listPolls.push({fn,opts});return poll(fn,opts)};
                    Object.defineProperty(window,'AgentSoccerRequests',{value:api,configurable:true});}});""")
            page = context.new_page()
            page.on('pageerror', lambda error: errors.append(str(error)))
            prompt_value = ['']
            page.on('dialog', lambda dialog: dialog.accept(prompt_value[0]) if dialog.type=='prompt' else dialog.accept())
            page.goto(base+'/__lists/login', wait_until='networkidle')
            row = lambda name: page.locator('#friend-list .friend-item').filter(has=page.get_by_text(name, exact=True))
            check('Friends and incoming requests load', page.locator('#friend-list .friend-item').count()==2 and page.locator('#friend-requests .friend-item').count()==2)
            row('Beta Player').get_by_role('button',name='Fav',exact=True).click()
            page.wait_for_function("document.querySelector('#friend-list .friend-name')?.textContent==='Beta Player'")
            check('Favorite pins to top through actual API', fdb.list_friends(user)[0]['uid']=='dev:beta')
            prompt_value[0] = 'Playmaker'
            row('Beta Player').get_by_role('button',name='Edit',exact=True).click()
            page.get_by_text('Playmaker',exact=True).wait_for()
            page.locator('#friend-filter').fill('PLAYMAKER')
            check('Filter matches nickname regardless of case',page.locator('#friend-list .friend-item').count()==1)
            page.locator('#friend-filter').fill('beta')
            check('Filter also matches underlying username',page.locator('#friend-list .friend-item').count()==1)
            page.locator('#friend-filter').fill('no such friend')
            check('No-match filter gives feedback', 'No friends match' in page.locator('#friend-list').inner_text() and page.locator('#friend-filter-status').inner_text()=='0 of 2 friends')
            page.locator('#friend-filter').fill('')
            prompt_value[0] = ''
            row('Playmaker').get_by_role('button',name='Edit',exact=True).click()
            page.get_by_text('Beta Player',exact=True).wait_for()
            page.reload(wait_until='networkidle')
            check('Empty nickname stays cleared after reload', not fdb.list_friends(user)[0].get('nickname') and row('Beta Player').count()==1)
            focused = row('Alpha Player').get_by_role('button',name='Chat',exact=True)
            focused.focus()
            page.evaluate("() => listPolls.find(t=>t.fn.name==='loadFriends').fn()")
            check('Background refresh preserves keyboard focus',page.evaluate("document.activeElement.dataset.friendKey==='dev:alpha:2'"))
            # Hold an old read, then favorite. The late read must not roll back the UI.
            page.evaluate(HOLD, '/api/friends')
            page.evaluate("() => {void listPolls.find(t=>t.fn.name==='loadFriends').fn();}")
            row('Alpha Player').get_by_role('button',name='Fav',exact=True).click()
            page.wait_for_function('pending.length===2')
            page.evaluate("() => answer(1,{ok:true})")
            page.wait_for_function('pending.length===3')
            page.evaluate("() => {answer(2,{friends:[{uid:'dev:alpha',username:'Current Player',favorite:true}]});answer(0,{friends:[{uid:'dev:alpha',username:'Stale Player'}]});}")
            page.get_by_text('Current Player',exact=True).wait_for()
            check('Old list response cannot overwrite a completed edit', 'Stale Player' not in page.locator('#friend-list').inner_text())
            # Filter while a mutation is pending, then fail both write and refresh.
            row('Current Player').get_by_role('button',name='Fav*',exact=True).click()
            page.wait_for_function('pending.length===4')
            page.locator('#friend-filter').fill('current')
            check('Filtering keeps actions locked during a write',row('Current Player').get_by_role('button',name='Chat',exact=True).is_disabled())
            page.evaluate("() => answer(3,{error:'Write unavailable'},503)")
            page.wait_for_function('pending.length===5')
            page.evaluate("() => answer(4,{error:'Read unavailable'},503)")
            page.wait_for_function("document.querySelector('#friend-msg').textContent==='Read unavailable'")
            check('Failed write and refresh restore replaced controls',row('Current Player').get_by_role('button',name='Fav*',exact=True).is_enabled())
            page.reload(wait_until='networkidle')
            page.locator('#friend-requests .friend-item').filter(has_text='Incoming Player').get_by_role('button',name='Accept').click()
            row('Incoming Player').wait_for()
            check('Accept adds both sides once', fdb.are_friends(user,'dev:incoming') and fdb.are_friends('dev:incoming',user))
            page.locator('#friend-requests .friend-item').filter(has_text='Declined Player').get_by_role('button',name='Decline').click()
            page.wait_for_function("document.querySelectorAll('#friend-requests .friend-item').length===0")
            check('Decline removes request without adding friend',not fdb.are_friends(user,'dev:declined'))
            page.locator('#new-chat-search').fill('Beta')
            page.get_by_role('button',name='Message Beta Player',exact=True).wait_for()
            check('Player search identifies existing friends',page.get_by_role('button',name='Message Beta Player',exact=True).is_visible())
            page.get_by_role('button',name='Message Beta Player',exact=True).click()
            check('Message opens the selected friend chat',page.locator('#dm-chat-mount .chat-title').inner_text()=='Beta Player' and page.locator('#new-chat-search').input_value()=='')
            page.locator('#new-chat-search').fill('New Player')
            page.get_by_role('button',name='Add friend New Player',exact=True).click()
            page.wait_for_function("document.querySelector('#friend-msg').textContent==='Request sent to New Player'")
            check('Player search sends a request through local API',len(fdb.list_requests('dev:new-player'))==1)
            row('Beta Player').get_by_role('button',name='Remove Beta Player from friends',exact=True).click()
            page.wait_for_function("!document.querySelector('[data-friend-key=\"dev:beta:0\"]')")
            page.reload(wait_until='networkidle')
            check('Removed friend stays removed after cached reload',row('Beta Player').count()==0 and not fdb.are_friends('dev:beta',user))

            page.goto(base+'/__lists/standings', wait_until='networkidle')
            page.locator('#player-filter').fill('BETA')
            check('Standings filter preserves original rank',page.locator('#player-rows tr:visible').count()==1 and page.locator('#player-rows tr:visible .rank').inner_text()=='2')
            page.locator('#player-filter').fill('missing')
            check('Standings has no-match feedback',page.locator('#player-filter-empty').is_visible())
            check('Standings updates matching count',page.locator('#player-count').text_content()=='0 of 3 players')
            page.locator('#player-filter').fill('')
            check('Clearing standings filter restores rows',page.locator('#player-rows tr:visible').count()==3)
            check('Standings treats player markup as text',page.locator('#player-rows img').count()==0 and '<img src=x>' in page.locator('#player-rows').inner_text())

            page.goto(base+'/customize', wait_until='networkidle')
            check('Roster has five names and four stats per team',page.locator('[id^=pname-]').count()==10 and page.locator('input[id^=stat-]').count()==40)
            check('Literal entities in saved player names survive render',page.locator('#pname-a0').input_value()==literal_name)
            page.locator('#pname-b4').fill('Captain & Keeper')
            page.locator('#pcolor-b4').fill('#123456')
            page.locator('#stat-b4_size').fill('40')
            page.locator('#stat-b4_power').fill('60')
            page.locator('#save-btn').click()
            page.wait_for_function("document.querySelector('#flash-msg').textContent.startsWith('Settings saved!')")
            page.reload(wait_until='networkidle')
            check('Roster names colors and stats persist after save',page.locator('#pname-a0').input_value()==literal_name and page.locator('#pname-b4').input_value()=='Captain & Keeper' and page.locator('#pcolor-b4').input_value()=='#123456' and page.locator('#stat-b4_power').input_value()=='60')
            page.get_by_role('button',name='Reset to Defaults',exact=True).click()
            check('Reset clears all names and resets both kits and stats',page.evaluate("""() => [...document.querySelectorAll('[id^=pname-]')].every(el=>el.value==='') && [...document.querySelectorAll('input[id^=stat-]')].every(el=>el.value==='50') && [...document.querySelectorAll('[id^=pcolor-a]')].every(el=>el.value==='#3b82f6') && [...document.querySelectorAll('[id^=pcolor-b]')].every(el=>el.value==='#ef4444')"""))
            check('Reset does not save before confirmation',get_customization(user)['player_names']['b'][4]=='Captain & Keeper')
            page.locator('#save-btn').click()
            page.wait_for_function("document.querySelector('#flash-msg').textContent.startsWith('Settings saved!')")
            page.reload(wait_until='networkidle')
            check('Saving reset persists empty roster names',page.locator('#pname-b4').input_value()=='')

            fdb.update_friend(user,'dev:alpha',nickname='W'*24)
            for width in (1280,375):
                page.set_viewport_size({'width':width,'height':900})
                for path in ('/messages','/__lists/standings','/customize'):
                    page.goto(base+path,wait_until='networkidle')
                    check(f'{path} at {width}px fits viewport',page.evaluate('document.documentElement.scrollWidth<=innerWidth+1'))
                    page.screenshot(path=str(folder/(path.strip('/').replace('/','-')+f'-{width}.png')),full_page=True)
            check('No uncaught browser exceptions',not errors)
            browser.close()
    finally:
        server.shutdown()
        (folder/'report.json').write_text(json.dumps({'checks':checks,'errors':errors},indent=2),encoding='utf-8')
        print('Report: '+str(folder),flush=True)
    assert checks and all(c['passed'] for c in checks), 'Browser checks failed'


if __name__=='__main__':
    run()
