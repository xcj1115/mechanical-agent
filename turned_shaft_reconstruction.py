"""Nominal geometry and analytical verification for PDF-driven turned shafts/rods.

Supports stepped cylinders, external tapers (e.g. 1:20), pointed cones, external
metric threads, relief grooves, end chamfers, shoulder fillets, keyway slots,
and transverse through pin holes.
"""
from __future__ import annotations

from math import atan, atan2, cos, degrees, hypot, isclose, pi, sin, sqrt

from connections import WorkbenchError
from sleeve_reconstruction import (TOL, check_segments, fillet_corner, number,
                                   require, taper_ratio, thread_callout)

SPEC_KEYS = {'kind', 'overall_length', 'segments', 'grooves', 'chamfers', 'fillets', 'slots', 'cross_holes', 'evidence'}


def _arc_direction(start, end, center):
    cross = (start[0] - center[0]) * (end[1] - center[1]) - (start[1] - center[1]) * (end[0] - center[0])
    return 1 if cross > 0 else -1


def _read_segments(rows, length):
    check_segments(rows, length, '轴段')
    segments = []
    for row in rows:
        form = row.get('form')
        a, b = float(row['from']), float(row['to'])
        span = b - a
        seg = {'form': form, 'from': a, 'to': b, 'callout': (row.get('callout') or '').strip()}
        if form == 'cylinder':
            d = number(row.get('diameter'), '轴段直径')
            seg.update(left_diameter=d, right_diameter=d, diameter=d)
        elif form == 'thread':
            thread = thread_callout(row.get('callout'))
            d = thread['nominal']
            seg.update(left_diameter=d, right_diameter=d, diameter=d, thread=thread)
        elif form == 'taper':
            left = float(row.get('left_diameter', -1))
            right = float(row.get('right_diameter', -1))
            require(left >= 0 and right >= 0 and (left > 0 or right > 0) and not isclose(left, right, abs_tol=1e-4),
                    f'距左端 {a:g}–{b:g} mm 的锥段端径无效。')
            if left > 0 and right > 0 and seg['callout']:
                ratio = taper_ratio(seg['callout'])
                require(isclose(abs(left - right), span / ratio, abs_tol=1e-4),
                        f'锥段 {seg["callout"]} 两端直径与长度 {span:g} mm 不符。')
                seg['ratio'] = ratio
            else:
                seg['ratio'] = span / abs(left - right)
            seg.update(
                left_diameter=round(left, 6),
                right_diameter=round(right, 6),
                half_angle_deg=degrees(atan(abs(right - left) / (2 * span))),
                pointed=(left == 0 or right == 0),
            )
            if row.get('printed_end') in ('left', 'right') and row.get('printed_diameter') is not None:
                pd = number(row['printed_diameter'], '锥段所注端径')
                target_d = left if row['printed_end'] == 'left' else right
                require(isclose(pd, target_d, abs_tol=1e-4), '锥段所注直径与其所在端不符。')
                seg.update(printed_diameter=pd, printed_end=row['printed_end'])
        else:
            raise WorkbenchError('轴段只支持圆柱段、外锥段和外螺纹段。')
        segments.append(seg)
    return segments


def _radius_at(segments, x, side='mid'):
    for seg in segments:
        if seg['from'] - TOL <= x <= seg['to'] + TOL:
            if isclose(x, seg['from'], abs_tol=TOL) and side == 'left':
                continue
            if isclose(x, seg['to'], abs_tol=TOL) and side == 'right':
                continue
            t = (x - seg['from']) / (seg['to'] - seg['from'])
            return (seg['left_diameter'] + t * (seg['right_diameter'] - seg['left_diameter'])) / 2
    raise WorkbenchError(f'无法在轴向位置 {x:g} mm 处找到对应轴段。')


