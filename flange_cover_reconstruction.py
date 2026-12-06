"""Nominal geometry and analytical verification for PDF-driven flanged covers.

Supports revolved stepped/tapered flange covers with stepped central bores,
outer/bore chamfers, arbitrary-angle shoulder fillets (including vertical-to-cone junctions),
and circular pitch-circle arrays of through or counterbored bolt holes.
"""
from __future__ import annotations

from math import atan, atan2, cos, degrees, hypot, isclose, pi, radians, sin

from connections import WorkbenchError
from sleeve_reconstruction import TOL, check_segments, number, require

SPEC_KEYS = {'kind', 'overall_length', 'outer', 'bore', 'chamfers', 'fillets', 'bolt_circle', 'evidence'}


def _arc_direction(start, end, center):
    cross = (start[0] - center[0]) * (end[1] - center[1]) - (start[1] - center[1]) * (end[0] - center[0])
    return 1 if cross > 0 else -1


def _fillet_general(prev_p, cur_p, next_p, radius):
    """Exact tangent circular fillet of radius `radius` at an arbitrary corner prev_p -> cur_p -> next_p."""
    v1 = (prev_p[0] - cur_p[0], prev_p[1] - cur_p[1])
    v2 = (next_p[0] - cur_p[0], next_p[1] - cur_p[1])
    l1, l2 = hypot(*v1), hypot(*v2)
    require(l1 > TOL and l2 > TOL, '圆角相邻边长度无效。')
    u1 = (v1[0] / l1, v1[1] / l1)
    u2 = (v2[0] / l2, v2[1] / l2)
    dot = max(-1.0, min(1.0, u1[0] * u2[0] + u1[1] * u2[1]))
    # Half-angle theta/2 between u1 and u2: tan(theta/2) = sqrt((1 - dot)/(1 + dot))
    require(abs(1.0 - abs(dot)) > 1e-6, '圆角处相邻边共线，无法倒圆角。')
    half_tan = ((1.0 - dot) / (1.0 + dot)) ** 0.5
    trim = radius / half_tan
    require(l1 >= trim - TOL and l2 >= trim - TOL, f'位置 {cur_p[0]:g} mm 处圆角 R{radius:g} 超出相邻边长。')
    start = (round(cur_p[0] + trim * u1[0], 6), round(cur_p[1] + trim * u1[1], 6))
    end = (round(cur_p[0] + trim * u2[0], 6), round(cur_p[1] + trim * u2[1], 6))
    bx, by = u1[0] + u2[0], u1[1] + u2[1]
    bl = hypot(bx, by)
    dist_c = hypot(trim, radius)
    center = (round(cur_p[0] + dist_c * bx / bl, 6), round(cur_p[1] + dist_c * by / bl, 6))
    return start, end, center, _arc_direction(start, end, center)


def _read_profile_segs(rows, length, label):
    check_segments(rows, length, label)
    segs = []
    for row in rows:
        form = row.get('form')
        a, b = float(row['from']), float(row['to'])
        span = b - a
        seg = {'form': form, 'from': a, 'to': b, 'callout': (row.get('callout') or '').strip()}
        if form == 'cylinder':
            d = number(row.get('diameter'), f'{label}直径')
            seg.update(left_diameter=d, right_diameter=d, diameter=d)
        elif form == 'taper':
            ld = number(row.get('left_diameter'), f'{label}锥段左径')
            rd = number(row.get('right_diameter'), f'{label}锥段右径')
            require(not isclose(ld, rd, abs_tol=1e-4), f'{label}锥段两端直径不可相等。')
            seg.update(left_diameter=round(ld, 6), right_diameter=round(rd, 6),
                       half_angle_deg=degrees(atan(abs(rd - ld) / (2 * span))))
        else:
            raise WorkbenchError(f'{label}只支持圆柱段和圆锥台段。')
        segs.append(seg)
    return segs


def _radius_on(segs, x, prefer='min'):
    vals = []
    for s in segs:
        if s['from'] - TOL <= x <= s['to'] + TOL:
            t = (x - s['from']) / (s['to'] - s['from'])
            vals.append((s['left_diameter'] + t * (s['right_diameter'] - s['left_diameter'])) / 2.0)
    require(vals, f'轴向位置 {x:g} mm 不在轮廓范围内。')
    return min(vals) if prefer == 'min' else max(vals)


