"""Read a turned-sleeve drawing from a vector PDF page.

The stroked outlines of the full-section main view give the profile topology and approximate sizes. The vision
model only transcribes printed callouts; each callout is then bound to one observed feature, and the solid is
built from the printed values. Any callout that cannot be bound, or a feature without a callout, stops the task
with its location on the sheet.
"""
from __future__ import annotations

from collections import defaultdict
from io import BytesIO
from math import atan2, hypot, pi
import re

from connections import WorkbenchError
from sleeve_reconstruction import TOL, require, sleeve_part_plan, taper_ratio, thread_callout

ANGLE_TOL = .012          # radians; strokes this close to the axis direction count as axis-parallel
SNAP = 1.6                # endpoint tolerance in preview pixels
SAMPLES = 600


def outline_width(edges):
    """Threshold separating visible outlines from thin lines, from the widest width carrying real length."""
    total = defaultdict(float)
    for x0, y0, x1, y1, width, _ in edges:
        total[round(width, 2)] += hypot(x1 - x0, y1 - y0)
    overall = sum(total.values())
    widths = sorted(w for w, length in total.items() if length >= .02 * overall)
    require(len(widths) >= 2 and widths[-1] >= 1.6 * widths[0],
            'PDF 图线没有可区分的粗实线和细实线，无法回读零件轮廓。')
    return widths[-1] * .75


def orientation(edge):
    x0, y0, x1, y1 = edge[:4]
    angle = atan2(y1 - y0, x1 - x0) % pi
    if angle < ANGLE_TOL or angle > pi - ANGLE_TOL:
        return 'h'
    if abs(angle - pi / 2) < ANGLE_TOL:
        return 'v'
    return 'o'


def merged_rows(edges, kind):
    """Axis-parallel straight strokes merged into (coordinate, start, end) rows."""
    grouped = defaultdict(list)
    for edge in edges:
        if edge[5] is not None or orientation(edge) != kind:
            continue
        x0, y0, x1, y1 = edge[:4]
        key, a, b = ((y0 + y1) / 2, min(x0, x1), max(x0, x1)) if kind == 'h' else ((x0 + x1) / 2, min(y0, y1), max(y0, y1))
        grouped[round(key * 2) / 2].append((a, b))
    rows = []
    for key in sorted(grouped):
        spans = sorted(grouped[key])
        current = list(spans[0])
        for a, b in spans[1:]:
            if a <= current[1] + SNAP:
                current[1] = max(current[1], b)
            else:
                rows.append((key, *current))
                current = [a, b]
        rows.append((key, *current))
    return rows


def overlap(a0, a1, b0, b1):
    return max(0., min(a1, b1) - max(a0, b0))


def register(edges, size_px):
    """Axis, end faces and outer silhouette of the dominant horizontal turned view, in preview pixels."""
    width_px, _ = size_px
    threshold = outline_width(edges)
    thick = [edge for edge in edges if edge[4] >= threshold]
    thin = [edge for edge in edges if edge[4] < threshold]
    horizontal = [row for row in merged_rows(thick, 'h') if row[2] - row[1] < .8 * width_px]  # not the frame
    vertical = merged_rows(thick, 'v')
    axes = set()
    for i, (ya, a0, a1) in enumerate(horizontal):
        for yb, b0, b1 in horizontal[i + 1:]:
            if yb - ya >= 25 and overlap(a0, a1, b0, b1) >= 20:
                axes.add(round((ya + yb) / 2 * 2) / 2)
    scored = []
    for axis in axes:
        support = 0.
        for y, a0, a1 in horizontal:
            if y < axis:
                support += sum(overlap(a0, a1, b0, b1) for m, b0, b1 in horizontal if abs(m - (2 * axis - y)) <= 1.)
        scored.append((support, axis))
    require(scored, '未在 PDF 页上找到轴线水平、上下对称的回转体主视图。')
    support, axis = max(scored)
    mirrored = [(y, a0, a1) for y, a0, a1 in horizontal
                if any(abs(m - (2 * axis - y)) <= 1. and overlap(a0, a1, b0, b1) > 0 for m, b0, b1 in horizontal)]
    radius = max(abs(y - axis) for y, _, _ in mirrored)
    silhouette = [(y, a0, a1) for y, a0, a1 in horizontal if abs(abs(y - axis) - radius) <= 1.]
    left, right = min(a0 for _, a0, _ in silhouette), max(a1 for _, _, a1 in silhouette)
    reach = .05 * (right - left) + 4
    band = (axis - radius, axis + radius)
    lefts = [x for x, y0, y1 in vertical if left - reach <= x <= left + 1 and overlap(y0, y1, *band) >= .3 * radius]
    rights = [x for x, y0, y1 in vertical if right - 1 <= x <= right + reach and overlap(y0, y1, *band) >= .3 * radius]
    require(lefts and rights, '主视图端面轮廓不完整，无法确定零件两端。')
    frame = {'axis_px': axis, 'x_left_px': min(lefts), 'x_right_px': max(rights), 'radius_px': radius,
             'outline_threshold_pt': threshold, 'symmetric_support_px': support}
    frame['view_box_px'] = [frame['x_left_px'], axis - radius, frame['x_right_px'], axis + radius]
    return frame