def _apply_grooves(segments, raw_grooves, length):
    """Splice cylindrical relief grooves into the base segments and return (profile_segments, grooves)."""
    require(isinstance(raw_grooves, list) and len(raw_grooves) <= 8, '环槽/退刀槽数据格式无效。')
    if not raw_grooves:
        return [dict(s) for s in segments], []
    grooves = []
    for row in raw_grooves:
        require(isinstance(row, dict), '环槽记录须为对象。')
        a, b = float(row.get('from', -1)), float(row.get('to', -1))
        d = number(row.get('diameter'), '环槽底径')
        require(0 < a < b < length and b - a >= .3, f'环槽轴向范围 {a:g}–{b:g} mm 无效。')
        grooves.append({'from': a, 'to': b, 'diameter': d, 'width': round(b - a, 6)})
    grooves.sort(key=lambda g: g['from'])
    for g0, g1 in zip(grooves, grooves[1:]):
        require(g0['to'] < g1['from'] - .2, '相邻环槽发生重叠。')

    # Splice each groove into the overlapping cylindrical/threaded segment.
    out = [dict(s) for s in segments]
    for g in grooves:
        ga, gb, gd = g['from'], g['to'], g['diameter']
        updated = []
        placed = False
        for seg in out:
            sa, sb = seg['from'], seg['to']
            if gb <= sa + TOL or ga >= sb - TOL:
                updated.append(seg)
                continue
            require(seg['form'] in ('cylinder', 'thread') and ga >= sa - TOL and gb <= sb + TOL,
                    f'环槽 {ga:g}–{gb:g} mm 须位于单一圆柱或螺纹段内。')
            require(gd < seg['left_diameter'] - .2, f'环槽底径 Ø{gd:g} 须小于所在轴段直径。')
            if ga > sa + TOL:
                updated.append({**seg, 'to': ga})
            updated.append({'form': 'groove', 'from': ga, 'to': gb, 'callout': f'Ø{gd:g}',
                            'diameter': gd, 'left_diameter': gd, 'right_diameter': gd})
            if gb < sb - TOL:
                updated.append({**seg, 'from': gb})
            placed = True
        require(placed, f'环槽 {ga:g}–{gb:g} mm 未匹配到轴段。')
        out = updated
    return out, grooves


def _read_chamfers(raw_chamfers, profile_segs, length):
    require(isinstance(raw_chamfers, list) and len(raw_chamfers) <= 2, '端面倒角列表无效。')
    chamfers = {}
    for row in raw_chamfers:
        require(isinstance(row, dict) and row.get('end') in ('left', 'right'), '端面倒角须指定 left 或 right。')
        end = row['end']
        require(end not in chamfers, f'{end} 端倒角重复。')
        size = number(row.get('size'), '端面倒角尺寸')
        seg = profile_segs[0] if end == 'left' else profile_segs[-1]
        r_end = (seg['left_diameter'] if end == 'left' else seg['right_diameter']) / 2
        span = seg['to'] - seg['from']
        require(r_end > size + .2 and span > size + .2, f'{end} 端倒角 C{size:g} 超出端部几何范围。')
        chamfers[end] = size
    return chamfers


def _read_fillets(raw_fillets, profile_segs, chamfers, length):
    require(isinstance(raw_fillets, list) and len(raw_fillets) <= 12, '轴肩/端部圆角列表无效。')
    fillets = []
    seen = set()
    for row in raw_fillets:
        require(isinstance(row, dict), '圆角记录须为对象。')
        station = float(row.get('station', -1))
        radius = number(row.get('radius'), '圆角半径')
        require(0 <= station <= length and round(station, 6) not in seen, f'圆角位置 {station:g} mm 无效或重复。')
        require(not (isclose(station, 0.0, abs_tol=TOL) and 'left' in chamfers), '左端同时指定了倒角和圆角。')
        require(not (isclose(station, length, abs_tol=TOL) and 'right' in chamfers), '右端同时指定了倒角和圆角。')
        seen.add(round(station, 6))
        fillets.append({'station': station, 'radius': radius})
    return fillets


def _read_slots(raw_slots, segments):
    require(isinstance(raw_slots, list) and len(raw_slots) <= 4, '键槽列表无效。')
    slots = []
    for index, row in enumerate(raw_slots, 1):
        require(isinstance(row, dict), '键槽记录须为对象。')
        x = number(row.get('x'), '键槽起点')
        span = number(row.get('length'), '键槽长度')
        width = number(row.get('width'), '键槽宽度')
        opposite = number(row.get('opposite_to_floor'), '键槽对边至槽底尺寸')
        host = next((s for s in segments if s['form'] == 'cylinder'
                     and s['from'] - TOL <= x and x + span <= s['to'] + TOL), None)
        require(host is not None, f'键槽 {x:g}–{x + span:g} mm 须完整位于单一圆柱轴段内。')
        radius = host['diameter'] / 2
        depth = host['diameter'] - opposite
        floor = radius - depth
        require(width < host['diameter'] - .5 and span > width + .2 and .2 < depth < radius - .5,
                f'键槽宽 {width:g}、长 {span:g} 或深 {depth:g} 与 Ø{host["diameter"]:g} 轴段冲突。')
        slots.append({
            'section': str(row.get('section') or chr(64 + index)),
            'x': x, 'length': span, 'width': width, 'radius': radius,
            'opposite_to_floor': opposite, 'depth': round(depth, 6), 'floor': round(floor, 6),
        })
    return slots


