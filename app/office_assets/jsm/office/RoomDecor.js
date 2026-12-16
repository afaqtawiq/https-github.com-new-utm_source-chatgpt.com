import * as THREE from 'three';

// All coordinates use meters. The two rows have ten private offices facing
// a central circulation corridor. The meeting/reception wing begins beyond
// the last office, never on top of a department.
export const OFFICE_W = 4.7, WALL_Z = 1.4, FAR_Z = 10.15, BACK_Z = -5.25, FRONT_Z = 5.25;
const COLUMNS = [-14.35, -9.65, -4.95, -.25, 4.45];
const ASSIGNED = [['clearance', 'transport', 'containers', 'finance', 'exchange'],
                  ['sales', 'service', 'admin', 'email', 'archive']];
export const WING_LEFT = 7.2, WING_RIGHT = 17.35, MEETING_ENTRY_X = 8.6, MEETING_Z = -5.5;
export const ROOM_RIGHT = COLUMNS[4] + OFFICE_W / 2;
export const SIDE_WALK = 1.48;

export function officeLayout(departments) {
  const keys = departments.map(d => typeof d === 'string' ? d : d.key);
  const desks = Object.create(null);
  for (let row = 0; row < ASSIGNED.length; row++) for (let i = 0; i < COLUMNS.length; i++) {
    const key = ASSIGNED[row][i];
    if (keys.includes(key)) desks[key] = [COLUMNS[i], row ? FRONT_Z : BACK_Z];
  }
  // Extend the office to the left for future departments instead of assigning
  // someone to an occupied desk or the meeting room.
  let extra = 0;
  for (const key of keys) if (!desks[key]) {
    desks[key] = [COLUMNS[0] - OFFICE_W * (1 + Math.floor(extra / 2)), extra % 2 ? FRONT_Z : BACK_Z];
    extra++;
  }
  const left = Math.min(COLUMNS[0], ...Object.values(desks).map(d => d[0])) - OFFICE_W / 2 - .2;
  const right = WING_RIGHT + .2;
  return {desks, left, right, centerX: (left + right) / 2, width: right - left, depth: 2 * FAR_Z};
}

export function officeContains(home, x, z) {
  const [hx, hz] = Array.isArray(home) ? home : [home.x, home.z];
  return Math.abs(x - hx) < OFFICE_W / 2 && (hz < 0 ? z < -WALL_Z && z > -FAR_Z : z > WALL_Z && z < FAR_Z);
}

// The employee's short automatic breaks use the open right-hand walkway,
// never cross a partition, and finish at their own desk.
export function localWalk(home, towardFarWall) {
  const [x, z] = Array.isArray(home) ? home : [home.x, home.z];
  const direction = (z < 0 ? -1 : 1) * (towardFarWall ? 1 : -1);
  const edge = x + SIDE_WALK;
  return {
    out: [[edge, z], [edge, z + direction * 1.55]],
    back: [[edge, z], [x, z]]
  };
}

export function conferenceSeats() {
  const seats = [];
  for (let i = 0; i < 5; i++) {
    const x = 9.6 + i * 1.28;
    seats.push([x, MEETING_Z - 1.58], [x, MEETING_Z + 1.58]);
  }
  return seats;
}

