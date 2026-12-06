"""Nominal geometry and analytical verification for PDF-driven lathe tailstock bodies (e.g. Exam 3 Part 1)."""
from __future__ import annotations

from math import acos, atan2, cos, hypot, isclose, pi, radians, sin, sqrt

from connections import WorkbenchError
from sleeve_reconstruction import TOL, number, require, thread_callout

SPEC_KEYS = {'kind', 'barrel', 'base', 'column', 'clamp_boss', 'end_bolts', 'top_hole', 'base_holes', 'fillet_radius', 'evidence'}


def _poly_area(pts):
    return 0.5 * abs(sum(pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1]
                         for i in range(len(pts))))


def _tangent_point_right_wall(z_base_r, y_base_top, y_center, r_barrel):
    """Exact tangent point on the right side of barrel circle (0, y_center, r_barrel) from (z_base_r, y_base_top)."""
    dz = z_base_r
    dy = y_base_top - y_center
    d = hypot(dz, dy)
    require(d > r_barrel + 1.0, '底座右缘与套筒外圆距离过近，无法作切线斜壁。')
    # Angle from circle center to base corner
    ang_base = atan2(dy, dz)
    # Offset angle to upper-right tangent point: cos(phi) = r_barrel / d
    phi = acos(r_barrel / d)
    ang_tan = ang_base + phi
    return round(r_barrel * cos(ang_tan), 6), round(y_center + r_barrel * sin(ang_tan), 6)