def _read_cross_holes(raw_holes, segments, slots):
    require(isinstance(raw_holes, list) and len(raw_holes) <= 4, '横向孔列表无效。')
    holes = []
    for row in raw_holes:
        require(isinstance(row, dict), '横向孔记录须为对象。')
        x = number(row.get('x'), '横向孔轴向位置')
        d = number(row.get('diameter'), '横向孔直径')
        r_h = d / 2
        host = next((s for s in segments if s['form'] == 'cylinder'
                     and s['from'] + r_h + .2 <= x <= s['to'] - r_h - .2), None)
        require(host is not None, f'横向孔 Ø{d:g}（x={x:g} mm）须完整位于单一圆柱轴段内。')
        radius = host['diameter'] / 2
        require(r_h < radius - .5, f'横向孔 Ø{d:g} 相对所在轴段 Ø{host["diameter"]:g} 过大。')
        require(all(x + r_h <= s['x'] - .2 or x - r_h >= s['x'] + s['length'] + .2 for s in slots),
                f'横向孔（x={x:g} mm）与键槽发生轴向干涉。')
        holes.append({'x': x, 'diameter': d, 'radius': r_h, 'host_radius': radius, 'host_diameter': host['diameter']})
    return holes


def _build_outline(profile_segs, chamfers, fillets, length):
    """Build closed counter-clockwise half-section outline [(p0, p1) or (p0, p1, center, dir)]."""
    pts = []
    first = profile_segs[0]
    last = profile_segs[-1]
    r0 = first['left_diameter'] / 2
    r_last = last['right_diameter'] / 2

    if r0 > TOL:
        pts.append((0.0, 0.0))
        if 'left' in chamfers:
            c = chamfers['left']
            pts.append((0.0, round(r0 - c, 6)))
            pts.append((round(c, 6), round(r0, 6)))
        else:
            pts.append((0.0, round(r0, 6)))
    else:
        pts.append((0.0, 0.0))

    for index, seg in enumerate(profile_segs):
        a, b = seg['from'], seg['to']
        rl, rr = seg['left_diameter'] / 2, seg['right_diameter'] / 2
        x_start = chamfers['left'] if index == 0 and 'left' in chamfers else a
        x_end = length - chamfers['right'] if index == len(profile_segs) - 1 and 'right' in chamfers else b
        # For a chamfered taper, interpolate radius at chamfer end
        if index == 0 and 'left' in chamfers and seg['form'] == 'taper':
            t = (x_start - a) / (b - a)
            y_start = rl + t * (rr - rl)
            pts[-1] = (round(x_start, 6), round(y_start, 6))
        elif index > 0:
            prev = pts[-1]
            if not (isclose(prev[0], x_start, abs_tol=TOL) and isclose(prev[1], rl, abs_tol=TOL)):
                pts.append((round(x_start, 6), round(rl, 6)))
        if index == len(profile_segs) - 1 and 'right' in chamfers and seg['form'] == 'taper':
            t = (x_end - a) / (b - a)
            y_end = rl + t * (rr - rl)
            pts.append((round(x_end, 6), round(y_end, 6)))
        else:
            pts.append((round(x_end, 6), round(rr, 6)))

    if r_last > TOL:
        if 'right' in chamfers:
            c = chamfers['right']
            pts.append((round(length, 6), round(r_last - c, 6)))
        pts.append((round(length, 6), 0.0))

    # Deduplicate consecutive identical points
    clean = [pts[0]]
    for p in pts[1:]:
        if hypot(p[0] - clean[-1][0], p[1] - clean[-1][1]) > TOL:
            clean.append(p)
    if hypot(clean[-1][0] - clean[0][0], clean[-1][1] - clean[0][1]) <= TOL:
        clean.pop()

    # Apply shoulder fillets (concave inner step corners) and end rounds (convex outer corners at x=0 or x=length)
    fillet_map = {round(f['station'], 6): f['radius'] for f in fillets}
    used_fillets = set()
    outline = []
    n = len(clean)
    corner_arcs = {}
    for i in range(n):
        prev_p = clean[(i - 1) % n]
        cur_p = clean[i]
        next_p = clean[(i + 1) % n]
        key = round(cur_p[0], 6)
        if key not in fillet_map or cur_p[1] <= TOL:
            continue
        v1 = (cur_p[0] - prev_p[0], cur_p[1] - prev_p[1])
        v2 = (next_p[0] - cur_p[0], next_p[1] - cur_p[1])
        axis_aligned = ((abs(v1[0]) <= TOL and abs(v2[1]) <= TOL) or (abs(v1[1]) <= TOL and abs(v2[0]) <= TOL))
        if not axis_aligned:
            continue
        is_end = isclose(cur_p[0], 0.0, abs_tol=TOL) or isclose(cur_p[0], length, abs_tol=TOL)
        other_y = prev_p[1] if abs(v1[0]) <= TOL else next_p[1]
        if is_end:
            if cur_p[1] < other_y:
                continue
        else:
            if cur_p[1] > other_y:
                continue
        rho = fillet_map[key]
        require(hypot(*v1) >= rho - TOL and hypot(*v2) >= rho - TOL,
                f'位置 {cur_p[0]:g} mm 处的圆角 R{rho:g} 超出相邻边长度。')
        arc_start, arc_end, center = fillet_corner(prev_p, cur_p, next_p, rho)
        corner_arcs[i] = (arc_start, arc_end, center, _arc_direction(arc_start, arc_end, center))
        used_fillets.add(key)

    require(len(used_fillets) == len(fillet_map), '存在无法匹配到直角轴肩或端部的圆角标注。')

    for i in range(n):
        nxt = (i + 1) % n
        seg_start = corner_arcs[i][1] if i in corner_arcs else clean[i]
        seg_end = corner_arcs[nxt][0] if nxt in corner_arcs else clean[nxt]
        edge_vec = (clean[nxt][0] - clean[i][0], clean[nxt][1] - clean[i][1])
        trim_vec = (seg_end[0] - seg_start[0], seg_end[1] - seg_start[1])
        require(edge_vec[0] * trim_vec[0] + edge_vec[1] * trim_vec[1] >= -TOL,
                f'相邻圆角在 {clean[i][0]:g}–{clean[nxt][0]:g} mm 处发生重叠。')
        if hypot(*trim_vec) > TOL:
            outline.append((seg_start, seg_end))
        if nxt in corner_arcs:
            outline.append(corner_arcs[nxt])
    return outline


