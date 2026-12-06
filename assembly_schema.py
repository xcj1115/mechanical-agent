"""Model-agnostic standardized assembly manifest schema, GB/T fastener library, datum inspector, and interference classifier."""
from __future__ import annotations

import json
from math import cos, isclose, isfinite, radians, sin, sqrt
from pathlib import Path
import re

from connections import WorkbenchError
from sleeve_reconstruction import require, thread_callout

# Standard GB/T nominal fastener tables so any AI model can specify a callout (e.g. "M8x20") without memorizing handbook dimensions.
GBT70_1_SOCKET_CAP = {
    4:  {'dk': 7.0,  'k': 4.0,  's': 3.0},
    5:  {'dk': 8.5,  'k': 5.0,  's': 4.0},
    6:  {'dk': 10.0, 'k': 6.0,  's': 5.0},
    8:  {'dk': 13.0, 'k': 8.0,  's': 6.0},
    10: {'dk': 16.0, 'k': 10.0, 's': 8.0},
    12: {'dk': 18.0, 'k': 12.0, 's': 10.0},
    16: {'dk': 24.0, 'k': 16.0, 's': 14.0},
}

GBT75_SLOTTED_SET = {
    4:  {'dog_d': 2.5, 'dog_l': 2.0, 'slot_width': 0.8, 'slot_depth': 1.0},
    5:  {'dog_d': 3.5, 'dog_l': 2.5, 'slot_width': 1.0, 'slot_depth': 1.2},
    6:  {'dog_d': 4.0, 'dog_l': 3.0, 'slot_width': 1.2, 'slot_depth': 1.5},
    8:  {'dog_d': 5.5, 'dog_l': 4.0, 'slot_width': 1.6, 'slot_depth': 1.8},
    10: {'dog_d': 7.0, 'dog_l': 5.0, 'slot_width': 1.6, 'slot_depth': 2.0},
    12: {'dog_d': 8.5, 'dog_l': 6.0, 'slot_width': 2.0, 'slot_depth': 2.5},
}

GBT6170_HEX_NUT = {
    4:  {'S': 7.0,  'm': 3.2},
    5:  {'S': 8.0,  'm': 4.7},
    6:  {'S': 10.0, 'm': 5.2},
    8:  {'S': 13.0, 'm': 6.8},
    10: {'S': 16.0, 'm': 8.4},
    12: {'S': 18.0, 'm': 10.8},
    16: {'S': 24.0, 'm': 14.8},
    20: {'S': 30.0, 'm': 18.0},
}

GBT97_1_WASHER = {
    4:  {'id': 4.3,  'od': 9.0,  't': 0.8},
    5:  {'id': 5.3,  'od': 10.0, 't': 1.0},
    6:  {'id': 6.4,  'od': 12.0, 't': 1.6},
    8:  {'id': 8.4,  'od': 16.0, 't': 1.6},
    10: {'id': 10.5, 'od': 20.0, 't': 2.0},
    12: {'id': 13.0, 'od': 24.0, 't': 2.5},
    16: {'id': 17.0, 'od': 30.0, 't': 3.0},
    20: {'id': 21.0, 'od': 37.0, 't': 3.0},
}

FASTENER_KINDS = {'socket_cap_screw', 'slotted_set_screw', 'dowel_pin', 'hex_nut', 'flat_key', 'plain_washer'}
THREADED_FASTENER_KINDS = {'socket_cap_screw', 'slotted_set_screw', 'hex_nut'}

CARDINAL_AXES = {
    '+X': (1.0, 0.0, 0.0), 'X': (1.0, 0.0, 0.0), '-X': (-1.0, 0.0, 0.0),
    '+Y': (0.0, 1.0, 0.0), 'Y': (0.0, 1.0, 0.0), '-Y': (0.0, -1.0, 0.0),
    '+Z': (0.0, 0.0, 1.0), 'Z': (0.0, 0.0, 1.0), '-Z': (0.0, 0.0, -1.0),
}

SAFE_NAME_RE = re.compile(r'^[A-Za-z0-9_\-\u4e00-\u9fff]{1,64}$')


def _pos_num(value, label):
    require(type(value) in (int, float) and isfinite(value) and 0.0 < float(value) <= 10_000.0,
            f'{label}须为有效正数（mm）。')
    return round(float(value), 6)


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _norm(v):
    return sqrt(_dot(v, v))


def _unit_vec(raw, label):
    require(isinstance(raw, (list, tuple)) and len(raw) == 3
            and all(type(n) in (int, float) and isfinite(n) for n in raw),
            f'{label}须为长度 3 的数值向量。')
    v = tuple(float(n) for n in raw)
    length = _norm(v)
    require(length > 1e-6, f'{label}不能为零向量。')
    return tuple(round(n / length, 9) for n in v)


def _rot_xyz_axes(angles_deg):
    """Extrinsic XYZ Euler angles (rx, ry, rz in degrees) -> canonical (x_axis, y_axis, z_axis)."""
    require(isinstance(angles_deg, (list, tuple)) and len(angles_deg) == 3
            and all(type(n) in (int, float) and isfinite(n) for n in angles_deg),
            'rot_xyz_deg 须为 [rx, ry, rz] 三个角度值（度）。')
    rx, ry, rz = (radians(float(a)) for a in angles_deg)
    cx, sx = cos(rx), sin(rx)
    cy, sy = cos(ry), sin(ry)
    cz, sz = cos(rz), sin(rz)
    # R = Rz * Ry * Rx; columns are images of local X, Y, Z axes
    x_axis = (round(cz * cy, 9), round(sz * cy, 9), round(-sy, 9))
    y_axis = (round(cz * sy * sx - sz * cx, 9), round(sz * sy * sx + cz * cx, 9), round(cy * sx, 9))
    z_axis = (round(cz * sy * cx + sz * sx, 9), round(sz * sy * cx - cz * sx, 9), round(cy * cx, 9))
    return list(x_axis), list(y_axis), list(z_axis)


