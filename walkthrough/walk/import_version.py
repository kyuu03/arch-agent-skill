# -*- coding: utf-8 -*-
"""把版本文件夹里的导出版网页模型提取成可漫游模型。

用法：
    py -3 import_version.py --latest 6      # 自动取最新的 N 个网页模型版本（推荐，随时可重跑）
    py -3 import_version.py <版本目录名> …    # 只导入指定版本
    py -3 import_version.py --all           # 版本目录下所有网页模型

做的事：从 HTML 里抽出内嵌的 SCENE JSON → 存 models/<id>/scene.json →
写入 models.json 注册 → 生成 walk.json。没变的版本直接复用，不会重复解析。
--latest 模式下 models.json 会被重写成这 N 个版本，下拉里只留最新的。
版本目录由 platform.config.json 的 paths.versions_root 指定，留空则用安装包内的「版本模型」。
"""
from pathlib import Path
import argparse
import hashlib
import json
import re

import build_walk

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
REGISTRY = HERE / 'models.json'


def load_config():
    try:
        return json.loads((HERE / 'platform.config.json').read_text('utf-8-sig'))
    except (OSError, ValueError):
        return {}


CFG = load_config()
_PATHS = CFG.get('paths') or {}
_PLATFORM = CFG.get('platform') or {}


def _dir(key, default):
    raw = str(_PATHS.get(key) or '').strip()
    return (ROOT / raw).resolve() if raw else default.resolve()


EXPORT_ROOT = _dir('versions_root', ROOT / '版本模型')
SCHEME = str(_PLATFORM.get('scheme') or '').strip()
SCHEME_PREFIX = SCHEME + '_' if SCHEME else ''
MIN_HTML = 1_000_000          # 小于 1 MB 的 html 不算网页模型（多为审看入口页）

NAME_MAP = {
    '整案模型': 'whole',
    '整案模型_场地修正版': 'whole-site',
    '细部修订': 'detail',
    '街区与室内深化': 'block',
    'CAD街道接口': 'cad',
    '西翼退台与客厅屋盖修订': 'westwing',
    '手机漫游': 'mobile',
    '紧凑客厅与户外活动': 'compact',
}


def _rest_of(folder_name):
    """20261201_某方案_细部修订 -> 细部修订（去掉日期和配置里的方案名前缀）。"""
    date, separator, rest = folder_name.partition('_')
    if not (separator and re.fullmatch(r'[0-9]{8}', date)):
        rest = folder_name
    if SCHEME_PREFIX and rest.startswith(SCHEME_PREFIX):
        rest = rest[len(SCHEME_PREFIX):]
    return rest


def slug(folder_name):
    """20261201_细部修订 -> 20261201-detail；没登记的按目录名哈希保证稳定唯一。"""
    date, _, _rest = folder_name.partition('_')
    if not re.fullmatch(r'[0-9]{8}', date):
        # 无日期的版本也需要可用于目录名和 URL 的稳定标识。
        digest = hashlib.sha256(folder_name.encode('utf-8')).hexdigest()[:16]
        return f'version-{digest}'
    rest = _rest_of(folder_name)
    tail = NAME_MAP.get(rest) or re.sub(r'[^0-9a-z]+', '-', rest.lower()).strip('-')
    if not tail:
        tail = hashlib.md5(folder_name.encode('utf-8')).hexdigest()[:8]
    return f'{date}-{tail}'


def title_of(folder_name):
    date, _, _rest = folder_name.partition('_')
    rest = _rest_of(folder_name)
    if len(date) == 8 and date.isdigit():
        return f'{date[4:6]}-{date[6:8]} {rest.replace("_", " ")}'
    return rest.replace('_', ' ')


def html_of(folder):
    files = [p for p in folder.glob('*.html') if p.stat().st_size >= MIN_HTML]
    return max(files, key=lambda p: p.stat().st_size) if files else None


def candidates():
    """按网页模型文件的新旧排序列出候选版本。"""
    found = []
    if not EXPORT_ROOT.is_dir():
        return found
    for folder in EXPORT_ROOT.iterdir():
        if not folder.is_dir():
            continue
        html = html_of(folder)
        if html is None:
            continue
        found.append((html.stat().st_mtime, folder, html))
    found.sort(key=lambda item: item[0], reverse=True)
    return found


