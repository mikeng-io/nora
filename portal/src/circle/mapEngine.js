import { PL, RD } from './sampleCity.js';

// The draft's map, kept as it was approved: the sample's people moving on one clock, drawn
// over the basemap's streets with one camera. It stands in until the map read exists.
export function mountMap(root, deps) {
const $ = (s) => root.querySelector(s), $$ = (s) => [...root.querySelectorAll(s)];
const { ic, P, T, av, avs, swap, reduce, onOpen, onAsk, mini, basemap } = deps;
let alive = true;
/* ---- map: one clock (a day and a minute), one camera; everything on screen is read from them ---- */
const RAIL='uvw',isRail=s=>!PL[s[0]]&&RAIL.includes(s[0].replace('-','')[0]);
/* a stay is [place, from, to]; a trip is [roads, from, to], "-" walks a road backwards */
const NOW0=846,ARR=858;let nowT=NOW0;
const DAY={
 0:{T:[['flat',360,520],['c',520,565],['hill',565,725],['-c',725,770],['flat',770,842],['a',842,ARR],['kiln',ARR,861],['b',861,876],['pier',876,1440]],
    M:[['studio',360,505],['-e -g',505,565],['hill',565,725],['g',725,748],['-v -u',748,770],['pier',770,838],['u v w',838,864],['north',864,1440]],
    I:[['flat',360,520],['c',520,565],['hill',565,725],['-c',725,770],['flat',770,1440]]},
 '-1':{T:[['flat',360,610],['a b',610,650],['pier',650,790],['-b -a',790,835],['flat',835,1140],['a',1140,1155],['kiln',1155,1380],['-a',1380,1395],['flat',1395,1440]],
    M:[['studio',360,640],['f',640,665],['pier',665,800],['-f',800,825],['studio',825,1440]],
    I:[['flat',360,1150],['a',1150,1165],['kiln',1165,1380],['-a',1380,1395],['flat',1395,1440]]},
 '-2':{T:[['flat',360,505],['a -d',505,540],['station',540,1090],['d -a',1090,1130],['flat',1130,1440]],
    M:[['studio',360,740],['-e',740,755],['station',755,820],['e',820,835],['studio',835,1440]],
    I:[['flat',360,530],['a',530,545],['kiln',545,1075],['-a',1075,1090],['flat',1090,1440]]},
 '-3':{T:[['flat',360,505],['a -d',505,540],['station',540,1090],['d -a',1090,1130],['flat',1130,1440]],
    M:[['studio',360,1110],['f',1110,1135],['pier',1135,1280],['-f',1280,1305],['studio',1305,1440]],
    I:[['flat',360,530],['a',530,545],['kiln',545,1075],['-a',1075,1090],['flat',1090,1440]]}};
const DN={'-3':'Thu','-2':'Fri','-1':'Sat',0:'Today',1:'Mon',2:'Tue',3:'Wed'},DL={'-3':'Thursday','-2':'Friday','-1':'Saturday',0:'Today',1:'Monday',2:'Tuesday',3:'Wednesday'};
const EV={boiler:{day:2,at:['flat'],icon:ic('wrench'),when:'In the morning',sub:'Flat 12',k:'boiler'},dinner:{day:3,at:['pier','kiln'],icon:ic('utensils'),when:'19:30',sub:'Harbour Lane or Kiln Street, not settled yet',k:'dinner'}};
const TOG={0:[['hill',565,725,['T','M','I'],'Walked Lantern Hill']],'-1':[['pier',665,790,['T','M'],'At Harbour Lane'],['kiln',1165,1380,['T','I'],'At Kiln Street']],'-2':[],'-3':[]};
const hm=t=>`${String(Math.floor(t/60)).padStart(2,'0')}:${String(Math.floor(t%60)).padStart(2,'0')}`;
let day=0,T0=NOW0,live=true,who=null,evs=null,follow=false,down=false,ready=false,size=[1,1];
const cam={x:470,y:330,k:1},aim={x:470,y:330,k:1};let drag=null;
const NS='http://www.w3.org/2000/svg',el=(n,a,to)=>{const e=document.createElementNS(NS,n);for(const k in a)e.setAttribute(k,a[k]);to&&to.append(e);return e};
const RP={};
/* each way as 41 points evenly along it, so a trip can be walked by fraction */
function along41(pts){const L=[0];for(let i=1;i<pts.length;i++)L.push(L[i-1]+Math.hypot(pts[i][0]-pts[i-1][0],pts[i][1]-pts[i-1][1]));const T=L[L.length-1]||1;
 return Array.from({length:41},(_,n)=>{const d=T*n/40;let i=1;while(i<pts.length-1&&L[i]<d)i++;const u=(d-L[i-1])/((L[i]-L[i-1])||1);return[pts[i-1][0]+(pts[i][0]-pts[i-1][0])*u,pts[i-1][1]+(pts[i][1]-pts[i-1][1])*u]})}
for(const r in RD){RP[r]=along41(RD[r][2]);if(RAIL.includes(r))el('path',{class:'rl',d:'M'+RD[r][2].map(q=>q.map(v=>v.toFixed(1)).join(' ')).join('L')},$('#roads'))}
for(const k of['pier','cross','station','north'])el('path',{class:'stn',d:`M${PL[k][1]} ${PL[k][2]}h0`},$('#roads'));
const pathOf=x=>x.split(' ').flatMap(r=>r[0]==='-'?[...RP[r[1]]].reverse():RP[r]);
const ends=x=>{const a=x.split(' '),f=a[0],l=a[a.length-1];return[f[0]==='-'?RD[f[1]][1]:RD[f][0],l[0]==='-'?RD[l[1]][0]:RD[l][1]]};
const isStay=s=>!!PL[s[0]];
const segs=p=>((DAY[day]||{})[p]||[]).filter(s=>day||s[1]<nowT).map(s=>day?s:[s[0],s[1],Math.min(s[2],nowT),s[2]>nowT]);
const segAt=(p,t)=>{const l=segs(p);return l.find(s=>t>=s[1]&&t<s[2])||l[l.length-1]};
const along=(x,f)=>{const a=pathOf(x),i=Math.min(a.length-1.001,Math.max(0,f)*(a.length-1)),j=Math.floor(i),u=i-j;return[a[j][0]+(a[j+1][0]-a[j][0])*u,a[j][1]+(a[j+1][1]-a[j][1])*u]};
const full=(p,s)=>(DAY[day][p].find(x=>x[1]===s[1]));
function posOf(p,t){const s=segAt(p,t);if(!s)return null;if(isStay(s))return PL[s[0]].slice(1);const f=full(p,s);return along(s[0],gait(s)((t-f[1])/(f[2]-f[1])))}
/* it pulls away, slows for a junction and pulls up, as a car does */
const warp=f=>f<=0?0:f>=1?1:f-.045*Math.sin(4*Math.PI*f);
/* a train runs and stands: it leaves a station, runs to the next, waits there. Nothing is received between stations */
const STAND=.28,railAt=(s,f)=>{const n=s[0].split(' ').length,x=Math.min(.99999,Math.max(0,f))*n,i=Math.floor(x);return{n,i,u:Math.min(1,(x-i)/(1-STAND))}};
const gait=s=>isRail(s)?f=>{const{n,i,u}=railAt(s,f);return(i+u*u*(3-2*u))/n}:warp;
/* the last station the phone was seen at, and when */
function seenAt(p,s){const f=full(p,s),{n,i,u}=railAt(s,(nowT-f[1])/(f[2]-f[1])),k=u<1?i:i+1,r=s[0].split(' ');return[k<n?ends(r[k])[0]:ends(r[n-1])[1],k?f[1]+(f[2]-f[1])*(k-STAND)/n:f[1]]}
/* what the page knows live: a position every FIX minutes of the draft's clock. It draws one position behind, so it only ever travels between two it has received */
const FIX=.5;let lost=null;
const heard=()=>Math.floor((lost??nowT)/FIX)*FIX;
function liveOf(p){const s=segAt(p,nowT);if(!s)return null;if(lost!==null&&p==='T')return{q:posOf(p,heard()),go:false};
 if(isRail(s)){const q=posOf(p,nowT),z=posOf(p,nowT-.05);return{q,est:true,go:Math.hypot(q[0]-z[0],q[1]-z[1])>.02,dir:Math.atan2(q[1]-z[1],q[0]-z[0])}}
 const n=heard(),u=(nowT-n)/FIX,a=posOf(p,n-FIX),b=posOf(p,n),q=[a[0]+(b[0]-a[0])*u,a[1]+(b[1]-a[1])*u],go=Math.hypot(b[0]-a[0],b[1]-a[1])>.4;
 return{q,go,dir:Math.atan2(b[1]-a[1],b[0]-a[0])}}
const isLive=()=>day===0&&live&&!down;
const spot=p=>isLive()?liveOf(p)?.q:posOf(p,T0);
const moving=p=>isLive()&&!isStay(segAt(p,nowT))&&!(lost!==null&&p==='T');
const name=p=>P[p][0],folk=['T','M','I'];
function line(p){const s=segAt(p,T0);if(!s)return'';const n=day===0&&live;
 if(isStay(s))return PL[s[0]][0];const[a,b]=ends(s[0]);return n&&lost!==null&&p==='T'?`On the road, no signal since ${hm(lost)}`:n&&isRail(s)?`Probably on the train, seen at ${PL[seenAt(p,s)[0]][0]}`:n?`Driving, left ${PL[a][0]} at ${hm(s[1])}`:`${PL[a][0]} to ${PL[b][0]}`}
function age(p){const s=segAt(p,T0);if(!s)return'';if(day===0&&live){if(isRail(s)){const m=Math.floor(nowT-seenAt(p,s)[1]);return m<1?'Just now':m+' min ago'}return lost!==null&&p==='T'?`${Math.max(1,Math.round(nowT-lost))} min ago`:moving(p)?'Live':'Just now'}return isStay(s)?`${hm(s[1])} to ${s[3]?'now':hm(s[2])}`:`${hm(s[1])} to ${hm(s[2])}`}

/* marks */
const marks={};
for(const k in PL)marks['p'+k]={e:Object.assign(document.createElement('span'),{className:'at plc',textContent:PL[k][0]}),at:()=>PL[k].slice(1)};
for(const p of folk){const e=Object.assign(document.createElement('button'),{className:'at pin',innerHTML:`<span class="live"></span><i class="hd"></i><i class="tb">${ic('train-front')}</i><span class="av" style="--h:${P[p][1]}">${p}</span>`});e.style.setProperty('--h',P[p][1]);e.dataset.who=p;e.setAttribute('aria-label',name(p));marks[p]={e,who:p,ox:0,at:()=>spot(p)}}
for(const k in EV)EV[k].at.forEach((pl,i)=>{const e=Object.assign(document.createElement('button'),{className:'at evp'+(EV[k].at.length>1?' maybe':''),innerHTML:`<i>${EV[k].icon}</i>`});e.dataset.event=k;e.setAttribute('aria-label',T[k].t+', '+PL[pl][0]);marks['e'+k+i]={e,ev:k,at:()=>PL[pl].slice(1)}});
for(const k in marks)$('#marks').append(marks[k].e);
const TL={};for(const p of folk){TL[p]=el('path',{class:'trip'},$('#trips'));TL[p].style.setProperty('--h',P[p][1])}
const TR={};for(const p of folk){TR[p]=el('path',{class:'trip est'},$('#trips'));TR[p].style.setProperty('--h',P[p][1])}
const DOTS=Array.from({length:7},()=>el('circle',{class:'fx'},$('#trips')));

/* camera: k is screen pixels per map unit */
const S=(x,y)=>[(x-cam.x)*cam.k+size[0]/2,(y-cam.y)*cam.k+size[1]/2];
function frame(pts,max=2.2){if(!pts.length)return;const xs=pts.map(p=>p[0]),ys=pts.map(p=>p[1]),a=Math.min(...xs),b=Math.max(...xs),c=Math.min(...ys),d=Math.max(...ys);
 const mx=mini?72:180,my=mini?64:220;aim.k=Math.max(.1,Math.min(max,(size[0]-mx)/Math.max(b-a,1),(size[1]-my)/Math.max(d-c,1)));aim.x=(a+b)/2;aim.y=(c+d)/2-8/aim.k}
function fitAll(){follow=false;if(who)frame(segs(who).flatMap(s=>isStay(s)?[PL[s[0]].slice(1)]:pathOf(s[0])));
 else if(day>0){const l=Object.values(EV).filter(e=>e.day===day).flatMap(e=>e.at.map(a=>PL[a].slice(1)));frame(l.length?l:Object.values(PL).map(p=>p.slice(1)),1.6)}
 else frame(Object.values(PL).map(p=>p.slice(1)))}
let last=0,raf=0,quiet=0;
function tick(now){raf=0;if(!alive)return;const dt=Math.min(60,now-last||16);last=now;
 if(nowT<NOW0+60){const was=nowT;nowT+=dt/3000;if(live&&day===0&&!down){T0=nowT;if(was<ARR&&nowT>=ARR||Math.floor(was)!==Math.floor(nowT)){texts();lanes()}}}
 if(follow&&who){const q=spot(who);if(q){aim.x=q[0];aim.y=q[1]}}
 const g=reduce?1:1-Math.exp(-dt/110);if(!drag)for(const k of'xyk')cam[k]+=(aim[k]-cam[k])*g;if(basemap&&!drag)basemap.view(cam.x,cam.y,cam.k);
 draw(g);raf=requestAnimationFrame(tick)}
function draw(g=1){const[w,h]=size;$('#geo').setAttribute('viewBox',`${cam.x-w/2/cam.k} ${cam.y-h/2/cam.k} ${w/cam.k} ${h/cam.k}`);
 const seen=day<=0&&!(down&&live),pp=folk.map(p=>[p,seen?spot(p):null]);
 for(const k in marks){const m=marks[k];if(m.who)continue;const[x,y]=S(...m.at());m.e.style.transform=`translate(${x}px,${y}px)`;if(m.ev)m.e.classList.toggle('off-map',EV[m.ev].day!==day);
  else{const a=m.at();if(k==='pcross')m.e.classList.toggle('far',cam.k<1);const n=[...pp.map(q=>q[1]),...Object.values(EV).filter(v=>v.day===day).flatMap(v=>v.at.map(z=>PL[z].slice(1)))];m.e.classList.toggle('occ',n.some(q=>q&&Math.hypot(q[0]-a[0],q[1]-a[1])*cam.k<24))}}
 for(const[p,q]of pp){const m=marks[p];m.e.classList.toggle('off-map',!q);if(!q)continue;const near=pp.filter(o=>o[1]&&Math.hypot(o[1][0]-q[0],o[1][1]-q[1])*cam.k<26).map(o=>o[0]),t=(near.indexOf(p)-(near.length-1)/2)*30;
  m.ox+=(t-m.ox)*g;const[x,y]=S(...q);m.e.style.transform=`translate(${x+m.ox}px,${y}px)`;m.e.classList.toggle('dim',!!who&&who!==p);const l=isLive()?liveOf(p):null,go=!!l&&l.go;m.e.classList.toggle('going',go);const sg=segAt(p,T0);m.e.classList.toggle('est',!!sg&&!isStay(sg)&&isRail(sg));m.e.classList.toggle('quiet',lost!==null&&p==='T'&&isLive());
  if(go){m.d??=l.dir;m.d+=Math.atan2(Math.sin(l.dir-m.d),Math.cos(l.dir-m.d))*g;m.hd??=m.e.querySelector('.hd');m.hd.style.transform=`rotate(${m.d}rad) translateX(30px)`}else m.d=undefined;m.e.setAttribute('aria-pressed',who===p)}
 /* the last few positions received, so it is plain what is known and what is drawn between */
 DOTS.forEach((c,i)=>{const t=heard()-(i+1)*FIX,on=isLive()&&!isStay(segAt('T',t))&&(!who||who==='T');c.style.opacity=on?.55*(1-i/7):0;if(on){const q=posOf('T',t);c.setAttribute('cx',q[0]);c.setAttribute('cy',q[1]);c.setAttribute('r',2.5/cam.k)}});
 /* a route is drawn for one person, up to the minute shown, never for everyone at once */
 for(const p of folk){let d='',e='';if(who===p&&seen)for(const s of segs(p)){if(isStay(s)||s[1]>T0)continue;const f=full(p,s),at=isLive()?(lost!==null&&p==='T'?heard():isRail(s)?nowT:nowT-FIX):T0,u=gait(s)(Math.min(1,(at-f[1])/(f[2]-f[1]))),a=pathOf(s[0]),n=Math.floor(u*(a.length-1)),c=[...a.slice(0,n+1),along(s[0],u)];const l='M'+c.map(q=>q.map(v=>v.toFixed(1)).join(' ')).join('L');isRail(s)?e+=l:d+=l}
  if(TL[p].dataset.d!==d){TL[p].dataset.d=d;TL[p].setAttribute('d',d||'M0 0')}if(TR[p].dataset.d!==e){TR[p].dataset.d=e;TR[p].setAttribute('d',e||'M0 0')}}}
const run=()=>{if(!raf)raf=requestAnimationFrame(tick)};
function measure(){const r=$('#map').getBoundingClientRect();if(r.width){size=[r.width,r.height]}}
const ro=new ResizeObserver(()=>{if(!alive)return;const w=size[0];measure();if(ready&&Math.abs(w-size[0])>2&&!follow)fitAll()});ro.observe($('#map'));
function openMap(){measure();if(!ready){ready=true;days();lanes();panel();fitAll();Object.assign(cam,aim)}last=performance.now();run()}

/* time */
function days(){$('#days').innerHTML=Object.keys(DN).map(Number).sort((a,b)=>a-b).map(d=>`<button class="day ${d>0?'ahead':''} ${Object.values(EV).some(e=>e.day===d)?'has':''}" data-day="${d}" aria-pressed="${d===day}" aria-label="${DL[d]}">${DN[d]}</button>`).join('')}
const LO=360,hi=()=>day?1440:nowT;
function lanes(){const h=hi()-LO;$('#lanes').innerHTML=folk.map(p=>`<div class="lane ${who&&who!==p?'dim':''}" style="--h:${P[p][1]}">${segs(p).map(s=>`<i class="${isStay(s)?'':isRail(s)?'t r':'t'}" style="left:${(s[1]-LO)/h*100}%;width:calc(${(s[2]-s[1])/h*100}% ${isStay(s)?'- 1px':''})"></i>`).join('')}</div>`).join('');
 const r=$('#range');r.min=LO;r.max=Math.floor(hi());r.value=live?r.max:T0;r.setAttribute('aria-valuetext',live?'Now':hm(T0))}
function head(){const w=$('#when'),c=down&&live?['bad',"Can't check now"]:day>0?['ahead',DL[day]]:live?['','Now']:['past',`${day?DL[day]+' ':'Today '}${hm(T0)}`];w.className='when glass '+c[0];if(w.textContent!==c[1])w.firstElementChild.textContent=c[1];$('#tonow').hidden=live;$('#map').classList.toggle('notnow',!live)}
function setDay(d){const was=day;day=d;live=d===0;T0=live?nowT:d<0?Math.min(T0,1439):nowT;if(d<0&&was>=0)T0=720;if(d>0){who=null}pickEvent(null);
 $$('.day').forEach(b=>b.setAttribute('aria-pressed',+b.dataset.day===d));$('#scrub').classList.toggle('shut',d>0);if(d<=0)lanes();panel();fitAll();run()}
$('#range').oninput=e=>{const v=+e.target.value,n=day===0&&v>=Math.floor(nowT);if(n!==live){live=n}T0=n?nowT:v;e.target.setAttribute('aria-valuetext',n?'Now':hm(v));texts();run()};

/* panel */
const row=p=>`<li><button class="li" data-who="${p}">${av(p)}<div><b>${name(p)}</b><div class="small soft" data-l="${p}"></div></div><span class="mono soft" data-a="${p}"></span></button></li>`;
function segRow(p,s,i){const with_=isStay(s)?folk.filter(o=>o!==p&&segs(o).some(x=>x[0]===s[0]&&Math.min(x[2],s[2])-Math.max(x[1],s[1])>20)):[];
 const tt=`${hm(s[1])} to ${s[3]?'now':hm(s[2])}`,E=isStay(s)?[]:ends(s[0]).map(x=>PL[x][0]),nm=isStay(s)?PL[s[0]][0]:s[3]?`From ${E[0]}${isRail(s)?', towards '+E[1]:''}`:E.join(' to ');
 return `<li class="${isStay(s)?'':'tr'}" style="--k:17px;--h:${P[p][1]}" data-s="${s[1]}"><div class="ev"><button class="go" data-seg="${i}"><div class="${isStay(s)?'':'soft'}">${nm}</div><div class="small soft">${tt}${isRail(s)?', probably by train':''}${with_.length?`, with ${with_.map(o=>o==='I'?'you':name(o)).join(' and ')}`:''}</div></button><button class="ib ask" data-about="${name(p)}, ${nm}, ${tt}" aria-label="Ask Nora about this">${ic('message-circle')}</button></div></li>`}
function panel(stay){const c=$('#cpanel'),y=$('#sheetp').scrollTop;let h='';
 if(who){h=`<div class="who"><button class="ib" data-everyone aria-label="Everyone">${ic('chevron-left')}</button>${av(who)}<h2>${name(who)}${day?', '+DL[day]:', today'}<div class="small soft" style="font:400 13px/1.5 var(--body);letter-spacing:0" data-l="${who}"></div></h2><span class="mono soft" data-a="${who}"></span></div><ol class="line dayl">${day===0&&who==='I'?`<li class="will" style="--k:17px"><div class="ev"><div style="padding:8px 0"><div><span class="tag">Guess</span> Kiln Street, about 19:30</div><div class="small soft">Where you usually go on a Sunday evening. Only you see this.</div></div></div></li>`:''}${segs(who).map((s,i)=>segRow(who,s,i)).reverse().join('')}</ol>`}
 else{const e=Object.keys(EV).filter(k=>EV[k].day===day),t=TOG[day]||[],nx=Object.keys(EV).filter(k=>day===0);
  const er=k=>`<li><button class="li" data-event="${k}"><span class="tag" style="background:var(--copper-w);color:var(--copper-t)">${day===0?DN[EV[k].day]+' ':''}${EV[k].when==='In the morning'?'am':EV[k].when}</span><div><b>${T[k].t}</b><div class="small soft">${EV[k].sub}</div></div></button></li>`;
  const ppl=`<div class="blk" style="margin-top:0"><h2>People</h2><ul class="list">${folk.map(row).join('')}<li><div class="li">${av('R')}<div><b>Ravi</b><div class="small soft">Not sharing where they are</div></div></div></li></ul></div>`;
  if(day>0)h=`<div class="blk" style="margin-top:0"><h2>${DL[day]}</h2>${e.length?e.map(k=>`<h3 style="font-size:17px;margin-top:16px">${T[k].t}</h3><p style="margin:4px 0 16px"><span class="will-t">${EV[k].when}</span> ${EV[k].sub}</p><button class="b out" data-open="${k}">Open the thread</button>`).join(''):`<p class="soft">Nothing with a place yet. When a thread has a time and a place, it shows here.</p>`}</div>`;
  else h=ppl+(t.length?`<div class="blk"><h2>Together</h2><ul class="list">${t.map((g,i)=>`<li><button class="li" data-tog="${i}"><div><b>${g[4]}</b><div class="small soft">${hm(g[1])} to ${hm(g[2])}</div></div>${avs(g[3])}</button></li>`).join('')}</ul></div>`:'')+(nx.length?`<div class="blk"><h2>Coming up</h2><ul class="list">${nx.map(er).join('')}</ul></div>`:'')+(day===0?`<div class="blk"><h2>Rooms</h2><ul class="list"><li><div class="li"><div><b>Sunday hikers</b><div class="small soft">2 threads, 3 documents</div></div>${avs(['T','M','R','I'])}</div></li><li><div class="li"><div><b>Flat 12</b><div class="small soft">1 thread</div></div>${avs(['T','I'])}</div></li></ul></div>`:'')}
 c.innerHTML=h;texts();$('#sheetp').scrollTop=stay?y:0}
/* only words that changed are redrawn */
function texts(){head();const off=down&&live;
 for(const p of folk){const l=$(`[data-l=${p}]`);if(!l)continue;const a=$(`[data-a=${p}]`),x=off?"Can't check right now":line(p),y=off?'':age(p);if(l.textContent!==x)swap(l,x);if(a.textContent!==y)a.textContent=y}
 if(who){const s=segAt(who,T0),n=$$('.dayl>li[data-s]').length;if(n!==segs(who).length)return panel(true);$$('.dayl>li[data-s]').forEach(i=>+i.dataset.s===s[1]?i.setAttribute('aria-current','true'):i.removeAttribute('aria-current'))}}
function pick(p){if(who===p&&p){follow=live;if(follow)aim.k=Math.max(aim.k,1.9);return}who=p;pickEvent(null);if(p&&day>0)return;
 lanes();const c=$('#cpanel');panel();if(!reduce)c.animate([{opacity:0,transform:`translateX(${p?12:-12}px)`},{opacity:1,transform:'none'}],{duration:240,easing:'cubic-bezier(.2,0,0,1)'});
 if(p&&live&&!down){follow=true;aim.k=Math.min(2,Math.max(1.6,size[0]/420))}else fitAll();run()}
function toSeg(i){const s=segs(who)[i];follow=false;live=false;T0=Math.floor(isStay(s)?(s[1]+s[2])/2:s[2]-1);if(s[3]){live=true;T0=nowT;follow=true}$('#range').value=live?$('#range').max:T0;texts();frame(isStay(s)?[PL[s[0]].slice(1)]:pathOf(s[0]),1.9);run()}
function pickEvent(k){evs=k;$$('.evp').forEach(b=>b.setAttribute('aria-pressed',b.dataset.event===k));if(k&&day!==EV[k].day){setDay(EV[k].day);pickEvent(k)}}
$('#cpanel').addEventListener('click',e=>{const b=e.target.closest('[data-tog]');if(!b)return;const g=TOG[day][b.dataset.tog];live=false;T0=Math.floor((g[1]+g[2])/2);$('#range').value=T0;follow=false;frame([PL[g[0]].slice(1)],1.9);texts();run()});

/* hands on the map move the basemap; the engine takes its camera from it and lets go of whoever it followed */
if(basemap)basemap.onUser((x,y,k,moving)=>{drag=moving||null;follow=false;cam.x=aim.x=x;cam.y=aim.y=y;cam.k=aim.k=k;run()});

const onClick = (e) => {
  const b = e.target.closest('button'); if (!b || mini) return; const d = b.dataset;
  if (d.who) pick(d.who);
  else if ('everyone' in d) pick(null);
  else if (d.day) setDay(+d.day);
  else if (d.seg) toSeg(+d.seg);
  else if (d.event) pickEvent(d.event);
  else if (d.open) onOpen(d.open);
  else if (d.about) onAsk(d.about);
  else if (b.id === 'tonow') setDay(0);
  else if (b.id === 'fit') fitAll();
};
root.addEventListener('click', onClick);
openMap();
return {
  destroy() {
    alive = false;
    if (raf) cancelAnimationFrame(raf);
    ro.disconnect();
    root.removeEventListener('click', onClick);
    for (const id of ['#marks', '#roads', '#trips', '#days', '#lanes', '#cpanel']) $(id).replaceChildren();
  },
  pick, fitAll,
  setLost(on) { lost = on ? nowT : null; if (ready) texts(); },
  setDown(on) { down = on; follow = false; if (!down && live) T0 = nowT; if (ready) { head(); texts(); } },
  people() { return folk.map((p) => ({ id: p, line: line(p), age: age(p), at: spot(p) })); },
};
}