def callout_box(edges, frame, observed, px_per_pt):
    """Crop for the main-view callouts: dimension rows whose ends sit on the view's stations, chained outward."""
    threshold = frame['outline_threshold_pt']
    axis, radius, x0, x1 = frame['axis_px'], frame['radius_px'], frame['x_left_px'], frame['x_right_px']
    marks = [x0 + u for u in observed['stations_px']]
    marks += [x0 + u for slot in observed['slots'] for u in (slot['from_px'], slot['to_px'])]
    arrow = 6 * px_per_pt * 72 / 25.4
    gap = 14 * px_per_pt * 72 / 25.4
    on_mark = lambda x: min(abs(x - m) for m in marks) <= arrow
    rows = [row for row in merged_rows([e for e in edges if e[4] < threshold], 'h') if on_mark(row[1]) and on_mark(row[2])]
    top, bottom = axis - radius, axis + radius
    for y, *_ in sorted(rows, key=lambda row: -row[0]):
        if top - gap <= y < top - 2:
            top = y
    for y, *_ in sorted(rows):
        if bottom + 2 < y <= bottom + gap:
            bottom = y
    span = x1 - x0
    return [x0 - .16 * span, top - 34, x1 + .16 * span, bottom + 8]


def half_pieces(edges, frame, sign):
    """Thick strokes of one half view as (u0, v0, u1, v1, curve) pixels: u from the left face, v off the axis."""
    axis, x0, x1, r = frame['axis_px'], frame['x_left_px'], frame['x_right_px'], frame['radius_px']
    pieces = []
    for ax, ay, bx, by, width, curve in edges:
        if width < frame['outline_threshold_pt']:
            continue
        va, vb = sign * (ay - axis), sign * (by - axis)
        if (min(ax, bx) >= x0 - SNAP and max(ax, bx) <= x1 + SNAP and min(va, vb) >= -SNAP
                and max(va, vb) <= r + SNAP):
            pieces.append((ax - x0, va, bx - x0, vb, curve))
    return pieces


def crossings(pieces, u):
    values = []
    for ua, va, ub, vb, curve in pieces:
        if abs(ub - ua) > 1e-6 and min(ua, ub) <= u <= max(ua, ub):
            values.append((va + (u - ua) / (ub - ua) * (vb - va), curve))
    return [row for row in values if row[0] > .5]


def inner_samples(pieces, length):
    rows = []
    for step in range(1, SAMPLES):
        u = length * step / SAMPLES
        values = crossings(pieces, u)
        rows.append((u, *min(values)) if values else (u, None, None))
    return rows


def vertical_lines(pieces, length):
    return sorted(((ua + ub) / 2, min(va, vb), max(va, vb)) for ua, va, ub, vb, curve in pieces
                  if curve is None and abs(ua - ub) < .6 and 3 * SNAP < (ua + ub) / 2 < length - 3 * SNAP)