// Instanced static furniture keeps the higher-detail room inexpensive on
// phones. Glass is deliberately not instanced so Three.js can sort panes.
export function createOfficeDecor(scene, layout, {loadTextures = true, maxAnisotropy = 4} = {}) {
  const loader = loadTextures ? new THREE.TextureLoader() : null;
  const textures = new Map();
  function texture(name, rx = 1, ry = 1) {
    if (!loader) return null;
    if (!textures.has(name)) {
      const copies = [];
      const base = loader.load('/office/assets/decor/' + name + '-v1.jpg', () => {
        for (const copy of copies) copy.needsUpdate = true;
      });
      
      base.colorSpace = THREE.SRGBColorSpace;
      base.wrapS = base.wrapT = THREE.MirroredRepeatWrapping;
      base.anisotropy = Math.min(8, maxAnisotropy);
      textures.set(name, {base,copies});
    }
    const {base,copies} = textures.get(name);
    const tex = base.clone();
    tex.repeat.set(rx, ry); tex.needsUpdate = true;
    copies.push(tex);
    return tex;
  }
  const M = (color, extra = {}) => new THREE.MeshStandardMaterial({color, roughness: .75, ...extra});
  const surface = (name, fallback, rx, ry, roughness) => {
    const map = texture(name, rx, ry);
    return M(map ? 0xffffff : fallback, {map, roughness});
  };
  const mat = {
    plaster: surface('plaster', 0xe9e3d8, 2, 2, .93),
    wood: surface('walnut', 0x806548, 1, 1, .48),
    woodFloor: surface('walnut', 0xab8866, 3, 6, .66),
    stone: surface('limestone', 0xd6cdbd, 16, 10, .58),
    rug: surface('carpet', 0x9b9790, 2, 2, 1),
    frame: M(0x272c2d, {metalness:.48, roughness:.35}),
    trim: M(0x9b8058, {metalness:.55, roughness:.46}),
    glass: M(0xc9e3e9, {transparent:true, opacity:.115, depthWrite:false, roughness:.17, metalness:.12}),
    frost: M(0xe0e5e3, {transparent:true, opacity:.38, depthWrite:false, roughness:.85}),
    window: M(0xb1c9d8, {emissive:0x6b879b, emissiveIntensity:.22, roughness:.2}),
    mullion: M(0x424a4a),
    screenFrame: M(0x262b2d, {roughness:.42}),
    screen: M(0x1e3e52, {emissive:0x2d5268, emissiveIntensity:.34, roughness:.35}),
    screenLine: M(0xa5c6cf, {emissive:0x346878, emissiveIntensity:.2}),
    silver: M(0xa8adae, {metalness:.5, roughness:.4}),
    chair: M(0x33383a, {roughness:.87}),
    chairBack: M(0x424b4c, {roughness:1}),
    seat: M(0x7c817b, {roughness:.92}),
    paper: M(0xf7f6f1),
    black: M(0x272a2b, {roughness:.72}),
    ceramic: M(0xdcd7cd, {roughness:.5}),
    soil: M(0x534337),
    leaves: [M(0x36684c), M(0x457d56), M(0x255540)],
    led: new THREE.MeshStandardMaterial({color:0xfff6e8, emissive:0xffdfaf, emissiveIntensity:.7, roughness:.45}),
    sofa: M(0xa5a39a, {roughness:1}),
    navy: M(0x223a49, {roughness:.9}),
    folders: [M(0x435d68), M(0x787365), M(0x9eab93), M(0x887561)]
  };
  const geom = {
    box: new THREE.BoxGeometry(1,1,1),
    cylinder: new THREE.CylinderGeometry(1,1,1,16),
    pot: new THREE.CylinderGeometry(.81,1,1,20),
    sphere: new THREE.SphereGeometry(1,12,8)
  };
  const batches = new Map(), decorative = new THREE.Group();
  decorative.name = 'Realistic office architecture'; scene.add(decorative);
  const pos = new THREE.Vector3(), quat = new THREE.Quaternion(), scale = new THREE.Vector3(), euler = new THREE.Euler();
  let count = 0, finalized = false, privateOfficeCount = 0;
  function object(kind, size, material, x, y, z, rotation = [0,0,0], shadow = true) {
    if (finalized) throw new Error('Office decor is already built');
    const geometry = geom[kind];
    pos.set(x,y,z); scale.set(...size); euler.set(...rotation); quat.setFromEuler(euler);
    const matrix = new THREE.Matrix4().compose(pos,quat,scale);
    count++;
    if (material.transparent) {
      const mesh = new THREE.Mesh(geometry,material);
      mesh.matrix.copy(matrix); mesh.matrixAutoUpdate=false; mesh.castShadow=false; mesh.receiveShadow=false;
      decorative.add(mesh); return;
    }
    const key = geometry.uuid + ':' + material.uuid + ':' + shadow;
    if (!batches.has(key)) batches.set(key,{geometry,material,shadow,matrices:[]});
    batches.get(key).matrices.push(matrix);
  }
  const box = (w,h,d,m,x,y,z,shadow=true,ry=0) => object('box',[w,h,d],m,x,y,z,[0,ry,0],shadow);
  const cyl = (r,h,m,x,y,z,shadow=true) => object('cylinder',[r,h,r],m,x,y,z,[0,0,0],shadow);
  const sphere = (sx,sy,sz,m,x,y,z,rot=[0,0,0],shadow=true) => object('sphere',[sx,sy,sz],m,x,y,z,rot,shadow);
  const post = (x,z,h=2.65) => box(.055,h,.055,mat.frame,x,h/2,z,false);
  const sharedPartitions = new Set();
  function pane(w,x,z,alongX) {
    if (w <= 0) return;
    box(alongX?w:.035,2.54,alongX?.035:w,mat.glass,x,1.31,z,false);
    box(alongX?w:.042,.18,alongX?.042:w,mat.frost,x,1.12,z,false);
    for (const y of [.055,2.61]) box(alongX?w:.065,.065,alongX?.065:w,mat.frame,x,y,z,false);
  }
  function sidePartition(x,zFar,zw) {
    const k=x.toFixed(3)+':'+Math.sign(zFar);
    if (sharedPartitions.has(k)) return;
    sharedPartitions.add(k);
    pane(Math.abs(zFar-zw),x,(zFar+zw)/2,false); post(x,zw); post(x,zFar);
    for (let z=zw+Math.sign(zFar)*2.85; Math.abs(z)<Math.abs(zFar)-.4; z+=Math.sign(zFar)*2.85) post(x,z);
  }
  function doorway(x0,x1,zw,door,into) {
    const half=.52;
    pane(door-half-x0,(x0+door-half)/2,zw,true);
    pane(x1-door-half,(door+half+x1)/2,zw,true);
    post(door-half,zw); post(door+half,zw);
    box(1.09,.07,.07,mat.frame,door,2.16,zw,false);
    // The glass door is partly open and has a dark pull handle.
    const hinge=door-half, a=-into*Math.PI/2, w=1.01;
    const dx=Math.cos(a)*w/2, dz=-Math.sin(a)*w/2;
    box(w,2.1,.035,mat.glass,hinge+dx,1.08,zw+dz,false,a);
    box(.035,.29,.055,mat.trim,hinge+Math.cos(a)*.88,1.03,zw-Math.sin(a)*.88,false,a);
  }
  function plant(x,z,s=1) {
    const r=.29*s;
    object('pot',[r,.39*s,r],mat.ceramic,x,.2*s,z);
    cyl(r*.77,.045*s,mat.soil,x,.39*s,z,false);
    cyl(.026*s,.6*s,mat.wood,x,.61*s,z,false);
    for(let i=0;i<9;i++){
      const a=i*2.399+1.1, rad=(.12+(i%3)*.09)*s;
      const y=(.56+(i%4)*.14)*s;
      sphere(.105*s,.27*s,.045*s,mat.leaves[i%3],x+Math.cos(a)*rad,y,z+Math.sin(a)*rad,
        [Math.sin(a)*.7,a,Math.cos(a)*.7],false);
    }
  }
  function chair(x,z,ry=0,manager=false) {
    const c=Math.cos(ry),s=Math.sin(ry);
    const at=(dx,dz)=>[x+c*dx+s*dz,z-s*dx+c*dz];
    const b=(w,h,d,m,dx,y,dz)=>{const [xx,zz]=at(dx,dz);box(w,h,d,m,xx,y,zz,true,ry);};
    const r=manager?.34:.28, [cx,cz]=at(0,0);
    if(manager){
      cyl(.065,.37,mat.silver,cx,.245,cz);
      for(let i=0;i<5;i++){
        const a=i*Math.PI*2/5+ry;
        const xx=x+Math.sin(a)*r*.55, zz=z+Math.cos(a)*r*.55;
        box(.045,.055,r,mat.frame,xx,.085,zz,true,a);
        sphere(.043,.045,.043,mat.black,x+Math.sin(a)*r,.055,z+Math.cos(a)*r,[0,0,0],false);
      }
    }else{
      for(const dx of [-.21,.21]) for(const dz of [-.18,.18]) b(.045,.42,.045,mat.frame,dx,.21,dz);
    }
    b(manager?.62:.54,.115,.56,manager?mat.chair:mat.seat,0,.47,0);
    b(manager?.57:.50,manager?.73:.44,.095,manager?mat.chairBack:mat.seat,0,manager?.9:.77,-.285);
    if(manager){
      b(.55,.12,.11,mat.chair,0,1.24,-.285);
      for(const dx of [-.31,.31]){
        b(.055,.24,.055,mat.frame,dx,.57,-.09);
        b(.09,.07,.36,mat.chair,dx,.69,0);
      }
    }
  }
  function monitor(x,z,angle=0,large=false) {
    const w=large?.8:.64;
    box(.24,.022,.22,mat.frame,x,.815,z,false,angle);
    box(.055,.26,.055,mat.silver,x,.955,z,false,angle);
    box(w,.46,.052,mat.screenFrame,x,1.19,z,false,angle);
    // The active side faces the seated person.
    const dx=-Math.sin(angle)*.028, dz=-Math.cos(angle)*.028;
    box(w-.045,.411,.005,mat.screen,x+dx,1.20,z+dz,false,angle);
    for(let i=0;i<3;i++) box(w*.47,.015,.006,mat.screenLine,x+dx-.06,1.28-i*.05,z+dz-.005,false,angle);
  }
  function desk(x,z) {
    box(2.18,.09,1.03,mat.wood,x,.775,z+.37);
    box(2.12,.025,1.0,mat.trim,x,.72,z+.37,false);
    box(.07,.69,.91,mat.frame,x-.98,.36,z+.37);
    box(.47,.68,.87,mat.wood,x+.82,.36,z+.37);
    for(let y=.18;y<.68;y+=.17) {
      box(.43,.014,.015,mat.frame,x+.82,y,z-.075,false);
      box(.14,.035,.025,mat.trim,x+.82,y+.059,z-.092,false);
    }
    box(1.52,.40,.045,mat.wood,x-.14,.46,z+.86);
    monitor(x-.46,z+.60,-.09,true);
    box(.49,.025,.18,mat.black,x-.43,.833,z+.19,false);
    sphere(.05,.021,.083,mat.black,x-.06,.83,z+.19,[0,0,0],false);
    box(.37,.018,.27,mat.silver,x+.48,.83,z+.43,false);
    box(.37,.26,.018,mat.silver,x+.48,.96,z+.56,false);
    box(.34,.23,.012,mat.screen,x+.48,.96,z+.545,false);
    box(.23,.018,.30,mat.paper,x-.68,.834,z-.02,false,.08);
    box(.012,.012,.14,mat.black,x-.53,.852,z-.015,false,.2);
    cyl(.052,.095,mat.ceramic,x+.83,.866,z+.08,false);
  }
  function cabinet(x,z,back) {
    const d=.46,h=back?1.73:.79;
    box(1.82,h,d,mat.wood,x,h/2,z);
    const facing=back?1:-1;
    for(const dx of [-.45,.45]){
      box(.88,.70,.035,mat.wood,x+dx,.38,z+facing*.23);
      box(.038,.15,.055,mat.trim,x+dx+Math.sign(-dx)*.32,.48,z+facing*.265,false);
    }
    if(back){
      for(let y=1.0;y<1.7;y+=.33){
        box(1.73,.04,d,mat.wood,x,y,z,false);
        for(let i=0;i<6;i++) box(.17,.22,.26,mat.folders[i%4],x-.66+i*.23,y+.14,z+.03,false);
      }
    }else{
      box(.28,.26,.22,mat.folders[0],x+.6,.92,z,false);
      box(.34,.06,.24,mat.paper,x-.48,.82,z,false);
    }
  }
  function ceilingLight(x,z,len) {
    box(len,.07,.14,mat.frame,x,2.98,z,false);
    box(len-.07,.025,.11,mat.led,x,2.93,z,false);
  }
  // Stone circulation floor and clean perimeter, with real window openings.
  box(layout.width,.11,layout.depth,mat.stone,layout.centerX,-.065,0,false);
  box(layout.width,.07,.16,mat.frame,layout.centerX,-.035,-FAR_Z,false);
  box(layout.width,.07,.16,mat.frame,layout.centerX,-.035,FAR_Z,false);
  box(.15,2.72,layout.depth,mat.plaster,layout.right,1.36,0,false);
  // Low left-side wall keeps all rooms visible from mobile and overhead views.
  box(.15,1.1,layout.depth,mat.plaster,layout.left,.55,0,false);
  box(layout.width,.74,.16,mat.plaster,layout.centerX,.37,-FAR_Z,false);
  box(layout.width,.44,.16,mat.plaster,layout.centerX,2.98,-FAR_Z,false);
  for(let x=layout.left+.4;x<layout.right-.4;x+=2.15){
    const w = Math.min(2.08,layout.right-x-.05);
    box(w,1.98,.07,mat.window,x+w/2,1.75,-FAR_Z,false);
    box(.055,2.02,.11,mat.mullion,x,1.75,-FAR_Z+.03,false);
    box(w,.045,.11,mat.mullion,x+w/2,1.1,-FAR_Z+.03,false);
  }
  // Fine corridor trim and suspended linear lighting; leave the roof open.
  for(const z of [-WALL_Z+.10,WALL_Z-.10]) box(ROOM_RIGHT-layout.left,.022,.065,mat.trim,(ROOM_RIGHT+layout.left)/2,.012,z,false);
  for(let x=layout.left+2;x<layout.right-1;x+=4.7) ceilingLight(x,0,2.5);

  function privateOffice(x,z) {
    privateOfficeCount++;
    const back=z<0, zFar=back?-FAR_Z:FAR_Z, zw=back?-WALL_Z:WALL_Z,
      x0=x-OFFICE_W/2,x1=x+OFFICE_W/2, door=x+SIDE_WALK;
    box(OFFICE_W-.09,.025,Math.abs(zFar-zw)-.08,mat.woodFloor,x,.008,(zFar+zw)/2,false);
    box(2.8,.025,2.65,mat.rug,x,.03,z+.16,false);
    for(const sx of [x0,x1])sidePartition(sx,zFar,zw);
    doorway(x0,x1,zw,door,back?-1:1);
    desk(x,z); chair(x,z-.42,0,true); chair(x-.65,z+1.47,Math.PI,false);
    const sz=zFar+(back?.37:-.37);
    cabinet(x-1.04,sz,back);
    plant(x1-.58,zFar+(back?.65:-.65),1.0);
    if(back){
      box(.86,.59,.045,mat.frame,x+1.04,1.72,zFar+.11,false);
      box(.76,.49,.050,mat.paper,x+1.04,1.72,zFar+.14,false);
      for(let i=0;i<4;i++) box(.51-(i%2)*.12,.024,.055,mat.folders[i],x+1.04,1.84-i*.08,zFar+.175,false);
    }
    ceilingLight(x,(zFar+zw)/2,2.35);
  }

  // A real ten-seat conference room in the right wing; no department shares it.
  pane(FAR_Z-WALL_Z,WING_LEFT,(-FAR_Z-WALL_Z)/2,false); post(WING_LEFT,-WALL_Z); post(WING_LEFT,-FAR_Z);
  doorway(WING_LEFT,WING_RIGHT,-WALL_Z,MEETING_ENTRY_X,-1);
  box(WING_RIGHT-WING_LEFT-.12,.02,FAR_Z-WALL_Z-.15,mat.rug,(WING_RIGHT+WING_LEFT)/2,.012,(-FAR_Z-WALL_Z)/2,false);
  const tableX=12.16;
  box(6.7,.092,1.95,mat.wood,tableX,.78,MEETING_Z);
  for(const x of [9.63,14.7])box(.52,.72,1.12,mat.frame,x,.36,MEETING_Z);
  for(const [x,z] of conferenceSeats()){
    const sign=z>MEETING_Z?1:-1;
    chair(x,z,sign>0?Math.PI:0,false);
    box(.31,.018,.24,mat.paper,x,.84,MEETING_Z+sign*.69,false);
    cyl(.048,.09,mat.ceramic,x+.24,.874,MEETING_Z+sign*.72,false);
  }
  box(2.5,1.36,.075,mat.screenFrame,tableX,1.9,-9.96);
  box(2.37,1.23,.019,mat.screen,tableX,1.9,-9.905,false);
  plant(16.62,-9.45,1.25); ceilingLight(tableX,MEETING_Z,5.2);
  // Reception / coffee lounge in the front wing, open to the corridor.
  box(WING_RIGHT-WING_LEFT-.16,.018,FAR_Z-WALL_Z-.1,mat.woodFloor,(WING_RIGHT+WING_LEFT)/2,.013,(FAR_Z+WALL_Z)/2,false);
  box(3.05,1.07,.92,mat.wood,14.5,.535,3.65);
  box(3.18,.065,1.06,mat.plaster,14.5,1.085,3.65);
  box(2.65,.10,.02,mat.trim,14.5,.22,3.16);
  box(.56,.38,.045,mat.screenFrame,14.15,1.31,3.8,false);
  box(2.85,.28,.85,mat.sofa,10.85,.35,8.75);
  box(2.85,.55,.18,mat.sofa,10.85,.72,9.12);
  for(const x of [9.48,12.22])box(.20,.31,.83,mat.sofa,x,.52,8.75);
  for(const x of [10.20,11.45])box(.73,.34,.13,mat.navy,x,.67,8.96,false);
  box(1.48,.08,.72,mat.wood,10.85,.50,7.30);
  for(const x of [10.22,11.48])box(.075,.45,.55,mat.frame,x,.25,7.3);
  box(2.65,.78,.57,mat.wood,15.55,.39,9.45);
  box(2.75,.04,.64,mat.plaster,15.55,.80,9.45);
  box(.40,.38,.36,mat.black,15.8,1.0,9.43);
  cyl(.10,.14,mat.ceramic,15.29,.89,9.43,false);
  plant(16.7,7.5,1.3); plant(8.2,9.4,1.15);
  ceilingLight(12.2,5.55,4);

  // Instancing uses one draw per material/shape group, not one per accessory.
  function finish(){
    if(finalized)return;finalized=true;
    for(const {geometry,material,shadow,matrices} of batches.values()){
      const m=new THREE.InstancedMesh(geometry,material,matrices.length);
      matrices.forEach((matrix,i)=>m.setMatrixAt(i,matrix));
      m.instanceMatrix.needsUpdate=true; m.castShadow=shadow; m.receiveShadow=true; m.computeBoundingSphere();
      decorative.add(m);
    }
    batches.clear();
    decorative.userData={objectCount:count,privateOfficeCount};
  }
  return {privateOffice, finish, decorative, seats:conferenceSeats().map(([x,z])=>new THREE.Vector3(x,0,z)), glass:mat.glass};
}
