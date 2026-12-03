/* Club management: verified writes, literal user text and explicit recovery. */
(() => {
  const {clanId, myClanId, userId} = window.clanPage;
  const request = AgentSoccerRequests.json;
  const byId = id => document.getElementById(id);
  const path = '/api/clans' + (clanId ? '/' + encodeURIComponent(clanId) : '');
  const body = value => ({method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(value)});
  let busy=false, leader=false, member=false, chat=null;
  function node(tag, text, className) {
    const el=document.createElement(tag);
    if(text != null) el.textContent=String(text);
    if(className) el.className=className;
    return el;
  }
  function button(text, action, disabled=false) {
    const el=node('button',text,'btn btn-secondary btn-sm');
    el.type='button'; el.disabled=disabled; el.addEventListener('click',action); return el;
  }
  async function action(work, success, statusId='c-msg') {
    if(busy)return;
    busy=true;
    const controls=[...document.querySelectorAll('main button:not(.chat-panel button)')].map(el=>[el,el.disabled]);
    controls.forEach(([el])=>el.disabled=true);
    const status=byId(statusId); status.textContent='Saving…';
    try {const result=await work(); status.textContent=typeof success==='function'?success(result):success;return result;}
    catch(error){status.textContent=error.message;}
    finally{busy=false;controls.forEach(([el,disabled])=>el.disabled=disabled);}
  }
  function readError(container,error,retry){
    container.replaceChildren(node('p',error.message,'meta'),button('Try again',retry));
  }
  async function loadClans(){
    const list=byId('clan-list');
    try {
      const data=await request('/api/clans');list.replaceChildren();
      for(const c of data.clans||[]){
        const card=node('article',null,'glass-card clan-card');
        const lead=(c.members||[]).find(m=>m.user_id===c.leader_id)?.username||String(c.leader_id||'').slice(0,8);
        card.append(node('h3',c.name),node('span',c.join_type,'badge'),node('p',c.description||'','meta'),
          node('p',`${c.member_count}/${c.member_limit} members · Leader ${lead}`,'meta'));
        const link=node('a','View','btn btn-secondary btn-sm');link.href='/clans/'+encodeURIComponent(c.id);card.append(link);
        if(c.id===myClanId) card.append(node('span','Your clan','badge'));
        else card.append(button('Join',()=>joinList(c.id),Boolean(myClanId)));
        list.append(card);
      }
      if(!list.children.length)list.append(node('p','No clans yet — create the first one!','meta'));
    }catch(error){readError(list,error,loadClans);}
  }
  async function joinList(id){
    const data=await action(()=>request('/api/clans/'+encodeURIComponent(id)+'/join',body({})),
      d=>d.joined?'Joined!':'Request sent — waiting for leader approval');
    if(data?.joined)location.href='/clans/'+encodeURIComponent(id);
  }
  window.createClan=async()=>{
    const data=await action(()=>request('/api/clans',body({name:byId('c-name').value.trim(),join_type:byId('c-type').value,description:byId('c-desc').value.trim()})),'Clan created');
    if(data?.clan?.id)location.href='/clans/'+encodeURIComponent(data.clan.id);
  };
  async function load(){
    try{
      const data=await request(path), c=data.clan, members=c.members||[];
      leader=c.leader_id===userId;member=members.some(m=>m.user_id===userId);
      byId('join-clan-btn').hidden=member;byId('leave-clan-btn').hidden=!member;byId('delete-clan-btn').hidden=!leader;
      byId('leader-controls').style.display=leader?'block':'none';byId('ct-create').style.display=leader?'block':'none';
      const box=byId('members');box.replaceChildren();
      for(const m of members){
        const row=node('div',null,'member-row'), isLead=m.user_id===c.leader_id;
        row.append(node('b',m.username+(isLead?' · LEADER':'')),node('span',String(m.joined_at||'').slice(0,10),'meta'));
        if(leader&&!isLead)row.append(button('Make leader',()=>transfer(m.user_id)));
        box.append(row);
      }
      const pending=data.pending||[], requests=byId('requests');requests.replaceChildren();
      byId('req-card').style.display=leader&&pending.length?'':'none';
      if(leader)for(const item of pending){
        const row=node('div',null,'member-row');row.append(node('b',item.username||String(item.user_id).slice(0,8)),
          button('Approve',()=>mutation('/requests/'+encodeURIComponent(item.id)+'/approve','Request approved')),
          button('Decline',()=>mutation('/requests/'+encodeURIComponent(item.id)+'/decline','Request declined')));requests.append(row);
      }
      const mount=byId('clan-chat-mount');
      if(member&&!chat){mount.replaceChildren();chat=new ChatPanel({mount,scope:'clan',scopeId:clanId,name:'Clan Chat',pollMs:2500,collapsed:false});}
      else if(!member){chat?.destroy();chat=null;mount.textContent='Join this clan to use its chat.';}
      await loadTournaments();
    }catch(error){readError(byId('members'),error,load);}
  }
  async function mutation(suffix,message,options={method:'POST'},status='c-msg'){
    const data=await action(()=>request(path+suffix,options),message,status);
    if(data)await load();return data;
  }
  window.join=()=>mutation('/join',d=>d.joined?'Joined!':'Request sent',body({}));
  window.leave=async()=>{if(confirm('Leave clan?')&&await action(()=>request(path+'/leave',{method:'POST'}),'Left clan'))location.href='/clans';};
  window.delClan=async()=>{if(confirm('Delete clan? This removes all members.')&&await action(()=>request(path,{method:'DELETE'}),'Clan deleted'))location.href='/clans';};
  async function transfer(id){if(confirm('Transfer leadership to this member?'))await mutation('/transfer','Leadership transferred',body({new_leader_id:id}));}
  window.renameClan=async()=>{
    const name=byId('rename-input').value.trim();if(!name){byId('leader-msg').textContent='Name required';return;}
    if(await action(()=>request(path,{...body({name}),method:'PATCH'}),'Renamed','leader-msg'))location.reload();
  };
  window.addMember=()=>{
    const username=byId('add-member-input').value.trim();if(!username){byId('leader-msg').textContent='Username required';return;}
    return mutation('/add-member','Member added',body({username}),'leader-msg');
  };
  window.createInviteLink=async()=>{
    const data=await action(()=>request(path+'/invite-link',{method:'POST'}),'Invite link created (valid for 7 days)','leader-msg');
    if(data){byId('invite-link').textContent=data.link;byId('copy-link-btn').style.display='inline-block';}
  };
  window.copyInviteLink=async()=>{
    try{await navigator.clipboard.writeText(byId('invite-link').textContent);byId('leader-msg').textContent='Link copied!';}
    catch{byId('leader-msg').textContent='Copy unavailable. Select and copy the link above.';}
  };
  function schedule(){
    const date=byId('ct-date').value,time=byId('ct-time').value;
    if(!date&&!time)return null;
    if(!date||!time)throw new Error('Choose both a date and a time.');
    const offset=Number(byId('ct-tz').value), minutes=Math.round(Math.abs(offset)*60);
    return `${date}T${time}:00${offset>=0?'+':'-'}${String(Math.floor(minutes/60)).padStart(2,'0')}:${String(minutes%60).padStart(2,'0')}`;
  }
  function fmtTime(value){if(!value)return 'Not scheduled';const date=new Date(value);return Number.isFinite(date.getTime())?date.toLocaleString([], {dateStyle:'medium',timeStyle:'short'}):'Not scheduled';}
  async function loadTournaments(){
    const box=byId('ct-list');
    try{
      const data=await request(path+'/tournaments');box.replaceChildren();
      for(const t of data.tournaments||[]){
        const card=node('article',null,'clan-card'), prefix='/tournaments/'+encodeURIComponent(t.id);
        card.append(node('h3',t.name),node('p',`${t.status} · ${(t.participants||[]).length} joined`,'meta'),node('p',fmtTime(t.scheduled_at),'meta'));
        const joined=(t.participants||[]).some(p=>p.participant_id==='clan_user:'+userId);
        if(t.status==='pending'&&member)card.append(button(joined?'Joined':'Join',()=>mutation(prefix+'/join','Joined tournament'),joined));
        if(t.status==='pending'&&leader)card.append(button('Generate bracket',()=>generate(prefix)));
        const link=node('a','View','btn btn-ghost btn-sm');link.href='/tournaments/'+encodeURIComponent(t.id);card.append(link);
        const names=new Map((t.participants||[]).map(p=>[p.id,p.name]));
        for(const m of t.matches||[]){
          const row=node('div',null,'member-row');
          row.append(node('span',`${names.get(m.participant_a)||'Player'} vs ${names.get(m.participant_b)||'Bye'} · ${fmtTime(m.scheduled_at)} · ${m.status}${m.status==='completed'?' · Winner '+(names.get(m.winner)||m.winner||'—'):''}`));
          const mine=(t.participants||[]).find(p=>p.participant_id==='clan_user:'+userId)?.id;
          if(m.status==='pending'&&mine&&(mine===m.participant_a||mine===m.participant_b))row.append(button('Join match',()=>mutation(prefix+'/matches/'+encodeURIComponent(m.id)+'/join','Joined match')));
          card.append(row);
        }
        box.append(card);
      }
      if(!box.children.length)box.append(node('p','No clan tournaments yet.','meta'));
    }catch(error){readError(box,error,loadTournaments);}
  }
  window.createClanTourn=async()=>{
    try{
      const name=byId('ct-name').value.trim();if(!name)throw new Error('Name required');
      await mutation('/tournaments','Tournament created',body({name,scheduled_at:schedule()}),'ct-msg');
    }catch(error){byId('ct-msg').textContent=error.message;}
  };
  async function generate(prefix){
    try{
      const time=schedule()||new Date(Date.now()+3600000).toISOString();
      if(confirm('Generate bracket for '+fmtTime(time)+'? The 10-minute disqualification rule applies.'))await mutation(prefix+'/generate','Bracket generated',body({match_scheduled_at:time}));
    }catch(error){byId('c-msg').textContent=error.message;}
  }
  if(clanId){
    const tz=byId('ct-tz'), current=-new Date().getTimezoneOffset()/60;
    for(let offset=-12;offset<=14;offset+=0.25){const option=node('option','UTC'+(offset>=0?'+':'')+offset);option.value=offset;tz.append(option);}
    tz.value=String(current);load();
  }else loadClans();
})();
