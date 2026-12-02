import * as THREE from '/three.module.js';

const $ = id => document.getElementById(id);
const state = {
  modelId: '', scene: null, walk: null,
  yaw: 0, pitch: 0, x: 0, y: 0, height: 0, eye: 1.62,
  vy: 0, onGround: true, ghost: false,
  keys: new Set(), ready: false, locked: false, contextOn: true,
};
const STEP_LIMIT = 0.55;
const JUMP_V = 5.4;      // 起跳初速 m/s，最高约 1.2 m，够上大台阶
const GRAVITY = 12;      // m/s²
const AIR_STEP = 0.02;   // 空中横移时允许的落脚高差
const RUN = 5.2, WALK = 2.6;

const canvasHost = $('view');
const renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
renderer.setPixelRatio(Math.min(window.devicePixelRatio, 1.5));
renderer.setSize(window.innerWidth, window.innerHeight);
renderer.toneMapping = THREE.ACESFilmicToneMapping;
renderer.toneMappingExposure = 1;
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFSoftShadowMap;
renderer.shadowMap.autoUpdate = false;   // 几何是静态的，阴影只烘一次
canvasHost.append(renderer.domElement);

const scene = new THREE.Scene();
scene.background = new THREE.Color('#e5e8e0');
const camera = new THREE.PerspectiveCamera(62, window.innerWidth / window.innerHeight, 0.08, 1500);

// 与原版网页模型一致的布光：半球 + 暖阳（投影）+ 环境光
const hemi = new THREE.HemisphereLight('#fff9ed', '#9da994', 2);
scene.add(hemi);
const sun = new THREE.DirectionalLight('#fff6df', 3);
sun.position.set(-80, 160, 30);
sun.castShadow = true;
sun.shadow.mapSize.set(1024, 1024);
Object.assign(sun.shadow.camera, { left: -110, right: 110, top: 140, bottom: -140, near: 0.1, far: 500 });
sun.shadow.bias = -0.0005;
scene.add(sun);
scene.add(new THREE.AmbientLight('#fff', 0.35));

function setStatus(text, done) {
  const el = $('load');
  if (!el) return;
  el.textContent = text;
  el.hidden = false;
  if (done) setTimeout(() => { el.hidden = true; }, 700);
}

const srgbToLinear = c => (c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4));

function hexToRgb(hex) {
  const v = String(hex || '#cccccc').replace('#', '');
  const n = parseInt(v.length === 3 ? v.split('').map(c => c + c).join('') : v, 16);
  // 顶点色按 sRGB 解释再转线性，才能和原版（材质色自动做色彩管理）看起来一致
  return [
    srgbToLinear(((n >> 16) & 255) / 255),
    srgbToLinear(((n >> 8) & 255) / 255),
    srgbToLinear((n & 255) / 255),
  ];
}

function buildMesh(meshes) {
  let tris = 0;
  for (const m of meshes) tris += (m.vertices.length / 3) | 0;
  const pos = new Float32Array(tris * 9);
  const col = new Float32Array(tris * 9);
  let p = 0;
  for (const m of meshes) {
    const [r, g, b] = hexToRgb(m.color);
    const vs = m.vertices;
    for (let i = 0; i + 2 < vs.length; i += 3) {
      for (let k = 0; k < 3; k++) {
        const v = vs[i + k];
        pos[p] = v[0];
        pos[p + 1] = v[2];
        pos[p + 2] = -v[1];
        col[p] = r;
        col[p + 1] = g;
        col[p + 2] = b;
        p += 3;
      }
    }
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  geometry.setAttribute('color', new THREE.BufferAttribute(col, 3));
  geometry.computeVertexNormals();
  geometry.computeBoundingSphere();
  const material = new THREE.MeshStandardMaterial({
    vertexColors: true, roughness: 0.9, metalness: 0.03, side: THREE.DoubleSide,
  });
  const mesh = new THREE.Mesh(geometry, material);
  mesh.castShadow = true;
  mesh.receiveShadow = true;
  return mesh;
}

function buildTransparent(meshes) {
  const groups = new Map();
  for (const m of meshes) {
    const key = `${m.color}|${m.opacity}`;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(m);
  }
  const root = new THREE.Group();
  for (const [key, list] of groups) {
    const [color, opacity] = key.split('|');
    const [r, g, b] = hexToRgb(color);
    let tris = 0;
    for (const m of list) tris += (m.vertices.length / 3) | 0;
    const pos = new Float32Array(tris * 9);
    let p = 0;
    for (const m of list) {
      const vs = m.vertices;
      for (let i = 0; i + 2 < vs.length; i += 3) {
        for (let k = 0; k < 3; k++) {
          const v = vs[i + k];
          pos[p] = v[0];
          pos[p + 1] = v[2];
          pos[p + 2] = -v[1];
          p += 3;
        }
      }
    }
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(pos, 3));
    geometry.computeVertexNormals();
    const material = new THREE.MeshStandardMaterial({
      color: new THREE.Color(r, g, b), roughness: 0.9, metalness: 0.03, transparent: true,
      opacity: Number(opacity) || 0.5, side: THREE.DoubleSide, depthWrite: false,
    });
    root.add(new THREE.Mesh(geometry, material));
  }
  return root;
}