def expected_volume(plan, slots=None, cross_holes=None):
    """Exact revolved solid volume minus keyway slots and transverse through holes (mm³)."""
    from numpy.polynomial.legendre import leggauss

    nodes, weights = leggauss(32)

    def integrate(fn, a, b):
        half = (b - a) / 2
        return float(half * sum(w * fn(a + half * (t + 1)) for t, w in zip(nodes, weights, strict=True)))

    total = 0.0
    for row in plan['outline']:
        (x0, y0), (x1, y1) = row[:2]
        if len(row) == 2:
            if not isclose(x1, x0, abs_tol=1e-12):
                total += pi * (x1 - x0) * (y0 * y0 + y0 * y1 + y1 * y1) / 3.0
        else:
            cx, cy = row[2]
            direction = row[3]
            r = hypot(x0 - cx, y0 - cy)
            a0, a1 = atan2(y0 - cy, x0 - cx), atan2(y1 - cy, x1 - cx)
            if direction > 0 and a1 <= a0:
                a1 += 2 * pi
            elif direction < 0 and a1 >= a0:
                a1 -= 2 * pi
            # dx/dt = -r sin(t), y(t) = cy + r sin(t); integrate pi * y^2 * dx/dt dt
            total += pi * integrate(lambda t: (cy + r * sin(t)) ** 2 * (-r * sin(t)), a0, a1)

    for slot in (plan['slots'] if slots is None else slots):
        r = slot['width'] / 2
        floor, radius = slot['floor'], slot['radius']
        total -= integrate(
            lambda theta: (sqrt(radius ** 2 - (r * sin(theta)) ** 2) - floor)
            * (slot['length'] - 2 * r + 2 * r * cos(theta)) * r * cos(theta),
            -pi / 2, pi / 2,
        )

    for hole in (plan['cross_holes'] if cross_holes is None else cross_holes):
        r_h, R = hole['radius'], hole['host_radius']
        # u = r_h * sin(t) removes endpoint singularity: V = 4 * r_h^2 * int_{-pi/2}^{pi/2} sqrt(R^2 - r_h^2 sin^2 t) * cos^2 t dt
        total -= 4.0 * (r_h ** 2) * integrate(
            lambda t: sqrt(max(0.0, R * R - (r_h * sin(t)) ** 2)) * (cos(t) ** 2),
            -pi / 2, pi / 2,
        )

    return total


