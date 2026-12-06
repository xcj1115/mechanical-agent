"""Nominal geometry of a turned sleeve: one outer diameter, a through bore with taper, steps and thread, keyways."""
from __future__ import annotations

from math import atan, atan2, cos, degrees, hypot, isclose, isfinite, pi, sin, sqrt
import re

from connections import WorkbenchError

# GB/T 193 coarse pitches for common metric sizes; other pitches must be printed in the callout.
COARSE_PITCH = {3: .5, 4: .7, 5: .8, 6: 1., 8: 1.25, 10: 1.5, 12: 1.75, 14: 2., 16: 2., 18: 2.5, 20: 2.5,
                22: 2.5, 24: 3., 27: 3., 30: 3.5, 33: 3.5, 36: 4., 39: 4., 42: 4.5, 45: 4.5, 48: 5., 52: 5.,
                56: 5.5, 60: 5.5, 64: 6.}
TOL = 1e-6
SPEC_KEYS = {'kind', 'overall_length', 'outer', 'bore', 'chamfers', 'fillets', 'slots', 'evidence'}


def require(condition, message):
    if not condition:
        raise WorkbenchError(message)


def number(raw, what):
    require(type(raw) in (int, float) and isfinite(raw) and 0 < raw <= 10_000, f'{what}缺失或不是有效的正数。')
    return float(raw)


def thread_callout(text):
    """Nominal size, pitch and suffix of a metric thread callout such as M24-LH or M24×1.5."""
    require(isinstance(text, str) and text.strip(), '螺纹代号缺失。')
    flat = text.strip().upper().replace('×', 'X').replace('*', 'X').replace(' ', '')
    match = re.fullmatch(r'M(\d+(?:\.\d+)?)(?:X(\d+(?:\.\d+)?))?(?:-?([0-9A-Z]{1,6}))?', flat)
    require(match, f'螺纹代号「{text}」不是可识别的普通螺纹规格。')
    nominal = float(match[1])
    pitch = float(match[2]) if match[2] else (COARSE_PITCH.get(int(nominal)) if nominal.is_integer() else None)
    require(pitch, f'螺纹代号「{text}」未注螺距，且不在粗牙螺距表内。')
    return {'callout': text.strip(), 'nominal': nominal, 'pitch': pitch, 'suffix': match[3] or '',
            'pitch_source': 'printed' if match[2] else 'GB/T 193 粗牙',
            # GB/T 196 basic minor diameter D1 = D - 1.0825 P.
            'minor': round(nominal - 1.0825317547 * pitch, 6)}


def taper_ratio(text):
    require(isinstance(text, str), '锥度标注缺失。')
    match = re.fullmatch(r'\s*(?:锥度\s*)?[▷◁<>∠]?\s*1\s*[:：]\s*(\d+(?:\.\d+)?)\s*', text)
    require(match and float(match[1]) >= 1, f'锥度标注「{text}」不是 1:n 形式。')
    return float(match[1])


def check_segments(rows, length, what):
    require(isinstance(rows, list) and 1 <= len(rows) <= 12, f'{what}分段缺失或过多。')
    position = 0.
    for row in rows:
        require(isinstance(row, dict) and type(row.get('from')) in (int, float) and type(row.get('to')) in (int, float)
                and isclose(row['from'], position, abs_tol=TOL) and row['to'] - row['from'] > .2,
                f'{what}分段不连续或长度过短。')
        position = row['to']
    require(isclose(position, length, abs_tol=TOL), f'{what}分段未覆盖总长。')


def bore_radius(segment, x):
    a, b = segment['from'], segment['to']
    left, right = segment['left_diameter'] / 2, segment['right_diameter'] / 2
    return left + (right - left) * (x - a) / (b - a)


def read_bore(rows, length):
    segments = []
    for index, row in enumerate(rows):
        form = row.get('form')
        segment = {'form': form, 'from': float(row['from']), 'to': float(row['to']), 'callout': row.get('callout')}
        if form == 'taper':
            ratio = taper_ratio(row['callout'])
            left, right = number(row['left_diameter'], '锥孔端径'), number(row['right_diameter'], '锥孔端径')
            span = segment['to'] - segment['from']
            require(isclose(abs(left - right), span / ratio, abs_tol=1e-6),
                    f'锥孔两端直径与锥度 1:{ratio:g}、长度 {span:g} mm 不符。')
            require(row.get('printed_end') in ('left', 'right') and isclose(
                number(row.get('printed_diameter'), '锥孔所注直径'),
                left if row['printed_end'] == 'left' else right, abs_tol=TOL), '锥孔所注直径与其所在端不符。')
            segment.update(left_diameter=left, right_diameter=right, ratio=ratio,
                           half_angle_deg=degrees(atan(1 / (2 * ratio))),
                           printed_diameter=float(row['printed_diameter']), printed_end=row['printed_end'])
        elif form == 'cylinder':
            diameter = number(row['diameter'], '内孔直径')
            segment.update(left_diameter=diameter, right_diameter=diameter, diameter=diameter)
        elif form == 'thread':
            require(index in (0, len(rows) - 1), '内螺纹须从一端端面开始。')
            thread = thread_callout(row['callout'])
            segment.update(left_diameter=thread['minor'], right_diameter=thread['minor'], thread=thread)
        else:
            raise WorkbenchError('内孔分段只支持锥孔、圆柱孔和普通内螺纹。')
        segments.append(segment)
    for a, b in zip(segments, segments[1:]):
        require(not isclose(a['right_diameter'], b['left_diameter'], abs_tol=1e-4),
                f'内孔在 {a["to"]:g} mm 处的相邻分段直径相同，应合并为一段。')
    return segments