def _align_axes(align: dict, label: str):
    """Build guaranteed right-handed orthonormal frame from two orthogonal cardinal axis mappings (e.g. {'x': '+Y', 'y': '+Z'})."""
    require(isinstance(align, dict) and len(align) == 2 and set(align) <= {'x', 'y', 'z'},
            f'{label} 的 align 须指定两个局部轴映射（如 {{"x": "+Y", "y": "+Z"}}）。')
    parsed = {}
    for k, raw in align.items():
        token = str(raw).strip().upper()
        require(token in CARDINAL_AXES, f'{label} 的 align.{k} 无效（须为 ±X、±Y、±Z）。')
        parsed[k] = CARDINAL_AXES[token]
    keys = sorted(parsed)
    a, b = parsed[keys[0]], parsed[keys[1]]
    require(abs(_dot(a, b)) < 1e-6, f'{label} 的 align 两个目标轴必须正交（当前 {align} 共线）。')
    if 'z' not in parsed:
        x_v, y_v = parsed['x'], parsed['y']
        z_v = _cross(x_v, y_v)
    elif 'y' not in parsed:
        x_v, z_v = parsed['x'], parsed['z']
        y_v = _cross(z_v, x_v)
    else:
        y_v, z_v = parsed['y'], parsed['z']
        x_v = _cross(y_v, z_v)
    return [list(x_v), list(y_v), list(z_v)]


def compile_orientation(inst: dict, label: str):
    """Compile any of: default identity, align={'x':...,'y':...}, rot_xyz_deg=[rx,ry,rz], or explicit x_axis/y_axis/z_axis."""
    has_align = 'align' in inst and inst['align'] is not None
    has_rot = 'rot_xyz_deg' in inst and inst['rot_xyz_deg'] is not None
    has_axes = any(k in inst for k in ('x_axis', 'y_axis', 'z_axis'))
    modes = sum((has_align, has_rot, has_axes))
    require(modes <= 1, f'{label} 不能同时混用 align、rot_xyz_deg 与 x_axis/y_axis/z_axis。')
    if has_align:
        x_v, y_v, z_v = _align_axes(inst['align'], label)
    elif has_rot:
        x_v, y_v, z_v = _rot_xyz_axes(inst['rot_xyz_deg'])
    elif has_axes:
        require(all(k in inst for k in ('x_axis', 'y_axis', 'z_axis')),
                f'{label} 显式姿态必须同时给出 x_axis、y_axis、z_axis。')
        x_v = list(_unit_vec(inst['x_axis'], f'{label}.x_axis'))
        y_v = list(_unit_vec(inst['y_axis'], f'{label}.y_axis'))
        z_v = list(_unit_vec(inst['z_axis'], f'{label}.z_axis'))
    else:
        x_v, y_v, z_v = [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]

    # Strict orthonormality and right-handedness check (det == +1)
    require(abs(_dot(x_v, y_v)) < 1e-4 and abs(_dot(y_v, z_v)) < 1e-4 and abs(_dot(z_v, x_v)) < 1e-4,
            f'{label} 的旋转矩阵三轴不正交。')
    det = _dot(x_v, _cross(y_v, z_v))
    require(isclose(det, 1.0, abs_tol=1e-3),
            f'{label} 的旋转矩阵行列式为 {det:.4f}（须为 +1 右手系，不可镜像）。')
    return x_v, y_v, z_v


