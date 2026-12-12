/* No floating point conversion of absolute sensor nanoseconds. */
(()=>{'use strict';
const el=id=>document.getElementById(id);
const names={idle:'정지',walk:'평지 걷기',stairs_up:'계단 오르기',stairs_down:'계단 내려가기',elevator_up:'엘리베이터 상승',elevator_down:'엘리베이터 하강'};
const eventNames={boarded:'탑승',door_closed:'문 닫힘',exited:'하차',stair_entry:'계단 진입',landing:'계단참',stair_exit:'계단 종료',hesitation:'머뭇거림'};
const markerName=m=>m.floor!=null?m.floor+'층':eventNames[m.event];
const shortcuts={S:'stair_entry',L:'landing',E:'stair_exit',H:'hesitation',B:'boarded',D:'door_closed',X:'exited'};
for(const [key,event] of Object.entries(shortcuts)){
 const b=document.createElement('button');
 b.textContent=key+' '+eventNames[event];b.dataset.event=event;b.disabled=true;
 el('eventButtons').append(b);
}
for(let i=1;i<=6;i++){
 const b=document.createElement('button');
 b.textContent=i+'층'; b.dataset.floor=i;b.disabled=true;b.onclick=()=>live(null,null,i);
 el('floors').append(b);
}
const eventButtons=[...document.querySelectorAll('[data-event]')];
const colors={idle:'#aab5c2',walk:'#47a886',stairs_up:'#6e65bc',stairs_down:'#d3833c',elevator_up:'#3685c6',elevator_down:'#bb659c'};
let key=null,doc=null,busy=false,loading=false,active=null,points=[],cursor=0,view=[0,60],drag=null,clock=null,lastAge=Infinity,sessionName='',lastRefresh=0;
const epoch=()=>performance.timeOrigin+performance.now();
const message=(text,error=false)=>{el('annotationMessage').textContent=text;el('annotationMessage').style.color=error?'#b3261e':'#225c80';};
async function api(path,body){const r=await fetch(path,body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:undefined);const d=await r.json();if(!r.ok)throw Error(d.error||'HTTP '+r.status);return d;}
const sec=e=>Number(BigInt(e.time)-BigInt(doc.first_ns))/1e9;
const ns=t=>(BigInt(doc.first_ns)+BigInt(Math.round(t*1e9))).toString();
const selected=()=>doc?.events.find(e=>e.id===active);
function controls(){for(const b of [...el('liveLabels').children,...el("floors").children,...eventButtons])b.disabled=!doc||busy||!clock||epoch()-clock.measured>120000;}
function showClock(){el('clockStatus').textContent=clock?`브라우저↔서버 자동 보정 ${clock.offset.toFixed(1)} ms · 왕복 ${clock.rtt.toFixed(1)} ms · 휴대폰 ${doc?.phone_sync?'측정 완료 (왕복 '+doc.phone_sync.rtt_ms.toFixed(1)+' ms)':'미동기화 / 수동'} · 적용 ${Number(doc?.phone_offset_ms||0).toFixed(1)} ms${epoch()-clock.measured>120000?' · 동기화 만료':''}`:'브라우저 시간 동기화 실패 · 연결 확인 후 자동 재시도합니다.';controls();}
async function syncClock(){let best=null;for(let i=0;i<5;i++){try{const start=epoch(),r=await api('/api/clock'),end=epoch();const a=Number(BigInt(r.received_ns)/1000n)/1000,b=Number(BigInt(r.sent_ns)/1000n)/1000;const rtt=Math.max(0,end-start-(b-a)),offset=((a-start)+(b-end))/2;if(!best||rtt<best.rtt)best={rtt,offset,measured:end};}catch(e){}}
 if(best)clock=best;showClock();}
syncClock();setInterval(syncClock,30000);
function render(){if(!doc)return;
 showClock();
 const label=doc.events.at(-1)?.label;
 const floor=doc.markers.filter(m=>m.floor!=null).at(-1)?.floor;
 el('truth').textContent='정답 · '+(names[label]||'동작 미입력')+'   /   마지막 확인 '+(floor==null?'층 미입력':floor+'층');
 for(const b of el('liveLabels').children)b.setAttribute('aria-pressed',b.dataset.label===label);
 for(const b of el('floors').children)b.setAttribute('aria-pressed',Number(b.dataset.floor)===floor);
 el('annotationSession').textContent='라벨 대상: '+sessionName+' · '+key.slice(0,8)+' · revision '+doc.revision+' · 저장 폴더: '+doc.folder;
 el('labelDownload').href='/api/labels.csv?session='+encodeURIComponent(key);
 el('phoneOffset').value=doc.phone_offset_ms;el('reviewed').checked=doc.reviewed;
 const markers=el('markerList'),previousMarker=markers.value;
 markers.replaceChildren();
 for(const m of doc.markers){const option=new Option(sec(m).toFixed(3)+'초 · '+markerName(m),m.id);markers.append(option);}
 if(doc.markers.some(m=>m.id===previousMarker))markers.value=previousMarker;
 const last=doc.markers.at(-1);
 el('eventSummary').textContent=last?'순간 이벤트 '+doc.markers.length+'개 · 최근 '+markerName(last)+' '+sec(last).toFixed(2)+'초'+(sec(last)>doc.duration_s?' · 센서 도착 대기':''):'순간 이벤트 0개';
 const list=el('eventList');list.replaceChildren();for(const e of doc.events){const o=document.createElement('option');o.value=e.id;o.textContent=sec(e).toFixed(3)+'초 · '+names[e.label]+(sec(e)>doc.duration_s?' · 센서 도착 대기':'');list.appendChild(o);}
 if(!doc.events.some(e=>e.id===active))active=doc.events.at(-1)?.id||null;
 if(active)list.value=active;selectEvent(false);controls();draw();}
function selectEvent(redraw=true){active=el('eventList').value||active;const e=selected();if(e){cursor=sec(e);el('eventTime').value=cursor.toFixed(3);el('editLabel').value=e.label;}if(redraw)draw();}
async function refresh(){if(!key||loading||busy)return;loading=true;const k=key;try{const d=await api('/api/annotations?session='+encodeURIComponent(k));if(k===key&&!busy&&(!doc||d.revision>=doc.revision)){const changed=!doc||d.revision!==doc.revision||d.reviewed!==doc.reviewed;doc=d;if(changed)render();else draw();}}catch(e){message(e.message,true);}finally{loading=false;}}
async function change(op,args={}){if(!doc||busy)return;const k=key,revision=doc.revision;busy=true;controls();try{const d=await api('/api/annotations',{key:k,revision,op,...args});if(k===key){doc=d;render();message('저장 완료 · 동작 경계 '+doc.events.length+'개 · 순간 이벤트 '+doc.markers.length+'개');}return true;}catch(e){message(e.message+' (목록을 다시 불러옵니다.)',true);doc=null;}finally{busy=false;controls();if(!doc)await refresh();}}
let inputs=Promise.resolve();
function live(label,event=null,floor=null){
 if(!doc||el('session').value&&el('session').value!==key){message('측정 연결을 확인하세요.',true);return;}if(!clock||epoch()-clock.measured>120000){message('시간 동기화가 필요합니다. 잠시 후 다시 입력하세요.',true);syncClock();return;}
 // Capture press time BEFORE any request. Never attach label to last rendered sensor sample.
 const ms=epoch()+clock.offset+Number(doc.phone_offset_ms),whole=Math.trunc(ms);
 const stamp=(BigInt(whole)*1000000n+BigInt(Math.round((ms-whole)*1e6))).toString();
 el('session').value=key;
 const target=key,offset=doc.phone_offset_ms;
 inputs=inputs.then(async()=>{
 if(!doc||key!==target||busy||offset!==doc.phone_offset_ms){
   message('측정이나 보정값이 변경되었습니다. 입력을 재확인하세요.',true);return;
 }
 const saved=floor!=null?await change('floor',{floor,time:stamp}):event?await change('mark_event',{event,time:stamp}):
     await change('add',{label,time:stamp,source:'live',sync:{rtt_ms:clock.rtt,browser_offset_ms:clock.offset,age_ms:epoch()-clock.measured}});
 if(saved&&lastAge>3)message('라벨 저장 완료 · 센서 수신이 지연/종료되었습니다. 나중에 그래프에서 시간을 확인하세요.',true);
 }).catch(e=>message(e.message,true));
}
for(const b of eventButtons)b.onclick=()=>live(null,b.dataset.event);
el('moveMarker').onclick=()=>{const id=el('markerList').value;if(id)change('move_marker',{id,time:ns(cursor)});};
el('deleteMarker').onclick=()=>{const id=el('markerList').value;if(id)change('delete_marker',{id});};
Object.entries(names).forEach(([value,name],i)=>{const b=document.createElement('button');b.textContent=(i+1)+' '+name;b.disabled=true;b.dataset.label=value;b.onclick=()=>live(value);el('liveLabels').appendChild(b);const o=document.createElement('option');o.value=value;o.textContent=name;el('editLabel').appendChild(o);});
window.addEventListener('monitor-state',e=>{const d=e.detail;lastAge=d.age_seconds??Infinity;const chosen=el('session').value;if(chosen&&d.key!==chosen)return;if(busy)return;
 if(d.key&&key!==d.key){key=d.key;doc=null;el('truth').textContent='측정 불러오는 중…';el('eventSummary').textContent='';active=null;points=[];sessionName=d.sessions.find(s=>s.key===key)?.name||key;el('labelEditor').hidden=true;controls();refresh();}
 else if(key&&performance.now()-lastRefresh>5000){lastRefresh=performance.now();refresh();}});
window.addEventListener('keydown',e=>{
 if(e.repeat||e.ctrlKey||e.metaKey||e.altKey||!el('hotkeys').checked||
    e.target.isContentEditable||e.target.matches?.('input:not([type=checkbox]),select,textarea'))return;
 const digit=/^(Digit|Numpad)([1-6])$/.exec(e.code);
 const marker=shortcuts[e.code.replace(/^Key/,'')];
 if(digit){
   e.preventDefault();
   const n=Number(digit[2]);
   if(e.shiftKey)live(null,null,n);else live(Object.keys(names)[n-1]);
 }else if(marker){e.preventDefault();live(null,marker);}
 else if(e.code==='KeyQ'){e.preventDefault();el('truth').scrollIntoView({block:'center'});message(el('truth').textContent+' · '+el('eventSummary').textContent);}
});
el('saveOffset').onclick=()=>change('offset',{milliseconds:Number(el('phoneOffset').value)});
el('undoLabel').onclick=()=>change('undo');
el('eventList').onchange=()=>selectEvent();
el('moveExact').onclick=()=>{const t=Number(el('eventTime').value);if(selected()&&Number.isFinite(t))change('move',{id:active,time:ns(t)});};
for(const b of document.querySelectorAll('[data-nudge]'))b.onclick=()=>{const e=selected();if(e)change('move',{id:active,time:ns(sec(e)+Number(b.dataset.nudge))});};
el('deleteLabel').onclick=()=>{if(selected())change('delete',{id:active});};
el('relabel').onclick=()=>{if(selected())change('relabel',{id:active,label:el('editLabel').value});};
el('addAtCursor').onclick=()=>{if(doc)change('add',{source:'manual',time:ns(cursor),label:el('editLabel').value});};
el('shiftLabels').onclick=()=>change('shift',{seconds:Number(el('shiftSeconds').value)});
el('reviewed').onchange=()=>change('review',{reviewed:el('reviewed').checked});
el('exportRecording').onclick=async()=>{if(!key||busy)return;const k=key;busy=true;controls();message('수신된 센서와 라벨을 같은 폴더에 저장하고 ZIP을 만드는 중…');try{const r=await fetch('/api/export?session='+encodeURIComponent(k));if(!r.ok){const d=await r.json();throw Error(d.error);}const blob=await r.blob(),url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download='recording-labelled.zip';a.click();setTimeout(()=>URL.revokeObjectURL(url),60000);message('저장 완료 · 센서, 동작 라벨과 순간 이벤트를 같은 측정 폴더에 저장했습니다. 수신 중이었다면 마지막 전송 후 다시 저장하세요.');}catch(e){message(e.message,true);}finally{busy=false;controls();}};
async function chart(full=false){if(!key)return;const k=key;try{await refresh();const d=await api('/api/annotation-chart?session='+encodeURIComponent(k));if(k!==key)return;points=d.points;if(full)setView(0,Math.max(1,d.duration_s));draw();}catch(e){message(e.message,true);}}
el('openEditor').onclick=()=>{if(!doc)return;el('labelEditor').hidden=!el('labelEditor').hidden;if(!el('labelEditor').hidden)chart(true);};
el('refreshChart').onclick=()=>chart(false);
function setView(a,b){if(!doc||!Number.isFinite(a)||!Number.isFinite(b)||b<=a){message('표시 범위를 확인하세요.',true);return;}view=[Math.max(0,a),Math.max(a+0.1,b)];el('viewStart').value=view[0].toFixed(2);el('viewEnd').value=view[1].toFixed(2);draw();}
el('applyView').onclick=()=>setView(Number(el('viewStart').value),Number(el('viewEnd').value));
el('fullView').onclick=()=>setView(0,Math.max(1,doc?.duration_s||1));
el('nearView').onclick=()=>setView(Math.max(0,cursor-10),cursor+10);
const cv=el('labelChart');el('plotMetric').onchange=draw;
function geom(){return {l:55,r:Math.max(56,cv.clientWidth-15),top:65,bottom:260};}
function draw(){if(!doc||el('labelEditor').hidden)return;const d=devicePixelRatio||1,w=cv.clientWidth,h=300;cv.width=w*d;cv.height=h*d;const c=cv.getContext('2d');c.scale(d,d);const g=geom(),X=t=>g.l+(g.r-g.l)*(t-view[0])/(view[1]-view[0]);c.font='12px system-ui';c.fillStyle='#52647a';const metric=el('plotMetric').value;c.fillText(el('plotMetric').selectedOptions[0].textContent+' · 위 색 띠 = 정답 동작',g.l,57);
 const p=points.filter(p=>p.t>=view[0]&&p.t<=view[1]&&p[metric]!=null);let lo=Math.min(0,...p.map(p=>p[metric])),hi=Math.max(1,...p.map(p=>p[metric]));const Y=v=>g.bottom-(g.bottom-g.top)*(v-lo)/(hi-lo||1);
 for(let i=0;i<5;i++){const v=lo+(hi-lo)*i/4,y=Y(v);c.strokeStyle='#e3e9f0';c.beginPath();c.moveTo(g.l,y);c.lineTo(g.r,y);c.stroke();c.fillStyle='#52647a';c.fillText(v.toFixed(1),5,y);const t=view[0]+(view[1]-view[0])*i/4;c.fillText(t.toFixed(1)+'s',Math.min(g.r-25,X(t)),285);}
 c.save();c.beginPath();c.rect(g.l,0,g.r-g.l,g.bottom+1);c.clip();
 for(let i=0;i<doc.events.length;i++){const e=doc.events[i],t=drag?.id===e.id?drag.t:sec(e),next=doc.events[i+1],end=next?(drag?.id===next.id?drag.t:sec(next)):doc.duration_s;c.fillStyle=colors[e.label];c.globalAlpha=.25;if(Math.min(end,doc.duration_s)>t)c.fillRect(X(t),8,X(Math.min(end,doc.duration_s))-X(t),27);c.globalAlpha=1;if(X(end)-X(t)>65){c.fillStyle='#132338';c.fillText(names[e.label],Math.max(g.l,X(t))+4,26);}c.strokeStyle=e.id===active?'#e02f50':'#7c8a9e';c.lineWidth=e.id===active?3:1;c.beginPath();c.moveTo(X(t),0);c.lineTo(X(t),g.bottom);c.stroke();}
 for(const m of doc.markers){const x=X(sec(m));c.fillStyle='#9e4910';c.fillText(markerName(m),x+3,48);c.strokeStyle='#c47131';c.setLineDash([4,4]);c.beginPath();c.moveTo(x,48);c.lineTo(x,g.bottom);c.stroke();}
 c.setLineDash([]);c.strokeStyle='#148974';c.lineWidth=2;c.beginPath();let started=false;for(const r of points){if(r.t<view[0]||r.t>view[1]||r[metric]==null){started=false;continue;}if(!started)c.moveTo(X(r.t),Y(r[metric]));else c.lineTo(X(r.t),Y(r[metric]));started=true;}c.stroke();c.strokeStyle='#243d59';c.setLineDash([3,3]);c.beginPath();c.moveTo(X(cursor),0);c.lineTo(X(cursor),g.bottom);c.stroke();c.restore();el('cursorText').textContent='선택 시각 '+cursor.toFixed(3)+'초 · 수신 끝 '+doc.duration_s.toFixed(3)+'초 · 그래프는 최대 6,000점으로 표시하며 라벨 시각은 원본 정밀도로 저장합니다.';
}
function point(e){const g=geom(),x=e.clientX-cv.getBoundingClientRect().left;return Math.max(0,Math.min(doc.duration_s,view[0]+(x-g.l)/(g.r-g.l)*(view[1]-view[0])));}
cv.onpointerdown=e=>{if(!doc||busy)return;cursor=point(e);const tolerance=(view[1]-view[0])*10/(geom().r-geom().l);const nearest=doc.events.reduce((best,x)=>!best||Math.abs(sec(x)-cursor)<Math.abs(sec(best)-cursor)?x:best,null);if(nearest&&Math.abs(sec(nearest)-cursor)<tolerance){active=nearest.id;el('eventList').value=active;selectEvent(false);drag={id:active,t:sec(nearest)};cv.setPointerCapture(e.pointerId);}draw();};
cv.onpointermove=e=>{if(drag){drag.t=point(e);cursor=drag.t;el('eventTime').value=cursor.toFixed(3);draw();}};
cv.onpointerup=()=>{if(drag){const d=drag;drag=null;change('move',{id:d.id,time:ns(d.t)});}};
cv.onpointercancel=()=>{drag=null;draw();};window.addEventListener('resize',draw);
})();