def _check_wall_thickness(outer, bore, length):
    xs = sorted({0.0, length, *(s['from'] for s in outer), *(s['to'] for s in outer),
                 *(s['from'] for s in bore), *(s['to'] for s in bore)})
    for a, b in zip(xs, xs[1:]):
        for x in (a, (a + b) / 2.0, b):
            r_out = _radius_on(outer, x, 'min')
            r_in = _radius_on(bore, x, 'max')
            require(r_out - r_in >= 1.0, f'距左端 {x:g} mm 处壁厚不足 1 mm（外半径 {r_out:g}、内半径 {r_in:g}）。')


def _raw_ring_points(outer, bore):
    """Build clockwise closed polygon: outer left->right, then bore right->left."""
    pts = []
    for idx, s in enumerate(outer):
        p0 = (round(s['from'], 6), round(s['left_diameter'] / 2.0, 6))
        p1 = (round(s['to'], 6), round(s['right_diameter'] / 2.0, 6))
        if idx == 0 or hypot(p0[0] - pts[-1][0], p0[1] - pts[-1][1]) > TOL:
            pts.append(p0)
        pts.append(p1)
    for s in reversed(bore):
        p0 = (round(s['to'], 6), round(s['right_diameter'] / 2.0, 6))
        p1 = (round(s['from'], 6), round(s['left_diameter'] / 2.0, 6))
        if hypot(p0[0] - pts[-1][0], p0[1] - pts[-1][1]) > TOL:
            pts.append(p0)
        pts.append(p1)
    clean = [pts[0]]
    for p in pts[1:]:
        if hypot(p[0] - clean[-1][0], p[1] - clean[-1][1]) > TOL:
            clean.append(p)
    if hypot(clean[-1][0] - clean[0][0], clean[-1][1] - clean[0][1]) <= TOL:
        clean.pop()
    return clean


def _apply_chamfers(pts, raw_chamfers, outer, bore, length):
    """Replace specified convex corners with exact C×45° chamfers."""
    require(isinstance(raw_chamfers, list) and len(raw_chamfers) <= 12, '端盖倒角列表无效。')
    if not raw_chamfers:
        return pts, []
    chamfers = []
    n = len(pts)
    # Signed area of clockwise ring polygon is NEGATIVE; convex corners turn clockwise (cross < 0)
    corner_cuts = {}
    for row in raw_chamfers:
        require(isinstance(row, dict) and row.get('side') in ('outer', 'bore'), '倒角须指定 outer 或 bore。')
        side = row['side']
        station = float(row.get('station', -1))
        size = number(row.get('size'), '倒角尺寸')
        require(0.0 <= station <= length, f'倒角位置 {station:g} mm 超出总长。')
        # Match convex vertex at x == station on outer (max y) or bore (min y)
        matches = []
        for i in range(n):
            prev_p, cur_p, next_p = pts[(i - 1) % n], pts[i], pts[(i + 1) % n]
            if not isclose(cur_p[0], station, abs_tol=TOL):
                continue
            v1 = (cur_p[0] - prev_p[0], cur_p[1] - prev_p[1])
            v2 = (next_p[0] - cur_p[0], next_p[1] - cur_p[1])
            cross = v1[0] * v2[1] - v1[1] * v2[0]
            if cross >= -1e-6:  # concave or collinear; chamfers only apply to convex corners
                continue
            r_out = _radius_on(outer, station, 'min')
            r_in = _radius_on(bore, station, 'max')
            if side == 'outer' and cur_p[1] >= r_out - TOL:
                matches.append(i)
            elif side == 'bore' and cur_p[1] <= r_in + TOL:
                matches.append(i)
        require(len(matches) == 1, f'未能唯一匹配 {side} 侧 x={station:g} mm 处的凸角倒角。')
        idx = matches[0]
        require(idx not in corner_cuts, f'倒角位置 {side} x={station:g} mm 重复。')
        prev_p, cur_p, next_p = pts[(idx - 1) % n], pts[idx], pts[(idx + 1) % n]
        # Trim by `size` along each edge (for taper edge meeting vertical end face, trim `size` along X on taper and `size` along Y on face)
        def _cut_point(other_p):
            dx, dy = other_p[0] - cur_p[0], other_p[1] - cur_p[1]
            el = hypot(dx, dy)
            if abs(dx) <= TOL:  # vertical edge
                require(abs(dy) > size + TOL, f'倒角 C{size:g} 超出端面高度。')
                return (cur_p[0], round(cur_p[1] + (size if dy > 0 else -size), 6))
            if abs(dy) <= TOL:  # horizontal edge
                require(abs(dx) > size + TOL, f'倒角 C{size:g} 超出圆柱长度。')
                return (round(cur_p[0] + (size if dx > 0 else -size), 6), cur_p[1])
            # Taper edge: move by `size` in X
            require(abs(dx) > size + TOL, f'倒角 C{size:g} 超出锥段长度。')
            t = size / abs(dx)
            return (round(cur_p[0] + t * dx, 6), round(cur_p[1] + t * dy, 6))

        p_before = _cut_point(prev_p)
        p_after = _cut_point(next_p)
        corner_cuts[idx] = (p_before, p_after)
        chamfers.append({'side': side, 'station': station, 'size': size, 'source': str(row.get('source') or f'C{size:g}')})

    out_pts = []
    for i, p in enumerate(pts):
        if i in corner_cuts:
            out_pts.extend(corner_cuts[i])
        else:
            out_pts.append(p)
    return out_pts, chamfers