def fit(points):
    n = len(points)
    mu, mv = sum(p[0] for p in points) / n, sum(p[1] for p in points) / n
    suu = sum((p[0] - mu) ** 2 for p in points)
    slope = sum((p[0] - mu) * (p[1] - mv) for p in points) / suu if suu else 0.
    residual = max(abs(p[1] - (mv + slope * (p[0] - mu))) for p in points)
    return mu, mv, slope, residual


def observe(edges, frame):
    """Observed sleeve geometry in pixels: bore intervals, steps, chamfers, fillet arcs and top keyways."""
    length = frame['x_right_px'] - frame['x_left_px']
    radius = frame['radius_px']
    lower, upper = half_pieces(edges, frame, 1), half_pieces(edges, frame, -1)
    steps = [row for row in vertical_lines(lower, length) if row[2] < radius - 2 * SNAP]
    stations = [0.]
    for u, *_ in steps:
        if u - stations[-1] > 2 * SNAP:
            stations.append(u)
    stations.append(length)
    samples = inner_samples(lower, length)
    require(all(v is not None for _, v, _ in samples), '主视图内孔轮廓未贯通两端，当前只支持通孔轴套。')
    intervals, fillets = [], []
    for a, b in zip(stations, stations[1:]):
        points = [(u, v) for u, v, _ in samples if a + SNAP < u < b - SNAP]
        margin = max(4 * SNAP, .08 * (b - a))
        core = [p for p in points if a + margin < p[0] < b - margin]
        require(len(core) >= 4, f'主视图 {a:.0f}–{b:.0f} px 段的内孔轮廓过短，无法判别。')
        mu, mv, slope, residual = fit(core)
        require(residual <= 1.2, f'主视图 {a:.0f}–{b:.0f} px 段的内孔轮廓不是直线或锥线，当前不支持。')
        line = lambda u, mu=mu, mv=mv, slope=slope: mv + slope * (u - mu)
        middle = min(range(len(points)), key=lambda k: abs(points[k][0] - mu))
        first = last = middle
        while first > 0 and abs(points[first - 1][1] - line(points[first - 1][0])) <= 1.:
            first -= 1
        while last < len(points) - 1 and abs(points[last + 1][1] - line(points[last + 1][0])) <= 1.:
            last += 1
        # A rounded concave corner bends the boundary toward the step before it reaches the station.
        for station, reach, inside in ((a, points[first][0] - a, a > 0), (b, b - points[last][0], b < length)):
            if inside and reach > 2.5 * SNAP:
                fillets.append({'station_px': station, 'size_px': reach})
        intervals.append({'from_px': a, 'to_px': b, 'left_px': line(a), 'right_px': line(b), 'slope': slope,
                          'fit_residual_px': residual})
    corners = {}
    for side, u in (('outer_left', 0.), ('outer_right', length)):
        sloped = [(ua, va, ub, vb) for ua, va, ub, vb, curve in lower if curve is None
                  and orientation((ua, va, ub, vb)) == 'o' and min(abs(ua - u), abs(ub - u)) <= SNAP
                  and max(va, vb) >= radius - SNAP]
        if sloped:
            ua, va, ub, vb = sloped[0]
            corners[side] = (abs(ub - ua) + abs(vb - va)) / 2
    lower_rows = {round(v): (u0, u1) for v, u0, u1 in
                  ((p[1], min(p[0], p[2]), max(p[0], p[2])) for p in lower if p[4] is None and orientation(p[:4]) == 'h')}
    slots = []
    upper_h = [(p[1], min(p[0], p[2]), max(p[0], p[2])) for p in upper if p[4] is None and orientation(p[:4]) == 'h']
    upper_v = [((p[0] + p[2]) / 2, min(p[1], p[3]), max(p[1], p[3])) for p in upper
               if p[4] is None and orientation(p[:4]) == 'v']
    inner_max = max(max(i['left_px'], i['right_px']) for i in intervals)
    for v, u0, u1 in sorted(upper_h):
        if not inner_max + 2 * SNAP < v < radius - 2 * SNAP or any(abs(k - v) <= 1 and overlap(u0, u1, *span) > 0
                                                                for k, span in lower_rows.items()):
            continue
        walls = [x for x, w0, w1 in upper_v if min(abs(x - u0), abs(x - u1)) <= SNAP and w0 <= v + SNAP and w1 >= radius - 2 * SNAP]
        if len({round(x) for x in walls}) >= 2 and not any(abs(s['from_px'] - u0) <= SNAP for s in slots):
            slots.append({'from_px': u0, 'to_px': u1, 'floor_px': v})
    return {'length_px': length, 'radius_px': radius, 'stations_px': stations, 'bore': intervals,
            'fillets': fillets, 'chamfers': corners, 'slots': slots}