def fillet_corner(previous, corner, following, rho):
    """Arc (start, end, center) rounding a right-angle corner between two axis-parallel edges."""
    def unit(a, b):
        d = hypot(b[0] - a[0], b[1] - a[1])
        return (b[0] - a[0]) / d, (b[1] - a[1]) / d
    u1, u2 = unit(corner, previous), unit(corner, following)
    require(abs(u1[0] * u2[0] + u1[1] * u2[1]) < 1e-9 and min(abs(u1[0]), abs(u1[1])) < 1e-12
            and min(abs(u2[0]), abs(u2[1])) < 1e-12, '内孔圆角只用于轴向与端面之间的直角台阶。')
    start = (corner[0] + rho * u1[0], corner[1] + rho * u1[1])
    end = (corner[0] + rho * u2[0], corner[1] + rho * u2[1])
    center = (corner[0] + rho * (u1[0] + u2[0]), corner[1] + rho * (u1[1] + u2[1]))
    return start, end, center


def sleeve_part_plan(spec, data):
    require(isinstance(spec, dict) and set(spec) == SPEC_KEYS and spec.get('kind') == 'turned_sleeve',
            '轴套建模记录缺少所需字段。')
    length = number(spec['overall_length'], '总长')
    outer, bore = spec['outer'], spec['bore']
    check_segments(outer, length, '外圆')
    check_segments(bore, length, '内孔')
    require(len(outer) == 1, '当前轴套路线只支持单一外径，阶梯外圆按阶梯轴路线建模。')
    radius = number(outer[0]['diameter'], '外径') / 2
    segments = read_bore(bore, length)
    for segment in segments:
        for x in (segment['from'], segment['to']):
            require(radius - bore_radius(segment, x) >= .5, '内孔与外圆之间的壁厚不足 0.5 mm，或内孔大于外圆。')

    chamfers = {}
    for row in spec['chamfers']:
        require(isinstance(row, dict) and row.get('edge') in ('outer_left', 'outer_right')
                and row['edge'] not in chamfers, '倒角只支持两端外圆棱边，每端一处。')
        size = number(row.get('size'), '倒角')
        end = segments[0] if row['edge'] == 'outer_left' else segments[-1]
        wall = radius - bore_radius(end, end['from'] if row['edge'] == 'outer_left' else end['to'])
        require(size < wall - .2 and size < length / 4, '端部倒角超出壁厚或外圆长度。')
        chamfers[row['edge']] = size

    # Inner boundary from left to right, with two corners at every step station.
    corners = [(0., segments[0]['left_diameter'] / 2)]
    for a, b in zip(segments, segments[1:]):
        corners += [(a['to'], a['right_diameter'] / 2), (b['from'], b['left_diameter'] / 2)]
    corners.append((length, segments[-1]['right_diameter'] / 2))
    rounded = {}
    for row in spec['fillets']:
        require(isinstance(row, dict) and type(row.get('station')) in (int, float), '内孔圆角格式无效。')
        station, rho = float(row['station']), number(row.get('radius'), '圆角半径')
        index = next((i for i, (a, b) in enumerate(zip(segments, segments[1:])) if isclose(a['to'], station, abs_tol=TOL)),
                     None)
        require(index is not None and index not in rounded, '内孔圆角须落在内孔台阶处，且每处一次。')
        a, b = segments[index], segments[index + 1]
        wide, step = (a, 1 + 2 * index) if a['right_diameter'] > b['left_diameter'] else (b, 2 + 2 * index)
        height = abs(a['right_diameter'] - b['left_diameter']) / 2
        require(wide['form'] == 'cylinder' and rho < height and rho < (wide['to'] - wide['from']) / 2,
                f'{station:g} mm 处的内孔圆角超出台阶高度或相邻孔长。')
        rounded[index] = (step, rho)
    corner_radius = {step: rho for step, rho in rounded.values()}

    inner = []
    cursor = corners[0]
    for i in range(1, len(corners)):
        corner = corners[i]
        if i in corner_radius:
            start, end, center = fillet_corner(corners[i - 1], corner, corners[i + 1], corner_radius[i])
            inner += [(cursor, start), (start, end, center)]
            cursor = end
        else:
            inner.append((cursor, corner))
            cursor = corner
    inner = [piece for piece in inner if hypot(piece[1][0] - piece[0][0], piece[1][1] - piece[0][1]) > TOL]

    c_left, c_right = chamfers.get('outer_left', 0.), chamfers.get('outer_right', 0.)
    points = [corners[0], (0., radius - c_left)] + ([(c_left, radius)] if c_left else [])
    points += [(length - c_right, radius)] + ([(length, radius - c_right)] if c_right else []) + [corners[-1]]
    outline = list(zip(points, points[1:]))
    outline += [(piece[1], piece[0], *piece[2:]) for piece in reversed(inner)]
    require(all(hypot(a[1][0] - b[0][0], a[1][1] - b[0][1]) < TOL for a, b in zip(outline, outline[1:] + outline[:1])),
            '轴套半剖轮廓不闭合。')

    slots = []
    for row in spec['slots']:
        require(isinstance(row, dict) and row.get('side') == 'top', '键槽须位于主视图上方的外圆。')
        x, span = number(row.get('from'), '键槽起点'), number(row.get('length'), '键槽长度')
        width, floor = number(row.get('width'), '键槽宽度'), number(row.get('floor'), '槽底位置')
        r = width / 2
        under = [bore_radius(s, t) for s in segments for t in (max(s['from'], x), min(s['to'], x + span))
                 if s['from'] < x + span and s['to'] > x]
        require(span > width and x >= c_left and x + span <= length - c_right
                and max(under) + .5 < floor < sqrt(radius ** 2 - r ** 2),
                '键槽长度、宽度、槽底或轴向位置与外圆或内孔冲突。')
        slots.append({'section': chr(65 + len(slots)), 'x': x, 'length': span, 'width': width, 'floor': floor,
                      'depth': radius - floor, 'radius': radius})
    slots.sort(key=lambda slot: slot['x'])
    require(all(a['x'] + a['length'] < b['x'] for a, b in zip(slots, slots[1:])), '两个键槽相交。')
    threads = [{**s['thread'], 'from': s['from'], 'to': s['to']} for s in segments if s['form'] == 'thread']
    operations = [{'feature': '轴套半剖截面回转（外圆、锥孔、台阶孔、螺纹底孔、倒角与圆角）'}]
    operations += [{'feature': f"键槽 {slot['section']}（宽 {slot['width']:g}、深 {slot['depth']:g} mm）"} for slot in slots]
    return {'kind': 'turned_sleeve', 'coverage': 'complete_for_pdf_turned_sleeve',
            'source_sha256': data['source_sha256'], 'page': data.get('page'), 'unit': data['requested_unit'],
            'page_evidence_id': data['evidence'][0]['id'], 'drawing_geometry': spec,
            'length': length, 'outer_radius': radius, 'bore': segments, 'chamfers': chamfers,
            'fillets': [{'station': segments[i]['to'], 'radius': rho} for i, (_, rho) in sorted(rounded.items())],
            'outline': outline, 'slots': slots, 'threads': threads, 'ordered_operations': operations}


