"""Nominal geometry and analytical verification for PDF-driven notched bushings.

Supports cylindrical bushings (plain or threaded through-bore, outer end chamfers)
with an eccentric cylindrical side notch (e.g. R31 clamping saddle on Exam 3 parts 14 & 15).
"""
from __future__ import annotations

from math import acos, isclose, pi, sqrt

from connections import WorkbenchError
from sleeve_reconstruction import TOL, number, require, thread_callout

SPEC_KEYS = {'kind', 'overall_length', 'outer_diameter', 'outer_callout', 'bore', 'chamfers', 'notch', 'evidence'}


def _disk_cap_area(radius, y_cut):
    """Area of disk x^2 + y^2 <= radius^2 lying in y >= y_cut."""
    if y_cut >= radius:
        return 0.0
    if y_cut <= -radius:
        return pi * radius * radius
    return radius * radius * acos(y_cut / radius) - y_cut * sqrt(max(0.0, radius * radius - y_cut * y_cut))


def expected_volume(plan, *, with_notch=True):
    """Exact revolved bushing volume minus eccentric cylindrical side notch (mm³)."""
    from numpy.polynomial.legendre import leggauss

    nodes, weights = leggauss(32)

    def integrate(fn, a, b):
        if b <= a + 1e-12:
            return 0.0
        half = (b - a) / 2.0
        return float(half * sum(w * fn(a + half * (t + 1.0)) for t, w in zip(nodes, weights, strict=True)))

    L = plan['length']
    R = plan['outer_radius']
    r_in = plan['bore_radius']
    c_l = plan['chamfers'].get('outer_left', 0.0)
    c_r = plan['chamfers'].get('outer_right', 0.0)

    def r_out_at(x):
        if c_l > 0 and x < c_l:
            return R - (c_l - x)
        if c_r > 0 and x > L - c_r:
            return R - (x - (L - c_r))
        return R

    # Exact revolved annulus volume
    vol = 0.0
    for (x0, y0), (x1, y1) in plan['outline']:
        if not isclose(x1, x0, abs_tol=1e-12):
            vol += pi * (x1 - x0) * (y0 * y0 + y0 * y1 + y1 * y1) / 3.0

    if not with_notch:
        return vol

    notch = plan['notch']
    xc, yc, rc = notch['cx'], notch['cy'], notch['radius']
    # Build sorted breakpoints where r_out(x) or circle boundary changes slope
    breaks = {0.0, L}
    if c_l > 0:
        breaks.add(c_l)
    if c_r > 0:
        breaks.add(L - c_r)
    if xc - rc > 0 and xc - rc < L:
        breaks.add(xc - rc)
    if xc + rc > 0 and xc + rc < L:
        breaks.add(xc + rc)
    # Intersection of circle with outer cylinder y = R
    if abs(yc - R) < rc:
        dx = sqrt(rc * rc - (yc - R) ** 2)
        for cand in (xc - dx, xc + dx):
            if 0.0 < cand < L:
                breaks.add(cand)
    pts = sorted(breaks)

    def cut_area(x):
        if abs(x - xc) >= rc:
            return 0.0
        y_cut = yc - sqrt(rc * rc - (x - xc) ** 2)
        ro = r_out_at(x)
        return max(0.0, _disk_cap_area(ro, y_cut) - _disk_cap_area(r_in, y_cut))

    removed = sum(integrate(cut_area, a, b) for a, b in zip(pts, pts[1:]))
    return vol - removed