def slot_width_view(edges, frame, slot):
    """Width of a top keyway from its projected outline (two parallel strokes aligned with the slot ends)."""
    axis, radius, x0 = frame['axis_px'], frame['radius_px'], frame['x_left_px']
    rows = [row for row in merged_rows([e for e in edges if e[4] >= frame['outline_threshold_pt']], 'h')
            if abs(row[0] - axis) > radius + 4]
    found = []
    for i, (ya, a0, a1) in enumerate(rows):
        for yb, b0, b1 in rows[i + 1:]:
            h = yb - ya
            if h <= 2 or abs(a0 - b0) > SNAP or abs(a1 - b1) > SNAP:
                continue
            if abs(a0 - (x0 + slot['from_px'] + h / 2)) <= 2 * SNAP and abs(a1 - (x0 + slot['to_px'] - h / 2)) <= 2 * SNAP:
                found.append({'width_px': h, 'box_px': [a0 - h / 2, ya, a1 + h / 2, yb]})
    require(len(found) == 1, '未找到与主视图键槽两端对正的键槽局部视图，无法核对槽宽。')
    return found[0]


CALLOUTS = """这是一张轴套零件图的全剖主视图局部。抄录图中标注，输出一个 JSON 对象：
{"outer":[],"bore":[],"axial":[],"overall":null}
outer：外圆直径，按台阶段从左到右原样抄文本，保留直径符号和公差代号。
bore：内孔从左到右逐段列出，每段为 {"form":"taper、cylinder 或 thread","callout":"原样文本","diameter":"该段所注直径文本或 null","diameter_end":"small、large 或 null"}。
锥孔的 callout 写锥度（如 1:20），diameter 写锥孔端部所注直径，diameter_end 写该直径注在锥孔小端还是大端。圆柱孔 callout 写直径。螺纹 callout 逐字抄螺纹代号。
axial：所有沿轴线方向的水平尺寸数字，不含总长，同一数字出现两次就写两次。overall：最下方从左端面到右端面的总长。
逐个看竖排文字。数字读不清写 null，禁止用像素测距离或编造数字。只返回 JSON。"""

DETAILS = """读这张轴套零件图，只输出一个 JSON 对象：
{"slot":{"width":null,"opposite_to_floor":null},"thread":null,"notes":{"fillet":null,"chamfer":null}}
slot：键槽断面或局部视图标注的槽宽，以及断面上「圆最远侧外缘到槽底」的尺寸（不是槽深）。没有键槽写 null。
thread：内螺纹代号，逐个字符照抄，区分字母 L、数字 1 和字母 I。没有螺纹写 null。
notes：技术要求中未注圆角、未注倒角的原文（如 未注圆角R2）。没有写 null。
数字读不清写 null，禁止编造。只返回 JSON。"""


def numeric(raw, what):
    if isinstance(raw, str):
        match = re.fullmatch(r'\s*[Øø⌀Φφϕɸ∅Фф]?\s*(\d+(?:\.\d+)?)\s*(?:[A-Za-z]{1,2}\d{1,2})?\s*', raw)
        require(match, f'{what}「{raw}」不是可识别的数字标注。')
        raw = float(match[1])
    require(type(raw) in (int, float) and 0 < raw <= 10_000, f'{what}缺失或无效。')
    return float(raw)


def within(measured, printed, rel, absolute):
    return abs(measured - printed) <= max(absolute, rel * printed)


