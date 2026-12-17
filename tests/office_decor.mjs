import assert from 'node:assert/strict';
import {readFile, writeFile, mkdtemp, rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {pathToFileURL} from 'node:url';
import vm from 'node:vm';

// Load the actual vendored Three.js and production module offline, without npm or a browser.
const temp=await mkdtemp(join(tmpdir(),'office-decor-'));
try {
  const assets=new URL('../app/office_assets/',import.meta.url);
  const three=join(temp,'three.mjs'), decorPath=join(temp,'decor.mjs');
  await writeFile(three,await readFile(new URL('three.module.min.js',assets)));
  const source=await readFile(new URL('jsm/office/RoomDecor.js',assets),'utf8');
  await writeFile(decorPath,source.replace("from 'three'",'from '+JSON.stringify(pathToFileURL(three).href)));
  const THREE=await import(pathToFileURL(three).href);
  const mod=await import(pathToFileURL(decorPath).href);
  const {officeLayout,officeContains,localWalk,conferenceSeats,createOfficeDecor,OFFICE_W,WALL_Z,SIDE_WALK,MEETING_ENTRY_X,MEETING_Z,WING_LEFT,WING_RIGHT,FAR_Z}=mod;
  const keys=['saber','clearance','transport','containers','finance','sales','service','email','exchange','archive','admin'];
  const layout=officeLayout(keys);
  assert.equal(Object.keys(layout.desks).length,keys.length);
  assert.equal(new Set(Object.values(layout.desks).map(d=>d.join(','))).size,keys.length);
  for (const key of keys) {
    const home=layout.desks[key];
    assert(officeContains(home,...home));
    for (const other of keys.filter(k=>k!==key)) {
      assert(!officeContains(home,...layout.desks[other]));
      if (Math.sign(home[1])===Math.sign(layout.desks[other][1])) {
        assert(Math.abs(home[0]-layout.desks[other][0])>=OFFICE_W-1e-8);
      }
    }
    for (const far of [true,false]) {
      const {out,back}=localWalk(home,far);
      let last=home;
      for (const point of [...out,...back]) {
        for(let i=0;i<=20;i++) {
          const t=i/20;
          assert(officeContains(home,last[0]*(1-t)+point[0]*t,last[1]*(1-t)+point[1]*t));
        }
        last=point;
      }
      assert.deepEqual(last,home);
      assert.notDeepEqual(out.at(-1),home);
    }
  }
  const expanded=officeLayout([...keys,'future1','future2','future3']);
  assert.equal(new Set(Object.values(expanded.desks).map(d=>d.join(','))).size,keys.length+3);
  assert(expanded.left<layout.left);
  const seats=conferenceSeats();
  assert.equal(new Set(seats.map(s=>s.join(','))).size,12);
  assert(seats.every(s=>keys.every(k=>!officeContains(layout.desks[k],...s))));
  const scene=new THREE.Scene();
  const decor=createOfficeDecor(scene,layout,{loadTextures:false});
  for(const p of Object.values(layout.desks))decor.privateOffice(...p);
  decor.finish();
  assert.equal(decor.decorative.userData.privateOfficeCount,keys.length);
  assert(decor.decorative.userData.objectCount>900);
  assert(decor.decorative.children.length<decor.decorative.userData.objectCount/3);
  const matrix=new THREE.Matrix4();
  for(const child of decor.decorative.children) {
    if(child.isInstancedMesh)for(let i=0;i<child.count;i++) {
      child.getMatrixAt(i,matrix); assert(matrix.elements.every(Number.isFinite));
    } else assert(child.matrix.elements.every(Number.isFinite));
  }
  // Exercise the actual page's movement functions with a deterministic clock and
  // animation stubs. No API requests, WebGL, real messages, or external services.
  const html=await readFile(new URL('../app/office_3d.html',import.meta.url),'utf8');
  // Test real camera bounds and the label collision resolver at common phone and desktop sizes.
  const fit=html.slice(html.indexOf('function fitRoom('),html.indexOf('function fitViewport('));
  const place=html.slice(html.indexOf('function placeLabel('),html.indexOf('const labelPoint'));
  for(const [width,height] of [[320,420],[390,620],[800,450],[1280,720]]) {
    const portrait=width<height;
    const camera=new THREE.PerspectiveCamera(portrait?50:45,width/height,.1,200);
    const ctx=vm.createContext({THREE,camera,layout});vm.runInContext(fit+place,ctx);
    for(const direction of [portrait?[-1,1.3,.06]:[-.06,.85,1],portrait?[-.001,1,0]:[0,1,.001]]) {
      const view={pos:new THREE.Vector3(),target:new THREE.Vector3()};
      ctx.fitRoom(view,new THREE.Vector3(...direction),new THREE.Vector3(layout.centerX,1.1,0));
      camera.position.copy(view.pos);camera.lookAt(view.target);camera.updateMatrixWorld();
      for(const x of [layout.left,layout.right])for(const y of [0,3])for(const z of [-layout.depth/2,layout.depth/2]){
        const v=new THREE.Vector3(x,y,z).project(camera);
        assert(Math.abs(v.x)<=.941&&Math.abs(v.y)<=.941,'room fits below the toolbar');
      }
      for(const positions of [Object.values(layout.desks),seats]) {
        const placed=[];
        for(const [x,z] of positions) {
          const p=new THREE.Vector3(x,1.5,z).project(camera);
          const r=ctx.placeLabel((1+p.x)*width/2,(1-p.y)*height/2,88,33,width,height,placed);
          assert(r.x>=0&&r.y>=0&&r.x+r.w<=width&&r.y+r.h<=height);
          assert(placed.every(o=>r.x+r.w<=o.x||o.x+o.w<=r.x||r.y+r.h<=o.y||o.y+o.h<=r.y),'names must not overlap');
          placed.push(r);
        }
      }
    }
  }
  // The zoomed meeting view must include all twelve chairs on narrow phones as well.
  for(const [width,height] of [[320,380],[390,550],[1280,680]]) {
    const portrait=width<height, camera=new THREE.PerspectiveCamera(portrait?50:45,width/height,.1,200);
    const ctx=vm.createContext({THREE,camera,layout});vm.runInContext(fit+place,ctx);
    const bounds=[WING_LEFT-.15,WING_RIGHT+.15,-FAR_Z-.15,-WALL_Z+.15];
    const view={pos:new THREE.Vector3(),target:new THREE.Vector3()};
    ctx.fitRoom(view,new THREE.Vector3(...(portrait?[-1,1.3,.06]:[-.06,.85,1])),
      new THREE.Vector3((WING_LEFT+WING_RIGHT)/2,1.1,(-FAR_Z-WALL_Z)/2),bounds);
    camera.position.copy(view.pos);camera.lookAt(view.target);camera.updateMatrixWorld();
    const placed=[];
    for(const [x,z] of seats){
      const p=new THREE.Vector3(x,1.5,z).project(camera);
      assert(Math.abs(p.x)<1&&Math.abs(p.y)<1,'meeting seat visible');
      const r=ctx.placeLabel((1+p.x)*width/2,(1-p.y)*height/2,88,33,width,height,placed);
      assert(placed.every(o=>r.x+r.w<=o.x||o.x+o.w<=r.x||r.y+r.h<=o.y||o.y+o.h<=r.y),'meeting names do not overlap');
      placed.push(r);
    }
  }
  const motion=html.slice(html.indexOf('function walkTo('),html.indexOf('// ---------- requested team meeting'));
  assert(html.includes('step(p, dt); wander(p, dt);'),'frame must still schedule automatic movement');
  let timerId=0;
  const timers=new Map(), ctx=vm.createContext({
    THREE,officeContains,localWalk,SIDE_WALK,console,current:null,
    setTimeout(fn){ const id=++timerId; timers.set(id,fn); return id; },
    clearTimeout(id){ timers.delete(id); },
    standUp(p,then){p.seated=false;then();},
    sitDown(p){p.seated=true;},play(){},renderTag(){}
  });
  vm.runInContext(motion,ctx);
  const make=key=>({key,home:new THREE.Vector3(layout.desks[key][0],0,layout.desks[key][1]),
    root:{position:new THREE.Vector3(layout.desks[key][0],0,layout.desks[key][1]),rotation:{y:0}},
    next:0,path:[],seated:true,away:false,speed:2.1});
  function complete(p) {for(let i=0;p.path.length&&i<2000;i++)ctx.step(p,.05);assert.equal(p.path.length,0);}
  const employees=keys.map(make);
  for(const p of employees) {ctx.wander(p,1);assert(p.away); assert(p.path.length>0); complete(p);assert(officeContains(p.home,p.root.position.x,p.root.position.z));}
  assert.equal(timers.size,keys.length,'all employees can move concurrently');
  for(const [id,fn] of [...timers]) {timers.delete(id);fn();}
  for(const p of employees) {complete(p);assert(!p.away);assert(p.seated);assert(p.root.position.equals(p.home));}
  const p=employees[0];p.next=0;ctx.wander(p,1);complete(p);
  const stale=p.breakTimer;
  assert(timers.has(stale));
  ctx.walkTo(p,[new THREE.Vector3(p.home.x+SIDE_WALK,0,0)],()=>{});
  assert(!timers.has(stale),'meeting cancels pending break return');
  // Run the real meeting button handler, not just the local wandering helpers.
  const meetingCode=html.slice(html.indexOf('function seatApproach('),html.indexOf('// ---------- view toggle ----------'));
  const els={'meeting':{textContent:'',disabled:false},'meeting-tools':{hidden:true},'meeting-status':{textContent:''},'meeting-chat':{}};
  const workers=Object.fromEntries(keys.map(k=>[k,make(k)]));
  let panelOpen=true, opened=0, focusCalls=0;
  const meetingCtx=vm.createContext({
    THREE,officeContains,localWalk,SIDE_WALK,WALL_Z,WING_LEFT,MEETING_ENTRY_X,MEETING_Z,
    people:workers,seats:decor.seats,current:null,meetingFocus:false,
    document:{getElementById(id){return els[id];}},
    panel:{classList:{remove(){panelOpen=false;},contains(){return panelOpen;}}},
    fitViewport(){focusCalls++;},openPanel(){opened++;panelOpen=true;},
    fetch:async()=>({json:async()=>({text:'report'})}),addMsg(){},
    setTimeout,clearTimeout,standUp(p,then){p.seated=false;then();},
    sitDown(p){p.seated=true;},play(){},renderTag(){}
  });
  vm.runInContext(motion+meetingCode,meetingCtx);
  els.meeting.onclick();
  assert(!panelOpen&&opened===0,'meeting starts without covering the 3D view');
  assert(!els['meeting-tools'].hidden);
  assert(els['meeting-status'].textContent.includes('0/11'));
  for(const w of Object.values(workers))assert(w.path.length&&w.travelSpeed===6);
  function moveTeam(seconds){for(let i=0;i<seconds*20;i++)for(const w of Object.values(workers))meetingCtx.step(w,.05);}
  moveTeam(15);
  assert(Object.values(workers).every(w=>w.atMeeting&&w.seated&&w.root.position.equals(w.seat)));
  assert.equal(new Set(Object.values(workers).map(w=>w.root.position.toArray().join(','))).size,keys.length);
  assert(els['meeting-status'].textContent.includes('11/11'));
  assert(meetingCtx.meetingFocus&&focusCalls>=2,'camera focuses after last attendee arrives');
  await els['meeting-chat'].onclick();assert(panelOpen&&opened===1);
  els.meeting.onclick();assert(els['meeting-tools'].hidden&&!panelOpen&&!meetingCtx.meetingFocus);
  moveTeam(15);assert(Object.values(workers).every(w=>w.root.position.equals(w.home)&&w.seated&&!w.away));
  // Ending or restarting halfway through a trip must not strand anyone.
  els.meeting.onclick();moveTeam(1);els.meeting.onclick();moveTeam(15);
  assert(Object.values(workers).every(w=>w.root.position.equals(w.home)&&!w.atMeeting));
  els.meeting.onclick();moveTeam(1);els.meeting.onclick();moveTeam(1);els.meeting.onclick();moveTeam(15);
  assert(Object.values(workers).every(w=>w.atMeeting&&w.root.position.equals(w.seat)));
  console.log('11 private rooms; 12 meeting seats; actual meeting button, visible arrivals, camera focus, chat, return and interruption OK');
} finally {await rm(temp,{recursive:true,force:true});}
