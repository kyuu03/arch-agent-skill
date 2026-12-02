# -*- coding: utf-8 -*-
"""把 scene.json 转成可漫步数据：碰撞网格 + 地面高度 + 出生点。

用法：
    py -3 build_walk.py <model-id>            # 构建注册表里的一个模型
    py -3 build_walk.py --all                 # 构建全部

输出 models/<id>/walk.json：
    grid   网格原点、格距、行列数
    solid  每格是否被墙体阻挡（base64，1 字节/格）
    height 每格可站立地面高度（base64，int16，单位 cm，-32768 表示无地面）
"""
from pathlib import Path
import argparse
import base64
import json
import math
import struct

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent              # 安装包根目录
REGISTRY = HERE / 'models.json'

CELL = 0.40          # 格距（米）
BODY_LOW = 0.35      # 人体碰撞带下沿
BODY_HIGH = 1.85     # 人体碰撞带上沿
STEP_LIMIT = 0.55    # 单步可跨越高差
WALK_TOP = 15.0      # 以上不计入网格（三层方案，最高约 14.8 m）
WALK_BOTTOM = -4.50  # 低于此值视为地下，不进网格
WALL_Z0 = -4.0       # 体素墙层的起始高度
WALL_DZ = 0.25       # 体素墙层厚度
WALL_LAYERS = 64     # 覆盖 -4.0 ~ 12.0 m
BUILDER = 3          # 生成规则版本：改规则时递增，导入脚本据此判断是否要重建

BLOCK_ROLES = {'architecture', 'structure', 'guards', 'glazing'}
FLOOR_ROLES = {'architecture', 'structure', 'landscape', 'stairs', 'parking', 'site', 'ramp', 'context'}
WALK_LEVELS = {-1, 0, 1, 2}
# 门扇、门洞这类构件在模型里是实体面板，但人要走的是门洞，不当墙
OPENING_WORDS = ('门扇', '门洞', '入口', '门厅')


def load_scene(path):
    return json.loads((ROOT / path).read_text('utf-8'))


def mesh_bounds(meshes):
    xs, ys = [], []
    for m in meshes:
        for v in m['vertices']:
            xs.append(v[0])
            ys.append(v[1])
    return min(xs), max(xs), min(ys), max(ys)


def raster_tri(grid, tri, value_test):
    """把三角形覆盖的格子在网格上标记；value_test(x, y) 返回要写入的值或 None。"""
    cols, rows, cell, x0, y0 = grid['cols'], grid['rows'], grid['cell'], grid['x0'], grid['y0']
    (ax, ay), (bx, by), (cx, cy) = tri
    minx, maxx = min(ax, bx, cx), max(ax, bx, cx)
    miny, maxy = min(ay, by, cy), max(ay, by, cy)
    i0 = max(0, int((minx - x0) / cell))
    i1 = min(cols - 1, int((maxx - x0) / cell))
    j0 = max(0, int((miny - y0) / cell))
    j1 = min(rows - 1, int((maxy - y0) / cell))
    if i1 < i0 or j1 < j0:
        return
    den = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
    if abs(den) < 1e-12:
        return
    for j in range(j0, j1 + 1):
        py = y0 + (j + .5) * cell
        for i in range(i0, i1 + 1):
            px = x0 + (i + .5) * cell
            w1 = ((by - cy) * (px - cx) + (cx - bx) * (py - cy)) / den
            w2 = ((cy - ay) * (px - cx) + (ax - cx) * (py - cy)) / den
            w3 = 1 - w1 - w2
            if w1 < -1e-6 or w2 < -1e-6 or w3 < -1e-6:
                continue
            value_test(j * cols + i)


def raster_tri_plane(grid, tri, zs, mark):
    """把三角形覆盖的格子按平面插值写入高度：坡道、台阶踏面、斜地形都能走上去。"""
    cols, rows, cell, x0, y0 = grid['cols'], grid['rows'], grid['cell'], grid['x0'], grid['y0']
    (ax, ay), (bx, by), (cx, cy) = tri
    minx, maxx = min(ax, bx, cx), max(ax, bx, cx)
    miny, maxy = min(ay, by, cy), max(ay, by, cy)
    i0 = max(0, int((minx - x0) / cell))
    i1 = min(cols - 1, int((maxx - x0) / cell))
    j0 = max(0, int((miny - y0) / cell))
    j1 = min(rows - 1, int((maxy - y0) / cell))
    if i1 < i0 or j1 < j0:
        return
    den = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
    if abs(den) < 1e-12:
        return
    for j in range(j0, j1 + 1):
        py = y0 + (j + .5) * cell
        for i in range(i0, i1 + 1):
            px = x0 + (i + .5) * cell
            w1 = ((by - cy) * (px - cx) + (cx - bx) * (py - cy)) / den
            w2 = ((cy - ay) * (px - cx) + (ax - cx) * (py - cy)) / den
            w3 = 1 - w1 - w2
            if w1 < -1e-6 or w2 < -1e-6 or w3 < -1e-6:
                continue
            mark(j * cols + i, w1 * zs[0] + w2 * zs[1] + w3 * zs[2])