STANDARD_SUFFIXES = {'', 'LH', 'RH', '5H', '6H', '7H', '6G', '7G', 'LH6H', 'LH7H'}


def bind_main(observed, callouts):
    """Bind the main-view transcription to the observed outline: scale, axial chain, outer and bore segments."""
    overall = numeric(callouts['overall'], '总长')
    scale = observed['length_px'] / overall
    mm = lambda px: px / scale
    radius_mm = mm(observed['radius_px'])
    require(isinstance(callouts['outer'], list) and len(callouts['outer']) == 1,
            '轴套外圆须恰有一个直径标注；阶梯外圆按阶梯轴路线处理。')
    outer_d = numeric(callouts['outer'][0], '外径')
    require(within(2 * radius_mm, outer_d, .04, .8),
            f'外径标注 {callouts["outer"][0]} 与主视图外轮廓（约 Ø{2 * radius_mm:.1f}）不符。')
    bore = callouts['bore']
    require(isinstance(bore, list) and len(bore) == len(observed['bore']),
            f'内孔标注 {len(bore) if isinstance(bore, list) else 0} 段，主视图内孔轮廓 {len(observed["bore"])} 段，'
            '请逐段核对锥孔、台阶孔和螺纹孔。')
    stations = [(0., 'end'), (observed['length_px'], 'end')]
    stations += [(u, 'step') for u in observed['stations_px'][1:-1]]
    for slot in observed['slots']:
        stations += [(slot['from_px'], 'slot'), (slot['to_px'], 'slot')]
    stations.sort()
    chain = [[0, len(stations) - 1, overall]]
    for raw in callouts['axial']:
        value = numeric(raw, '轴向尺寸')
        matches = sorted((abs(mm(b[0] - a[0]) - value), i, j) for i, a in enumerate(stations)
                         for j, b in enumerate(stations) if j > i and within(mm(b[0] - a[0]), value, .015, .7))
        require(matches and (len(matches) == 1 or matches[1][0] - matches[0][0] > .5),
                f'轴向尺寸 {value:g} 无法唯一对应主视图上的端面、台阶或键槽端，请只抄录主视图的轴向尺寸。')
        if [matches[0][1], matches[0][2]] not in [row[:2] for row in chain]:
            chain.append([matches[0][1], matches[0][2], value])
    positions, queue = {0: 0.}, [0]
    for node in queue:
        for a, b, value in chain:
            for here, there, sign in ((a, b, 1), (b, a, -1)):
                if here != node:
                    continue
                target = positions[node] + sign * value
                if there in positions:
                    require(abs(positions[there] - target) <= 1e-6, '轴向尺寸链闭合冲突，请核对标注。')
                else:
                    positions[there] = target
                    queue.append(there)
    missing = [mm(u) for i, (u, _) in enumerate(stations) if i not in positions]
    require(not missing, '主视图' + '、'.join(f'距左端约 {u:.0f} mm' for u in missing) + ' 处缺少轴向定位尺寸。')
    for i, (u, _) in enumerate(stations):
        require(within(mm(u), positions[i], .03, 1.5),
                f'距左端约 {mm(u):.1f} mm 的轮廓位置与尺寸链推得的 {positions[i]:g} mm 不符。')
    at = {round(u, 3): positions[i] for i, (u, _) in enumerate(stations)}
    rows, record = [], []
    for index, (printed, seen) in enumerate(zip(bore, observed['bore'], strict=True)):
        require(isinstance(printed, dict) and printed.get('form') in ('taper', 'cylinder', 'thread')
                and isinstance(printed.get('callout'), str), f'第 {index + 1} 段内孔的形式或标注未读出。')
        a, b = at[round(seen['from_px'], 3)], at[round(seen['to_px'], 3)]
        left_mm, right_mm = 2 * mm(seen['left_px']), 2 * mm(seen['right_px'])
        sloped = abs(left_mm - right_mm) > max(.6, .02 * (b - a))
        where = f'距左端 {a:g}–{b:g} mm 的内孔'
        if printed['form'] == 'taper':
            require(sloped, f'{where}标注为锥孔，主视图轮廓却是圆柱孔。')
            ratio = taper_ratio(printed['callout'])
            measured = (b - a) / abs(left_mm - right_mm)
            require(within(measured, ratio, .25, 0), f'{where}锥度 {printed["callout"]} 与轮廓斜率（约 1:{measured:.1f}）不符。')
            d = numeric(printed.get('diameter'), '锥孔端径')
            end = printed.get('diameter_end')
            # The printed diameter sits at one end; the drawn ends decide unless both fit the tolerance.
            fits = [side for side, drawn in (('left', left_mm), ('right', right_mm)) if within(drawn, d, .08, 1.5)]
            require(fits, f'{where}所注 Ø{d:g} 与两端图形（约 Ø{left_mm:.1f}、Ø{right_mm:.1f}）都不符。')
            small_side = 'left' if left_mm < right_mm else 'right'
            if len(fits) == 1:
                side = fits[0]
            else:
                require(end in ('small', 'large'), f'{where}的端径未注明属于小端还是大端。')
                side = small_side if end == 'small' else ('right' if small_side == 'left' else 'left')
            on_left = side == 'left'
            end = 'small' if side == small_side else 'large'
            other = d + (b - a) / ratio if end == 'small' else d - (b - a) / ratio
            require(other > 0, f'{where}的锥度与长度推得的端径无效。')
            left_d, right_d = (d, other) if on_left else (other, d)
            rows.append({'form': 'taper', 'callout': printed['callout'].strip(), 'from': a, 'to': b,
                         'left_diameter': round(left_d, 6), 'right_diameter': round(right_d, 6),
                         'printed_diameter': d, 'printed_end': 'left' if on_left else 'right'})
            record.append({'printed': f'{printed["callout"]}，{end == "small" and "小端" or "大端"} Ø{d:g}',
                           'drawn_mm': [round(left_mm, 2), round(right_mm, 2)], 'from': a, 'to': b})
        elif printed['form'] == 'cylinder':
            require(not sloped, f'{where}标注为圆柱孔，主视图轮廓却是锥线。')
            d = numeric(printed.get('diameter') or printed['callout'], '内孔直径')
            require(within(left_mm, d, .06, 1.), f'{where}所注 Ø{d:g} 与图形（约 Ø{left_mm:.1f}）不符。')
            rows.append({'form': 'cylinder', 'callout': printed['callout'].strip(), 'diameter': d, 'from': a, 'to': b})
            record.append({'printed': printed['callout'], 'drawn_mm': round(left_mm, 2), 'from': a, 'to': b})
        else:
            require(not sloped, f'{where}标注为螺纹，主视图轮廓却是锥线。')
            thread = thread_callout(printed['callout'])
            require(within(left_mm, thread['minor'], .08, 1.2) or within(left_mm, thread['nominal'], .04, .8),
                    f'{where}螺纹 {printed["callout"]} 与图形（约 Ø{left_mm:.1f}）不符。')
            rows.append({'form': 'thread', 'callout': printed['callout'].strip(), 'from': a, 'to': b})
            record.append({'printed': printed['callout'], 'drawn_mm': round(left_mm, 2), 'from': a, 'to': b})
    return {'overall': overall, 'scale': scale, 'outer_d': outer_d, 'outer_callout': callouts['outer'][0].strip(),
            'stations': stations, 'positions': positions, 'chain': chain, 'at': at, 'bore': rows, 'record': record}


