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
  // Exercise the actual animated suit GLB and production appearance functions
  // so the portrait update cannot accidentally leave Faisal in a ghutra.
  const fromThree = 'from ' + JSON.stringify(pathToFileURL(three).href);
  async function loadAddon(sourcePath, targetName, transform = s => s) {
    const dest = join(temp,targetName);
    const input = await readFile(new URL(sourcePath,assets),'utf8');
    await writeFile(dest,transform(input.replace("from 'three'",fromThree)));
    return dest;
  }
  const utils = await loadAddon('jsm/utils/BufferGeometryUtils.js','BufferGeometryUtils.mjs');
  const loaderFile = await loadAddon('jsm/loaders/GLTFLoader.js','GLTFLoader.mjs',
    s => s.replace("'../utils/BufferGeometryUtils.js'",JSON.stringify(pathToFileURL(utils).href)));
  const skeletonFile = await loadAddon('jsm/utils/SkeletonUtils.js','SkeletonUtils.mjs');
  const decoderFile = await loadAddon('jsm/libs/meshopt_decoder.module.js','meshopt.mjs');
  const {GLTFLoader} = await import(pathToFileURL(loaderFile).href);
  const SkeletonUtils = await import(pathToFileURL(skeletonFile).href);
  const {MeshoptDecoder} = await import(pathToFileURL(decoderFile).href);
  const glb = await readFile(new URL('models/people/suit_male.glb',assets));
  const gltf = await new GLTFLoader().setMeshoptDecoder(MeshoptDecoder)
    .parseAsync(glb.buffer.slice(glb.byteOffset,glb.byteOffset+glb.byteLength),'');
  const appearance = html.slice(html.indexOf('const people = {};'),html.indexOf('function play(p, name'));
  const appearanceScene = new THREE.Scene();
  const appearanceCtx = vm.createContext({
    THREE,SkeletonUtils,scene:appearanceScene,suitModel:gltf,
    COLORS:{clearance:0x3b82f6,transport:0xf59e0b},
    mat: c=>new THREE.MeshStandardMaterial({color:c})
  });
  vm.runInContext(appearance+'\nmodels.suit_male=suitModel; clips=suitModel.animations;',appearanceCtx);
  const faisal=vm.runInContext("makePerson({key:'clearance',model:'suit_male'})",appearanceCtx);
  const colleague=vm.runInContext("makePerson({key:'transport',model:'suit_male'})",appearanceCtx);
  function materialNamed(p,name) {
    let result;
    p.root.traverse(o=>{
      for(const m of (Array.isArray(o.material)?o.material:[o.material])) {
        if(m?.name===name)result=m;
      }
    });
    assert(result,'missing '+name+' material');
    return result;
  }
  appearanceCtx.faisal=faisal;
  const head=faisal.root.getObjectByName('Head');
  const initialChildren=head.children.length;
  vm.runInContext("scene.add(faisal.root); dress(faisal,LOOK.clearance);",appearanceCtx);
  assert.equal(faisal.head,head);
  assert.equal(head.children.length,initialChildren,'business suit must not be covered by traditional headwear');
  assert.equal(materialNamed(faisal,'Hair').visible,true);
  assert.equal(materialNamed(faisal,'Hair').color.getHex(),0x241b17);
  assert.equal(materialNamed(faisal,'Black').color.getHex(),0x30333b);
  assert.equal(materialNamed(faisal,'Shirt').color.getHex(),0xd4e0f1);
  assert.equal(materialNamed(faisal,'Details').color.getHex(),0x233957);
  assert.equal(materialNamed(colleague,'Hair').visible,false);
  assert.equal(materialNamed(colleague,'Black').color.getHex(),0xf3f2ec);
  assert(faisal.actions.SitDown && faisal.actions.StandUp && faisal.actions.Walk);
  faisal.actions.Walk.play(); faisal.mixer.update(.1);
  assert(faisal.mixer.time>0,'existing animation mixer must still advance');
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
