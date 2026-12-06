"""Nominal geometry and analytical verification for PDF-driven spoked handwheels (e.g. Exam 3 Part 11)."""
from __future__ import annotations

from math import asin, atan, cos, hypot, isclose, pi, sin, sqrt

from connections import WorkbenchError
from sleeve_reconstruction import TOL, number, require, thread_callout

SPEC_KEYS = {'kind', 'overall_width', 'rim_od', 'rim_id', 'hub_diameter', 'hub_length',
             'bore_diameter', 'keyway', 'spokes', 'handle_thread', 'fillet_radius', 'evidence'}


def _spoke_geometry(overall_width, rim_od, rim_id, hub_d, hub_l, spoke_d, back_offset):
    """Solve exact spoke centerline (x_hub, r_hub) -> (x_rim, r_rim) with back edge meeting hub at overall_width - back_offset."""
    r_tube = (rim_od - rim_id) / 4.0
    r_rim = (rim_od + rim_id) / 4.0
    x_rim = r_tube  # rim spans [0, 2*r_tube]
    r_hub = hub_d / 2.0
    r_sp = spoke_d / 2.0
    x_back_edge = overall_width - back_offset

    # Solve x_c(r_hub) = x_back_edge - r_sp / cos(beta), tan(beta) = (x_c(r_hub) - x_rim) / (r_rim - r_hub)
    beta = 0.4
    for _ in range(20):
        x_hub_c = x_back_edge - r_sp / cos(beta)
        beta = atan((x_hub_c - x_rim) / (r_rim - r_hub))
    x_hub_c = x_back_edge - r_sp / cos(beta)
    # Check spoke fits within hub axial span [overall_width - hub_l, overall_width]
    x_front_edge = x_hub_c - r_sp / cos(beta)
    hub_front = overall_width - hub_l
    require(x_front_edge >= hub_front - 0.5 and x_back_edge <= overall_width + 0.1,
            f'轮辐根部（x={x_front_edge:.2f}–{x_back_edge:.2f} mm）超出轮毂宽度范围（{hub_front:g}–{overall_width:g} mm）。')
    return {
        'x_rim': round(x_rim, 6), 'r_rim': round(r_rim, 6), 'r_tube': round(r_tube, 6),
        'x_hub_c': round(x_hub_c, 6), 'r_hub': round(r_hub, 6),
        'tilt_rad': beta, 'r_spoke': r_sp,
    }


def expected_volume(plan, *, with_rim=True, with_spokes=True, with_keyway=True, with_handle_hole=True):
    """Exact/high-precision analytical volume of hub + rim torus + N spokes - keyway - rim handle hole (mm³)."""
    from numpy.polynomial.legendre import leggauss

    nodes, weights = leggauss(32)

    def integrate(fn, a, b):
        half = (b - a) / 2.0
        return float(half * sum(w * fn(a + half * (t + 1.0)) for t, w in zip(nodes, weights, strict=True)))

    r_hub = plan['hub_diameter'] / 2.0
    r_bore = plan['bore_diameter'] / 2.0
    l_hub = plan['hub_length']
    r_rim = plan['spoke_geom']['r_rim']
    r_tube = plan['spoke_geom']['r_tube']

    # 1. Hollow cylindrical hub
    vol = pi * (r_hub ** 2 - r_bore ** 2) * l_hub

    # 2. Rim torus: V = 2 * pi^2 * R * r^2
    if with_rim:
        vol += 2.0 * (pi ** 2) * r_rim * (r_tube ** 2)

    # 3. N inclined cylindrical spokes (from hub outer cylinder to rim torus surface)
    if with_spokes:
        sg = plan['spoke_geom']
        r_sp = sg['r_spoke']
        beta = sg['tilt_rad']
        # Axis from (x_hub_c, r_hub) to (x_rim, r_rim); compute exact exposed spoke length via 2D cross-section integral
        # Parameterize spoke cross-section by (u, v) in disk u^2 + v^2 <= r_sp^2:
        # Along spoke ray s, point in wheel coords is:
        #   X(s) = x_hub_c - s * sin(beta) + u * cos(beta)
        #   Y(s) = r_hub   + s * cos(beta) + u * sin(beta)
        #   Z(s) = v
        # Hub boundary: Y^2 + Z^2 = r_hub^2 -> s_start(u, v)
        # Rim torus boundary: (sqrt(Y^2 + Z^2) - r_rim)^2 + (X - x_rim)^2 = r_tube^2 -> s_end(u, v)
        s_nom = hypot(sg['r_rim'] - sg['r_hub'], sg['x_hub_c'] - sg['x_rim'])
        sb, cb = sin(beta), cos(beta)

        def spoke_ray_len(u, v):
            # Solve Y(s)^2 + v^2 = r_hub^2 for s_start near 0
            y_hub = sqrt(max(0.0, r_hub * r_hub - v * v))
            s0 = (y_hub - r_hub - u * sb) / cb
            # Solve torus equation by bisection on [s_nom - r_tube - 2, s_nom]
            lo, hi = max(s0, s_nom - r_tube - 3.0), s_nom
            for _ in range(28):
                mid = (lo + hi) / 2.0
                X = sg['x_hub_c'] - mid * sb + u * cb
                Y = r_hub + mid * cb + u * sb
                rho = hypot(Y, v)
                val = (rho - r_rim) ** 2 + (X - sg['x_rim']) ** 2 - r_tube * r_tube
                if val > 0:
                    lo = mid
                else:
                    hi = mid
            return max(0.0, (lo + hi) / 2.0 - s0)

        def inner_v(u):
            vmax = sqrt(max(0.0, r_sp * r_sp - u * u))
            return integrate(lambda v: spoke_ray_len(u, v), -vmax, vmax)

        v_one_spoke = integrate(inner_v, -r_sp, r_sp)
        vol += plan['spokes']['count'] * v_one_spoke

    # 4. Hub keyway cut (rectangular notch width b, top y = d_bore/2 + t2)
    if with_keyway and plan.get('keyway'):
        kw = plan['keyway']
        hw = kw['width'] / 2.0
        y_top = kw['opposite_to_floor'] - r_bore
        # Area between bore arc y = sqrt(r_bore^2 - z^2) and y = y_top for z in [-hw, +hw]
        y_chord = sqrt(r_bore * r_bore - hw * hw)
        seg_area = r_bore * r_bore * asin(hw / r_bore) - hw * y_chord
        rect_area = 2.0 * hw * (y_top - y_chord)
        vol -= (rect_area + seg_area) * l_hub

    # 5. Axial M10 through-hole in the rim at radius r_rim (drilling straight through torus of tube radius r_tube)
    if with_handle_hole and plan.get('handle_thread'):
        r_h = plan['handle_thread']['minor'] / 2.0

        def hole_y(z):
            ymax = sqrt(max(0.0, r_h * r_h - z * z))
            return integrate(
                lambda dy: 2.0 * sqrt(max(0.0, r_tube * r_tube - (hypot(r_rim + dy, z) - r_rim) ** 2)),
                -ymax, ymax,
            )

        vol -= integrate(hole_y, -r_h, r_h)

    return vol


