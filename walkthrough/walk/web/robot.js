const $ = id => document.getElementById(id);
const panel = $('robot');
const body = $('robot-body');
const toggle = $('robot-toggle');
const feedback = $('robot-feedback');
const countEl = $('robot-count');
const noteEl = $('robot-note');
const sendBtn = $('robot-send');
const shotBtn = $('robot-shot');
const closeBtn = $('robot-close');
const pasteBtn = $('robot-paste');
const exportBtn = $('robot-export');
const shotStrip = $('robot-shot-strip');
const logEl = $('robot-log');

const legacyStorageKey = 'walk.interview.entries.v1';
const draftKey = id => 'walk.interview.entries.v2.' + id;
const draftWrites = new Map();
const modelKey = 'walk.model';

let modelId = '';
let entries = [];
let token = '';
let busy = false;
let currentShot = null;   // {id, image, place}
let collapsed = false;
let switching = false;
const draftText = new Map();
let aiReady = null;

function setFeedback(text) { feedback.textContent = text; }

async function ensureToken(force = false) {
  if (token && !force) return token;
  try {
    const r = await fetch('/api/session');
    if (r.ok) token = (await r.json()).token || '';
  } catch {}
  return token;
}

async function api(path, payload, retried = false) {
  await ensureToken();
  const r = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-AC-Token': token },
    body: JSON.stringify(payload),
  });
  if (r.status === 403 && !retried) {
    await ensureToken(true);
    return api(path, payload, true);
  }
  const data = await r.json();
  if (!r.ok) throw new Error(data.error || '服务暂时不可用。');
  return data;
}

function save() {
  const id = modelId;
  if (!id) return Promise.resolve();
  const snapshot = JSON.stringify(entries);
  try { localStorage.setItem(draftKey(id), snapshot); } catch {}
  const pending = draftWrites.get(id) || Promise.resolve();
  const next = pending.catch(() => {}).then(() =>
    api('/api/draft', { modelId: id, entries: JSON.parse(snapshot) }),
  );
  draftWrites.set(id, next);
  next.catch(() => {}).finally(() => {
    if (draftWrites.get(id) === next) draftWrites.delete(id);
  });
  return next;
}

function iconState() {
  noteEl.disabled = switching;
  sendBtn.disabled = switching || busy || !noteEl.value.trim() || !window.walk?.isReady();
  sendBtn.textContent = busy ? '追问中…' : (currentShot ? '发送' : '记录此处');
  shotBtn.disabled = switching || busy || !window.walk?.isReady();
  if (pasteBtn) pasteBtn.disabled = switching || busy;
  closeBtn.disabled = switching || busy || !currentShot;
  exportBtn.disabled = switching || busy || !entries.length;
  countEl.textContent = entries.length ? `${entries.length} 条` : '';
  $('robot-clear').hidden = !entries.length;
  $('robot-clear').disabled = switching || busy;
  $('robot-reset').disabled = switching || busy;
}

function paint() {
  if (!entries.length) { logEl.innerHTML = ''; return; }
  const frag = document.createDocumentFragment();
  for (const e of entries) {
    const row = document.createElement('div');
    row.className = 'r-turn ' + (e.role === 'ai' ? 'ai' : 'user');
    const label = document.createElement('span');
    label.className = 'r-label';
    label.textContent = e.role === 'ai' ? 'AI 追问' : '你';
    const text = document.createElement('div');
    text.textContent = e.text;
    row.append(label, text);
    if (e.role === 'user' && e.awaiting && aiReady !== false) {
      const retry = document.createElement('button');
      retry.className = 'r-retry';
      retry.textContent = '重试 AI';
      retry.onclick = () => ask(e);
      row.append(retry);
    }
    if (e.role === 'ai' && e.alts && e.alts.length) {
      const swap = document.createElement('button');
      swap.className = 'r-retry';
      const votes = (e.votes || []).map(v => v.score).join(' : ');
      swap.textContent = '换个问法';
      swap.title = votes ? `双模型评分 ${votes}` : '换用另一句候选追问';
      swap.onclick = () => {
        if (switching || busy) return;
        const next = e.alts.shift();
        e.alts.push(e.text);
        e.text = next;
        save();
        paint();
      };
      row.append(swap);
    }
    frag.append(row);
  }
  logEl.replaceChildren(frag);
  logEl.scrollTop = logEl.scrollHeight;
}

function setShot(shot) {
  currentShot = shot;
  if (!shot) {
    shotStrip.hidden = true;
    shotStrip.innerHTML = '';
  } else {
    shotStrip.hidden = false;
    shotStrip.innerHTML = `<img alt="当前视点" src="data:image/png;base64,${shot.image}">`;
  }
  iconState();
}