def compile_fastener_spec(raw: dict, label: str) -> dict:
    """Validate and expand GB/T fastener spec (supports shorthand callouts like 'M8x20', 'A4x25', 'M12', '5x5x16', '12')."""
    require(isinstance(raw, dict) and raw.get('kind') in FASTENER_KINDS,
            f'{label} 标准件类型无效（支持：{", ".join(sorted(FASTENER_KINDS))}）。')
    kind = raw['kind']
    callout = str(raw.get('callout') or '').strip()

    if kind == 'socket_cap_screw':
        d, L = raw.get('d'), raw.get('L')
        if callout and (d is None or L is None):
            m = re.match(r'^M(\d+(?:\.\d+)?)\s*[xX×*]\s*(\d+(?:\.\d+)?)$', callout)
            require(m, f'{label} 内六角螺钉规格「{callout}」格式须为 M8x20。')
            d, L = float(m[1]), float(m[2])
        d, L = _pos_num(d, f'{label}.d'), _pos_num(L, f'{label}.L')
        defaults = GBT70_1_SOCKET_CAP.get(int(round(d))) if isclose(d, round(d)) else None
        dk = _pos_num(raw.get('dk') if raw.get('dk') is not None else (defaults['dk'] if defaults else None), f'{label}.dk')
        k = _pos_num(raw.get('k') if raw.get('k') is not None else (defaults['k'] if defaults else None), f'{label}.k')
        s = _pos_num(raw.get('s') if raw.get('s') is not None else (defaults['s'] if defaults else None), f'{label}.s')
        require(dk > d and s < dk * 0.85, f'{label} 螺钉头部尺寸与公称直径冲突。')
        out = {'kind': kind, 'd': d, 'L': L, 'dk': dk, 'k': k, 's': s, 'standard': 'GB/T 70.1'}
        if raw.get('t_hex') is not None:
            out['t_hex'] = _pos_num(raw['t_hex'], f'{label}.t_hex')
        return out

    if kind == 'slotted_set_screw':
        d, L = raw.get('d'), raw.get('L')
        if callout and (d is None or L is None):
            m = re.match(r'^M(\d+(?:\.\d+)?)\s*[xX×*]\s*(\d+(?:\.\d+)?)$', callout)
            require(m, f'{label} 紧定螺钉规格「{callout}」格式须为 M10x22。')
            d, L = float(m[1]), float(m[2])
        d, L = _pos_num(d, f'{label}.d'), _pos_num(L, f'{label}.L')
        defaults = GBT75_SLOTTED_SET.get(int(round(d))) if isclose(d, round(d)) else None
        dog_d = _pos_num(raw.get('dog_d') if raw.get('dog_d') is not None else (defaults['dog_d'] if defaults else None), f'{label}.dog_d')
        dog_l = _pos_num(raw.get('dog_l') if raw.get('dog_l') is not None else (defaults['dog_l'] if defaults else None), f'{label}.dog_l')
        require(dog_d < d and dog_l < L - 2.0, f'{label} 长圆柱端尺寸超出螺钉范围。')
        return {
            'kind': kind, 'd': d, 'L': L, 'dog_d': dog_d, 'dog_l': dog_l, 'standard': 'GB/T 75',
            'slot_width': _pos_num(raw.get('slot_width') or (defaults['slot_width'] if defaults else 1.6), f'{label}.slot_width'),
            'slot_depth': _pos_num(raw.get('slot_depth') or (defaults['slot_depth'] if defaults else 2.0), f'{label}.slot_depth'),
        }

    if kind == 'dowel_pin':
        d, L = raw.get('d'), raw.get('L')
        if callout and (d is None or L is None):
            m = re.match(r'^[ABab]?(\d+(?:\.\d+)?)\s*[xX×*]\s*(\d+(?:\.\d+)?)$', callout)
            require(m, f'{label} 圆柱销规格「{callout}」格式须为 A4x25 或 4x25。')
            d, L = float(m[1]), float(m[2])
        d, L = _pos_num(d, f'{label}.d'), _pos_num(L, f'{label}.L')
        chamfer = _pos_num(raw.get('chamfer', min(0.5, d * 0.15)), f'{label}.chamfer')
        require(chamfer < d / 2.0 and 2.0 * chamfer < L, f'{label} 圆柱销倒角过大。')
        return {'kind': kind, 'd': d, 'L': L, 'chamfer': chamfer, 'standard': 'GB/T 119'}

    if kind == 'hex_nut':
        nominal = raw.get('d')
        if callout and nominal is None:
            th = thread_callout(callout)
            nominal = th['nominal']
            bore_default = th['minor']
        else:
            bore_default = None
        if nominal is not None:
            nominal = _pos_num(nominal, f'{label}.d')
            defaults = GBT6170_HEX_NUT.get(int(round(nominal))) if isclose(nominal, round(nominal)) else None
            if bore_default is None:
                bore_default = thread_callout(f'M{int(round(nominal))}')['minor'] if isclose(nominal, round(nominal)) else nominal * 0.84
        else:
            defaults = None
        S = _pos_num(raw.get('S') if raw.get('S') is not None else (defaults['S'] if defaults else None), f'{label}.S')
        m = _pos_num(raw.get('m') if raw.get('m') is not None else (defaults['m'] if defaults else None), f'{label}.m')
        bore_d = _pos_num(raw.get('bore_d') if raw.get('bore_d') is not None else bore_default, f'{label}.bore_d')
        require(bore_d < S - 1.5, f'{label} 螺母内孔径超出对边宽度。')
        return {'kind': kind, 'S': S, 'm': m, 'bore_d': bore_d, 'standard': 'GB/T 6170'}

    if kind == 'flat_key':
        b, h, L = raw.get('b'), raw.get('h'), raw.get('L')
        if callout and (b is None or h is None or L is None):
            m = re.match(r'^(\d+(?:\.\d+)?)\s*[xX×*]\s*(\d+(?:\.\d+)?)\s*[xX×*]\s*(\d+(?:\.\d+)?)$', callout)
            require(m, f'{label} 平键规格「{callout}」格式须为 5x5x16。')
            b, h, L = float(m[1]), float(m[2]), float(m[3])
        b, h, L = _pos_num(b, f'{label}.b'), _pos_num(h, f'{label}.h'), _pos_num(L, f'{label}.L')
        require(L > b, f'{label} 平键长度须大于键宽。')
        return {'kind': kind, 'b': b, 'h': h, 'L': L, 'standard': 'GB/T 1096'}

    # plain_washer
    size_key = None
    if callout:
        m = re.match(r'^(?:GB/T\s*97\.1[-\d]*\s*)?(\d+)$', callout.upper())
        if m:
            size_key = int(m[1])
    elif raw.get('nominal') is not None:
        size_key = int(round(_pos_num(raw['nominal'], f'{label}.nominal')))
    defaults = GBT97_1_WASHER.get(size_key) if size_key is not None else None
    od = _pos_num(raw.get('od') if raw.get('od') is not None else (defaults['od'] if defaults else None), f'{label}.od')
    id_ = _pos_num(raw.get('id') if raw.get('id') is not None else (defaults['id'] if defaults else None), f'{label}.id')
    t = _pos_num(raw.get('t') if raw.get('t') is not None else (defaults['t'] if defaults else None), f'{label}.t')
    require(od > id_ + 1.0, f'{label} 垫圈外径须大于内径。')
    return {'kind': kind, 'od': od, 'id': id_, 't': t, 'standard': 'GB/T 97.1'}


