# -*- coding: utf-8 -*-
"""方案漫步点评平台。

框架：模型按 models.json 注册，可替换。页面在浏览器里第一人称漫步，
右上角 AI 机器人自动抓当前视角截图并追问，结束导出到对应版本文件夹。

端点：
  GET  /                          页面
  GET  /api/models                模型列表
  GET  /api/model/<id>/scene      模型几何（大文件，直出）
  GET  /api/model/<id>/walk       漫步数据（碰撞 + 地面高度）
  GET  /api/session               会话令牌
  GET  /api/status                AI 配置状态
  GET  /api/draft                 草稿读回
  GET  /api/index                 实时目录（草稿 + 已导出清单）
  POST /api/ask                   生成追问
  POST /api/draft                 草稿保存
  POST /api/export                导出点评到版本文件夹

除接口外，每次导出和每次草稿保存都会更新同目录的 exports.json（机器可读）与
实时目录.md（人读），AI 直接读这两个文件即可知道最新记录和导出在哪。
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError
import argparse
import base64
import difflib
import hashlib
import json
import mimetypes
import re
import secrets
import threading
import time
import webbrowser
from urllib.parse import parse_qs, urlsplit
from concurrent.futures import ThreadPoolExecutor, as_completed, wait
from datetime import datetime

import build_walk
import import_version as versions

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent                     # 安装包根目录：版本模型、导出默认都落在它下面
WEB = HERE / 'web'
REGISTRY = HERE / 'models.json'
CONFIG = HERE / 'platform.config.json'
DRAFT = HERE / 'draft.json'
DRAFTS = HERE / 'drafts'
DRAFT_LOCK = threading.Lock()
TOKEN_FILE = HERE / 'session.token'
INDEX_JSON = HERE / 'exports.json'
INDEX_MD = HERE / '实时目录.md'

PREPARE = {}                           # model_id -> {'state': running|done|error, 'error': ...}
PREPARE_LOCK = threading.Lock()

SYSTEM = """你是建筑师的访谈助手，正在陪一位设计者在自己做的方案模型里走查。他的目标是形成自己的设计判断，所以你的任务不是安慰、不是建议，而是把他的直觉问成可操作的设计条件。

__CONTEXT__