def notched_bushing_part_plan(spec, data):
    """Validate and compile a PDF-driven notched bushing specification into a native build plan."""
    require(isinstance(spec, dict) and set(spec) == SPEC_KEYS and spec['kind'] == 'notched_bushing',
            'PDF 缺口衬套零件方案字段缺失或类型不符。')
    length = number(spec['overall_length'], '衬套总长')
    outer_d = number(spec['outer_diameter'], '衬套外径')
    outer_r = outer_d / 2.0

    bore = spec['bore']
    require(isinstance(bore, dict) and bore.get('form') in ('cylinder', 'thread'), '衬套内孔须为光孔或螺纹孔。')
    threads = []
    if bore['form'] == 'cylinder':
        bore_d = number(bore.get('diameter'), '衬套内孔直径')
        bore_info = {'form': 'cylinder', 'callout': (bore.get('callout') or f'Ø{bore_d:g}').strip(), 'diameter': bore_d}
    else:
        th = thread_callout(bore.get('callout'))
        bore_d = th['minor']
        bore_info = {'form': 'thread', 'callout': th['callout'], 'diameter': bore_d, 'thread': th}
        threads.append({**th, 'from': 0.0, 'to': length})
    bore_r = bore_d / 2.0
    require(outer_r - bore_r >= 1.5, '衬套壁厚不足 1.5 mm。')

    chamfers_in = spec['chamfers']
    require(isinstance(chamfers_in, list) and len(chamfers_in) <= 2, '衬套倒角列表无效。')
    chamfers = {}
    for row in chamfers_in:
        require(isinstance(row, dict) and row.get('edge') in ('outer_left', 'outer_right'),
                '衬套倒角须指定 outer_left 或 outer_right。')
        size = number(row.get('size'), '倒角尺寸')
        require(size < outer_r - bore_r - 0.5 and size < length / 3.0, f'倒角 C{size:g} 超出衬套几何范围。')
        chamfers[row['edge']] = size

    notch = spec['notch']
    require(isinstance(notch, dict), '缺口圆柱面参数缺失。')
    cx = float(notch.get('cx', -1e9))
    cy = number(notch.get('cy'), '缺口圆心偏距')
    rc = number(notch.get('radius'), '缺口圆弧半径')
    # Verify notch circle cuts into the outer cylinder without breaking through the inner bore
    # Minimum y of circle over x in [0, length]
    nearest_x = min(max(cx, 0.0), length)
    require(abs(nearest_x - cx) < rc, '偏心圆弧与衬套外圆不相交。')
    min_y = cy - sqrt(rc * rc - (nearest_x - cx) ** 2)
    require(bore_r + 0.5 < min_y < outer_r - 0.5,
            f'偏心圆弧切入深度无效（最低点 y={min_y:.2f} mm，需介于内孔半径 {bore_r:.2f} 与外半径 {outer_r:.2f} 之间）。')

    # Build clockwise closed half-section outline for revolved bushing (outer left->right, bore right->left)
    c_l = chamfers.get('outer_left', 0.0)
    c_r = chamfers.get('outer_right', 0.0)
    pts = []
    if c_l > 0:
        pts.extend([(0.0, round(outer_r - c_l, 6)), (round(c_l, 6), outer_r)])
    else:
        pts.append((0.0, outer_r))
    if c_r > 0:
        pts.extend([(round(length - c_r, 6), outer_r), (length, round(outer_r - c_r, 6))])
    else:
        pts.append((length, outer_r))
    pts.extend([(length, round(bore_r, 6)), (0.0, round(bore_r, 6))])
    outline = [(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))]

    operations = [{'feature': '衬套回转主体（外圆、通孔及端部倒角）'}]
    for th in threads:
        operations.append({'feature': f'内螺纹装饰线 {th["callout"]}'})
    operations.append({'feature': f'偏心圆柱面双向贯通切除（R{rc:g}，圆心 x={cx:g}、y={cy:g} mm）'})

    ident = data['evidence'][0]['id']
    plan = {
        'kind': 'notched_bushing',
        'coverage': 'complete_for_pdf_notched_bushing',
        'source_sha256': data['source_sha256'],
        **({'page': data['page']} if data.get('page') is not None else {}),
        'unit': data['requested_unit'],
        'page_evidence_id': ident,
        'length': length,
        'outer_radius': outer_r,
        'bore_radius': bore_r,
        'envelope_mm': [length, outer_d, outer_d],
        'outer_callout': str(spec['outer_callout']).strip(),
        'bore': bore_info,
        'threads': threads,
        'chamfers': chamfers,
        'notch': {'cx': cx, 'cy': cy, 'radius': rc, 'min_y': round(min_y, 6)},
        'outline': outline,
        'drawing_geometry': spec,
        'ordered_operations': operations,
        'datum': {'references': [ident], 'source': '左端面与回转轴线交点为原点，X 轴为回转轴，前视基准面切偏心弧槽。'},
    }
    plan['expected_volume_mm3'] = round(expected_volume(plan), 6)
    require(plan['expected_volume_mm3'] > 0, '衬套实体体积无效。')
    return plan