def bind_details(observed, main, details, slot_views):
    """Bind the slot section, the thread designation and the general notes; return spec and open questions."""
    mm = lambda px: px / main['scale']
    at, questions = main['at'], []
    rows = [dict(row) for row in main['bore']]
    for row in rows:
        if row['form'] != 'thread':
            continue
        text = details.get('thread')
        if isinstance(text, str) and text.strip():
            again, first = thread_callout(text), thread_callout(row['callout'])
            require(again['nominal'] == first['nominal'] and again['pitch'] == first['pitch'],
                    f'两次识读的螺纹规格不一致：{row["callout"]}、{text}。')
            if again['suffix'] != first['suffix']:
                questions.append(f'螺纹代号两次识读分别为「{row["callout"]}」和「{text.strip()}」，请核对原图后缀。')
            elif not first['suffix'] and again['suffix']:
                row['callout'] = text.strip()
        suffix = thread_callout(row['callout'])['suffix']
        if suffix not in STANDARD_SUFFIXES:
            questions.append(f'螺纹代号「{row["callout"]}」的后缀「{suffix}」不是 GB/T 197 标记（左旋为 LH），'
                             '已按公称直径和粗牙螺距建模，旋向和公差带请确认。')
    notes = details.get('notes') if isinstance(details.get('notes'), dict) else {}

    def note(key, letter):
        text = notes.get(key)
        if not text:
            return None
        match = re.search(letter + r'\s*(\d+(?:\.\d+)?)', str(text).upper())
        require(match, f'技术要求「{text}」中未读出 {letter} 值。')
        return float(match[1]), str(text).strip()

    chamfer, fillet = note('chamfer', 'C'), note('fillet', 'R')
    chamfers = []
    for edge, size_px in sorted(observed['chamfers'].items()):
        side = '左' if edge == 'outer_left' else '右'
        require(chamfer is not None, f'{side}端外圆画有倒角，但未读出倒角尺寸或未注倒角要求。')
        require(within(mm(size_px), chamfer[0], .35, .6), f'{side}端倒角图形（约 {mm(size_px):.1f}）与「{chamfer[1]}」不符。')
        chamfers.append({'edge': edge, 'size': chamfer[0], 'source': chamfer[1]})
    fillets = []
    for row in observed['fillets']:
        station = at[round(row['station_px'], 3)]
        require(fillet is not None, f'距左端 {station:g} mm 的内孔台阶画有圆角，但未读出圆角要求。')
        require(.35 * fillet[0] <= mm(row['size_px']) <= 1.6 * fillet[0] + .3,
                f'距左端 {station:g} mm 的圆角图形（约 R{mm(row["size_px"]):.1f}）与「{fillet[1]}」不符。')
        fillets.append({'station': station, 'radius': fillet[0], 'source': fillet[1]})
    slots = []
    require(len(observed['slots']) <= 1, '当前轴套读图只支持单个顶部键槽，多键槽请分项确认。')
    printed = details.get('slot') if isinstance(details.get('slot'), dict) else {}
    for slot, view in zip(observed['slots'], slot_views, strict=True):
        width = numeric(printed.get('width'), '键槽宽度')
        opposite = numeric(printed.get('opposite_to_floor'), '对边至槽底尺寸')
        require(within(mm(view['width_px']), width, .08, .6), f'键槽宽 {width:g} 与局部视图（约 {mm(view["width_px"]):.1f}）不符。')
        floor = opposite - main['outer_d'] / 2
        require(within(mm(slot['floor_px']), floor, .06, .6), f'对边至槽底 {opposite:g} 与主视图槽底位置不符。')
        start, end = at[round(slot['from_px'], 3)], at[round(slot['to_px'], 3)]
        slots.append({'side': 'top', 'from': start, 'length': end - start, 'width': width, 'floor': floor,
                      'opposite_to_floor': opposite})
    positions = main['positions']
    spec = {'kind': 'turned_sleeve', 'overall_length': main['overall'],
            'outer': [{'callout': main['outer_callout'], 'diameter': main['outer_d'], 'from': 0., 'to': main['overall']}],
            'bore': rows, 'chamfers': chamfers, 'fillets': fillets, 'slots': slots,
            'evidence': {'axial_chain': [[positions[a], positions[b], value] for a, b, value in main['chain']],
                         'stations_mm': [{'position': positions[i], 'kind': kind}
                                         for i, (_, kind) in enumerate(main['stations'])],
                         'bore_binding': main['record'], 'scale_px_per_mm': main['scale']}}
    return spec, questions


