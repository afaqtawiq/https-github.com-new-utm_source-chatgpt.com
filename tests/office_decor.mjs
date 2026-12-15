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
  const {officeLayout,officeContains,localWalk,conferenceSeats,createOfficeDecor,OFFICE_W,WALL_Z,SIDE_WALK,MEETING_ENTRY_X,MEETING_Z,WING_LEFT}=mod;
  const keys=['clearance','transport','containers','finance','sales','service','email','exchange','archive','admin'];
  const layout=officeLayout(keys);
  assert.equal(Object.keys(layout.desks).length,10);
  assert.equal(new Set(Object.values(layout.desks).map(d=>d.join(','))).size,10);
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
  assert.equal(new Set(Object.values(expanded.desks).map(d=>d.join(','))).size,13);
  assert(expanded.left<layout.left);
  const seats=conferenceSeats();
  assert.equal(new Set(seats.map(s=>s.join(','))).size,10);
  assert(seats.every(s=>keys.every(k=>!officeContains(layout.desks[k],...s))));
  const scene=new THREE.Scene();
  const decor=createOfficeDecor(scene,layout,{loadTextures:false});
  for(const p of Object.values(layout.desks))decor.privateOffice(...p);
  decor.finish();
  assert.equal(decor.decorative.userData.privateOfficeCount,10);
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
  assert.equal(timers.size,10,'all employees can move concurrently');
  for(const [id,fn] of [...timers]) {timers.delete(id);fn();}
  for(const p of employees) {complete(p);assert(!p.away);assert(p.seated);assert(p.root.position.equals(p.home));}
  const p=employees[0];p.next=0;ctx.wander(p,1);complete(p);
  const stale=p.breakTimer;
  assert(timers.has(stale));
  ctx.walkTo(p,[new THREE.Vector3(p.home.x+SIDE_WALK,0,0)],()=>{});
  assert(!timers.has(stale),'meeting cancels pending break return');
  console.log('10 private rooms; 10 meeting seats; instanced geometry; automatic movement and cancellation OK');
} finally {await rm(temp,{recursive:true,force:true});}