def infer_standard_fastener_from_meta(title: str = '', drawing_or_std: str = '', label: str = '') -> dict | None:
    """Infer and compile a GB/T standard fastener spec from BOM / sheet title metadata (returns None for non-standard parts)."""
    combined = ' '.join(x for x in (drawing_or_std, title, label) if x).strip()
    if not combined:
        return None
    upper = combined.upper().replace('×', 'X').replace('＊', 'X').replace('*', 'X')

    def _try(kind: str, callout: str):
        try:
            return compile_fastener_spec({'kind': kind, 'callout': callout}, label or title or callout)
        except WorkbenchError:
            return None

    # 1. GB/T 75 slotted set screw with long dog point (check BEFORE GB/T 70 / generic screw!)
    if re.search(r'GB/T\s*75\b|紧定螺钉', upper):
        m = re.search(r'M(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)', upper)
        if m:
            return _try('slotted_set_screw', f'M{m[1]}x{m[2]}')

    # 2. GB/T 70 / 70.1 socket head cap screw (or generic "螺钉 M8x20" with standard M-callout)
    if re.search(r'GB/T\s*70(?:\.1)?\b|内六角|螺钉', upper):
        m = re.search(r'M(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)', upper)
        if m:
            return _try('socket_cap_screw', f'M{m[1]}x{m[2]}')

    # 3. GB/T 119 dowel pin (e.g. "销 A4x25" / "GB/T119-86 销A4×25")
    if re.search(r'GB/T\s*119\b|圆柱销|销\s*[AB]?\d', upper):
        m = re.search(r'(?:销\s*)?([AB]?\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)', upper)
        if m:
            return _try('dowel_pin', f'{m[1]}x{m[2]}')

    # 4. GB/T 6170 hex nut (e.g. "螺母 M12" / "GB/T6170-2000 螺母M12")
    if re.search(r'GB/T\s*6170\b|六角螺母|螺母\s*M\d', upper):
        m = re.search(r'M(\d+(?:\.\d+)?)', upper)
        if m:
            return _try('hex_nut', f'M{m[1]}')

    # 5. GB/T 1096 flat key (e.g. "键 5x5x16" / "GB/T1096-2000 键5×5×16")
    if re.search(r'GB/T\s*1096\b|平键|键\s*\d', upper):
        m = re.search(r'(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)', upper)
        if m:
            return _try('flat_key', f'{m[1]}x{m[2]}x{m[3]}')

    # 6. GB/T 97.1 plain washer (ONLY when a nominal size like "垫圈 12" or "GB/T 97.1-2000 12" is present — NEVER matches non-standard "垫圈"!)
    if re.search(r'GB/T\s*97\.1\b', upper) or re.search(r'垫圈\s*\d+\b', upper):
        m = re.search(r'垫圈\s*(\d+)\b', upper) or re.search(r'GB/T\s*97\.1(?:-\d{2,4})?\s+(\d+)\b', upper)
        if m:
            return _try('plain_washer', m[1])

    return None


def _local_aabb_from_plan(pdoc: dict):
    """Derive exact local [min_x, min_y, min_z, max_x, max_y, max_z] mm from a verified 建模执行记录.json."""
    kind = pdoc.get('kind')
    if kind == 'tailstock_body':
        b, bs = pdoc['barrel'], pdoc['base']
        hw = bs['width'] / 2.0
        return (0.0, 0.0, -hw, b['length'], b['center_height'] + b['outer_diameter'] / 2.0, hw)
    if kind == 'turned_shaft_pdf':
        rmax = max((max(s.get('diameter') or 0.0, s.get('left_diameter') or 0.0, s.get('right_diameter') or 0.0) / 2.0
                    for s in pdoc.get('segments', [])), default=10.0)
        return (0.0, -rmax, -rmax, pdoc['length'], rmax, rmax)
    if kind == 'turned_sleeve':
        r = pdoc['outer_radius']
        return (0.0, -r, -r, pdoc['length'], r, r)
    if kind == 'flanged_cover':
        rmax = max((max(s.get('diameter') or 0.0, s.get('left_diameter') or 0.0, s.get('right_diameter') or 0.0) / 2.0
                    for s in pdoc.get('outer', [])), default=10.0)
        return (0.0, -rmax, -rmax, pdoc['length'], rmax, rmax)
    if kind == 'notched_bushing':
        r = pdoc['outer_radius']
        return (0.0, -r, -r, pdoc['length'], r, r)
    if kind == 'handwheel':
        r = pdoc['rim_od'] / 2.0
        return (0.0, -r, -r, pdoc['overall_width'], r, r)
    if kind == 'lever_handle':
        from math import cos as _cos, radians as _rad, sin as _sin
        rh = pdoc['hub_diameter'] / 2.0
        hh = pdoc['hub_height'] / 2.0
        rt = pdoc['tip_radius']
        ang = _rad(pdoc['arm_angle_deg'])
        tx = pdoc['arm_length'] * _cos(ang) + rt
        ty = pdoc['arm_length'] * _sin(ang) + rt
        return (-rh, -hh, -rh, max(rh, tx), max(hh, ty), rh)
    if kind == 'plain_ring':
        r = (pdoc.get('outer_circle_mm') or [0, 0, 10])[2]
        return (-r, -r, 0.0, r, r, float(pdoc.get('depth_mm') or 1.0))
    return None


def _local_aabb_from_fastener(fspec: dict):
    kind = fspec['kind']
    if kind == 'socket_cap_screw':
        r = fspec['dk'] / 2.0
        return (-fspec['k'], -r, -r, fspec['L'], r, r)
    if kind == 'slotted_set_screw':
        r = fspec['d'] / 2.0
        return (0.0, -r, -r, fspec['L'], r, r)
    if kind == 'dowel_pin':
        hl, r = fspec['L'] / 2.0, fspec['d'] / 2.0
        return (-hl, -r, -r, hl, r, r)
    if kind == 'hex_nut':
        r = fspec['S'] / sqrt(3.0)
        return (0.0, -r, -r, fspec['m'], r, r)
    if kind == 'flat_key':
        hb = fspec['b'] / 2.0
        return (0.0, 0.0, -hb, fspec['L'], fspec['h'], hb)
    if kind == 'plain_washer':
        r = fspec['od'] / 2.0
        return (0.0, -r, -r, fspec['t'], r, r)
    return None


def _transform_aabb(aabb, x_v, y_v, z_v, origin):
    x0, y0, z0, x1, y1, z1 = aabb
    mins, maxs = [1e18, 1e18, 1e18], [-1e18, -1e18, -1e18]
    for lx in (x0, x1):
        for ly in (y0, y1):
            for lz in (z0, z1):
                for axis in range(3):
                    w = lx * x_v[axis] + ly * y_v[axis] + lz * z_v[axis] + origin[axis]
                    if w < mins[axis]:
                        mins[axis] = w
                    if w > maxs[axis]:
                        maxs[axis] = w
    return mins, maxs