def crop_image(jpeg, box, size_px):
    from PIL import Image

    image = Image.open(BytesIO(jpeg)).convert('RGB')
    sx, sy = image.width / size_px[0], image.height / size_px[1]
    l, t, r, b = box
    x0, y0 = max(0, round(l * sx)), max(0, round(t * sy))
    x1, y1 = min(image.width, round(r * sx)), min(image.height, round(b * sy))
    require(x1 - x0 >= 16 and y1 - y0 >= 16, '主视图标注裁切区域超出页图范围。')
    crop = image.crop((x0, y0, x1, y1))
    return crop.resize((crop.width * 2, crop.height * 2), Image.Resampling.LANCZOS)


def prepare(path, page, size_px):
    """Vector-only pass: no model calls. Raises when the page has no registrable turned main view."""
    from pdf_vectors import page_strokes

    edges, px_per_pt = page_strokes(path, page, size_px)
    frame = register(edges, size_px)
    observed = observe(edges, frame)
    has_taper = any(abs(b['right_px'] - b['left_px']) > max(1.5, .02 * (b['to_px'] - b['from_px']))
                    for b in observed['bore'])
    require(len(observed['bore']) >= 2 or observed['slots'] or has_taper,
            '未检测到多段内孔、锥孔或键槽特征，不按复合轴套专线处理。')
    frame['callout_box_px'] = callout_box(edges, frame, observed, px_per_pt)
    slot_views = [slot_width_view(edges, frame, slot) for slot in observed['slots']]
    return {'frame': frame, 'observed': observed, 'slot_views': slot_views}