def handwheel_part_plan(spec, data):
    """Validate and compile a PDF-driven spoked handwheel into a native build plan."""
    require(isinstance(spec, dict) and set(spec) == SPEC_KEYS and spec['kind'] == 'handwheel',
            'PDF 手轮零件方案字段缺失或类型不符。')
    overall = number(spec['overall_width'], '手轮总宽')
    rim_od = number(spec['rim_od'], '轮缘外径')
    rim_id = number(spec['rim_id'], '轮缘内径')
    hub_d = number(spec['hub_diameter'], '轮毂外径')
    hub_l = number(spec['hub_length'], '轮毂长度')
    bore_d = number(spec['bore_diameter'], '中心孔直径')
    require(rim_od > rim_id + 4.0 and rim_id > hub_d + 8.0 and hub_d > bore_d + 6.0,
            '手轮轮缘外径、内径、轮毂外径与中心孔径关系无效。')
    require(hub_l <= overall - 2.0, '轮毂长度超出允许范围。')

    sp = spec['spokes']
    require(isinstance(sp, dict), '轮辐参数缺失。')
    sp_count = sp.get('count')
    require(type(sp_count) is int and 2 <= sp_count <= 8, '轮辐数量须为 2–8 的整数。')
    sp_d = number(sp.get('diameter'), '轮辐直径')
    back_off = float(sp.get('back_offset', 0.0))
    require(0.0 <= back_off < hub_l / 2.0, '轮辐后端偏置无效。')
    spoke_geom = _spoke_geometry(overall, rim_od, rim_id, hub_d, hub_l, sp_d, back_off)

    kw = spec.get('keyway')
    kw_info = None
    if kw is not None:
        require(isinstance(kw, dict), '键槽参数须为对象。')
        kw_w = number(kw.get('width'), '键槽宽度')
        kw_opp = number(kw.get('opposite_to_floor'), '孔底至槽底尺寸')
        depth = round(kw_opp - bore_d, 6)
        require(0.5 < depth < (hub_d - bore_d) / 2.0 - 1.5 and kw_w < bore_d - 2.0,
                f'轮毂键槽宽 {kw_w:g}、d+t2={kw_opp:g} 与 Ø{bore_d:g} 孔或 Ø{hub_d:g} 轮毂冲突。')
        kw_info = {'width': kw_w, 'opposite_to_floor': kw_opp, 'depth': depth,
                   'top_y': round(kw_opp - bore_d / 2.0, 6)}

    th = spec.get('handle_thread')
    th_info = None
    if th is not None:
        require(isinstance(th, dict), '手柄安装螺纹孔参数须为对象。')
        th_parsed = thread_callout(th.get('callout'))
        th_r = number(th.get('radius'), '手柄螺纹孔中心距')
        require(isclose(th_r, spoke_geom['r_rim'], abs_tol=2.0),
                f'手柄螺纹孔中心距 {th_r:g} 与轮缘中心圆半径 {spoke_geom["r_rim"]:g} 不符。')
        require(th_parsed['nominal'] < 2.0 * spoke_geom['r_tube'] - 2.0, '手柄螺纹孔径超出轮缘截面直径。')
        th_info = {**th_parsed, 'radius': th_r}

    r_fillet = float(spec.get('fillet_radius') or 0.0)
    require(0.0 <= r_fillet <= 5.0, '圆角半径无效。')

    # Hub half-section (Front Plane, revolved around X axis): [overall - hub_l, overall] x [bore_d/2, hub_d/2]
    x_hf = round(overall - hub_l, 6)
    r_b, r_h = round(bore_d / 2.0, 6), round(hub_d / 2.0, 6)
    hub_outline = [
        ((x_hf, r_b), (overall, r_b)),
        ((overall, r_b), (overall, r_h)),
        ((overall, r_h), (x_hf, r_h)),
        ((x_hf, r_h), (x_hf, r_b)),
    ]

    # Single spoke half-section rectangle (Front Plane, revolved 360° around its inclined centerline)
    beta = spoke_geom['tilt_rad']
    # Unit direction along spoke from hub toward rim: (-sin(beta), cos(beta))
    ux, uy = -sin(beta), cos(beta)
    # Normal to spoke axis: (cos(beta), sin(beta))
    nx, ny = cos(beta), sin(beta)
    r_sp = spoke_geom['r_spoke']
    # Start safely inside hub wall (r_start = r_bore + (r_hub - r_bore) * 0.45) and end at rim center (r_rim)
    r_start = r_b + 0.55 * (r_h - r_b)
    s_start = (r_start - r_h) / cos(beta)  # negative (inside hub)
    s_end = (spoke_geom['r_rim'] - r_h) / cos(beta)

    def _sp_pt(s, n_off):
        return (round(spoke_geom['x_hub_c'] + s * ux + n_off * nx, 6),
                round(r_h + s * uy + n_off * ny, 6))

    spoke_outline = [
        (_sp_pt(s_start, 0.0), _sp_pt(s_end, 0.0)),
        (_sp_pt(s_end, 0.0), _sp_pt(s_end, r_sp)),
        (_sp_pt(s_end, r_sp), _sp_pt(s_start, r_sp)),
        (_sp_pt(s_start, r_sp), _sp_pt(s_start, 0.0)),
    ]

    operations = [
        {'feature': f'轮毂回转（Ø{hub_d:g}×{hub_l:g}，中心孔 Ø{bore_d:g}）'},
        {'feature': f'轮缘圆环回转（外径 Ø{rim_od:g}、内径 Ø{rim_id:g}，截圆 Ø{2*spoke_geom["r_tube"]:g}）'},
        {'feature': f'倾斜轮辐回转并圆周阵列 {sp_count}×Ø{sp_d:g}'},
    ]
    if kw_info:
        operations.append({'feature': f'轮毂键槽贯通切除（宽 {kw_info["width"]:g}，d+t2={kw_info["opposite_to_floor"]:g} mm）'})
    if th_info:
        operations.append({'feature': f'轮缘手柄安装螺纹孔 {th_info["callout"]}（R={th_info["radius"]:g} mm）'})

    ident = data['evidence'][0]['id']
    plan = {
        'kind': 'handwheel',
        'coverage': 'complete_for_pdf_handwheel',
        'source_sha256': data['source_sha256'],
        **({'page': data['page']} if data.get('page') is not None else {}),
        'unit': data['requested_unit'],
        'page_evidence_id': ident,
        'overall_width': overall, 'rim_od': rim_od, 'rim_id': rim_id,
        'hub_diameter': hub_d, 'hub_length': hub_l, 'bore_diameter': bore_d,
        'keyway': kw_info,
        'spokes': {'count': sp_count, 'diameter': sp_d, 'back_offset': back_off},
        'spoke_geom': spoke_geom,
        'handle_thread': th_info,
        'fillet_radius': r_fillet,
        'hub_outline': hub_outline,
        'spoke_outline': spoke_outline,
        'drawing_geometry': spec,
        'ordered_operations': operations,
        'datum': {'references': [ident], 'source': '左轮缘切面与中心轴交点为原点，X 轴为手轮回转轴。'},
    }
    plan['expected_volume_mm3'] = round(expected_volume(plan), 6)
    require(plan['expected_volume_mm3'] > 0, '手轮实体体积无效。')
    return plan