def compile_assembly_manifest(raw: dict, *, base_dir: Path | None = None, check_files: bool = True) -> tuple[dict, dict]:
    """Validate and compile a model-authored assembly manifest into canonical form ready for SolidWorks execution."""
    require(isinstance(raw, dict) and raw.get('kind') == 'assembly_manifest',
            '装配清单须为 JSON 对象且 kind == "assembly_manifest"。')
    asm_name = str(raw.get('assembly_name') or 'Assembly').strip()
    require(SAFE_NAME_RE.match(asm_name), f'装配体文件名「{asm_name}」包含非法字符或过长。')
    raw_parts = raw.get('parts')
    raw_instances = raw.get('instances')
    require(isinstance(raw_parts, list) and 1 <= len(raw_parts) <= 64, 'parts 须为 1–64 项非空列表。')
    require(isinstance(raw_instances, list) and 1 <= len(raw_instances) <= 128, 'instances 须为 1–128 项非空列表。')

    parts, by_item, filenames = [], {}, set()
    for idx, item in enumerate(raw_parts, 1):
        require(isinstance(item, dict), f'parts[{idx}] 须为对象。')
        item_id = str(item.get('item', '')).strip()
        require(bool(item_id) and len(item_id) <= 16, f'parts[{idx}] 缺少有效 item 序号。')
        require(item_id not in by_item, f'parts 中存在重复的 item 序号：{item_id}')
        name = str(item.get('name') or f'零件{item_id}').strip()[:80]
        filename = str(item.get('filename') or f'{item_id}.SLDPRT').strip()
        require(filename.lower().endswith('.sldprt') and '/' not in filename and '\\' not in filename and '..' not in filename,
                f'parts[{item_id}] 文件名「{filename}」须为单级 .SLDPRT 文件名。')
        require(filename.casefold() not in filenames, f'parts 中存在重复的 filename：{filename}')
        filenames.add(filename.casefold())

        has_source = bool(item.get('source'))
        has_fastener = bool(item.get('fastener'))
        require(has_source != has_fastener, f'parts[{item_id}] 必须且只能提供 source 或 fastener 之一。')
        compiled_item = {'item': item_id, 'name': name, 'filename': filename}
        if has_source:
            src = Path(str(item['source']))
            if not src.is_absolute() and base_dir is not None:
                src = (base_dir / src).resolve()
            if check_files:
                require(src.is_file() and src.suffix.lower() == '.sldprt', f'parts[{item_id}] 源零件不存在或非 .SLDPRT：{src}')
            compiled_item['source'] = str(src)
            # Detect threads & local AABB from sibling 建模执行记录.json if present
            plan_json = src.parent.parent / '建模执行记录.json'
            if plan_json.is_file():
                try:
                    pdoc = json.loads(plan_json.read_text(encoding='utf-8'))
                    fdoc = pdoc.get('fastener') if isinstance(pdoc.get('fastener'), dict) else None
                    if (pdoc.get('threads') or pdoc.get('handle_thread') or pdoc.get('end_bolts')
                            or pdoc.get('top_hole')
                            or (isinstance(pdoc.get('bore'), dict) and pdoc['bore'].get('form') == 'thread')
                            or (fdoc and fdoc.get('kind') in THREADED_FASTENER_KINDS)):
                        compiled_item['has_thread'] = True
                    aabb = _local_aabb_from_fastener(fdoc) if fdoc else _local_aabb_from_plan(pdoc)
                    if aabb is not None:
                        compiled_item['_aabb'] = aabb
                except (OSError, ValueError, KeyError, TypeError):
                    pass
        else:
            fspec = compile_fastener_spec(item['fastener'], f'parts[{item_id}]')
            compiled_item['fastener'] = fspec
            if fspec['kind'] in THREADED_FASTENER_KINDS:
                compiled_item['has_thread'] = True
            aabb = _local_aabb_from_fastener(fspec)
            if aabb is not None:
                compiled_item['_aabb'] = aabb
        parts.append(compiled_item)
        by_item[item_id] = compiled_item

    instances = []
    warnings = []
    seen_poses = set()
    used_items = set()
    first_inst_by_item = {}
    est_mins, est_maxs = [1e18, 1e18, 1e18], [-1e18, -1e18, -1e18]
    has_est_box = False

    for idx, inst in enumerate(raw_instances, 1):
        require(isinstance(inst, dict), f'instances[{idx}] 须为对象。')
        item_id = str(inst.get('item', '')).strip()
        require(item_id in by_item, f'instances[{idx}] 引用了未在 parts 中声明的序号：{item_id}')
        rel = inst.get('relative_to')
        origin = inst.get('origin_mm')
        if rel is not None:
            require(origin is None, f'instances[{idx}]（#{item_id}）不能同时提供 origin_mm 与 relative_to。')
            require(isinstance(rel, dict), f'instances[{idx}]（#{item_id}）relative_to 须为对象。')
            off = rel.get('offset_mm')
            require(isinstance(off, (list, tuple)) and len(off) == 3
                    and all(type(n) in (int, float) and isfinite(n) for n in off),
                    f'instances[{idx}]（#{item_id}）relative_to.offset_mm 须为 [dx, dy, dz] 毫米偏移。')
            if 'ref_index' in rel and rel['ref_index'] is not None:
                ridx = rel['ref_index']
                require(type(ridx) is int and 0 <= ridx < len(instances),
                        f'instances[{idx}]（#{item_id}）relative_to.ref_index 须引用更靠前的已装配实例。')
                ref_inst = instances[ridx]
            elif 'ref_item' in rel and rel['ref_item'] is not None:
                ritem = str(rel['ref_item']).strip()
                require(ritem in first_inst_by_item,
                        f'instances[{idx}]（#{item_id}）relative_to.ref_item="{ritem}" 必须先于本实例出现在 instances 中。')
                ref_inst = first_inst_by_item[ritem]
            else:
                raise WorkbenchError(f'instances[{idx}]（#{item_id}）relative_to 须提供 ref_item 或 ref_index。')
            frame = str(rel.get('frame') or 'world').strip().lower()
            require(frame in {'world', 'local'}, f'instances[{idx}] relative_to.frame 须为 "world" 或 "local"。')
            dx, dy, dz = (float(n) for n in off)
            ro = ref_inst['origin_mm']
            if frame == 'local':
                rx, ry, rz = ref_inst['x_axis'], ref_inst['y_axis'], ref_inst['z_axis']
                origin_mm = [round(ro[k] + dx * rx[k] + dy * ry[k] + dz * rz[k], 6) for k in range(3)]
            else:
                origin_mm = [round(ro[0] + dx, 6), round(ro[1] + dy, 6), round(ro[2] + dz, 6)]
        else:
            require(isinstance(origin, (list, tuple)) and len(origin) == 3
                    and all(type(n) in (int, float) and isfinite(n) and abs(float(n)) <= 50_000.0 for n in origin),
                    f'instances[{idx}]（#{item_id}）origin_mm 须为 [x, y, z] 毫米坐标（或使用 relative_to）。')
            origin_mm = [round(float(n), 6) for n in origin]
        x_v, y_v, z_v = compile_orientation(inst, f'instances[{idx}]（#{item_id}）')
        pose_key = (item_id, tuple(round(n, 3) for n in origin_mm), tuple(round(n, 3) for n in x_v))
        if pose_key in seen_poses:
            warnings.append(f'instances[{idx}]（#{item_id}）在坐标 {origin_mm} 与前序实例重合，请核对是否重复插入。')
        seen_poses.add(pose_key)
        used_items.add(item_id)
        entry = {'item': item_id, 'x_axis': x_v, 'y_axis': y_v, 'z_axis': z_v, 'origin_mm': origin_mm}
        instances.append(entry)
        first_inst_by_item.setdefault(item_id, entry)
        if '_aabb' in by_item[item_id]:
            bmin, bmax = _transform_aabb(by_item[item_id]['_aabb'], x_v, y_v, z_v, origin_mm)
            for k in range(3):
                est_mins[k] = min(est_mins[k], bmin[k])
                est_maxs[k] = max(est_maxs[k], bmax[k])
            has_est_box = True

    unused = [p['item'] for p in parts if p['item'] not in used_items]
    if unused:
        warnings.append(f'以下 BOM 零件未在 instances 中装配：{", ".join(unused)}。')

    clean_parts = [{k: v for k, v in p.items() if k != '_aabb'} for p in parts]
    compiled = {
        'kind': 'assembly_manifest',
        'assembly_name': asm_name,
        'parts': clean_parts,
        'instances': instances,
    }
    est_box = ({
        'min_mm': [round(v, 3) for v in est_mins],
        'max_mm': [round(v, 3) for v in est_maxs],
        'envelope_mm': [round(est_maxs[k] - est_mins[k], 3) for k in range(3)],
    } if has_est_box else None)
    summary = {
        'ok': True,
        'assembly_name': asm_name,
        'bom_item_count': len(clean_parts),
        'instance_count': len(instances),
        'part_items': [p['item'] for p in clean_parts if 'source' in p],
        'fastener_items': [p['item'] for p in clean_parts if 'fastener' in p],
        'unused_items': unused,
        'estimated_bounding_box': est_box,
        'warnings': warnings,
    }
    return compiled, summary