def section_volume(outline, steps=64):
    """Volume of the closed half section revolved about X, from its first moment (Green's theorem)."""
    from numpy.polynomial.legendre import leggauss

    nodes, weights = leggauss(steps)
    moment = 0.
    for piece in outline:
        (x0, y0), (x1, y1) = piece[:2]
        if len(piece) == 2:
            moment += -(x1 - x0) * (y0 * y0 + y0 * y1 + y1 * y1) / 6  # ∮ -y²/2 dx
            continue
        cx, cy = piece[2]
        r = hypot(x0 - cx, y0 - cy)
        a0 = atan2(y0 - cy, x0 - cx)
        sweep = atan2(y1 - cy, x1 - cx) - a0
        sweep = (sweep + pi) % (2 * pi) - pi  # Fillets are quarter arcs, never the long way round.
        half = sweep / 2
        for t, w in zip(nodes, weights, strict=True):
            angle = a0 + half * (t + 1)
            y = cy + r * sin(angle)
            moment += w * (-y * y / 2) * (-r * sin(angle) * half)
    return abs(2 * pi * moment)


def slot_volume(slot):
    from numpy.polynomial.legendre import leggauss

    nodes, weights = leggauss(48)
    r, radius, floor, length = slot['width'] / 2, slot['radius'], slot['floor'], slot['length']
    total = 0.
    for t, w in zip(nodes, weights, strict=True):
        theta = t * pi / 2
        total += w * (sqrt(radius ** 2 - (r * sin(theta)) ** 2) - floor) * (length - 2 * r + 2 * r * cos(theta)) * r * cos(theta)
    return total * pi / 2


def expected_volume(plan, slots=None):
    slots = plan['slots'] if slots is None else slots
    return section_volume(plan['outline']) - sum(slot_volume(slot) for slot in slots)