let mainGroup = null, contextGroup = null;

async function loadModel(id) {
  setStatus('正在读取模型…');
  const info = await (await fetch('/api/models')).json();
  const meta = info.models.find(m => m.id === id);
  if (!meta) throw new Error('没有可用模型');
  const title = `${meta.title || meta.id} · 漫步点评`;

  const walkRes = await fetch(`/api/model/${meta.id}/walk`);
  if (!walkRes.ok) throw new Error('漫步数据缺失，请先运行 build_walk.py');
  const walk = await walkRes.json();

  setStatus('正在加载几何…');
  const res = await fetch(`/api/model/${meta.id}/scene`);
  if (!res.ok) throw new Error('模型文件读取失败');
  const data = await res.json();

  setStatus('正在合并网格…');
  await new Promise(r => setTimeout(r, 30));
  const solidOpaque = [];
  const transparent = [];
  const contextMeshes = [];
  for (const m of data.meshes || []) {
    if (!m.vertices || m.vertices.length < 3) continue;
    if (m.role === 'context') { contextMeshes.push(m); continue; }
    if (Number(m.opacity ?? 1) < 0.98) transparent.push(m);
    else solidOpaque.push(m);
  }
  const nextMain = new THREE.Group();
  nextMain.add(buildMesh(solidOpaque));
  if (transparent.length) nextMain.add(buildTransparent(transparent));
  const nextContext = new THREE.Group();
  if (contextMeshes.length) nextContext.add(buildMesh(contextMeshes));
  nextContext.visible = state.contextOn;

  if (mainGroup) scene.remove(mainGroup);
  if (contextGroup) scene.remove(contextGroup);
  mainGroup = nextMain;
  contextGroup = nextContext;
  scene.add(mainGroup, contextGroup);
  state.modelId = meta.id;
  state.walk = walk;
  state.scene = data;
  document.title = title;
  renderer.shadowMap.needsUpdate = true;

  const sp = state.walk.spawn || {};
  state.x = sp.x ?? 0;
  state.y = sp.y ?? 0;
  state.height = sp.height ?? 0;
  state.yaw = sp.yaw ?? 0;
  state.pitch = 0;
  state.eye = sp.eye ?? 1.62;
  state.vy = 0;
  state.onGround = true;
  decodeWalk();
  state.ready = true;
  setStatus('', true);
  buildMinimap();
  $('hint').hidden = false;
}

// ---------- 碰撞与地面 ----------

function cellAt(x, y) {
  const g = state.walk.grid;
  const i = Math.floor((x - g.x0) / g.cell);
  const j = Math.floor((y - g.y0) / g.cell);
  if (i < 0 || j < 0 || i >= g.cols || j >= g.rows) return -1;
  return j * g.cols + i;
}

let wallBytes = null, heights = null, heightOffsets = null;
let wallZ0 = -4, wallDz = 0.25, wallLayers = 64;