def classify_interferences(interferences: list[dict], compiled: dict, placed: list[dict] | None = None) -> dict:
    """Separate expected cosmetic thread engagements (male major in female minor) from unexpected collisions."""
    by_stem = {Path(p['filename']).stem.casefold(): p for p in compiled['parts']}
    by_inst = {str(row.get('instance') or '').casefold(): row for row in (placed or [])}

    def part_of(comp_name: str):
        stem = comp_name.rsplit('-', 1)[0].casefold()
        return by_stem.get(stem)

    expected_threads, unexpected = [], []
    for row in interferences:
        comps = row.get('components') or []
        parts = [part_of(c) for c in comps]
        is_thread_pair = (len(parts) == 2 and all(parts) and any(p.get('has_thread') for p in parts)
                          and any(p.get('fastener', {}).get('kind') in THREADED_FASTENER_KINDS or p.get('has_thread')
                                  for p in parts))
        both_threaded = len(parts) == 2 and all(p and p.get('has_thread') for p in parts)
        if both_threaded or (is_thread_pair and any(p.get('fastener', {}).get('kind') in THREADED_FASTENER_KINDS for p in parts)):
            expected_threads.append({**row, 'reason': '标准/装饰螺纹副公称大径与底孔小径预期啮合'})
        else:
            poses = {c: by_inst[c.casefold()]['origin_mm'] for c in comps if c.casefold() in by_inst}
            unexpected.append({**row, **({'origins_mm': poses} if poses else {})})
    return {
        'total_count': len(interferences),
        'expected_thread_count': len(expected_threads),
        'unexpected_count': len(unexpected),
        'expected_thread_engagements': expected_threads,
        'unexpected_interferences': unexpected,
    }


