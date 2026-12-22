import { webkit } from "playwright-core"; const b=await webkit.launch(); const P=[]; const U="http://127.0.0.1:5314/";
for (let i=0;i<2;i++){ const p=await (await b.newContext()).newPage(); await p.goto(U); await p.waitForTimeout(400); await p.click("#join"); P.push(p); }
const L=await (await b.newContext()).newPage(); L.on("pageerror",e=>console.log("ERR",e.message)); L.on("console",m=>m.text().startsWith("ROOM")&&console.log(m.text()));
await L.addInitScript(()=>{ // A room: each phone's tones, as late as its speaker is, less what it was told to correct, with an echo and noise.
  const NAT=window.WebSocket; let st=null,off=0,best=1e9,sock; window.WebSocket=function(u){ const w=sock=new NAT(u); w.addEventListener("message",({data})=>{const m=JSON.parse(data),t=performance.now(); if(m.t==="state") st=m; if(m.t==="pong"&&t-m.c<best){best=t-m.c; off=m.s-(t+m.c)/2;}}); return w; };
  const LATE=[22,202,22];
  let type="auto"; Object.defineProperty(navigator,"audioSession",{value:{get type(){return type},set type(v){type=v}}});
  const media={ getUserMedia: async()=>{ if(type==="playback") throw new DOMException("AudioSession category is not compatible with audio capture.","InvalidStateError"); const c=new AudioContext(); await c.resume(); const d=c.createMediaStreamDestination(); let seen=0;
    const n=c.createBuffer(1,c.sampleRate*2,c.sampleRate); n.getChannelData(0).forEach((_,i,a)=>a[i]=(Math.random()-.5)*.02); const ns=c.createBufferSource(); ns.buffer=n; ns.loop=true; ns.connect(d); ns.start();
    const files=await Promise.all([0,1,2].map(k=>fetch(`/media/tones-${k}.wav`).then(r=>r.arrayBuffer()).then(x=>c.decodeAudioData(x))));
    setInterval(()=>{ const p=st?.play; if(!p||p.what!=="tones"||p.start===seen) return; seen=p.start; st.devices.filter(x=>x.joined).forEach(x=>{ const when=c.currentTime+(p.start-(performance.now()+off)+LATE[x.slot]-x.late)/1000; console.log("ROOM slot",x.slot,"speaker",LATE[x.slot],"corrected by",x.late.toFixed(1)); for(const [e,g] of [[0,.2],[.006,.22]]){ const s=c.createBufferSource(),v=c.createGain(); v.gain.value=g*(1-.6*x.slot); s.buffer=files[x.slot]; s.connect(v).connect(d); s.start(when+e);} }); },30);
    return d.stream; } };
  Object.defineProperty(navigator,"mediaDevices",{value:media}); });
await L.goto(U); await L.waitForTimeout(1500); await L.click("#join"); await L.waitForTimeout(800); await L.click("#hear"); await L.waitForTimeout(1500); console.log("second listener:", await P[0].textContent("#hear"), await P[0].isDisabled("#hear")); await P[0].click("#stop");
for(let i=0;i<30;i++){ await L.waitForTimeout(2000); const s=await L.textContent("#say"); if(/Done|Only|No phone|could not|allowed/.test(s)){ console.log(s); break; } }
console.log((await L.evaluate(()=>[...document.querySelectorAll("#who li")].map(e=>e.textContent))).join(" | ")); await L.click("#clicks"); await L.waitForTimeout(6000); console.log("after, playing:", await L.evaluate(()=>[...document.querySelectorAll("#who small")].map(e=>e.textContent).join(" | ")), "mode", await L.evaluate(()=>navigator.audioSession.type)); await b.close();