function bytesOf(text) {
  const bin = atob(text);
  const buf = new ArrayBuffer(bin.length);
  const view = new Uint8Array(buf);
  for (let i = 0; i < bin.length; i++) view[i] = bin.charCodeAt(i);
  return buf;
}

function decodeWalk() {
  const w = state.walk;
  wallBytes = new Uint8Array(bytesOf(w.walls));
  heightOffsets = new Uint32Array(bytesOf(w.heightOffsets));
  heights = new Int16Array(bytesOf(w.height));
  wallZ0 = w.grid.wallZ0 ?? -4;
  wallDz = w.grid.wallDz ?? 0.25;
  wallLayers = w.grid.wallLayers ?? 64;
}

// 墙体按高度分层记录：只有真正在这个高度上的几何才挡人
function wallAt(idx, z) {
  const layer = Math.floor((z - wallZ0) / wallDz);
  if (layer < 0 || layer >= wallLayers) return false;
  return (wallBytes[idx * 8 + (layer >> 3)] & (1 << (layer & 7))) !== 0;
}

// 胶囊体：脚上 0.55 m（台阶级）到头顶 1.6 m 之间有任何墙就当挡住；
// 低于台阶高度的踢面/门槛不挡，人可以直接迈过去
function blockedAt(idx, feet) {
  for (let z = feet + STEP_LIMIT; z <= feet + 1.6; z += wallDz) {
    if (wallAt(idx, z)) return true;
  }
  return false;
}

// 一个格子可能有多层楼板：默认取脚下能踩到的最高那层（台阶自动抬升），nearest 模式取离脚底最近的一层
function floorNear(idx, feet, limit, nearest = false) {
  let pick = null;
  for (let s = heightOffsets[idx]; s < heightOffsets[idx + 1]; s++) {
    const h = heights[s] / 100;
    if (limit !== null && h - feet > limit) continue;
    if (pick === null) { pick = h; continue; }
    if (nearest) { if (Math.abs(h - feet) < Math.abs(pick - feet)) pick = h; }
    else if (h > pick) pick = h;
  }
  return pick;
}

function hasFloor(idx) {
  return heightOffsets[idx + 1] > heightOffsets[idx];
}

function lowestFloor(idx) {
  const start = heightOffsets[idx];
  return heightOffsets[idx + 1] > start ? heights[start] / 100 : null;
}

// 下落时接住的那一层：不高于脚底的最高楼板
function floorBelow(idx, feet) {
  let pick = null;
  for (let s = heightOffsets[idx]; s < heightOffsets[idx + 1]; s++) {
    const h = heights[s] / 100;
    if (h <= feet + 0.001 && (pick === null || h > pick)) pick = h;
  }
  return pick;
}

function groundAt(x, y, feet = state.height) {
  const idx = cellAt(x, y);
  if (idx < 0) return null;
  return floorNear(idx, feet, null, true);
}

function canStand(x, y, fromHeight, airborne) {
  const idx = cellAt(x, y);
  if (idx < 0) return null;
  if (state.ghost) {
    const h = floorNear(idx, fromHeight, null, true);
    return h === null ? fromHeight : h;
  }
  if (blockedAt(idx, fromHeight)) return null;   // 胶囊体撞墙
  return floorNear(idx, fromHeight, airborne ? AIR_STEP : STEP_LIMIT);
}

// ---------- 视角 ----------

function applyCamera() {
  const eyeY = state.height + state.eye;
  camera.position.set(state.x, eyeY, -state.y);
  const cp = Math.cos(state.pitch);
  camera.lookAt(
    state.x + Math.sin(state.yaw) * cp,
    eyeY + Math.sin(state.pitch),
    -(state.y + Math.cos(state.yaw) * cp)
  );
}

function commitMove(nx, ny, h) {
  state.x = nx; state.y = ny;
  if (state.ghost) { state.height = h; state.vy = 0; state.onGround = true; return; }
  if (!state.onGround) return;
  if (state.height - h > STEP_LIMIT) { state.onGround = false; state.vy = 0; }
  else state.height = h;
}