def _apply_fillets(pts, raw_fillets, outer, bore, length):
    """Apply concave (or convex) circular fillets and return outline [(p0, p1) or (p0, p1, c, dir)]."""
    require(isinstance(raw_fillets, list) and len(raw_fillets) <= 12, '端盖圆角列表无效。')
    n = len(pts)
    corner_arcs = {}
    fillets = []
    for row in raw_fillets:
        require(isinstance(row, dict) and row.get('side') in ('outer', 'bore'), '圆角须指定 outer 或 bore。')
        side = row['side']
        station = float(row.get('station', -1))
        radius = number(row.get('radius'), '圆角半径')
        require(0.0 < station < length, f'圆角位置 {station:g} mm 无效。')
        matches = []
        for i in range(n):
            prev_p, cur_p, next_p = pts[(i - 1) % n], pts[i], pts[(i + 1) % n]
            if not isclose(cur_p[0], station, abs_tol=TOL):
                continue
            v1 = (cur_p[0] - prev_p[0], cur_p[1] - prev_p[1])
            v2 = (next_p[0] - cur_p[0], next_p[1] - cur_p[1])
            cross = v1[0] * v2[1] - v1[1] * v2[0]
            if cross <= 1e-6:  # concave corner has cross > 0 in CW polygon
                continue
            r_out = _radius_on(outer, station, 'min')
            r_in = _radius_on(bore, station, 'max')
            if side == 'outer' and cur_p[1] >= r_out - TOL:
                matches.append(i)
            elif side == 'bore' and cur_p[1] <= r_in + TOL:
                matches.append(i)
        require(len(matches) == 1, f'未能唯一匹配 {side} 侧 x={station:g} mm 处的凹角圆角。')
        idx = matches[0]
        require(idx not in corner_arcs, f'圆角位置 {side} x={station:g} mm 重复。')
        corner_arcs[idx] = _fillet_general(pts[(idx - 1) % n], pts[idx], pts[(idx + 1) % n], radius)
        fillets.append({'side': side, 'station': station, 'radius': radius, 'source': str(row.get('source') or f'R{radius:g}')})

    outline = []
    for i in range(n):
        nxt = (i + 1) % n
        seg_start = corner_arcs[i][1] if i in corner_arcs else pts[i]
        seg_end = corner_arcs[nxt][0] if nxt in corner_arcs else pts[nxt]
        edge_vec = (pts[nxt][0] - pts[i][0], pts[nxt][1] - pts[i][1])
        trim_vec = (seg_end[0] - seg_start[0], seg_end[1] - seg_start[1])
        require(edge_vec[0] * trim_vec[0] + edge_vec[1] * trim_vec[1] >= -TOL,
                f'相邻圆角在 {pts[i][0]:g}–{pts[nxt][0]:g} mm 处发生重叠。')
        if hypot(*trim_vec) > TOL:
            outline.append((seg_start, seg_end))
        if nxt in corner_arcs:
            outline.append(corner_arcs[nxt])
    return outline, fillets


