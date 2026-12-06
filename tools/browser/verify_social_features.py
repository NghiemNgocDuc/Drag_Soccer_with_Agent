"""Local side-feature races, failure recovery and desktop/mobile route review.

All chat, invitation and research requests use browser fixtures. No messages
or invitations are delivered and no external research service is called.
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
    from db.profiles import _MEM_USERS

    user = 'dev:social-qa'
    _MEM_USERS[user] = 'Social QA'
    clan = {'id':'qa-clan', 'name':'Test club', 'description':'Local test', 'leader_id':user,
            'member_count':2, 'member_limit':32, 'join_type':'open',
            'members':[{'user_id':user,'username':'Social QA'},
                       {'user_id':'friend','username':'<img src=x onerror=alert(1)>'}]}

    @application.app.route('/__social/login')
    def login():
        session.update(user_id=user, username='Social QA')
        return redirect('/messages')

    @application.app.route('/__social/clan')
    def clan_fixture():
        return render_template('social/clan.html', username='Social QA', clan=clan, pending=[])

    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    server = make_server('127.0.0.1', 0, application.app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}'
    out = Path(tempfile.mkdtemp(prefix='agent-soccer-social-'))
    checks, errors = [], []

    def check(name, passed):
        checks.append({'name':name,'passed':bool(passed)})
        print(('PASS ' if passed else 'FAIL ') + name, flush=True)

    def respond(route, data, status=200):
        route.fulfill(status=status, content_type='application/json', body=json.dumps(data))

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={'width':1280,'height':900})
            context.route('https://**', lambda route: route.abort())
            page = context.new_page()
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.on('dialog', lambda dialog: dialog.dismiss())
            context.route('**/api/friends', lambda route: respond(route, {'friends':[{'uid':'friend','username':'Friend','presence':'online'}]}))
            context.route('**/chat/**', lambda route: respond(route, {'conversations':[{'conv_id':'qa-conv','other_uid':'friend','other_name':'Friend'}], 'messages':[], 'next_after':-1}))
            context.route('**/api/clans', lambda route: respond(route, {'clans':[clan]}))
            context.route('**/api/clans/qa-clan', lambda route: respond(route, {'clan':clan,'pending':[]}))
            context.route('**/api/clans/qa-clan/tournaments', lambda route: respond(route, {'tournaments':[{'id':'cup','name':'Club cup','status':'pending','participants':[{'id':'p1','participant_id':'clan_user:'+user,'name':'Social QA'}]}]}))
            context.route('**/api/research/**', lambda route: respond(route, {'papers':[], 'results':[]}))
            page.goto(base+'/__social/login', wait_until='networkidle')
            page.evaluate(HOLD, '/api/friends/invite-match')
            page.get_by_role('button',name='Invite',exact=True).click()
            check('Cancel invitation sends no request', page.evaluate('pending.length') == 0)
            page.evaluate(HOLD, '/api/friends/request')
            page.locator('#friend-search').fill('New friend')
            page.evaluate('() => {addFriend();addFriend();}')
            page.wait_for_function('pending.length===1')
            check('Friend request blocks duplicate submissions',page.locator('#add-friend-btn').is_disabled())
            page.evaluate("() => answer(0,{error:'Friend service unavailable'},503)")
            page.wait_for_function("document.querySelector('#friend-msg').textContent==='Friend service unavailable'")
            check('Failed friend request preserves input',page.locator('#friend-search').input_value()=='New friend')
            page.evaluate(HOLD, '/online/invite/search')
            page.locator('#new-chat-search').fill('Old')
            page.wait_for_function('pending.length===1')
            page.locator('#new-chat-search').fill('New')
            page.wait_for_function('pending.length===2')
            page.evaluate("() => {answer(1,[{id:'new',username:'New player'}]);answer(0,[{id:'old',username:'Old player'}]);}")
            page.wait_for_function("document.querySelector('#new-chat-results .friend-name')?.textContent==='New player'")
            check('Player search ignores stale responses',page.locator('#new-chat-results .friend-name').inner_text()=='New player')

            page.evaluate(HOLD, '/chat/')
            page.evaluate("() => {window.testChat=new ChatPanel({mount:document.querySelector('#dm-chat-mount'),scope:'dm',withUid:'old',collapsed:false,pollMs:60000});testChat.setConversation('new-conv','New friend','new');testChat.poll();}")
            check('Chat polls once per conversation',page.evaluate('pending.length')==2)
            page.evaluate("() => {answer(1,{scope_id:'new-conv',messages:[{mid:2,body:'New conversation',sender_id:'new'}],next_after:2});answer(0,{scope_id:'old-conv',messages:[{mid:1,body:'Old conversation',sender_id:'old'}],next_after:1});}")
            page.wait_for_function("testChat.after===2")
            check('Chat ignores previous conversation response',page.evaluate("testChat.opts.scopeId==='new-conv' && testChat.msgs.size===1"))
            page.evaluate("() => {testChat._input.value='First message';testChat.send('First message');testChat.send('First message');}")
            check('Chat send retains selected recipient and blocks duplicates',page.evaluate("pending.length===3 && JSON.parse(pending[2].options.body).to_uid==='new'"))
            page.evaluate("() => {testChat._input.value='New draft';answer(2,{ok:true,message:{mid:3,scope_id:'new-conv',sender_id:'me',body:'First message'}});}")
            page.wait_for_function('testChat._sending===null')
            check('Successful send preserves newer draft and recipient',page.evaluate("testChat._input.value==='New draft' && testChat.opts.withUid==='new'"))
            page.evaluate("() => {testChat.send('New draft');testChat.setRecipient('third','Third friend');answer(3,{ok:true,message:{mid:4,scope_id:'new-conv',body:'New draft'}});}")
            page.wait_for_timeout(80)
            check('Late send cannot change newly selected chat',page.evaluate("testChat.opts.withUid==='third' && testChat.msgs.size===0"))
            page.evaluate('testChat.destroy()')

            page.goto(base+'/clans',wait_until='networkidle')
            check('Clan list renders user text safely',page.locator('#clan-list h3').inner_text()=='Test club')
            page.goto(base+'/__social/clan',wait_until='networkidle')
            check('Clan member markup stays literal',page.locator('#members img').count()==0 and '<img' in page.locator('#members').inner_text())
            check('Joined clan tournament button stays disabled',page.locator('#ct-list').get_by_role('button',name='Joined',exact=True).is_disabled())
            page.evaluate(HOLD, '/api/clans/qa-clan/tournaments')
            page.locator('#ct-name').fill('Test cup')
            page.locator('#ct-date').fill('2027-01-15')
            page.locator('#ct-time').fill('08:30')
            page.locator('#ct-tz').select_option('5.5')
            page.evaluate('() => {createClanTourn();createClanTourn();}')
            page.wait_for_function('pending.length===1')
            check('Clan schedule preserves fractional time zones',page.evaluate("JSON.parse(pending[0].options.body).scheduled_at==='2027-01-15T08:30:00+05:30'"))
            page.evaluate("() => answer(0,{error:'Tournament unavailable'},503)")
            page.wait_for_function("document.querySelector('#ct-msg').textContent==='Tournament unavailable'")
            check('Clan failure restores create control',page.locator('#ct-create').get_by_role('button',name='Create',exact=True).is_enabled())

            page.goto(base+'/research',wait_until='networkidle')
            page.evaluate(HOLD, '/api/research/')
            page.evaluate("() => {openDetail('old');openDetail('new');}")
            page.evaluate("() => {answer(1,{paper:{paperId:'new',title:'New paper',url:'javascript:alert(1)',fieldsOfStudy:['<img src=x>']}});answer(0,{paper:{paperId:'old',title:'Old paper'}});}")
            page.wait_for_function("document.querySelector('#modal-content h2')?.textContent==='New paper'")
            check('Paper details ignore stale response and unsafe links',page.locator('#modal-content img').count()==0 and page.locator('#modal-content a').get_attribute('href')=='#')
            page.evaluate("() => {toggleSave('new');toggleSave('new');}")
            page.wait_for_function('pending.length===3')
            check('Paper can be saved directly from details once',page.evaluate("JSON.parse(pending[2].options.body).paper.paperId==='new'"))
            page.evaluate("() => answer(2,{ok:true})")
            page.wait_for_function('pending.length===4')
            page.evaluate("() => answer(3,{papers:[{paper_id:'new',title:'New paper',notes:''}]})")
            page.locator('#detail-notes').fill('My notes')
            page.locator('#save-notes').click()
            page.wait_for_function('pending.length===5')
            page.evaluate("() => answer(4,{error:'Notes unavailable'},503)")
            page.wait_for_function("document.querySelector('#notes-status').textContent==='Notes unavailable'")
            check('Failed notes preserve draft and allow retry',page.locator('#detail-notes').input_value()=='My notes' and page.locator('#save-notes').is_enabled())

            page.goto(base+'/leaderboard',wait_until='networkidle')
            page.evaluate(HOLD, '/api/leaderboard/models')
            page.evaluate("() => {switchTab('models');sortModels('speed');loadModels();}")
            check('Model standings block duplicate loads',page.evaluate('pending.length')==2)
            page.evaluate("() => {answer(1,{entries:[{model_id:'new',model_name:'New model',username:'Player',score:50}],total:1});answer(0,{entries:[{model_id:'old',model_name:'Old model',username:'Player',score:10}],total:1});}")
            page.wait_for_function("document.querySelector('#models-tbody').textContent.includes('New model')")
            check('Model standings ignore previous sort response','Old model' not in page.locator('#models-tbody').inner_text())
            page.locator('#models-tbody .btn-detail').click()
            page.wait_for_function('pending.length===3')
            page.keyboard.press('Escape')
            page.evaluate("() => answer(2,{model_name:'Late model',score:50,details:[]})")
            page.wait_for_timeout(50)
            check('Late benchmark response cannot reopen closed dialog',not page.locator('#detail-modal').evaluate("e=>e.classList.contains('open')"))

            page.goto(base+'/learn',wait_until='networkidle')
            page.evaluate(HOLD, '/api/tutorial/check')
            page.locator('#check-btn').click()
            page.wait_for_function('pending.length===1')
            page.locator('.lesson:not(.locked) .lesson-head').first.click()
            page.evaluate("() => answer(0,{status:'done',passed:true,lesson_id:99})")
            page.wait_for_timeout(50)
            check('Late milestone response cannot overwrite selected lesson','99' not in page.locator('#check-state').inner_text() and page.locator('#check-btn').is_enabled())

            page.goto(base+'/analytics',wait_until='networkidle')
            page.evaluate(HOLD, '/api/analytics/matrix/recompute')
            page.locator('#btn-recompute').click()
            page.wait_for_function('pending.length===1')
            check('Analytics computation disables repeat submission',page.locator('#btn-recompute').is_disabled())
            page.evaluate("() => answer(0,{error:'Compute unavailable'},503)")
            page.wait_for_function("document.querySelector('.matrix-panel .status-chip').textContent==='Compute unavailable'")
            check('Analytics failure restores retry control',page.locator('#btn-recompute').is_enabled())

            page.goto(base+'/customize',wait_until='networkidle')
            check('Customization offers rewards without broken coin purchases',page.get_by_role('link',name='View achievements and rewards').count()==1 and page.locator('[onclick*=buyShop]').count()==0)

            # Read-only route coverage complements action regressions above.
            routes=['/messages','/clans','/__social/clan','/match-history','/achievements','/learn','/research','/analytics','/leaderboard','/leaderboard/ranked','/spectate','/hub/social','/hub/learn']
            for width in (1280,375):
                page.set_viewport_size({'width':width,'height':900})
                for path in routes:
                    before=len(errors)
                    response=page.goto(base+path,wait_until='networkidle')
                    page.wait_for_timeout(100)
                    check(f'{path} {width}: loads without errors or horizontal overflow',response.status==200 and len(errors)==before and page.evaluate('document.documentElement.scrollWidth<=innerWidth+1'))
                page.goto(base+'/__social/clan',wait_until='networkidle')
                page.screenshot(path=str(out/f'clan-{width}.png'),full_page=True)
            check('No uncaught browser exceptions',not errors)
            browser.close()
    finally:
        server.shutdown()
        (out/'report.json').write_text(json.dumps({'checks':checks,'errors':errors},indent=2),encoding='utf-8')
        print(f'Report: {out}',flush=True)
    if not all(c['passed'] for c in checks):raise SystemExit(1)


if __name__=='__main__':run()
