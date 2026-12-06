"""Verify the mobile interface on loopback with isolated player fixtures.

No real chats, friend requests or integrations are used. Screenshots and the
JSON report are written to a temporary directory. Run with ``--audit`` to
collect layout evidence without enforcing redesign-specific navigation checks.
"""
from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from tools.browser.verify_game_performance import isolated_environment


def run(*, audit=False, messages_only=False):
    isolated_environment()
    from flask import redirect, render_template, session
    from playwright.sync_api import sync_playwright
    from werkzeug.serving import make_server
    import app as application
    from db import friends as fdb
    from db.profiles import _MEM_USERS

    user = 'dev:mobile-design-qa'
    names = {user: 'Mobile QA', 'dev:mobile-alex': 'Alex Morgan',
             'dev:mobile-avery': 'Avery With A Very Long Player Name',
             'dev:mobile-incoming': 'Jamie Park'}
    _MEM_USERS.update(names)
    for uid in ('dev:mobile-alex', 'dev:mobile-avery'):
        fdb.add_friend_pair(user, names[user], uid, names[uid])
    fdb.update_friend(user, 'dev:mobile-alex', favorite=True)
    fdb.update_friend(user, 'dev:mobile-avery', nickname='W' * 24)
    fdb.create_request('dev:mobile-incoming', names['dev:mobile-incoming'], user)
    entries = [dict(username=name, wins=12-i, losses=i, draws=2, games_played=14,
                    win_rate=round((12-i)/14*100, 1))
               for i, name in enumerate(('Mobile QA', 'Alex Morgan', 'Avery With A Very Long Player Name'))]

    @application.app.route('/__mobile/login')
    def login_fixture():
        session.update(user_id=user, username=names[user])
        return redirect('/hub/play')

    @application.app.route('/__mobile/standings')
    def standings_fixture():
        return render_template('competition/leaderboard.html', entries=entries, username=names[user])

    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    server = make_server('127.0.0.1', 0, application.app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}'
    folder = Path(tempfile.mkdtemp(prefix='agent-soccer-mobile-design-'))
    report = {'checks': [], 'errors': [], 'artifacts': str(folder), 'layout': {}}

    def check(name, passed, evidence=None):
        report['checks'].append({'name': name, 'passed': bool(passed), 'evidence': evidence})
        print(('PASS ' if passed else 'FAIL ') + name, flush=True)

    def ready(page, path):
        response = page.goto(base + path, wait_until='networkidle')
        page.evaluate('document.fonts.ready')
        page.wait_for_timeout(650)
        assert response and response.ok, f'{path} did not load'

    def targets(page, selector):
        return page.locator(selector).evaluate_all('''nodes => nodes.filter(node=>node.getClientRects().length)
          .map(node=>{const b=node.getBoundingClientRect();return {
            label:node.getAttribute('aria-label')||node.textContent.trim().slice(0,45),
            width:b.width,height:b.height};})''')

    def touch_check(page, label, selector):
        evidence = targets(page, selector)
        check(label, bool(evidence) and all(t['width'] >= 43.5 and t['height'] >= 43.5 for t in evidence), evidence)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={'width':375, 'height':812}, has_touch=True)
            context.route('https://**', lambda route: route.abort())
            context.route('**/chat/**', lambda route: route.fulfill(status=200,
                content_type='application/json', body=json.dumps({'conversations': [], 'messages': [], 'next_after': -1})))
            page = context.new_page()
            page.on('pageerror', lambda error: report['errors'].append(str(error)))
            ready(page, '/__mobile/login')

            paths = ('/hub/play', '/hub/workshop', '/hub/compete', '/hub/social', '/hub/learn',
                     '/messages', '/__mobile/standings', '/customize')
            if messages_only:
                paths=('/messages',)
            for width, height in ((320,740), (375,812), (430,932), (844,390), (1280,900)):
                page.set_viewport_size({'width':width, 'height':height})
                for path in paths:
                    ready(page, path)
                    label = f'{path} {width}x{height}'
                    layout = page.evaluate('''() => ({width:innerWidth,scrollWidth:document.documentElement.scrollWidth,
                      overflows:[...document.querySelectorAll('main *')].filter(el=>{
                        const b=el.getBoundingClientRect();return b.width && (b.right>innerWidth+1||b.left< -1)
                          && !el.closest('.cp-table-scroll,.table-scroll,.table-wrap');
                      }).slice(0,10).map(el=>({tag:el.tagName,id:el.id,class:el.className}))})''')
                    report['layout'][label] = layout
                    check(label + ': no horizontal page overflow', layout['scrollWidth'] <= width+1, layout)
                    check(label + ': primary page heading is visible', page.locator('main h1').first.is_visible())
                    if width in (320,375,430):
                        touch_check(page, label + ': header controls are touch sized',
                                    '.as-menu-toggle,.as-account-menu>summary,[data-motion-toggle]')
                        dock=page.locator('.as-mobile-dock')
                        check(label + ': five mobile destinations are reachable',dock.is_visible() and dock.locator('a').count()==5)
                        touch_check(page,label + ': dock targets are touch sized','.as-mobile-dock a')
                        check(label + ': current destination is identified',dock.locator('a[aria-current]').count()==1)
                        check(label + ': dock stays compact',dock.bounding_box()['height']<100)
                        page.evaluate('window.scrollTo(0,document.body.scrollHeight)')
                        clearance=page.evaluate("({main:document.querySelector('main').getBoundingClientRect().bottom,dock:document.querySelector('.as-mobile-dock').getBoundingClientRect().top,padding:getComputedStyle(document.body).paddingBottom})")
                        check(label + ': page content clears the dock',clearance['main']<=clearance['dock']+1,clearance)
                    elif width>700:
                        check(label + ': desktop/tablet has no phone dock',not page.locator('.as-mobile-dock').is_visible())
                    if path == '/messages':
                        check(label + ': both long and ordinary friend names render', page.locator('#friend-list .friend-item').count() == 2)
                        check(label + ': empty conversation text fits its card',page.evaluate("document.querySelector('#dm-empty p').getBoundingClientRect().bottom<=document.querySelector('#direct-messages').getBoundingClientRect().bottom"))
                        if width <= 430:
                            touch_check(page, label + ': friend actions are touch sized', '#friend-list button,#add-friend-btn')
                    if path=='/hub/play':
                        check(label + ': match entry stays compact and readable',page.locator('.hub-play-intro .btn').bounding_box()['height']<=64)
                    if path == '/customize' and width <= 430:
                        page.locator('#save-btn').scroll_into_view_if_needed()
                        check(label + ': save action remains reachable', page.locator('#save-btn').is_visible())
                    page.evaluate('window.scrollTo(0,0)')
                    page.wait_for_timeout(650)
                    if width in (375,1280) or (width==320 and path in ('/messages','/customize')):
                        page.screenshot(path=str(folder / (path.strip('/').replace('/','-')+f'-{width}.png')), full_page=True)

            # Keyboard behavior matters even when the device also has a touch screen.
            page.set_viewport_size({'width':375,'height':812})
            ready(page, '/hub/play')
            menu = page.locator('.as-menu-toggle')
            menu.focus()
            page.keyboard.press('Enter')
            check('Keyboard opens the mobile navigation', menu.get_attribute('aria-expanded') == 'true' and page.locator('#as-nav-links').is_visible())
            page.keyboard.press('Escape')
            check('Escape closes mobile navigation and restores focus', menu.get_attribute('aria-expanded') == 'false' and menu.evaluate('el=>el===document.activeElement'))
            menu.click()
            page.locator('.as-nav-group').first.locator('summary').click()
            nested = page.locator('.as-nav-group').first.locator('details')
            check('Mobile navigation exposes child destinations', nested.get_attribute('open') is not None and nested.get_by_role('link', name='Play a match', exact=True).is_visible())
            page.keyboard.press('Escape')
            check('Escape closes nested menu before the main navigation', nested.get_attribute('open') is None and menu.get_attribute('aria-expanded') == 'true')
            page.keyboard.press('Escape')

            ready(page,'/messages')
            page.locator('#friend-filter').focus()
            check('Typing hides the mobile dock',not page.locator('.as-mobile-dock').is_visible())
            page.locator('#friend-filter').evaluate('el=>el.blur()')
            check('Leaving input restores the mobile dock',page.locator('.as-mobile-dock').is_visible())
            ready(page,'/play2d')
            check('Gameplay leaves the dock hidden',not page.locator('.as-mobile-dock').is_visible())
            check('Gameplay canvas has no decorative transform',page.locator('#pitch-container').evaluate("el=>getComputedStyle(el).transform==='none'"))
            ready(page,'/hub/play')

            # User/OS preferences must win over decorative motion, across navigation.
            page.locator('[data-motion-toggle]').click()
            check('Motion switch saves the off preference', page.evaluate("localStorage.getItem('agent-soccer-motion')==='off'") and not page.locator('html').evaluate("el=>el.classList.contains('as-motion-enabled')"))
            ready(page, '/hub/social')
            check('Saved motion preference survives navigation', page.locator('[data-motion-toggle]').get_attribute('aria-pressed') == 'false')
            check('Motion off leaves no running decorative animations', page.evaluate("document.getAnimations().every(a=>a.playState!=='running')"))
            page.locator('[data-motion-toggle]').click()
            page.emulate_media(reduced_motion='reduce')
            ready(page, '/hub/play')
            check('OS reduced motion disables the page switch', page.locator('[data-motion-toggle]').is_disabled() and page.locator('[data-motion-toggle]').get_attribute('aria-pressed') == 'false')
            check('Reduced motion leaves content visible and decorations still', page.locator('main h1').is_visible() and page.evaluate("document.getAnimations().every(a=>a.playState!=='running')"))
            page.emulate_media(reduced_motion='no-preference')

            # Guest form: no credentials are submitted.
            guest = browser.new_context(viewport={'width':375,'height':812}, has_touch=True)
            guest.route('https://**', lambda route: route.abort())
            sign_in = guest.new_page()
            sign_in.on('pageerror', lambda error: report['errors'].append(str(error)))
            for width,height in ((320,740),(375,812),(430,932),(844,390),(1280,900)):
                sign_in.set_viewport_size({'width':width,'height':height})
                ready(sign_in, '/login')
                check(f'Login {width}px fits viewport', sign_in.evaluate('document.documentElement.scrollWidth<=innerWidth+1'))
                check(f'Login {width}px exposes usable sign-in fields', sign_in.locator('#email').is_visible() and sign_in.locator('#password').is_visible())
                if width<=430:
                    touch_check(sign_in, f'Login {width}px primary controls are touch sized', '#login-form input,#login-form button')
                if width==375:
                    sign_in.screenshot(path=str(folder/'login-375.png'), full_page=True)
            check('No uncaught browser exceptions', not report['errors'], report['errors'])
            browser.close()
    finally:
        server.shutdown()
        (folder/'report.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
        print('Report: '+str(folder),flush=True)
    if not audit:
        assert report['checks'] and all(item['passed'] for item in report['checks']), 'Mobile browser checks failed'
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--audit', action='store_true')
    parser.add_argument('--messages-only', action='store_true')
    args=parser.parse_args()
    run(audit=args.audit,messages_only=args.messages_only)