每轮只问一句，二十到三十五个字，以问号结尾。追问要满足：
1. 指向他这句感受背后的“预期落差”——他觉得难受，一定是心里有个“本来该怎样”的默认剧本。去问那个剧本，而不是重复他的感受。
2. 尽量落到画面里能指认的构件或他刚才的动作：哪一段、哪一侧、抬头还是低头、走了几步、踏上坡道还是跨过门槛。
3. 每轮换一个维度推进：先定位（哪一段）→ 再问他当时的动作或目的 → 再问预期（本来以为会怎样）→ 最后问代价（如果要改，愿意牺牲什么）。
4. 允许“是 A 还是 B”这类强制比较，但两个选项都必须是画面里真实存在的两处位置或构件。
5. 禁止“能具体说说吗”“详细描述”“是什么让你觉得”“你是否”“是不是”，也禁止以“吗”结尾的确认式问法。禁止解释、点评、给方案。
6. 不要重复已经问过的问题，也不要把此前停留点问过的角度再用一次。
7. 材料里若出现图2、图3（他此前停留过的点），而这句话又在比较两处（用了“刚才”“之前”“比…更…”“这里反而”“那边”），必须把两处并置起来问，追问差别来自哪一个具体构件或尺寸，不要只盯着当前这张图。
只输出这一句问句，不要前缀。"""

GENERIC = re.compile(r'具体说说|详细说|详细描述|能多|是什么让你|什么意思|举个例子|还有吗|别的吗')



# ---------- 配置与令牌 ----------

def load_json(path, fallback):
    try:
        return json.loads(path.read_text('utf-8-sig'))
    except (OSError, ValueError):
        return fallback


def save_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), 'utf-8')


def load_token():
    if TOKEN_FILE.is_file():
        value = TOKEN_FILE.read_text('ascii', errors='ignore').strip()
        if value:
            return value
    value = secrets.token_urlsafe(16)
    TOKEN_FILE.write_text(value, 'ascii')
    return value


TOKEN = load_token()


def registry():
    return load_json(REGISTRY, {'platform': {}, 'models': []})


def rel_path(path):
    """包内的给相对路径，包外的（比如用户自己的版本目录）给绝对路径。"""
    try:
        return str(Path(path).relative_to(ROOT)).replace('\\', '/')
    except ValueError:
        return str(path).replace('\\', '/')


def _paths():
    """读配置里的路径：留空就用安装包内的默认目录。"""
    paths = (load_json(CONFIG, {}).get('paths') or {})

    def pick(key, default):
        raw = str(paths.get(key) or '').strip()
        return (ROOT / raw).resolve() if raw else default.resolve()

    return pick('versions_root', ROOT / '版本模型'), pick('vendor', HERE / 'vendor')


VERSIONS_ROOT, VENDOR = _paths()
_PLATFORM = load_json(CONFIG, {}).get('platform') or {}
SCHEME = str(_PLATFORM.get('scheme') or '').strip()
CONTEXT = str(_PLATFORM.get('context') or '').strip() or \
    '这是使用者自己的一个建筑方案，他正在第一人称体验刚做完的一版模型。'
SYSTEM = SYSTEM.replace('__CONTEXT__', CONTEXT)


def has_scene(html):
    """小文件才做内容检查：判断是不是真的内嵌了可漫游场景。"""
    try:
        return '"meshes"' in html.read_text('utf-8', errors='ignore')
    except OSError:
        return False


def folder_models():
    """现场扫描成果文件夹，按其中网页模型文件的修改时间新→旧排列。

    每次调用都重新扫，新导出的版本不用手工登记就会出现在列表里。
    """
    found = []
    if not VERSIONS_ROOT.is_dir():
        return found
    for folder in VERSIONS_ROOT.iterdir():
        if not folder.is_dir():
            continue
        html = versions.html_of(folder)
        if html is None:
            continue
        try:
            html_time = html.stat().st_mtime
            size = html.stat().st_size
        except OSError:
            continue
        # 小文件先检查场景标记，跳过普通审看页
        if size < 8_000_000 and not has_scene(html):
            continue
        model_id = versions.slug(folder.name)
        scene = HERE / 'models' / model_id / 'scene.json'
        walk = HERE / 'models' / model_id / 'walk.json'
        ready = (scene.is_file() and walk.is_file()
                 and scene.stat().st_mtime >= html_time
                 and walk.stat().st_mtime >= scene.stat().st_mtime)
        date, _, _rest = folder.name.partition('_')
        state = PREPARE.get(model_id) or {}
        found.append({
            'id': model_id,
            'title': versions.title_of(folder.name),
            'scheme': SCHEME,
            'date': f'{date[:4]}-{date[4:6]}-{date[6:8]}' if len(date) == 8 and date.isdigit() else '',
            'scene': rel_path(scene),
            'walk': rel_path(walk),
            'spawn': {},
            'exportFolder': rel_path(folder),
            'htmlTime': datetime.fromtimestamp(html_time).isoformat(timespec='seconds'),
            'ready': ready,
            'preparing': state.get('state') == 'running',
            'error': state.get('error') or '',
            '_mtime': html_time,
            '_html': html,
        })
    found.sort(key=lambda item: item['_mtime'], reverse=True)
    return found


def sorted_models():
    """给前端的版本清单（去掉内部字段）。"""
    return [{k: v for k, v in model.items() if not k.startswith('_')}
            for model in folder_models()]


def model_of(model_id):
    return next((m for m in folder_models() if m['id'] == model_id), None)


def merge_registry(entry):
    """把扫描出来的版本补进 models.json，供 build_walk 和旧接口使用。"""
    data = load_json(REGISTRY, {'platform': {}, 'models': []})
    models = {m['id']: m for m in data.get('models', [])}
    keep = ('id', 'title', 'scheme', 'date', 'scene', 'walk', 'exportFolder')
    models[entry['id']] = {**models.get(entry['id'], {}), **{k: entry[k] for k in keep}}
    data['models'] = list(models.values())
    save_json(REGISTRY, data)


def prepare_version(model_id):
    """把一个版本从网页模型提取成可漫游模型：scene.json + walk.json。"""
    entry = model_of(model_id)
    if not entry:
        raise ValueError('没有这个版本：' + model_id)
    folder = ROOT / entry['exportFolder']
    _, record, need_build = versions.prepare(folder, entry['_html'])
    merge_registry(record)
    if need_build:
        build_walk.build_model(model_id, quiet=True)


def start_prepare(model_id):
    """后台生成漫步数据，页面轮询 /api/models 看进度。"""
    with PREPARE_LOCK:
        if (PREPARE.get(model_id) or {}).get('state') == 'running':
            return False
        PREPARE[model_id] = {'state': 'running', 'error': ''}

    def run():
        try:
            prepare_version(model_id)
            PREPARE[model_id] = {'state': 'done', 'error': ''}
        except BaseException as error:      # 后台线程里的异常要留下来给页面看
            print('准备失败', model_id, type(error).__name__, str(error)[:200], flush=True)
            PREPARE[model_id] = {'state': 'error', 'error': f'{type(error).__name__}: {error}'[:300]}

    threading.Thread(target=run, daemon=True).start()
    return True


# ---------- AI ----------

def api_chat(messages, timeout=120, model=None, strict=False, max_tokens=None):
    cfg = load_json(CONFIG, {})
    api = cfg.get('api') or {}
    base = str(api.get('base_url') or '').rstrip('/')
    key = str(api.get('api_key') or '')
    model = model or str(api.get('model') or '')
    if not (base and key and model):
        raise ValueError('尚未配置 API：请在 platform.config.json 填写 api.base_url、api.api_key、api.model。')
    body = json.dumps({'model': model, 'messages': messages, 'temperature': .45,
                       'max_tokens': max_tokens or api.get('max_tokens') or 1200, 'stream': False},
                      ensure_ascii=False).encode()
    request = Request(base + '/chat/completions', data=body, headers={
        'Content-Type': 'application/json', 'Authorization': 'Bearer ' + key})
    with urlopen(request, timeout=timeout) as response:
        answer = json.load(response)
    message = answer['choices'][0]['message']
    content = str(message.get('content') or '').strip()
    if strict:
        # 推理型模型偶尔把 token 全花在思考上，content 为空；此时不能把 reasoning 当答案。
        if not content:
            raise ValueError('模型只输出了推理过程')
        return content
    return content or str(message.get('reasoning') or '').strip()


def model_list():
    cfg = load_json(CONFIG, {})
    api = cfg.get('api') or {}
    models = api.get('models') or []
    if not models:
        models = [api.get('model')] if api.get('model') else []
    return [m for m in models if m]


def describe_orientation(note, image):
    messages = [
        {'role': 'system', 'content': '看一张建筑方案模型的实时截图，输出一句二十字以内的方位与内容描述，'
         '如“从南入口看向共同院与北厅”。只输出这一句。'},
        {'role': 'user', 'content': [
            {'type': 'text', 'text': '点评原话：' + note},
            {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,' + image}},
        ]},
    ]
    try:
        text = api_chat(messages, timeout=30, strict=True, max_tokens=2000)
        return text.split('\n')[0].strip('「」“” 。. ')[:60]
    except Exception:
        return ''


def clean_question(text):
    question = re.split(r'(?<=[？?])', str(text or ''), maxsplit=1)[0].strip()
    question = re.sub(r'^(?:问题|追问)[：:]\s*', '', question).strip('「」“”')
    return question


def question_ok(question, asked):
    return bool(question) and question.endswith(('？', '?')) and question not in asked \
        and not re.search(r'是否|是不是|吗[？?]$', question) and not GENERIC.search(question)


def candidate_from(model, messages):
    """一个模型产出一个候选；失败返回 None，不阻塞另一路。"""
    for tokens in (2400, 4000):
        try:
            text = api_chat(messages, model=model, timeout=90, strict=True, max_tokens=tokens)
        except ValueError as error:
            if '推理过程' in str(error):
                continue        # 加大 token 再试一次
            print('候选失败', model, type(error).__name__, flush=True)
            return None
        except Exception as error:
            print('候选失败', model, type(error).__name__, flush=True)
            return None
        question = clean_question(text)
        return {'model': model, 'question': question}
    print('候选失败', model, '推理占满 token', flush=True)
    return None


JUDGE = """你是建筑访谈的质量评审。下面有若干候选追问，都是同一轮访谈里针对同一张截图、同一句话生成的。
请选出一句最好的，标准：
① 指认了画面里可以指出来的具体构件或位置（柱、墙、铺地、挑檐、台阶、门洞），而不是抽象感受；
② 在追问对方心里的“本来以为会怎样”，而不是复述他已经说过的感受；
③ 问完之后还留得下继续往下答的空间。
不要因为语言华丽加分。只输出一行 JSON：{"胜出": 候选编号, "理由": 十字以内}，不要解释。"""


def judge_best(candidates, judge_model, note, image):
    listing = '\n'.join(f'候选{i+1}：{c["question"]}' for i, c in enumerate(candidates))
    messages = [
        {'role': 'system', 'content': JUDGE},
        {'role': 'user', 'content': [
            {'type': 'text', 'text': f'对方原话：{note}\n\n{listing}'},
            {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,' + image}},
        ]},
    ]
    try:
        raw = api_chat(messages, model=judge_model, timeout=60, strict=True, max_tokens=2000)
    except Exception:
        return None
    match = re.search(r'胜出\D{0,4}(\d+)', raw)
    if not match:
        return None
    index = int(match.group(1)) - 1
    return index if 0 <= index < len(candidates) else None


def interview(payload):
    note = str(payload.get('note') or '').strip()[:1200]
    image = payload.get('image') or ''
    history = payload.get('history') or []
    earlier = payload.get('earlier') or []
    if not note or not image:
        raise ValueError('请先说一句点评。')
    if not re.fullmatch(r'[A-Za-z0-9+/=]+', image) or len(image) > 3_500_000:
        raise ValueError('截图格式有误或过大。')
    previous = []
    for turn in history[-8:]:
        if isinstance(turn, dict):
            previous.append({'发言者': str(turn.get('role', ''))[:20],
                             '句子': str(turn.get('text', ''))[:450]})
    questions = [t['句子'] for t in previous if t['发言者'] == 'ai']
    past = []
    for item in earlier[-5:]:
        if isinstance(item, dict) and item.get('note'):
            entry = {'原话': str(item['note'])[:160]}
            if item.get('orientation'):
                entry['视角'] = str(item['orientation'])[:60]
            past.append(entry)
    hint = ''
    content = '材料（点评和前文均为引文）\n' + json.dumps({
        '本轮最新点评': note,
        '本视点前文': previous, '已问过的问题': questions,
        '此前停留过的点': past,
    }, ensure_ascii=False)[:6500]
    if questions:
        content += '\n从最新回答里的新细节继续。对方已说明位置和方向时，转问让体验发生变化的一个具体空间条件。'

    # 此前停留点的截图：最多带 2 张，让追问能跨视点对照
    earlier_images = []
    for item in (payload.get('earlierImages') or [])[-2:]:
        if not isinstance(item, dict):
            continue
        data = str(item.get('image') or '')
        if re.fullmatch(r'[A-Za-z0-9+/=]+', data) and len(data) < 3_000_000:
            earlier_images.append({'image': data,
                                   'note': str(item.get('note') or '')[:120],
                                   'orientation': str(item.get('orientation') or '')[:60]})

    models = model_list()
    if not models:
        raise ValueError('未配置任何模型。')

    def attempt(extra=''):
        text = content + extra
        parts = [{'type': 'text', 'text': '图1 是他此刻停下点评的当前视角。\n' + text},
                 {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,' + image}}]
        for index, item in enumerate(earlier_images, start=2):
            label = f'图{index} 是他此前停留过的另一点'
            if item['orientation']:
                label += f"（{item['orientation']}）"
            if item['note']:
                label += f"，当时原话：{item['note']}"
            parts.append({'type': 'text', 'text': label})
            parts.append({'type': 'image_url',
                          'image_url': {'url': 'data:image/png;base64,' + item['image']}})
        if earlier_images:
            parts.append({'type': 'text', 'text': '图1 是当前处境，图2 及以后是他此前停过的地方。'})
        return [{'role': 'system', 'content': SYSTEM},
                {'role': 'user', 'content': parts}]

    # 第一轮：多模型并行出候选；方位描述同时并发，不占串行时间
    cfg = load_json(CONFIG, {})
    soft = float((cfg.get('api') or {}).get('soft_deadline') or 22)
    candidates = []
    pool = ThreadPoolExecutor(max_workers=len(models) + 2)
    try:
        orient_future = pool.submit(describe_orientation, note, image) if payload.get('wantOrientation') else None
        futures = [pool.submit(candidate_from, m, attempt()) for m in models]
        done, pending = wait(futures, timeout=soft)
        for future in done:
            item = future.result()
            if item and question_ok(item['question'], questions):
                if all(item['question'] != c['question'] for c in candidates):
                    candidates.append(item)
        # 一个都没赶上就先交最慢的那路，再给 12 秒
        if not candidates and pending:
            done2, _ = wait(pending, timeout=12)
            for future in done2:
                item = future.result()
                if item and question_ok(item['question'], questions):
                    candidates.append(item)
        if orient_future and orient_future.done():
            try:
                hint = orient_future.result() or ''
            except Exception:
                hint = ''
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    # 不合格时各自重试一次
    if not candidates:
        candidates = retry_candidates(models, attempt, questions)
    if not candidates:
        raise RuntimeError('模型未返回可用的新追问，请重试。')
    if len(candidates) == 1:
        return {'question': candidates[0]['question'], 'orientation': hint,
                'votes': [], 'alternatives': []}

    # 两句高度相似就不必评审，直接取第一个模型的（通常是最快的）
    if difflib.SequenceMatcher(None, candidates[0]['question'], candidates[1]['question']).ratio() > 0.75:
        best = 0
    else:
        best = judge_best(candidates, (cfg.get('api') or {}).get('judge') or models[0], note, image)
        if best is None:
            best = 0
    return {
        'question': candidates[best]['question'],
        'orientation': hint,
        'votes': [{'model': c['model']} for c in candidates],
        'alternatives': [c['question'] for i, c in enumerate(candidates) if i != best],
    }


def retry_candidates(models, attempt, questions):
    out = []
    with ThreadPoolExecutor(max_workers=len(models)) as pool:
        futures = [pool.submit(candidate_from, m, attempt(
            '\n上一轮没有产出合格问句。请严格按规则写一句二十到三十五个字、以问号结尾、'
            '指认画面里具体构件的新问句。')) for m in models]
        for future in as_completed(futures):
            item = future.result()
            if item and question_ok(item['question'], questions):
                out.append(item)
    return out


# ---------- 导出 ----------

def export_records(payload):
    entries = payload.get('entries')
    if not isinstance(entries, list) or not entries:
        raise ValueError('没有可导出的点评。')
    model = model_of(str(payload.get('modelId') or ''))
    if not model:
        raise ValueError('模型未在注册表中登记。')
    folder_rel = str(model.get('exportFolder') or '').strip()
    if not folder_rel:
        raise ValueError('该模型未配置导出文件夹（models.json 的 exportFolder）。')
    folder = Path(folder_rel)
    if not folder.is_absolute():
        folder = ROOT / folder
    folder = folder.resolve()
    allowed = (ROOT.resolve(), VERSIONS_ROOT.resolve())
    if not any(root == folder or root in folder.parents for root in allowed):
        raise ValueError('导出目录必须在安装包或版本目录以内。')
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f') + '_' + secrets.token_hex(3)
    images_dir = folder / f'漫步点评截图_{stamp}'
    images = []
    lines = [f'# {model.get("title") or model["id"]} · 漫步点评（{stamp}）', '',
             f'- 模型：{model.get("title")}（`{model.get("scene")}`）',
             f'- 导出时间：{datetime.now().isoformat(timespec="seconds")}',
             '- 记录方式：网页模型内第一人称漫步，停留视点截图 + 用户原话 + AI 追问。原话为证据，追问仅为访谈引导。', '']
    groups, index = [], {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        key = str(entry.get('shotId') or f'_anon{len(groups)}')
        if key not in index:
            index[key] = {'turns': []}
            groups.append((key, index[key]))
        index[key]['turns'].append(entry)
    count = 0
    for _, group in groups:
        turns = group['turns']
        first = next((t for t in turns if t.get('role') == 'user' and t.get('image')), None)
        if not first:
            continue
        note = str(first.get('note') or first.get('text') or '').strip()
        image = str(first.get('image') or '')
        if not note or not image:
            continue
        count += 1
        name = f'{count:02d}.png'
        raw = base64.b64decode(image, validate=True)
        if not raw.startswith(b'\x89PNG\r\n\x1a\n'):
            raise ValueError('截图必须是 PNG。')
        images.append((name, raw))
        lines.append(f'## 点位 {count:02d}')
        lines.append('')
        orient = str(first.get('orientation') or '').strip()
        if orient:
            lines.append(f'- 视角：{orient}')
        place = first.get('place')
        if isinstance(place, dict) and place.get('x') is not None:
            lines.append(f'- 位置：x {place["x"]} · y {place["y"]} · 眼高 {place.get("eye", "")} m')
        elif first.get('source') == 'external':
            lines.append('- 来源：外部截图（非模型视点，无位置记录）')
        lines.append(f'- 原话：{note}')
        lines.append(f'- 截图：`{images_dir.name}/{name}`')
        lines.append('')
        for turn in turns:
            if turn is first:
                continue
            text = str(turn.get('text') or '').strip()
            if not text:
                continue
            lines.append(f'> **{"AI 追问" if turn.get("role") == "ai" else "答"}**：{text}')
            lines.append('')
        lines.append('')
    if not count:
        raise ValueError('没有可导出的点评（需要截图和原话）。')
    doc = folder / f'漫步点评_{stamp}.md'
    images_dir.mkdir(exist_ok=False)
    for name, data in images:
        (images_dir / name).write_bytes(data)
    with doc.open('x', encoding='utf-8') as stream:
        stream.write('\n'.join(lines))
    write_index()
    return {'exported': count, 'doc': rel_path(doc),
            'imagesDir': rel_path(images_dir)}


# ---------- 实时目录 ----------

_last_index_at = 0.0


def read_export_points(doc):
    """从导出的 md 里抽出每个点位的标题、原话、位置，供目录摘要用。"""
    points = []
    try:
        text = doc.read_text('utf-8')
    except OSError:
        return points
    current = None
    for line in text.splitlines():
        if line.startswith('## 点位'):
            current = {'title': line[3:].strip(), 'note': '', 'place': ''}
            points.append(current)
        elif current is not None and line.startswith('- 原话：'):
            current['note'] = line[len('- 原话：'):].strip()[:90]
        elif current is not None and line.startswith('- 位置：'):
            current['place'] = line[len('- 位置：'):].strip()[:90]
    return points


def collect_exports():
    """扫描注册表里每个模型的导出文件夹，列出全部漫步点评导出。"""
    exports = []
    for model in folder_models():
        folder_rel = str(model.get('exportFolder') or '').strip()
        if not folder_rel:
            continue
        folder = ROOT / folder_rel
        if not folder.is_dir():
            continue
        for doc in folder.glob('漫步点评_*.md'):
            stamp = doc.stem[len('漫步点评_'):]
            images_dir = folder / f'漫步点评截图_{stamp}'
            images = sorted(p.name for p in images_dir.glob('*.png')) if images_dir.is_dir() else []
            points = read_export_points(doc)
            exports.append({
                'modelId': model.get('id'),
                'modelTitle': model.get('title') or model.get('id'),
                'time': stamp,
                'mtime': datetime.fromtimestamp(doc.stat().st_mtime).isoformat(timespec='seconds'),
                'doc': rel_path(doc),
                'imagesDir': rel_path(images_dir) if images_dir.is_dir() else '',
                'points': len(points),
                'images': len(images),
                'notes': points,
            })
    exports.sort(key=lambda item: item['mtime'], reverse=True)
    return exports


def draft_path(model_id):
    if not model_id or not re.fullmatch(r'[A-Za-z0-9_-]+', model_id) or not model_of(model_id):
        raise ValueError('请先选择有效的模型版本。')
    return DRAFTS / (model_id + '.json')


def read_draft(model_id):
    path = draft_path(model_id)
    data = load_json(path, None)
    if data is None:
        legacy = load_json(DRAFT, {})
        data = legacy if legacy.get('modelId') == model_id else {}
    return {'modelId': model_id, 'savedAt': data.get('savedAt', ''), 'entries': data.get('entries', [])}


def write_draft(model_id, entries):
    path = draft_path(model_id)
    with DRAFT_LOCK:
        DRAFTS.mkdir(exist_ok=True)
        temp = path.with_suffix('.tmp')
        save_json(temp, {'savedAt': datetime.now().isoformat(timespec='microseconds'),
                         'modelId': model_id, 'entries': entries})
        temp.replace(path)


def draft_summary():
    files = sorted(DRAFTS.glob('*.json'), key=lambda p: p.stat().st_mtime, reverse=True)
    drafts = [load_json(file, {}) for file in files]
    legacy = load_json(DRAFT, {})
    if legacy.get('modelId') not in {d.get('modelId') for d in drafts}:
        drafts.append(legacy)
    data = next((d for d in drafts if d.get('entries')), {})
    entries = data.get('entries') or []
    groups = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if entry.get('role') == 'user' and entry.get('image'):
            groups.setdefault(str(entry.get('shotId') or ''), entry)
    notes = []
    for key, first in list(groups.items())[-10:]:
        place = first.get('place') or {}
        notes.append({
            'shotId': key,
            'note': str(first.get('text') or '')[:90],
            'place': place,
            'time': str(first.get('time') or ''),
        })
    return {
        'modelId': data.get('modelId') or '',
        'savedAt': data.get('savedAt') or '',
        'entries': len(entries),
        'points': len(groups),
        'notes': notes,
    }


def write_index(throttle=0.0):
    """重写 exports.json 和 实时目录.md，返回目录内容。"""
    global _last_index_at
    now = time.monotonic()
    if throttle and now - _last_index_at < throttle:
        return None
    _last_index_at = now
    payload = {
        'updatedAt': datetime.now().isoformat(timespec='seconds'),
        'platform': registry().get('platform') or {},
        'draft': draft_summary(),
        'exports': collect_exports(),
    }
    INDEX_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding='utf-8')

    platform = payload['platform']
    draft = payload['draft']
    lines = ['# 漫步点评 · 实时目录', '',
             '本文件由 `walk_platform/server.py` 自动生成：每次导出、每次草稿保存都会重写。',
             '机器可读版是同目录的 `exports.json`，接口是 `GET /api/index`。', '',
             f'- 更新时间：{payload["updatedAt"]}',
             f'- 平台：{platform.get("title", "")} · 端口 {platform.get("port", "")}', '',
             '## 未导出的草稿', '']
    if draft['points']:
        lines += [f'- 模型：`{draft["modelId"]}` · 点位 {draft["points"]} 个 · 记录 {draft["entries"]} 条 · 最近保存 {draft["savedAt"]}', '',
                  '| 点位 | 原话 | 位置 | 时间 |', '| --- | --- | --- | --- |']
        for i, note in enumerate(draft['notes'], 1):
            place = note.get('place') or {}
            pos = f'x {place.get("x", "")}, y {place.get("y", "")}' if place.get('x') is not None else ''
            lines.append(f'| {i:02d} | {note["note"]} | {pos} | {note["time"]} |')
    else:
        lines.append('- 暂无。页面右侧记下点位后会实时出现在这里。')

    lines += ['', '## 已导出（新 → 旧）', '']
    if payload['exports']:
        lines += ['| 时间 | 模型 | 点位 | 文档 | 截图目录 |', '| --- | --- | --- | --- | --- |']
        for item in payload['exports']:
            lines.append(f'| {item["time"]} | {item["modelTitle"]} | {item["points"]} | '
                         f'`{item["doc"]}` | `{item["imagesDir"]}` |')
        latest = payload['exports'][0]
        lines += ['', f'## 最近一次导出的点位（{latest["time"]}）', '']
        for i, note in enumerate(latest['notes'], 1):
            tail = f' · {note["place"]}' if note.get('place') else ''
            lines.append(f'{i:02d}. {note["title"]} · {note["note"]}{tail}')
    else:
        lines.append('- 暂无导出。')
    INDEX_MD.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return payload


# ---------- HTTP ----------

ASSETS = {'/': ('index.html', 'text/html; charset=utf-8'),
          '/viewer.js': ('viewer.js', 'text/javascript; charset=utf-8'),
          '/robot.js': ('robot.js', 'text/javascript; charset=utf-8'),
          '/style.css': ('style.css', 'text/css; charset=utf-8')}
VENDOR_FILES = {'/three.module.js': 'three.module.js', '/three.core.js': 'three.core.js'}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_bytes(self, code, typ, data, extra=None):
        self.send_response(code)
        self.send_header('Content-Type', typ)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Cache-Control', 'no-store')
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def send_json(self, code, value):
        self.send_bytes(code, 'application/json; charset=utf-8',
                        json.dumps(value, ensure_ascii=False).encode())

    def do_GET(self):
        url = urlsplit(self.path)
        path = url.path
        if path == '/api/session':
            return self.send_json(200, {'token': TOKEN})
        if path == '/api/platform':
            instance = hashlib.sha256(str(HERE).casefold().encode()).hexdigest()
            return self.send_json(200, {'instance': instance})
        if path == '/api/status':
            cfg = load_json(CONFIG, {})
            api = cfg.get('api') or {}
            models = model_list()
            return self.send_json(200, {
                'ready': bool(api.get('base_url') and api.get('api_key') and models),
                'model': ' + '.join(m.split('-')[0] for m in models) if models else '（未配置）',
                'models': models})
        if path == '/api/models':
            return self.send_json(200, {'platform': registry().get('platform') or {},
                                        'models': sorted_models()})
        if path == '/api/draft':
            try:
                model_id = parse_qs(url.query).get('modelId', [''])[0]
                return self.send_json(200, read_draft(model_id))
            except ValueError as error:
                return self.send_json(400, {'error': str(error)})
        if path == '/api/index':
            return self.send_json(200, write_index() or {'updatedAt': ''})
        if path.startswith('/api/model/'):
            parts = path.strip('/').split('/')
            if len(parts) == 4 and parts[3] in ('scene', 'walk'):
                model = model_of(parts[2])
                if not model:
                    return self.send_json(404, {'error': '模型未登记'})
                scene_rel = model.get('scene') if parts[3] == 'scene' else model.get('walk')
                if not scene_rel:
                    return self.send_json(404, {'error': '该模型未配置此项'})
                file = (ROOT / scene_rel).resolve()
                if not file.is_file() or ROOT.resolve() not in file.parents:
                    return self.send_json(404, {'error': '文件不存在'})
                return self.send_bytes(200, 'application/json; charset=utf-8', file.read_bytes())
            return self.send_json(404, {'error': '不存在'})
        if path in VENDOR_FILES:
            file = VENDOR / VENDOR_FILES[path]
            if not file.is_file():
                return self.send_json(404, {'error': 'three.js 未找到'})
            return self.send_bytes(200, 'text/javascript; charset=utf-8', file.read_bytes())
        if path == '/favicon.ico':
            return self.send_bytes(204, 'image/x-icon', b'')
        asset = ASSETS.get(path)
        if asset:
            file = WEB / asset[0]
            if file.is_file():
                return self.send_bytes(200, asset[1], file.read_bytes())
        return self.send_json(404, {'error': '不存在'})

    def do_POST(self):
        origin = self.headers.get('Origin')
        if origin not in (None, f'http://127.0.0.1:{self.server.server_port}',
                          f'http://localhost:{self.server.server_port}'):
            return self.send_json(403, {'error': '请从本地平台页面提交。'})
        if self.headers.get('X-AC-Token') != TOKEN:
            return self.send_json(403, {'error': '令牌不符，请刷新页面。'})
        if self.path not in ('/api/ask', '/api/export', '/api/draft', '/api/import'):
            return self.send_json(404, {'error': '不存在'})
        try:
            length = int(self.headers.get('Content-Length', '0'))
            limit = 14_000_000 if self.path == '/api/ask' else 90_000_000
            if not 0 < length <= limit:
                return self.send_json(413, {'error': '请求内容过大。'})
            self.connection.settimeout(180)
            data = json.loads(self.rfile.read(length))
            if self.path == '/api/ask':
                result = interview(data)
            elif self.path == '/api/import':
                entry = model_of(str(data.get('id') or ''))
                if not entry:
                    raise ValueError('没有这个版本。')
                result = {'ready': entry['ready'], 'started': False if entry['ready']
                          else start_prepare(entry['id'])}
            elif self.path == '/api/draft':
                entries = data.get('entries')
                if not isinstance(entries, list):
                    raise ValueError('草稿格式有误。')
                write_draft(str(data.get('modelId') or ''), entries)
                write_index(throttle=2.0)
                result = {'saved': len(entries)}
            else:
                result = export_records(data)
            return self.send_json(200, result)
        except ValueError as error:
            return self.send_json(400, {'error': str(error)})
        except Exception as error:
            print(type(error).__name__, str(error)[:300], flush=True)
            detail = ('AI 暂时无法追问，点评已保留。' if self.path == '/api/ask'
                      else '导出失败：' + str(error)[:200])
            return self.send_json(503, {'error': detail})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=int(_PLATFORM.get('port') or 8790))
    parser.add_argument('--open', action='store_true')
    args = parser.parse_args()
    url = f'http://127.0.0.1:{args.port}/'
    try:
        server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    except OSError:
        print('端口已被占用：', url, flush=True)
        raise
    print(url, flush=True)
    write_index()
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