function tryMove(dx, dy) {
  if (!state.walk) return;
  const air = !state.onGround;
  const nx = state.x + dx, ny = state.y + dy;
  const h = canStand(nx, ny, state.height, air);
  if (h !== null) { commitMove(nx, ny, h); return; }
  const hx = canStand(nx, state.y, state.height, air);
  if (hx !== null) { commitMove(nx, state.y, hx); return; }
  const hy = canStand(state.x, ny, state.height, air);
  if (hy !== null) { commitMove(state.x, ny, hy); }
}

// 关掉穿墙时把人放回脚下最近的地面，否则会直接掉下去
function settleOnGround() {
  const feet = state.height;
  const here = groundAt(state.x, state.y);
  if (here !== null && feet - here <= 2.5) {
    state.height = here; state.vy = 0; state.onGround = true;
    return;
  }
  const g = state.walk.grid;
  const ci = Math.floor((state.x - g.x0) / g.cell);
  const cj = Math.floor((state.y - g.y0) / g.cell);
  let best = null;
  for (let dj = -3; dj <= 3; dj++) {
    for (let di = -3; di <= 3; di++) {
      const x = g.x0 + (ci + di + 0.5) * g.cell;
      const y = g.y0 + (cj + dj + 0.5) * g.cell;
      const h = groundAt(x, y);
      if (h === null || h > feet + 0.05 || feet - h > 2.5) continue;
      const d = di * di + dj * dj;
      if (!best || d < best.d) best = { d, x, y, h };
    }
  }
  if (best) {
    state.x = best.x; state.y = best.y; state.height = best.h;
    state.vy = 0; state.onGround = true;
  }
}

function jump() {
  if (!state.ready || !state.onGround) return;
  state.onGround = false;
  state.vy = JUMP_V;
}

function stepVertical(dt) {
  if (state.onGround) return;
  state.vy -= GRAVITY * dt;
  state.height += state.vy * dt;
  const idx = cellAt(state.x, state.y);
  const g = (idx >= 0) ? floorBelow(idx, state.height) : null;
  if (g !== null && state.vy <= 0 && state.height <= g) {
    state.height = g;
    state.vy = 0;
    state.onGround = true;
  }
}

// ---------- 输入 ----------

const canvas = renderer.domElement;
canvas.tabIndex = 0;
canvas.addEventListener('click', () => {
  if (state.locked) return;
  try {
    const result = canvas.requestPointerLock?.();
    if (result?.catch) result.catch(() => {});
  } catch { /* 指针锁定不可用时退回拖动看四周 */ }
});
document.addEventListener('pointerlockchange', () => {
  state.locked = document.pointerLockElement === canvas;
  $('hint').textContent = state.locked
    ? '鼠标看四周 · W A S D 移动 · 空格 跳 · G 穿墙 · Shift 快走 · F 停下点评 · Esc 释放鼠标'
    : '点击画面开始漫步';
});

let dragging = false, lastX = 0, lastY = 0;
canvas.addEventListener('mousedown', e => { dragging = true; lastX = e.clientX; lastY = e.clientY; });
window.addEventListener('mouseup', () => { dragging = false; });
window.addEventListener('mousemove', e => {
  if (!state.ready) return;
  if (state.locked || dragging) {
    const dx = e.movementX ?? (e.clientX - lastX);
    const dy = e.movementY ?? (e.clientY - lastY);
    lastX = e.clientX; lastY = e.clientY;
    state.yaw += dx * 0.0026;
    state.pitch = Math.max(-1.2, Math.min(1.2, state.pitch - dy * 0.0026));
    applyCamera();
  }
});

window.addEventListener('keydown', e => {
  if (e.target.closest?.('input,textarea,select,[contenteditable]')) return;
  if (e.code === 'KeyF') { e.preventDefault(); window.robot?.stop(); return; }
  if (e.code === 'KeyR') { state.contextOn = !state.contextOn; if (contextGroup) contextGroup.visible = state.contextOn; renderer.shadowMap.needsUpdate = true; return; }
  if (e.code === 'Space') { e.preventDefault(); if (!e.repeat) jump(); return; }
  if (e.code === 'KeyG') {
    state.ghost = !state.ghost;
    state.vy = 0;
    state.onGround = true;
    if (!state.ghost) settleOnGround();
    const chip = $('ghost-chip');
    if (chip) chip.hidden = !state.ghost;
    return;
  }
  state.keys.add(e.code);
});
window.addEventListener('keyup', e => state.keys.delete(e.code));
window.addEventListener('blur', () => state.keys.clear());