function takeShot() {
  if (!window.walk?.isReady()) return null;
  const image = window.walk.capture();
  const place = window.walk.view();
  return { id: crypto.randomUUID(), image, place };
}

async function ask(record) {
  if (busy || switching || !entries.includes(record)) return;
  busy = true;
  iconState();
  paint();
  setFeedback('AI 正在看这个视角…');
  try {
    const before = entries.indexOf(record);
    const history = entries.slice(0, before)
      .filter(x => x.shotId === record.shotId)
      .map(({ role, text }) => ({ role, text }));
    const wantOrientation = !record.orientation;
    // 此前停留过的点：让追问能跨视点对照，而不是每站重新开始
    const earlier = [];
    const earlierImages = [];
    for (const x of entries) {
      if (x.role !== 'user' || !x.image || x.shotId === record.shotId) continue;
      earlier.push({ note: x.text, orientation: x.orientation || '' });
      earlierImages.push({ image: x.image, note: x.text, orientation: x.orientation || '' });
    }
    const result = await api('/api/ask', {
      note: record.text, image: record.image, history, wantOrientation,
      earlier, earlierImages: earlierImages.slice(-2),
    });
    record.awaiting = false;
    if (wantOrientation && result.orientation) record.orientation = result.orientation;
    entries.splice(entries.indexOf(record) + 1, 0, {
      role: 'ai', text: result.question, shotId: record.shotId,
      alts: result.alternatives || [], votes: result.votes || [],
      time: new Date().toISOString(),
    });
    setFeedback('可以在同一视点接着说，或按 F 换个地方。');
    save();
  } catch (error) {
    record.awaiting = true;
    setFeedback(error.message || '点评已保留，可重试。');
    save();
  } finally {
    busy = false;
    iconState();
    paint();
  }
}

function submitNote() {
  const text = noteEl.value.trim();
  if (switching || busy || !text) return;
  if (!currentShot) {
    const shot = takeShot();
    if (!shot) { setFeedback('模型还在加载。'); return; }
    setShot(shot);
  }
  const record = {
    role: 'user', text, image: currentShot.image, place: currentShot.place,
    shotId: currentShot.id, source: currentShot.source || 'model',
    orientation: '', time: new Date().toISOString(), awaiting: true,
  };
  entries.push(record);
  noteEl.value = '';
  save();
  if (aiReady === false) {
    paint();
    iconState();
    setFeedback('点评已记录，可以直接导出。');
  } else {
    ask(record);
  }
}

// 按 F 或点「记录此处」：锁住当前视角，等你说一句
function stop() {
  if (switching || busy || !window.walk?.isReady()) return;
  const shot = takeShot();
  setShot(shot);
  setFeedback('已记录这个视角。说一句你此刻的感觉。');
  noteEl.focus();
  expand();
}

// 外部截图：从剪贴板贴进来的图（SU 截图、别处截的图都行），只带图、不记位置
function blobToPngB64(blob) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(blob);
    const img = new Image();
    img.onload = () => {
      const canvas = document.createElement('canvas');
      canvas.width = img.naturalWidth;
      canvas.height = img.naturalHeight;
      canvas.getContext('2d').drawImage(img, 0, 0);
      URL.revokeObjectURL(url);
      resolve(canvas.toDataURL('image/png').split(',')[1]);
    };
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error('图片读取失败')); };
    img.src = url;
  });
}

async function useExternalShot(blob, id = modelId) {
  const image = await blobToPngB64(blob);
  if (switching || busy || modelId !== id) return;
  setShot({ id: crypto.randomUUID(), image, place: null, source: 'external' });
  setFeedback('已贴入外部截图，写一句点评就行 —— 这条只存图，不记位置。');
  expand();
  noteEl.focus();
}

window.addEventListener('paste', async e => {
  if (switching || busy) return;
  const items = [...((e.clipboardData && e.clipboardData.items) || [])];
  const hit = items.find(item => item.type && item.type.startsWith('image/'));
  if (!hit) return;
  e.preventDefault();
  const file = hit.getAsFile();
  if (!file) return;
  try {
    await useExternalShot(file);
  } catch {
    setFeedback('剪贴板里的图片读不出来。');
  }
});

