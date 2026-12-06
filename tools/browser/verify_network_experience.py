"""Isolated network lifecycle and warm-cache checks; no real chat sends."""
from __future__ import annotations
import json
import logging
from pathlib import Path
import sys
import tempfile
import threading

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from tools.browser.verify_game_performance import isolated_environment


def run():
    isolated_environment()
    from flask import redirect,session
    from playwright.sync_api import sync_playwright
    from werkzeug.serving import make_server
    import app as application
    @application.app.route('/__network/login')
    def login():
        session.update(user_id='dev:network-qa',username='Network QA')
        return redirect('/hub/play')
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    server=make_server('127.0.0.1',0,application.app,threaded=True)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    base=f'http://127.0.0.1:{server.server_port}'
    checks=[];errors=[];metrics={}
    out=Path(tempfile.mkdtemp(prefix='agent-soccer-network-'))
    def check(name,passed):
        checks.append({'name':name,'passed':bool(passed)})
        print(('PASS ' if passed else 'FAIL ')+name,flush=True)
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch(headless=True)
            # No request routing in this context: routing disables browser cache.
            context=browser.new_context(viewport={'width':375,'height':812})
            page=context.new_page()
            page.on('pageerror',lambda e:errors.append(str(e)))
            cdp=context.new_cdp_session(page)
            cdp.send('Network.enable')
            cdp.send('Network.emulateNetworkConditions',{'offline':False,'latency':100,
                'downloadThroughput':200000,'uploadThroughput':100000})
            page.goto(base+'/__network/login',wait_until='networkidle')
            page.evaluate('document.fonts.ready')
            resources="""() => performance.getEntriesByType('resource').filter(r=>r.name.includes('/static/')).map(r=>({url:r.name,bytes:r.transferSize,duration:r.duration}))"""
            cold=page.evaluate(resources)
            check('Compressed fonts load without fallback errors',page.evaluate("""async() => {
              for(const [name,weights] of [['Be Vietnam Pro',[400,500,600,700]],['Space Grotesk',[500,700]]])
                for(const weight of weights){const fonts=await document.fonts.load(`${weight} 16px \"${name}\"`,'Soccer Việt Nam');if(!fonts.length||fonts.some(f=>f.status!=='loaded'))return false;}
              return !performance.getEntriesByType('resource').some(r=>r.name.includes('/fonts/')&&r.name.endsWith('.ttf'));
            }"""))
            check('Throttled phone navigation is usable',page.locator('.as-mobile-dock').is_visible())
            page.goto(base+'/hub/play',wait_until='networkidle')
            page.evaluate('document.fonts.ready')
            warm=page.evaluate(resources)
            metrics['cold_static_transfer_bytes']=sum(r['bytes'] for r in cold)
            metrics['warm_static_transfer_bytes']=sum(r['bytes'] for r in warm)
            versioned=[r for r in warm if '?v=' in r['url']]
            check('Versioned shared assets use browser cache on return',len(versioned)>=7 and all(r['bytes']==0 for r in versioned))
            check('Warm navigation transfers less static data',metrics['warm_static_transfer_bytes']<metrics['cold_static_transfer_bytes'])
            check('Each font stylesheet is requested only once',all(sum(name in r['url'] for r in cold)==1 for name in ('be-vietnam.css','space-grotesk.css')))
            context.close()

            context=browser.new_context()
            context.route('https://**',lambda r:r.abort())
            context.route('**/api/friends',lambda r:r.fulfill(json={'friends':[{'uid':'friend','username':'Friend','presence':'online'}]}))
            context.route('**/chat/**',lambda r:r.fulfill(json={'conversations':[{'conv_id':'test','other_uid':'friend','other_name':'Friend','unread':2}],'messages':[],'next_after':-1}))
            context.add_init_script("""window.polls=[];window.reads=[];window.testHidden=false;
                Object.defineProperty(document,'hidden',{configurable:true,get:()=>testHidden});
                window.setHidden=value=>{testHidden=value;document.dispatchEvent(new Event('visibilitychange'))};
                const fetchOriginal=window.fetch;
                window.fetch=(url,options={})=>{reads.push({url:String(url),signal:options.signal});return fetchOriginal(url,options)};
                Object.defineProperty(window,'AgentSoccerRequests',{configurable:true,set(api){
                  const create=api.poll;api.poll=(task,options)=>{const p=create(task,{...options,intervalMs:60000});polls.push(p);return p};
                  Object.defineProperty(window,'AgentSoccerRequests',{value:api,configurable:true});}});""")
            page=context.new_page();page.on('pageerror',lambda e:errors.append(str(e)))
            page.goto(base+'/__network/login',wait_until='networkidle')
            page.goto(base+'/messages',wait_until='networkidle')
            check('Friends and badge share one conversation read',page.evaluate("reads.filter(r=>r.url==='/chat/conversations').length===1"))
            page.get_by_role('button',name='Chat',exact=True).click()
            page.wait_for_function("reads.some(r=>r.url.startsWith('/chat/messages?'))")
            check('GIF gallery has no downloads before opening',page.locator('.chat-gif-grid img[src]').count()==0)
            page.evaluate("switchTab('global')")
            page.wait_for_function("reads.some(r=>r.url.includes('scope=global'))")
            page.wait_for_timeout(100)
            page.evaluate('reads=[]')
            page.evaluate('() => Promise.all(polls.map(p=>p.run()))')
            check('Only the visible conversation polls',page.evaluate("reads.filter(r=>r.url.startsWith('/chat/messages?')).length===1 && reads.some(r=>r.url.includes('scope=global'))"))
            page.evaluate('() => {setHidden(true);reads=[];}')
            page.evaluate('() => Promise.all(polls.map(p=>p.run()))')
            check('Hidden page issues no background reads',page.evaluate('reads.length===0'))
            page.evaluate('setHidden(false)')
            page.wait_for_function('reads.length>=4')
            check('Returning to the page refreshes data',page.evaluate("reads.some(r=>r.url==='/api/friends') && reads.some(r=>r.url.includes('scope=global'))"))
            page.wait_for_timeout(100)
            context.set_offline(True)
            page.wait_for_function('navigator.onLine===false')
            page.evaluate('reads=[]')
            page.evaluate('() => Promise.all(polls.map(p=>p.run()))')
            check('Offline page stops periodic requests',page.evaluate('reads.length===0'))
            context.set_offline(False)
            page.wait_for_function('reads.length>=4')
            check('Reconnect refreshes without reloading the page',page.evaluate("reads.some(r=>r.url==='/chat/conversations')"))
            check('No browser exceptions',not errors)
            browser.close()
    finally:
        server.shutdown()
    report={'checks':checks,'errors':errors,'metrics':metrics}
    (out/'report.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(json.dumps(metrics),flush=True);print('Report: '+str(out),flush=True)
    return 0 if all(c['passed'] for c in checks) and not errors else 1

if __name__=='__main__':
    raise SystemExit(run())