window.addEventListener('resize', () => {
  camera.aspect = window.innerWidth / window.innerHeight;
  camera.updateProjectionMatrix();
  renderer.setSize(window.innerWidth, window.innerHeight);
});

// ---------- 小地图 ----------

let mmBase = null;
function buildMinimap() {
  const g = state.walk.grid;
  const c = document.createElement('canvas');
  c.width = g.cols; c.height = g.rows;
  const ctx = c.getContext('2d');
  const img = ctx.createImageData(g.cols, g.rows);
  for (let j = 0; j < g.rows; j++) {
    for (let i = 0; i < g.cols; i++) {
      const idx = j * g.cols + i;
      const o = idx * 4;
      let hasWall = false;
      for (let b = 0; b < 8; b++) if (wallBytes[idx * 8 + b]) { hasWall = true; break; }
      if (hasWall) { img.data[o] = 70; img.data[o + 1] = 78; img.data[o + 2] = 74; img.data[o + 3] = 235; }
      else if (hasFloor(idx)) { img.data[o] = 214; img.data[o + 1] = 222; img.data[o + 2] = 208; img.data[o + 3] = 210; }
    }
  }
  ctx.putImageData(img, 0, 0);
  mmBase = c;
}

function drawMinimap() {
  const el = $('minimap');
  if (!el || !mmBase) return;
  const ctx = el.getContext('2d');
  const g = state.walk.grid;
  ctx.clearRect(0, 0, el.width, el.height);
  ctx.drawImage(mmBase, 0, 0, el.width, el.height);
  const px = ((state.x - g.x0) / g.cell) / g.cols * el.width;
  const py = ((state.y - g.y0) / g.cell) / g.rows * el.height;
  ctx.fillStyle = '#c2452c';
  ctx.beginPath();
  ctx.arc(px, py, 3.6, 0, Math.PI * 2);
  ctx.fill();
  ctx.strokeStyle = '#16302c';
  ctx.lineWidth = 1.4;
  ctx.beginPath();
  ctx.moveTo(px, py);
  ctx.lineTo(px + Math.sin(state.yaw) * 11, py + Math.cos(state.yaw) * 11);
  ctx.stroke();
}

// ---------- 主循环 ----------

let last = performance.now();
function frame(now) {
  requestAnimationFrame(frame);
  const dt = Math.min(0.05, (now - last) / 1000);
  last = now;
  if (state.ready) {
    const k = state.keys;
    let fx = 0, fy = 0;
    if (k.has('KeyW') || k.has('ArrowUp')) fy += 1;
    if (k.has('KeyS') || k.has('ArrowDown')) fy -= 1;
    if (k.has('KeyA') || k.has('ArrowLeft')) fx -= 1;
    if (k.has('KeyD') || k.has('ArrowRight')) fx += 1;
    if (fx || fy) {
      const len = Math.hypot(fx, fy) || 1;
      fx /= len; fy /= len;
      const speed = (k.has('ShiftLeft') || k.has('ShiftRight') ? RUN : WALK) * dt;
      const sin = Math.sin(state.yaw), cos = Math.cos(state.yaw);
      // 前后沿视线方向，左右沿视线右侧
      const dx = (sin * fy + cos * fx) * speed;
      const dy = (cos * fy - sin * fx) * speed;
      tryMove(dx, dy);
    }
    stepVertical(dt);
    applyCamera();
    drawMinimap();
  }
  renderer.render(scene, camera);
}

// ---------- 对外接口（机器人用） ----------