def inspect_part_datum(target: Path) -> dict:
    """Extract a concise, standardized local-datum and mating-interface card from a modeled part folder or JSON."""
    target = Path(target).resolve()
    plan_path = report_path = prt_path = None
    if target.is_dir():
        for candidate in (target / '建模执行记录.json', *sorted(target.glob('*/建模执行记录.json'))):
            if candidate.is_file():
                plan_path = candidate
                break
        for candidate in (target / '执行报告.json', *sorted(target.glob('*/执行报告.json'))):
            if candidate.is_file():
                report_path = candidate
                break
        for candidate in (target / 'CAD产物' / '可编辑零件.SLDPRT', *sorted(target.glob('*/CAD产物/*.SLDPRT'))):
            if candidate.is_file():
                prt_path = candidate
                break
    elif target.is_file():
        if target.name == '建模执行记录.json':
            plan_path = target
            if (target.parent / '执行报告.json').is_file():
                report_path = target.parent / '执行报告.json'
            if (target.parent / 'CAD产物' / '可编辑零件.SLDPRT').is_file():
                prt_path = target.parent / 'CAD产物' / '可编辑零件.SLDPRT'
        elif target.name in ('执行报告.json', '任务结果.json'):
            report_path = target
            if (target.parent / '建模执行记录.json').is_file():
                plan_path = target.parent / '建模执行记录.json'
            for candidate in (target.parent / 'CAD产物' / '可编辑零件.SLDPRT', *sorted(target.parent.glob('*/CAD产物/*.SLDPRT'))):
                if candidate.is_file():
                    prt_path = candidate
                    break
        elif target.suffix.lower() == '.sldprt':
            prt_path = target
            for root in (target.parent, target.parent.parent):
                if (root / '建模执行记录.json').is_file():
                    plan_path = root / '建模执行记录.json'
                if (root / '执行报告.json').is_file():
                    report_path = root / '执行报告.json'

    require(plan_path is not None or report_path is not None,
            f'未找到零件的建模方案或执行报告（{target}）。请指定任务目录、建模执行记录.json 或 .SLDPRT 文件。')

    plan = json.loads(plan_path.read_text(encoding='utf-8')) if plan_path else {}
    report = json.loads(report_path.read_text(encoding='utf-8')) if report_path else {}
    kind = plan.get('kind', 'unknown')
    card = {
        'part_file': str(prt_path) if prt_path else None,
        'plan_file': str(plan_path) if plan_path else None,
        'kind': kind,
        'coverage': plan.get('coverage') or report.get('coverage'),
        'cad_validation': report.get('cad_validation'),
        'datum': (plan.get('datum') or {}).get('source'),
        'expected_volume_mm3': plan.get('expected_volume_mm3'),
        'verified_volume_mm3': (report.get('verification') or {}).get('volume_mm3'),
        'interfaces': {},
    }
    if kind == 'turned_shaft_pdf':
        card['interfaces'] = {
            'axis': '+X (x=0 left end -> x=length right end)',
            'length_mm': plan['length'],
            'segments': [{'from': s['from'], 'to': s['to'], 'form': s['form'],
                          'diameter': s.get('diameter') or [s.get('left_diameter'), s.get('right_diameter')],
                          'callout': s.get('callout')} for s in plan.get('segments', [])],
            'threads': plan.get('threads', []),
            'keyways': plan.get('keyways') or plan.get('slots') or [],
            'cross_holes': plan.get('cross_holes', []),
        }
    elif kind == 'turned_sleeve':
        card['interfaces'] = {
            'axis': '+X (x=0 left end -> x=length right end)',
            'length_mm': plan['length'],
            'outer_diameter_mm': round(2.0 * plan['outer_radius'], 6),
            'bore': [{'from': s['from'], 'to': s['to'], 'form': s['form'],
                      'diameter': s.get('diameter') or [s.get('left_diameter'), s.get('right_diameter')]}
                     for s in plan.get('bore', [])],
            'slots': plan.get('slots', []),
            'threads': plan.get('threads', []),
        }
    elif kind == 'flanged_cover':
        outer = [{'from': s['from'], 'to': s['to'], 'form': s['form'],
                  'diameter': s.get('diameter') or [s.get('left_diameter'), s.get('right_diameter')]}
                 for s in plan.get('outer', [])]
        cb = (plan.get('bolt_circle') or {}).get('counterbore') or {}
        card['interfaces'] = {
            'axis': '+X (x=0 left end -> x=length right end)',
            'length_mm': plan['length'],
            'outer': outer,
            'bore': [{'from': s['from'], 'to': s['to'], 'diameter': s.get('diameter')} for s in plan.get('bore', [])],
            'bolt_circle': plan.get('bolt_circle'),
            'orientation_note': (
                f"局部 x=0..{outer[0]['to']} 为 Ø{outer[0]['diameter']} 段，"
                f"沉孔从局部 {cb.get('from_face', '?')} 侧 (x={cb.get('face_x', '?')}) 开口（装配时沉孔开口须朝外侧、止口/小径段朝向壳体端面，必要时用 align x:-X 翻转 180°）"
            ) if outer else '',
        }
    elif kind == 'notched_bushing':
        card['interfaces'] = {
            'axis': '+X (x=0 left end -> x=length right end; notch center on +Y side)',
            'length_mm': plan['length'],
            'outer_diameter_mm': round(2.0 * plan['outer_radius'], 6),
            'bore': plan.get('bore'),
            'notch': plan.get('notch'),
        }
    elif kind == 'lever_handle':
        card['interfaces'] = {
            'axis': 'Hub sphere center at (0,0,0), bore along Y, pin hole along Z, arm tilts in +X/+Y plane',
            'hub_diameter_mm': plan['hub_diameter'], 'hub_height_mm': plan['hub_height'],
            'bore_diameter_mm': plan['bore_diameter'], 'pin_diameter_mm': plan['pin_diameter'],
            'arm_length_mm': plan['arm_length'], 'arm_angle_deg': plan['arm_angle_deg'],
        }
    elif kind == 'handwheel':
        overall_w = float(plan['overall_width'])
        hub_l = float(plan['hub_length'])
        rim_tube_d = round((float(plan['rim_od']) - float(plan['rim_id'])) / 2.0, 3)
        rim_x_range = [0.0, rim_tube_d]
        hub_x_range = [round(overall_w - hub_l, 3), round(overall_w, 3)]
        ht = dict(plan.get('handle_thread') or {})
        if ht.get('radius') is not None:
            ht['rim_x_range'] = rim_x_range
            ht['hole_axis'] = (
                f'+X (轮缘轴向贯通螺孔位于局部 x={rim_x_range[0]}..{rim_x_range[1]}, y=+{ht["radius"]}, z=0；'
                f'手把螺纹段须旋入轮缘孔 x={rim_x_range[0]}..{rim_x_range[1]} 内并使台阶面紧贴轮缘外侧 x={rim_x_range[1]}，'
                f'绝不可放在轮毂右端 x={overall_w} 导致悬空！)'
            )
            ht['local_entry_xyz'] = [rim_tube_d, ht['radius'], 0.0]
        card['interfaces'] = {
            'axis': (
                f'+X (轮缘在局部 x={rim_x_range[0]}..{rim_x_range[1]}，轮毂 Ø{plan["hub_diameter"]:g}/孔 Ø{plan["bore_diameter"]:g} '
                f'在局部 x={hub_x_range[0]}..{hub_x_range[1]}；锁紧垫圈与螺母紧贴轮毂右端面 x={hub_x_range[1]})'
            ),
            'overall_width_mm': plan['overall_width'], 'rim_od_mm': plan['rim_od'], 'rim_id_mm': plan['rim_id'],
            'rim_x_range_mm': rim_x_range,
            'hub_diameter_mm': plan['hub_diameter'], 'hub_length_mm': plan['hub_length'],
            'hub_x_range_mm': hub_x_range,
            'bore_diameter_mm': plan['bore_diameter'], 'keyway': plan.get('keyway'),
            'handle_thread': ht or plan.get('handle_thread'),
        }
    elif kind == 'tailstock_body':
        b = plan['barrel']
        y_top = round(float(b['center_height']) + float(b['outer_diameter']) / 2.0, 3)
        cb_info = dict(plan.get('clamp_boss') or {})
        if cb_info.get('bore_depth') is not None:
            cb_info['y_top'] = y_top
            cb_info['y_bottom'] = round(y_top - float(cb_info.get('height') or cb_info['bore_depth']), 3)
            cb_info['bore_y_range'] = [round(y_top - float(cb_info['bore_depth']), 3), y_top]
        eb_info = dict(plan.get('end_bolts') or {})
        if eb_info.get('pcd') is not None:
            r_pcd = float(eb_info['pcd']) / 2.0
            cy = float(b['center_height'])
            eb_info['left_face_x'] = 0.0
            eb_info['right_face_x'] = float(b['length'])
            eb_info['centers_yz'] = [
                [round(cy + r_pcd, 3), 0.0],
                [round(cy, 3), round(r_pcd, 3)],
                [round(cy - r_pcd, 3), 0.0],
                [round(cy, 3), round(-r_pcd, 3)],
            ]
        th_info = dict(plan.get('top_hole') or {})
        if th_info:
            th_info['y_top'] = y_top
            th_info['z'] = 0.0
            th_info['bore_top_y'] = round(float(b['center_height']) + float(b['bore_diameter']) / 2.0, 3)
        card['interfaces'] = {
            'axis': 'Barrel along +X (x=0..length) at (y=center_height, z=0); base bottom at y=0; clamp boss vertical at (x, z)',
            'envelope_mm': plan['envelope_mm'],
            'barrel': b, 'base': plan['base'],
            'clamp_boss': cb_info, 'end_bolts': eb_info, 'top_hole': th_info,
        }
    elif kind == 'plain_ring':
        card['interfaces'] = {
            'axis': '+Z extrusion (z=0..depth_mm, centered at x=0, y=0)',
            'depth_mm': plan.get('depth_mm'), 'envelope_mm': plan.get('envelope_mm'),
            'outer_radius_mm': (plan.get('outer_circle_mm') or [0, 0, 0])[2],
            'inner_radius_mm': (plan.get('holes_mm') or [[0, 0, 0]])[0][2],
        }
    elif isinstance(kind, str) and kind.startswith('standard_') and isinstance(plan.get('fastener'), dict):
        fspec = plan['fastener']
        fkind = fspec.get('kind', kind.removeprefix('standard_'))
        axis_map = {
            'socket_cap_screw': 'Along +X: head in [-k, 0], shank in [0, L], centered at y=0, z=0',
            'slotted_set_screw': 'Along +X: slotted head at x=0, body in [0, L-dog_l], dog point in [L-dog_l, L], centered at y=0, z=0',
            'dowel_pin': 'Along +X: centered in [-L/2, +L/2], y=0, z=0',
            'hex_nut': 'Along +X: thickness in [0, m], centered at y=0, z=0',
            'flat_key': 'x in [0, L], height y in [0, h], width z in [-b/2, +b/2]',
            'plain_washer': 'Along +X: thickness in [0, t], centered at y=0, z=0',
        }
        card['datum'] = card['datum'] or axis_map.get(fkind, 'Standard GB/T fastener local origin')
        card['interfaces'] = {
            'axis': axis_map.get(fkind, '+X'),
            'fastener': fspec,
        }
    else:
        card['interfaces'] = {'envelope_mm': plan.get('envelope_mm') or (report.get('verification') or {}).get('envelope_mm')}

    # Attach exact local AABB [min_x, min_y, min_z, max_x, max_y, max_z] so assembly agents never need extra read_file calls!
    aabb = (
        _local_aabb_from_fastener(plan['fastener'])
        if isinstance(kind, str) and kind.startswith('standard_') and isinstance(plan.get('fastener'), dict)
        else _local_aabb_from_plan(plan)
    )
    if isinstance(card.get('interfaces'), dict) and card['interfaces'].get('axis'):
        card['axis'] = card['interfaces']['axis']
    if aabb is not None:
        card['local_aabb_mm'] = [round(float(v), 3) for v in aabb]
    return card