def _read_bolt_circle(raw, outer, bore):
    if raw is None:
        return None
    require(isinstance(raw, dict), '螺栓孔分度圆参数须为对象。')
    count = raw.get('count')
    require(type(count) is int and 2 <= count <= 24, '螺栓孔数量须为 2–24 之间的整数。')
    pcd = number(raw.get('pcd'), '分度圆直径')
    phase_deg = float(raw.get('phase_deg', 0.0))
    d_thru = number(raw.get('through_diameter'), '螺栓通孔直径')
    flange_from = float(raw.get('flange_from', -1))
    flange_to = float(raw.get('flange_to', -1))
    flange_thick = round(flange_to - flange_from, 6)
    require(flange_from >= 0 and flange_thick >= 2.0, '螺栓孔所在法兰段厚度无效。')
    # Verify bolt circle sits cleanly inside the flange cylindrical ring
    flange = next((s for s in outer if s['form'] == 'cylinder'
                   and isclose(s['from'], flange_from, abs_tol=TOL)
                   and isclose(s['to'], flange_to, abs_tol=TOL)), None)
    require(flange is not None, f'法兰段 {flange_from:g}–{flange_to:g} mm 未匹配到圆柱法兰外圆。')
    r_pcd = pcd / 2.0
    max_hole_r = d_thru / 2.0
    cb = raw.get('counterbore')
    cb_checked = None
    if cb is not None:
        require(isinstance(cb, dict), '沉孔参数须为对象。')
        d_cb = number(cb.get('diameter'), '沉孔直径')
        depth_cb = number(cb.get('depth'), '沉孔深度')
        from_face = cb.get('from_face')
        require(from_face in ('left', 'right'), '沉孔起算端面须为 left 或 right。')
        require(d_cb > d_thru + 0.5, '沉孔直径须大于通孔直径。')
        require(0.5 < depth_cb < flange_thick - 0.8, f'沉孔深度 {depth_cb:g} mm 须小于法兰厚度 {flange_thick:g} mm。')
        max_hole_r = d_cb / 2.0
        face_x = flange_to if from_face == 'right' else flange_from
        cb_checked = {'diameter': d_cb, 'radius': d_cb / 2.0, 'depth': depth_cb,
                      'from_face': from_face, 'face_x': face_x}

    # Check radial clearance against flange outer radius and any adjacent steps/bores across [flange_from, flange_to]
    r_flange = flange['diameter'] / 2.0
    require(r_pcd + max_hole_r <= r_flange - 1.0,
            f'螺栓孔（PCD Ø{pcd:g}、孔 Ø{2*max_hole_r:g}）超出法兰外径 Ø{flange["diameter"]:g}。')
    # Check bore and neighboring outer steps do not collide with bolt holes
    for x in (flange_from, (flange_from + flange_to) / 2.0, flange_to):
        r_bore = _radius_on(bore, x, 'max')
        require(r_pcd - max_hole_r >= r_bore + 1.0,
                f'螺栓孔与距左端 {x:g} mm 处内孔 Ø{2*r_bore:g} 发生干涉。')
    # Also ensure bolt holes do not intersect non-flange sections on either side (so Through-All cut only cuts the flange!)
    for s in outer:
        if s is flange:
            continue
        r_other = max(s['left_diameter'], s['right_diameter']) / 2.0
        require(r_pcd - max_hole_r >= r_other + 0.5,
                f'螺栓孔（PCD Ø{pcd:g}）与相邻轴段 Ø{2*r_other:g} 发生干涉。')

    # Compute exact hole center coordinates (y, z) in model space (angle 0 = +Y, CCW around +X)
    centers = []
    for k in range(count):
        ang = radians(phase_deg + 360.0 * k / count)
        y = round(r_pcd * cos(ang), 6)
        z = round(r_pcd * sin(ang), 6)
        centers.append({'index': k + 1, 'angle_deg': round(phase_deg + 360.0 * k / count, 6), 'y': y, 'z': z})

    return {
        'count': count, 'pcd': pcd, 'radius': r_pcd, 'phase_deg': phase_deg,
        'through_diameter': d_thru, 'through_radius': d_thru / 2.0,
        'flange_from': flange_from, 'flange_to': flange_to, 'flange_thickness': flange_thick,
        'counterbore': cb_checked, 'centers': centers,
    }