window.walk = {
  state,
  isReady: () => state.ready,
  stop() { /* 没有惯性，停下即静止 */ },
  view: () => ({
    x: +state.x.toFixed(2), y: +state.y.toFixed(2),
    height: +state.height.toFixed(2), yaw: +state.yaw.toFixed(3),
    eye: state.eye,
  }),
  capture(maxW = 1200, maxH = 780) {
    renderer.render(scene, camera);
    const src = renderer.domElement;
    const scale = Math.min(1, maxW / src.width, maxH / src.height);
    const w = Math.max(2, Math.round(src.width * scale));
    const h = Math.max(2, Math.round(src.height * scale));
    const off = document.createElement('canvas');
    off.width = w; off.height = h;
    off.getContext('2d').drawImage(src, 0, 0, w, h);
    return off.toDataURL('image/png').split(',')[1];
  },
  goTo(x, y, yaw) {
    const h = groundAt(x, y);
    if (h === null) return false;
    state.x = x; state.y = y; state.height = h;
    state.vy = 0; state.onGround = true;
    if (yaw !== undefined) state.yaw = yaw;
    applyCamera();
    return true;
  },
};

// ---------- 启动 ----------

// 新导出的版本还没有漫步数据：让服务端现场提取场景并生成碰撞，再轮询等它完成
async function ensureReady(id) {
  const pick = async () => {
    const info = await (await fetch('/api/models')).json();
    return (info.models || []).find(m => m.id === id);
  };
  let meta = await pick();
  if (!meta) throw new Error('没有这个版本');
  if (meta.ready) return;

  setStatus('首次打开这个版本：正在提取场景并生成漫步数据…');
  const { token } = await (await fetch('/api/session')).json();
  const result = await fetch('/api/import', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-AC-Token': token },
    body: JSON.stringify({ id }),
  });
  if (!result.ok) throw new Error((await result.json()).error || '无法导入模型');
  for (let i = 0; i < 300; i++) {
    await new Promise(r => setTimeout(r, 2000));
    meta = await pick();
    if (meta && meta.ready) { setStatus('', true); return; }
    if (meta && meta.error) throw new Error(meta.error);
  }
  throw new Error('生成漫步数据超时');
}

(async () => {
  try {
    const select = $('model-select');
    select.disabled = true;

    // 每次打开都重新扫版本目录，列表由服务端现场生成
    const paint = async keep => {
      const info = await (await fetch('/api/models')).json();
      const list = info.models || [];
      select.replaceChildren(...list.map(m => {
        const date = (m.date || '').replace(/-/g, '.');
        const mark = m.ready ? '' : (m.preparing ? '（正在生成）' : '（待生成）');
        return new Option([date, m.title || m.id].filter(Boolean).join(' · ') + mark, m.id);
      }));
      if (keep && list.some(m => m.id === keep)) select.value = keep;
      return list;
    };

    let list = await paint('');
    if (!list.length) throw new Error('还没有版本：把导出的网页模型放进「版本模型/<版本名>/」，或改 platform.config.json 里的 paths.versions_root，然后刷新');

    // 默认取扫描到的最新版本；没生成过漫步数据的，先在后台生成
    const initial = list[0].id;
    let current = initial;
    select.value = initial;

    select.onchange = async () => {
      const target = select.value;
      if (target === current) return;
      if (!window.robot?.beginModelSwitch()) {
        select.value = current;
        return;
      }
      select.disabled = true;
      try {
        await ensureReady(target);
        await paint(target);
        setStatus('切换模型中…');
        await loadModel(target);
        current = state.modelId;
        select.value = current;
        await window.robot.setModel(current);
      } catch (error) {
        setStatus('切换失败：' + error.message);
        select.value = current;
        setTimeout(() => setStatus('', true), 4000);
      } finally {
        window.robot.endModelSwitch();
        select.disabled = false;
      }
    };

    await ensureReady(initial);
    await paint(initial);
    await loadModel(initial);
    current = state.modelId;
    select.value = current;
    await window.robot?.init(current);
    select.disabled = false;
    applyCamera();
  } catch (error) {
    setStatus('加载失败：' + error.message);
    console.error(error);
  }
})();

requestAnimationFrame(frame);