if (pasteBtn) {
  pasteBtn.onclick = async () => {
    if (switching || busy) return;
    const id = modelId;
    try {
      const items = await navigator.clipboard.read();
      for (const item of items) {
        const type = (item.types || []).find(t => t.startsWith('image/'));
        if (type) { await useExternalShot(await item.getType(type), id); return; }
      }
      setFeedback('剪贴板里没有图片。先复制一张截图再点。');
    } catch {
      noteEl.focus();
      setFeedback('浏览器没给读剪贴板权限：在输入框里直接按 Ctrl+V 粘贴截图。');
    }
  };
}

function expand() {
  if (collapsed) {
    collapsed = false;
    panel.classList.remove('collapsed');
    toggle.setAttribute('aria-expanded', 'true');
  }
}

toggle.onclick = () => {
  collapsed = !collapsed;
  panel.classList.toggle('collapsed', collapsed);
  toggle.setAttribute('aria-expanded', String(!collapsed));
};

sendBtn.onclick = submitNote;
shotBtn.onclick = stop;
noteEl.addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); submitNote(); }
});
noteEl.oninput = iconState;

$('robot-reset').onclick = stop;

// 结束当前这个视点：截图和草稿框收起，已有的记录全部保留，可以接着走到下一个点
closeBtn.onclick = () => {
  if (switching || busy || !currentShot) return;
  setShot(null);
  noteEl.value = '';
  setFeedback('已结束这个视点，记录都保留。走过去按 F 记录下一个点。');
  iconState();
};

$('robot-clear').onclick = async () => {
  if (!entries.length || busy || switching) return;
  if (!confirm(`清空这 ${entries.length} 条记录？已导出的文件不受影响。`)) return;
  entries = [];
  save();
  setShot(null);
  paint();
  iconState();
  setFeedback('已清空，可以重新开始。');
};

exportBtn.onclick = async () => {
  if (!entries.length || busy || switching) return;
  busy = true;
  iconState();
  try {
    const info = await (await fetch('/api/models')).json();
    const meta = (info.models || []).find(m => m.id === modelId);
    const points = new Set(entries.filter(e => e.role === 'user' && e.image).map(e => e.shotId)).size;
    if (!confirm(`把 ${points} 个点位的点评导出到「${meta?.title || modelId}」的版本文件夹？`)) return;
    setFeedback('正在导出…');
    const result = await api('/api/export', { entries, modelId });
    entries = [];
    await save().catch(() => {});
    paint();
    iconState();
    setFeedback(`已导出 ${result.exported} 个点位 → ${result.imagesDir}`);
  } catch (error) {
    setFeedback(error.message || '导出失败，记录仍保留。');
  } finally {
    busy = false;
    iconState();
  }
};

async function refreshStatus() {
  try {
    const s = await (await fetch('/api/status')).json();
    const changed = aiReady !== s.ready;
    aiReady = s.ready;
    if (changed) paint();
    const el = $('ai-status');
    el.dataset.ready = s.ready;
    el.textContent = s.ready ? `AI 就绪 · ${s.model}` : 'AI 未配置';
  } catch {
    $('ai-status').textContent = '服务未连接';
  }
}

async function restoreDraft(id) {
  try {
    const local = localStorage.getItem(draftKey(id));
    if (local !== null) return JSON.parse(local);
    const legacy = localStorage.getItem(legacyStorageKey);
    if (legacy && localStorage.getItem(modelKey) === id) {
      localStorage.setItem(draftKey(id), legacy);
      localStorage.removeItem(legacyStorageKey);
      return JSON.parse(legacy);
    }
  } catch {}
  try {
    const response = await fetch('/api/draft?modelId=' + encodeURIComponent(id));
    const draft = await response.json();
    if (response.ok && Array.isArray(draft.entries)) return draft.entries;
  } catch {}
  return [];
}

window.robot = {
  async init(id) {
    await window.robot.setModel(id);
    await initialStatus;
  },
  beginModelSwitch() {
    if (busy || switching) {
      setFeedback('请等当前操作完成再切换模型。');
      return false;
    }
    switching = true;
    iconState();
    return true;
  },
  endModelSwitch() {
    switching = false;
    iconState();
  },
  async setModel(id) {
    if (id === modelId) return;
    switching = true;
    if (modelId) draftText.set(modelId, noteEl.value);
    setShot(null);
    entries = [];
    modelId = id;
    noteEl.value = draftText.get(id) || '';
    paint();
    const restored = await restoreDraft(id);
    entries = Array.isArray(restored) ? restored : [];
    try { localStorage.setItem(modelKey, id); } catch {}
    setFeedback(entries.length ? '已恢复这个版本的点评。' : '');
    paint();
    window.robot.endModelSwitch();
  },
  stop,
};
paint();
iconState();
const initialStatus = refreshStatus();
setInterval(refreshStatus, 20000);