def turned_shaft_part_plan(spec, data):
    """Validate and compile a PDF-driven turned shaft specification into a native build plan."""
    require(isinstance(spec, dict) and set(spec) == SPEC_KEYS and spec['kind'] == 'turned_shaft_pdf',
            'PDF 回转轴零件方案字段缺失或类型不符。')
    length = number(spec['overall_length'], '总长')
    segments = _read_segments(spec['segments'], length)
    profile_segs, grooves = _apply_grooves(segments, spec['grooves'], length)
    chamfers = _read_chamfers(spec['chamfers'], profile_segs, length)
    fillets = _read_fillets(spec['fillets'], profile_segs, chamfers, length)
    slots = _read_slots(spec['slots'], segments)
    cross_holes = _read_cross_holes(spec['cross_holes'], segments, slots)
    outline = _build_outline(profile_segs, chamfers, fillets, length)

    max_r = max(max(s['left_diameter'], s['right_diameter']) for s in segments) / 2
    threads = []
    for seg in profile_segs:
        if seg['form'] == 'thread':
            th = seg['thread']
            threads.append({
                'callout': th['callout'], 'nominal': th['nominal'], 'pitch': th['pitch'],
                'minor': th['minor'], 'suffix': th['suffix'], 'pitch_source': th['pitch_source'],
                'from': seg['from'], 'to': seg['to'],
                'chamfer_left': chamfers.get('left', 0.0) if isclose(seg['from'], 0.0, abs_tol=TOL) else 0.0,
                'chamfer_right': chamfers.get('right', 0.0) if isclose(seg['to'], length, abs_tol=TOL) else 0.0,
            })

    operations = [{'feature': '回转轴半剖截面回转（外圆柱、外锥、退刀槽、倒角与圆角）'}]
    for th in threads:
        operations.append({'feature': f'外螺纹装饰线 {th["callout"]}', 'from_mm': th['from'], 'to_mm': th['to']})
    for slot in slots:
        operations.append({'feature': f'键槽 {slot["section"]}（宽 {slot["width"]:g}、深 {slot["depth"]:g} mm）'})
    for idx, hole in enumerate(cross_holes, 1):
        operations.append({'feature': f'横向通孔 {idx}（Ø{hole["diameter"]:g}，x={hole["x"]:g} mm）'})

    ident = data['evidence'][0]['id']
    plan = {
        'kind': 'turned_shaft_pdf',
        'coverage': 'complete_for_pdf_turned_shaft',
        'source_sha256': data['source_sha256'],
        **({'page': data['page']} if data.get('page') is not None else {}),
        'unit': data['requested_unit'],
        'page_evidence_id': ident,
        'length': length,
        'max_radius': max_r,
        'envelope_mm': [length, 2 * max_r, 2 * max_r],
        'segments': segments,
        'profile_segments': profile_segs,
        'grooves': grooves,
        'chamfers': chamfers,
        'fillets': fillets,
        'threads': threads,
        'slots': slots,
        'cross_holes': cross_holes,
        'outline': outline,
        'drawing_geometry': spec,
        'ordered_operations': operations,
        'datum': {'references': [ident], 'source': '左端面与回转轴线交点为原点，X 轴为回转轴。'},
    }
    plan['expected_volume_mm3'] = round(expected_volume(plan), 6)
    require(plan['expected_volume_mm3'] > 0, '回转轴实体体积无效。')
    return plan