def raster_segment(grid, p0, p1, value_test):
    """竖直面在 XY 上退化成一条线段：按"到线段的距离"打格，宽度约一格。"""
    cols, rows, cell, x0, y0 = grid['cols'], grid['rows'], grid['cell'], grid['x0'], grid['y0']
    (ax, ay), (bx, by) = p0, p1
    minx, maxx = min(ax, bx), max(ax, bx)
    miny, maxy = min(ay, by), max(ay, by)
    i0 = max(0, int((minx - x0) / cell) - 1)
    i1 = min(cols - 1, int((maxx - x0) / cell) + 1)
    j0 = max(0, int((miny - y0) / cell) - 1)
    j1 = min(rows - 1, int((maxy - y0) / cell) + 1)
    if i1 < i0 or j1 < j0:
        return
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    reach = cell * 0.62
    for j in range(j0, j1 + 1):
        py = y0 + (j + .5) * cell
        for i in range(i0, i1 + 1):
            px = x0 + (i + .5) * cell
            if length2 < 1e-12:
                dist2 = (px - ax) ** 2 + (py - ay) ** 2
            else:
                t = ((px - ax) * dx + (py - ay) * dy) / length2
                t = 0.0 if t < 0 else (1.0 if t > 1 else t)
                qx, qy = ax + t * dx, ay + t * dy
                dist2 = (px - qx) ** 2 + (py - qy) ** 2
            if dist2 <= reach * reach:
                value_test(j * cols + i)


def walkable_plane(a, b, c):
    """法线 z 分量够大才当可走面，把墙、玻璃这类竖直面排除掉（坡道斜率约 20° 以内都算）。"""
    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    nx = uy * vz - uz * vy
    ny = uz * vx - ux * vz
    nz = ux * vy - uy * vx
    length = math.sqrt(nx * nx + ny * ny + nz * nz)
    return length > 1e-9 and abs(nz) / length >= 0.35