def extract_scene(html_path):
    """网页模型把场景 JSON 直接内嵌在脚本里，从 "meshes" 往前找第一个能解出整段的 { 起点。"""
    text = html_path.read_text('utf-8', errors='ignore')
    anchor = text.find('"meshes"')
    if anchor < 0:
        raise SystemExit(f'没找到内嵌场景数据：{html_path}')
    decoder = json.JSONDecoder()
    pos = anchor
    for _ in range(400):
        pos = text.rfind('{', 0, pos)
        if pos < 0:
            break
        try:
            scene, _ = decoder.raw_decode(text[pos:pos + 200_000_000])
        except ValueError:
            continue
        if isinstance(scene, dict) and isinstance(scene.get('meshes'), list) and scene['meshes']:
            return scene
    raise SystemExit(f'场景数据解析失败：{html_path}')


def _rel(path):
    try:
        return str(Path(path).relative_to(ROOT)).replace('\\', '/')
    except ValueError:
        return str(path).replace('\\', '/')


def entry_of(folder, model_id):
    date, _, _rest = folder.name.partition('_')
    return {
        'id': model_id,
        'title': title_of(folder.name),
        'scheme': SCHEME,
        'date': f'{date[:4]}-{date[4:6]}-{date[6:8]}' if len(date) == 8 and date.isdigit() else '',
        'scene': _rel(HERE / 'models' / model_id / 'scene.json'),
        'walk': _rel(HERE / 'models' / model_id / 'walk.json'),
        'spawn': {},
        'exportFolder': str(folder),
    }


def prepare(folder, html_path):
    """解析一个版本并落 scene.json；返回 (model_id, entry, 是否需要重建碰撞)。"""
    model_id = slug(folder.name)
    out_dir = HERE / 'models' / model_id
    scene_path = out_dir / 'scene.json'
    walk_path = out_dir / 'walk.json'
    fresh = (scene_path.is_file() and walk_path.is_file()
             and scene_path.stat().st_mtime >= html_path.stat().st_mtime)
    if fresh:
        try:
            built = json.loads(walk_path.read_text('utf-8')).get('builder')
        except (OSError, ValueError):
            built = None
        if built != build_walk.BUILDER:
            fresh = False
    if not fresh:
        out_dir.mkdir(parents=True, exist_ok=True)
        scene = extract_scene(html_path)
        if 'meshes' not in scene:
            raise SystemExit(f'SCENE 里没有 meshes：{html_path}')
        scene_path.write_text(json.dumps(scene, ensure_ascii=False), encoding='utf-8')
        print(f'建模 {model_id} ← {html_path.name}（{html_path.stat().st_size / 1048576:.1f} MB）', flush=True)
    else:
        print(f'复用 {model_id}（{html_path.name} 未变）', flush=True)
    return model_id, entry_of(folder, model_id), not fresh


def save_registry(order, index):
    models = [index[i] for i in order if i in index]
    for model in models:
        model.pop('_', None)
    registry = json.loads(REGISTRY.read_text('utf-8-sig')) if REGISTRY.is_file() else {}
    registry['models'] = models
    REGISTRY.write_text(json.dumps(registry, ensure_ascii=False, indent=2), encoding='utf-8')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('folders', nargs='*')
    parser.add_argument('--latest', type=int, help='自动取最新 N 个网页模型版本，重写 models.json')
    parser.add_argument('--all', action='store_true')
    args = parser.parse_args()

    existing = {}
    if REGISTRY.is_file():
        for model in json.loads(REGISTRY.read_text('utf-8-sig')).get('models', []):
            existing[model['id']] = model

    if args.latest:
        picked = candidates()[:args.latest]
    elif args.all:
        picked = candidates()
    elif args.folders:
        picked = []
        for name in args.folders:
            folder = EXPORT_ROOT / name
            if not folder.is_dir():
                raise SystemExit(f'没有这个目录：{folder}')
            html = html_of(folder)
            if html is None:
                raise SystemExit(f'该目录里没有网页模型：{folder}')
            picked.append((html.stat().st_mtime, folder, html))
    else:
        raise SystemExit('用法：--latest N / --all / 或给出成果目录名')

    if not picked:
        raise SystemExit('没有找到网页模型版本。')

    index = dict(existing)
    order, todo = [], []
    for _, folder, html in picked:
        model_id, entry, need_build = prepare(folder, html)
        index[model_id] = {**index.get(model_id, {}), **entry}
        order.append(model_id)
        if need_build:
            todo.append(model_id)
    save_registry(order, index)
    for model_id in todo:
        build_walk.build_model(model_id, quiet=True)
    print('完成，下拉里现在是：', ', '.join(order), flush=True)


if __name__ == '__main__':
    main()