def expected_volume(plan):
    """High-precision analytical volume estimate of the tailstock body (mm³)."""
    from numpy.polynomial.legendre import leggauss

    nodes, weights = leggauss(32)

    def integrate(fn, a, b):
        if b <= a + 1e-12:
            return 0.0
        half = (b - a) / 2.0
        return float(half * sum(w * fn(a + half * (t + 1.0)) for t, w in zip(nodes, weights, strict=True)))

    b = plan['barrel']
    bs = plan['base']
    col = plan['column']
    cb = plan['clamp_boss']
    r_out = b['outer_diameter'] / 2.0
    r_in = b['bore_diameter'] / 2.0
    y_c = b['center_height']

    # 1. Base plate + solid column (before barrel, clamp boss, cavity) along x in [x0, x1] (length = bs['length'])
    # Compute exact YZ cross-section area of base+column UNION barrel circle at any x in [base_x0, base_x1]
    # Base+column outer polygon (without barrel cap above y_tan) + barrel circle:
    # Even cleaner: integrate exact Z-width of solid cross-section over y in [0, y_c + r_out]!
    z_l_base = -bs['width'] / 2.0
    z_r_base = bs['width'] / 2.0
    z_col_l = col['web_outer_z']
    z_tan, y_tan = plan['right_wall_tangent']

    def base_col_z_span(y):
        """Return (z_min, z_max) of the base+column+barrel solid profile (excluding bottom slots) at height y."""
        if y < bs['thickness']:
            z_lo, z_hi = z_l_base, z_r_base
        elif y <= y_tan:
            t = (y - bs['thickness']) / (y_tan - bs['thickness'])
            z_hi = z_r_base + t * (z_tan - z_r_base)
            z_lo = z_col_l if y <= y_c else 0.0
        else:
            z_lo, z_hi = 1e9, -1e9
        # Union with barrel circle (0, y_c, r_out)
        if abs(y - y_c) < r_out:
            dz_b = sqrt(max(0.0, r_out * r_out - (y - y_c) ** 2))
            z_lo = min(z_lo, -dz_b)
            z_hi = max(z_hi, dz_b)
        return z_lo, z_hi

    def section_area_base_col():
        ys = sorted({0.0, bs['thickness'], y_c - r_out, y_c, y_tan, y_c + r_out})
        area = 0.0
        for a, c in zip(ys, ys[1:]):
            area += integrate(lambda y: max(0.0, base_col_z_span(y)[1] - base_col_z_span(y)[0]), a, c)
        # Subtract bottom guideway slots (wide shallow channel + deeper narrow center slot)
        area -= bs['channel_width'] * bs['channel_depth']
        area -= bs['slot_width'] * (bs['slot_depth'] - bs['channel_depth'])
        return area

    # End-wall solid volume (over base_length) + barrel overhang outside base_length
    overhang = b['length'] - bs['length']
    vol = section_area_base_col() * bs['length'] + pi * (r_out ** 2) * overhang

    # 2. Subtract middle cavity (length = col['cavity_length'], YZ cut z >= web_inner_z, y in [base_thick, y_c - r_out] with R35 vault)
    z_web_in = col['web_inner_z']
    r_arch = col['arch_radius']
    y_cav_top = y_c - r_out  # 102.5

    def cav_width(y):
        if y <= bs['thickness'] or y >= y_cav_top:
            return 0.0
        _, z_hi = base_col_z_span(y)
        # Left edge of cavity: vertical z = z_web_in up to y = y_cav_top - r_arch, then R35 arc centered at (0, y_cav_top - r_arch)
        y_arch_c = y_cav_top - r_arch
        if y <= y_arch_c:
            z_lo = z_web_in
        else:
            dy = y - y_arch_c
            z_lo = -sqrt(max(0.0, r_arch * r_arch - dy * dy))
        return max(0.0, z_hi - z_lo)

    cav_ys = sorted({bs['thickness'], y_cav_top - r_arch, y_cav_top})
    cav_area = sum(integrate(cav_width, a, c) for a, c in zip(cav_ys, cav_ys[1:]))
    vol -= cav_area * col['cavity_length']

    # 3. Add Clamp Boss volume strictly outside the barrel + column (y in [y_c - r_out, y_c + r_out], height = cb['height'])
    # Clamp boss on XZ is circle (cb_x, cb_z, R_cb) + bridge rectangle [cb_x - R_cb, cb_x + R_cb] x [cb_z, 0]
    cb_x, cb_z, cb_r = cb['x'], cb['z'], cb['outer_radius']

    def clamp_extra_area(y):
        # At height y in [y_c - r_out, y_c + r_out], barrel covers z in [-dz_b, +dz_b] for all x in [0, b['length']].
        # For y <= y_c and x in [base_x0, base_x1], base+column also covers z >= web_outer_z!
        dz_b = sqrt(max(0.0, r_out * r_out - (y - y_c) ** 2))
        x_lo, x_hi = cb_x - cb_r, cb_x + cb_r
        xs_cb = sorted({x_lo, x_hi} | ({bs['x0']} if x_lo < bs['x0'] < x_hi else set())
                       | ({bs['x1']} if x_lo < bs['x1'] < x_hi else set()))

        def width_at_x(x):
            z_lo = cb_z - sqrt(max(0.0, cb_r * cb_r - (x - cb_x) ** 2))
            z_hi = min(-dz_b, z_col_l) if (y <= y_c and bs['x0'] <= x <= bs['x1']) else -dz_b
            return max(0.0, z_hi - z_lo)

        return sum(integrate(width_at_x, a, c) for a, c in zip(xs_cb, xs_cb[1:]))

    cb_y_lo = y_c + r_out - cb['height']
    cb_y_hi = y_c + r_out
    cb_ys_boss = sorted({cb_y_lo, cb_y_hi} | ({y_c} if cb_y_lo < y_c < cb_y_hi else set()))
    vol += sum(integrate(clamp_extra_area, a, c) for a, c in zip(cb_ys_boss, cb_ys_boss[1:]))

    # 4. Subtract through quill bore Ø62 along full barrel length
    vol -= pi * (r_in ** 2) * b['length']

    # 5. Subtract clamp bore Ø24 (depth 85 from top y_c + r_out) — subtract intersection with quill bore if any!
    r_cb_in = cb['bore_diameter'] / 2.0
    # Distance between clamp bore center z = -40 and barrel center z = 0 is 40; r_cb_in (12) + r_in (31) = 43 > 40!
    # So the Ø24 clamp bore slightly clips the Ø62 quill bore by 3 mm (where R31 clamping bushings engage the quill)!
    # Compute exact volume removed by Ø24 vertical cylinder that is NOT already inside the Ø62 horizontal bore!
    y_top = y_c + r_out
    y_bot_cb = y_top - cb['bore_depth']

    def cb_hole_slice(y):
        # Horizontal chord of barrel bore at height y: z in [-dz_in, +dz_in]
        dz_in = sqrt(max(0.0, r_in * r_in - (y - y_c) ** 2)) if abs(y - y_c) < r_in else 0.0
        # Part of disk (x-cb_x)^2 + (z-cb_z)^2 <= r_cb_in^2 with z <= -dz_in
        z_cut = -dz_in - cb_z  # distance from cb_z to -dz_in (positive when -dz_in > cb_z)
        if z_cut >= r_cb_in:
            return pi * r_cb_in * r_cb_in
        if z_cut <= -r_cb_in:
            return 0.0
        # Full circle minus cap above z_cut
        cap = r_cb_in * r_cb_in * acos(z_cut / r_cb_in) - z_cut * sqrt(max(0.0, r_cb_in * r_cb_in - z_cut * z_cut))
        return pi * r_cb_in * r_cb_in - cap

    cb_ys = sorted({y_bot_cb, max(y_bot_cb, y_c - r_in), min(y_top, y_c + r_in), y_top})
    vol -= sum(integrate(cb_hole_slice, a, c) for a, c in zip(cb_ys, cb_ys[1:]))

    # 6. Subtract 8x M8 end bolt holes (4 each end, depth 23)
    eb = plan['end_bolts']
    vol -= eb['total_count'] * pi * ((eb['minor'] / 2.0) ** 2) * eb['drill_depth']

    # 7. Subtract top M10 set-screw hole from barrel top to quill bore
    th = plan['top_hole']
    vol -= pi * ((th['minor'] / 2.0) ** 2) * (r_out - r_in)

    # 8. Subtract base holes (2x Ø20 through, 2x M10 through, 2x M10 blind)
    bh = plan['base_holes']
    base_web_h = bs['thickness'] - bs['slot_depth']
    vol -= 2 * pi * ((bh['through_plain_d'] / 2.0) ** 2) * base_web_h
    vol -= 2 * pi * ((bh['through_thread_minor'] / 2.0) ** 2) * base_web_h
    vol -= 2 * pi * ((bh['blind_thread_minor'] / 2.0) ** 2) * bh['blind_drill_depth']

    return vol