def expected_volume(plan, *, with_through=True, with_counterbore=True):
    """Exact revolved ring volume minus pitch-circle through holes and counterbores (mm³)."""
    from numpy.polynomial.legendre import leggauss

    nodes, weights = leggauss(32)

    def integrate(fn, a, b):
        half = (b - a) / 2.0
        return float(half * sum(w * fn(a + half * (t + 1.0)) for t, w in zip(nodes, weights, strict=True)))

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
            total += pi * integrate(lambda t: (cy + r * sin(t)) ** 2 * (-r * sin(t)), a0, a1)

    bc = plan.get('bolt_circle')
    if bc and with_through:
        total -= bc['count'] * pi * (bc['through_radius'] ** 2) * bc['flange_thickness']
    if bc and bc.get('counterbore') and with_counterbore:
        cb = bc['counterbore']
        # Counterbore enlarges the through hole from through_radius to cb.radius over depth cb.depth
        total -= bc['count'] * pi * (cb['radius'] ** 2 - bc['through_radius'] ** 2) * cb['depth']
    return total


def flange_cover_part_plan(spec, data):
    """Validate and compile a PDF-driven flanged cover specification into a native build plan."""
    require(isinstance(spec, dict) and set(spec) == SPEC_KEYS and spec['kind'] == 'flanged_cover',
            'PDF 端盖/法兰零件方案字段缺失或类型不符。')
    length = number(spec['overall_length'], '总长')
    outer = _read_profile_segs(spec['outer'], length, '外轮廓')
    bore = _read_profile_segs(spec['bore'], length, '内孔')
    _check_wall_thickness(outer, bore, length)
    raw_pts = _raw_ring_points(outer, bore)
    ch_pts, chamfers = _apply_chamfers(raw_pts, spec['chamfers'], outer, bore, length)
    outline, fillets = _apply_fillets(ch_pts, spec['fillets'], outer, bore, length)
    bolt_circle = _read_bolt_circle(spec['bolt_circle'], outer, bore)

    max_r = max(p[1] for piece in outline for p in piece[:2])
    operations = [{'feature': '端盖半剖封闭截面回转（阶梯外圆、锥面、阶梯通孔、倒角与圆角）'}]
    if bolt_circle:
        operations.append({
            'feature': f'分度圆 Ø{bolt_circle["pcd"]:g} 均布 {bolt_circle["count"]}×Ø{bolt_circle["through_diameter"]:g} 螺栓通孔',
        })
        if bolt_circle['counterbore']:
            cb = bolt_circle['counterbore']
            operations.append({
                'feature': f'沉孔 {bolt_circle["count"]}×Ø{cb["diameter"]:g}（深 {cb["depth"]:g} mm）',
            })

    ident = data['evidence'][0]['id']
    plan = {
        'kind': 'flanged_cover',
        'coverage': 'complete_for_pdf_flanged_cover',
        'source_sha256': data['source_sha256'],
        **({'page': data['page']} if data.get('page') is not None else {}),
        'unit': data['requested_unit'],
        'page_evidence_id': ident,
        'length': length,
        'max_radius': max_r,
        'envelope_mm': [length, round(2 * max_r, 6), round(2 * max_r, 6)],
        'outer': outer,
        'bore': bore,
        'chamfers': chamfers,
        'fillets': fillets,
        'bolt_circle': bolt_circle,
        'outline': outline,
        'drawing_geometry': spec,
        'ordered_operations': operations,
        'datum': {'references': [ident], 'source': '左端面与回转轴线交点为原点，X 轴为回转轴，右视基准面定螺栓孔分度圆。'},
    }
    plan['expected_volume_mm3'] = round(expected_volume(plan), 6)
    require(plan['expected_volume_mm3'] > 0, '端盖实体体积无效。')
    return plan