def build_model(model_id, quiet=False):
    registry = json.loads(REGISTRY.read_text('utf-8-sig'))
    model = next((m for m in registry['models'] if m['id'] == model_id), None)
    if not model:
        raise SystemExit(f'注册表里没有模型：{model_id}')
    scene = load_scene(model['scene'])
    meshes = scene['meshes']

    site = [m for m in meshes if m['role'] != 'context' and m['level'] in WALK_LEVELS]
    x0, x1, y0, y1 = mesh_bounds(site)
    margin = 6.0
    x0 -= margin
    y0 -= margin
    cols = int(math.ceil((x1 - x0 + margin) / CELL))
    rows = int(math.ceil((y1 - y0 + margin) / CELL))
    grid = {'x0': round(x0, 3), 'y0': round(y0, 3), 'cell': CELL, 'cols': cols, 'rows': rows,
            'wallZ0': WALL_Z0, 'wallDz': WALL_DZ, 'wallLayers': WALL_LAYERS}
    walls = bytearray(cols * rows * 8)   # 每格 64 位，按 0.25 m 分层记录墙体
    height = [dict() for _ in range(cols * rows)]   # 每格可能有多层楼板

    def mark_wall(idx, lo, hi):
        a = max(0, int(math.floor((lo - WALL_Z0) / WALL_DZ)))
        b = min(WALL_LAYERS - 1, int(math.ceil((hi - WALL_Z0) / WALL_DZ)) - 1)
        if b < a:
            return
        base = idx * 8
        for layer in range(a, b + 1):
            walls[base + (layer >> 3)] |= 1 << (layer & 7)

    def mark_floor(idx, h):
        height[idx][round(h, 2)] = True

    block_tris = 0
    floor_tris = 0
    for m in meshes:
        role = m['role']
        level = m['level']
        verts = m['vertices']
        name = str(m.get('name') or '')
        if not verts:
            continue
        # 墙体：只取竖直面，按真实高度分层登记（水平楼板不当墙，楼梯/门洞自然可走）
        if role in BLOCK_ROLES and level in WALK_LEVELS and not any(w in name for w in OPENING_WORDS):
            for k in range(0, len(verts) - 2, 3):
                a, b, c = verts[k], verts[k + 1], verts[k + 2]
                tlo = min(a[2], b[2], c[2])
                thi = max(a[2], b[2], c[2])
                if thi < WALK_BOTTOM or tlo > WALK_TOP or walkable_plane(a, b, c):
                    continue
                tri = ((a[0], a[1]), (b[0], b[1]), (c[0], c[1]))
                # 取投影最长的一条边当线段，竖直面在平面上本来就是一条线
                edges = [(tri[0], tri[1]), (tri[1], tri[2]), (tri[2], tri[0])]
                p0, p1 = max(edges, key=lambda e: (e[0][0] - e[1][0]) ** 2 + (e[0][1] - e[1][1]) ** 2)
                raster_segment(grid, p0, p1, lambda idx, l=tlo, h=thi: mark_wall(idx, l, h))
                block_tris += 1
        # 地面：逐三角形取平面高度（水平面、坡道、台阶踏面一视同仁）
        if role in FLOOR_ROLES and level in WALK_LEVELS:
            for k in range(0, len(verts) - 2, 3):
                a, b, c = verts[k], verts[k + 1], verts[k + 2]
                lo = min(a[2], b[2], c[2])
                hi = max(a[2], b[2], c[2])
                if lo > WALK_TOP or hi < WALK_BOTTOM or not walkable_plane(a, b, c):
                    continue
                raster_tri_plane(grid, ((a[0], a[1]), (b[0], b[1]), (c[0], c[1])),
                                 (a[2], b[2], c[2]),
                                 lambda idx, z: mark_floor(idx, z))
                floor_tris += 1

    # 出生点：取注册表里的坐标，吸附到最近的有效地面
    spawn = model.get('spawn') or {}

    def nearest_floor(x, y, radius=14):
        ci = int((x - grid['x0']) / CELL)
        cj = int((y - grid['y0']) / CELL)
        best = None
        for dj in range(-radius, radius + 1):
            for di in range(-radius, radius + 1):
                i, j = ci + di, cj + dj
                if not (0 <= i < cols and 0 <= j < rows):
                    continue
                hs = height[j * cols + i]
                if not hs:
                    continue
                h = min(hs)
                d = di * di + dj * dj
                if best is None or d < best[0]:
                    best = (d, grid['x0'] + (i + .5) * CELL, grid['y0'] + (j + .5) * CELL, h)
        return best

    found = nearest_floor(spawn.get('x', (x0 + x1) / 2), spawn.get('y', (y0 + y1) / 2))
    if found:
        _, sx, sy, sh = found
    else:
        sx, sy, sh = (x0 + x1) / 2, (y0 + y1) / 2, 0.0

    # 没有地面数据的空格，用最近邻的最低地面补上（避免"无名之墙"）
    from collections import deque
    queue = deque(idx for idx, hs in enumerate(height) if hs)
    while queue:
        idx = queue.popleft()
        base_h = min(height[idx])
        i, j = idx % cols, idx // cols
        for di, dj in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            ii, jj = i + di, j + dj
            if not (0 <= ii < cols and 0 <= jj < rows):
                continue
            nb = jj * cols + ii
            if height[nb]:
                continue
            height[nb][round(base_h, 2)] = True
            queue.append(nb)

    # 每格存全部楼板高度（聚类去重），用偏移量索引，不设固定槽位
    offsets = [0]
    values = []
    floor_cells = 0
    for idx, hs in enumerate(height):
        if hs:
            floor_cells += 1
            ordered = sorted(hs)
            groups = [[ordered[0]]]
            for v in ordered[1:]:
                if v - groups[-1][-1] <= 0.08:
                    groups[-1].append(v)
                else:
                    groups.append([v])
            for group in groups:
                values.append(max(-32767, min(32767, int(round(sum(group) / len(group) * 100)))))
        offsets.append(len(values))

    packed_height = struct.pack('<%dh' % len(values), *values)
    packed_offsets = struct.pack('<%dI' % len(offsets), *offsets)
    wall_cells = sum(1 for i in range(cols * rows) if any(walls[i * 8 + b] for b in range(8)))
    out_dir = HERE / 'models' / model_id
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        'modelId': model_id,
        'revision': scene.get('revision'),
        'builder': BUILDER,
        'grid': grid,
        'walls': base64.b64encode(bytes(walls)).decode('ascii'),
        'height': base64.b64encode(packed_height).decode('ascii'),
        'heightOffsets': base64.b64encode(packed_offsets).decode('ascii'),
        'spawn': {'x': round(sx, 3), 'y': round(sy, 3), 'height': round(sh, 3),
                  'yaw': spawn.get('yaw', 0.0), 'eye': spawn.get('eye', 1.62)},
        'stats': {'blockTriangles': block_tris, 'floorTriangles': floor_tris,
                  'wallCells': wall_cells, 'floorCells': floor_cells,
                  'cells': cols * rows, 'surfaces': len(values)},
    }
    out_path = out_dir / 'walk.json'
    out_path.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
    if quiet:
        stats = payload['stats']
        print(f'  碰撞：含墙格 {stats["wallCells"]} · 地面格 {stats["floorCells"]} · '
              f'出生点 ({payload["spawn"]["x"]}, {payload["spawn"]["y"]})', flush=True)
        return payload
    print(json.dumps({'model': model_id, 'out': str(out_path.relative_to(ROOT)),
                      'sizeMB': round(out_path.stat().st_size / 1048576, 2), **payload['stats'],
                      'spawn': payload['spawn']}, ensure_ascii=False, indent=1))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('model', nargs='?')
    parser.add_argument('--all', action='store_true')
    args = parser.parse_args()
    if args.all:
        for m in json.loads(REGISTRY.read_text('utf-8-sig'))['models']:
            build_model(m['id'])
    elif args.model:
        build_model(args.model)
    else:
        parser.error('请给出模型 id 或 --all')