def tailstock_body_part_plan(spec, data):
    """Validate and compile a PDF-driven lathe tailstock body into a native build plan."""
    require(isinstance(spec, dict) and set(spec) == SPEC_KEYS and spec['kind'] == 'tailstock_body',
            'PDF 尾架体零件方案字段缺失或类型不符。')

    b = spec['barrel']
    bs = spec['base']
    col = spec['column']
    cb = spec['clamp_boss']
    eb = spec['end_bolts']
    th = spec['top_hole']
    bh = spec['base_holes']

    b_len = number(b['length'], '套筒总长')
    b_od = number(b['outer_diameter'], '套筒外径')
    b_id = number(b['bore_diameter'], '套筒内孔径')
    y_c = number(b['center_height'], '中心高')
    require(b_od > b_id + 10.0 and y_c > b_od / 2.0 + 30.0, '套筒外径、内孔径或中心高无效。')

    bs_len = number(bs['length'], '底座长度')
    bs_w = number(bs['width'], '底座宽度')
    bs_t = number(bs['thickness'], '底座厚度')
    ch_w = number(bs['channel_width'], '底面宽槽宽')
    ch_d = number(bs['channel_depth'], '底面宽槽深')
    sl_w = number(bs['slot_width'], '底面导向槽宽')
    sl_d = number(bs['slot_depth'], '底面导向槽深')
    require(bs_len <= b_len and sl_d > ch_d > 0 and sl_w < ch_w < bs_w - 20.0 and bs_t > sl_d + 8.0,
            '底座尺寸或底面导向槽尺寸无效。')
    base_x0 = round((b_len - bs_len) / 2.0, 6)
    base_x1 = round(base_x0 + bs_len, 6)

    cav_len = number(col['cavity_length'], '中间空腔长度')
    web_t = number(col['web_thickness'], '立板壁厚')
    r_arch = number(col['arch_radius'], '立板圆弧半径')
    cav_r = float(col.get('cavity_fillet') or 4.0)
    require(cav_len < bs_len - 16.0 and r_arch < bs_w / 2.0 - web_t - 5.0, '立板空腔或圆弧尺寸无效。')
    cav_x0 = round((b_len - cav_len) / 2.0, 6)
    cav_x1 = round(cav_x0 + cav_len, 6)
    web_inner_z = -r_arch
    web_outer_z = round(web_inner_z - web_t, 6)

    cb_x = number(cb['x'], '夹紧凸台轴向位置')
    cb_z_off = number(cb['z_offset'], '夹紧凸台偏距')
    cb_r = number(cb['outer_radius'], '夹紧凸台外半径')
    cb_h = number(cb['height'], '夹紧凸台高度')
    cb_bd = number(cb['bore_diameter'], '夹紧孔直径')
    cb_depth = number(cb['bore_depth'], '夹紧孔深度')
    require(cb_r > cb_bd / 2.0 + 4.0 and cb_depth < cb_h - 3.0 and cb_x > cb_r - 2.0,
            '夹紧凸台或夹紧孔尺寸无效。')

    eb_th = thread_callout(eb['callout'])
    eb_pcd = number(eb['pcd'], '端面螺栓分度圆')
    eb_drill = number(eb['drill_depth'], '端面螺纹底孔深')
    eb_tdepth = number(eb['thread_depth'], '端面螺纹深')
    require(b_id + 6.0 < eb_pcd < b_od - 6.0 and eb_drill >= eb_tdepth > 5.0, '端面螺栓孔参数无效。')

    top_th = thread_callout(th['callout'])
    top_x = number(th['x'], '顶部螺孔轴向位置')
    require(10.0 < top_x < b_len - 10.0, '顶部螺孔位置超出套筒长度。')

    bh_th_through = thread_callout(bh['through_thread_callout'])
    bh_th_blind = thread_callout(bh['blind_thread_callout'])
    bh_plain_d = number(bh['through_plain_diameter'], '底座通孔直径')
    bh_plain_span = number(bh['through_plain_span'], '底座通孔间距')
    bh_edge = number(bh['blind_edge_offset'], '底座端螺孔边距')
    bh_step = number(bh['through_step_offset'], '底座螺孔间距')
    bh_blind_drill = number(bh['blind_drill_depth'], '底座盲孔钻深')
    bh_blind_tdepth = number(bh['blind_thread_depth'], '底座盲孔螺纹深')

    z_tan, y_tan = _tangent_point_right_wall(bs_w / 2.0, bs_t, y_c, b_od / 2.0)

    # Base+column closed profile on Right Plane (YZ -> sketch sx = -Z, sy = Y)
    # In model (z, y) coords:
    r_out = b_od / 2.0
    hw = bs_w / 2.0
    hch = ch_w / 2.0
    hsl = sl_w / 2.0
    base_col_zy = [
        (-hw, 0.0), (-hch, 0.0), (-hch, ch_d), (-hsl, ch_d), (-hsl, sl_d),
        (hsl, sl_d), (hsl, ch_d), (hch, ch_d), (hch, 0.0), (hw, 0.0),
        (hw, bs_t), (z_tan, y_tan), (0.0, y_c), (web_outer_z, y_c),
        (web_outer_z, bs_t), (-hw, bs_t),
    ]

    # Cavity profile on Right Plane (YZ): cuts from z = web_inner_z (-35) out to z = hw + 5, y = bs_t to y = y_c - r_out
    # with R35 vault arc at top-left (center at (0, y_c - r_out - r_arch), radius r_arch)!
    y_cav_top = round(y_c - r_out, 6)
    y_arch_c = round(y_cav_top - r_arch, 6)

    operations = [
        {'feature': f'底座与立板主体拉伸（{bs_len:g}×{bs_w:g}×{bs_t:g}，含底面 {ch_w:g}×{ch_d:g} 与 {sl_w:g}×{sl_d:g} 导向槽）'},
        {'feature': f'水平套筒外圆拉伸（Ø{b_od:g}×{b_len:g}，中心高 {y_c:g}）'},
        {'feature': f'竖直夹紧凸台拉伸（R{cb_r:g}×{cb_h:g}，x={cb_x:g}、z=-{cb_z_off:g}）'},
        {'feature': f'立板中间拱形空腔切除（长 {cav_len:g}，壁厚 {web_t:g}，拱弧 R{r_arch:g}）'},
        {'feature': f'套筒主通孔贯穿切除（Ø{b_id:g}）'},
        {'feature': f'夹紧衬套孔盲切除（Ø{cb_bd:g}，深 {cb_depth:g}）'},
        {'feature': f'前后端面 8×{eb_th["callout"]} 螺栓底孔（PCD Ø{eb_pcd:g}，深 {eb_drill:g}）'},
        {'feature': f'顶部导向螺孔 {top_th["callout"]}（x={top_x:g}）'},
        {'feature': f'底座安装孔组（2×Ø{bh_plain_d:g}、2×{bh_th_through["callout"]} 通孔及 2×{bh_th_blind["callout"]} 盲孔）'},
    ]

    ident = data['evidence'][0]['id']
    plan = {
        'kind': 'tailstock_body',
        'coverage': 'complete_for_pdf_tailstock_body',
        'source_sha256': data['source_sha256'],
        **({'page': data['page']} if data.get('page') is not None else {}),
        'unit': data['requested_unit'],
        'page_evidence_id': ident,
        'barrel': {'length': b_len, 'outer_diameter': b_od, 'bore_diameter': b_id, 'center_height': y_c},
        'base': {'length': bs_len, 'width': bs_w, 'thickness': bs_t, 'x0': base_x0, 'x1': base_x1,
                 'channel_width': ch_w, 'channel_depth': ch_d, 'slot_width': sl_w, 'slot_depth': sl_d},
        'column': {'cavity_length': cav_len, 'cav_x0': cav_x0, 'cav_x1': cav_x1,
                   'web_thickness': web_t, 'arch_radius': r_arch, 'cavity_fillet': cav_r,
                   'web_inner_z': web_inner_z, 'web_outer_z': web_outer_z,
                   'y_cav_top': y_cav_top, 'y_arch_c': y_arch_c},
        'clamp_boss': {'x': cb_x, 'z': -cb_z_off, 'outer_radius': cb_r, 'height': cb_h,
                       'bore_diameter': cb_bd, 'bore_depth': cb_depth},
        'end_bolts': {**eb_th, 'total_count': 8, 'per_end': 4, 'pcd': eb_pcd,
                      'drill_depth': eb_drill, 'thread_depth': eb_tdepth},
        'top_hole': {**top_th, 'x': top_x},
        'base_holes': {
            'through_plain_d': bh_plain_d,
            'through_plain_xs': [round(b_len / 2.0 - bh_plain_span / 2.0, 6), round(b_len / 2.0 + bh_plain_span / 2.0, 6)],
            'through_thread_minor': bh_th_through['minor'],
            'through_thread_callout': bh_th_through['callout'],
            'through_thread_xs': [round(base_x0 + bh_edge + bh_step, 6), round(base_x1 - bh_edge - bh_step, 6)],
            'blind_thread_minor': bh_th_blind['minor'],
            'blind_thread_callout': bh_th_blind['callout'],
            'blind_thread_xs': [round(base_x0 + bh_edge, 6), round(base_x1 - bh_edge, 6)],
            'blind_drill_depth': bh_blind_drill,
            'blind_thread_depth': bh_blind_tdepth,
        },
        'right_wall_tangent': [z_tan, y_tan],
        'base_col_zy': base_col_zy,
        'envelope_mm': [b_len, round(y_c + r_out, 6), bs_w],
        'drawing_geometry': spec,
        'ordered_operations': operations,
        'datum': {'references': [ident], 'source': '套筒左端面 x=0、底座底面 y=0、套筒轴线 z=0。'},
    }
    plan['expected_volume_mm3'] = round(expected_volume(plan), 6)
    require(plan['expected_volume_mm3'] > 0, '尾架体实体体积无效。')
    return plan