def read_main(prepared, jpeg, size_px, routes, cancel, attempts):
    from shaft_photo import shaft_profiles, visual_json

    reader = routes['interpret'][0]

    def check(raw):
        require(isinstance(raw, dict) and raw.keys() == {'outer', 'bore', 'axial', 'overall'}
                and isinstance(raw['axial'], list), '模型未返回外径、内孔、轴向尺寸和总长。')
        return raw, bind_main(prepared['observed'], raw)

    crop = crop_image(jpeg, prepared['frame']['callout_box_px'], size_px)
    shapes = '、'.join('锥孔' if abs(b['right_px'] - b['left_px']) > max(1.5, .02 * (b['to_px'] - b['from_px']))
                     else '圆柱孔或螺纹' for b in prepared['observed']['bore'])
    prompt = (CALLOUTS + f'\n主视图矢量轮廓从左到右共有 {len(prepared["observed"]["bore"])} 段内孔'
              f'（依次为：{shapes}）。锥孔端部的直径标注必须填在该锥孔对象的 diameter 字段中，不要拆成单独的圆柱孔段。')
    return visual_json(crop, prompt, reader, shaft_profiles(reader, routes), cancel, check,
                       attempts=attempts, purpose='主视图标注')


def read_details(prepared, main, jpeg, routes, cancel, data, attempts):
    from PIL import Image
    from shaft_photo import shaft_profiles, visual_json

    reader = routes['classify_views'][0]

    def check(raw):
        require(isinstance(raw, dict) and raw.keys() == {'slot', 'thread', 'notes'}, '模型未返回键槽、螺纹和技术要求。')
        spec, questions = bind_details(prepared['observed'], main, raw, prepared['slot_views'])
        return raw, questions, sleeve_part_plan(spec, data)

    page = Image.open(BytesIO(jpeg)).convert('RGB')
    return visual_json(page, DETAILS, reader, shaft_profiles(reader, routes), cancel, check,
                       attempts=attempts, purpose='断面、螺纹与技术要求')


def read_sleeve(path, page, jpeg, size_px, routes, cancel, data, evidence):
    """Whole reading pass outside the staged workflow (used by diagnostics and tests)."""
    prepared = prepare(path, page, size_px)
    evidence.update(frame=prepared['frame'], observed=prepared['observed'], slot_views=prepared['slot_views'])
    attempts = evidence.setdefault('vision_attempts', [])
    (callouts, main), first = read_main(prepared, jpeg, size_px, routes, cancel, attempts)
    (details, questions, plan), second = read_details(prepared, main, jpeg, routes, cancel, data, attempts)
    evidence.update(callouts=callouts, details=details)
    return plan, questions, [first, second]
