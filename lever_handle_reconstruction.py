"""Nominal geometry and analytical verification for PDF-driven spherical-hub lever handles (e.g. Exam 3 Part 6)."""
from __future__ import annotations

from math import cos, hypot, isclose, pi, radians, sin, sqrt, tan

from connections import WorkbenchError
from sleeve_reconstruction import TOL, number, require

SPEC_KEYS = {'kind', 'hub_diameter', 'hub_height', 'bore_diameter', 'pin_diameter',
             'arm_length', 'arm_angle_deg', 'arm_taper_deg', 'tip_radius', 'fillet_radius', 'evidence'}


def _arm_sphere_intersection_s(R_s, L, R_t, alpha):
    """Exact axial coordinate s where the tapered arm cone intersects the sphere of radius R_s."""
    # Cone radius at axial station s: r(s) = r0 + m * s, where m = tan(alpha)
    r_tan = R_t * cos(alpha)
    s_tan = L - R_t * sin(alpha)
    m = tan(alpha)
    r0 = r_tan - m * s_tan
    # Solve s^2 + (r0 + m*s)^2 = R_s^2 -> (1 + m^2) s^2 + 2*m*r0*s + (r0^2 - R_s^2) = 0
    A = 1.0 + m * m
    B = 2.0 * m * r0
    C = r0 * r0 - R_s * R_s
    disc = B * B - 4.0 * A * C
    require(disc > 0, '手柄杆锥面与球体不相交。')
    s_int = (-B + sqrt(disc)) / (2.0 * A)
    require(0.0 < s_int < R_s, '手柄杆与球体交点位置无效。')
    return s_int, r0 + m * s_int


def expected_volume(plan, *, with_arm=True, with_pin=True, with_fillet=False):
    """Exact analytical volume of the truncated hollow spherical hub + angled tapered arm - through pin hole (mm³)."""
    from numpy.polynomial.legendre import leggauss

    nodes, weights = leggauss(32)

    def integrate(fn, a, b):
        half = (b - a) / 2.0
        return float(half * sum(w * fn(a + half * (t + 1.0)) for t, w in zip(nodes, weights, strict=True)))

    R_s = plan['hub_diameter'] / 2.0
    h = plan['hub_height'] / 2.0
    r_b = plan['bore_diameter'] / 2.0

    # 1. Exact hollow truncated sphere volume
    vol = 2.0 * pi * h * (R_s * R_s - r_b * r_b - (h * h) / 3.0)

    # 2. Angled tapered arm + SR tip strictly outside the R_s sphere
    if with_arm:
        L = plan['arm_length']
        R_t = plan['tip_radius']
        alpha = radians(plan['arm_taper_deg'] / 2.0)
        s_tan = L - R_t * sin(alpha)
        r_tan = R_t * cos(alpha)
        s_int, r_int = _arm_sphere_intersection_s(R_s, L, R_t, alpha)
        # Frustum from s_int to s_tan
        v_cone = pi * (s_tan - s_int) * (r_int * r_int + r_int * r_tan + r_tan * r_tan) / 3.0
        # Tip spherical cap from s_tan to L + R_t (height = R_t * (1 + sin(alpha)))
        h_tip = R_t * (1.0 + sin(alpha))
        v_tip = pi * h_tip * h_tip * (3.0 * R_t - h_tip) / 3.0
        # Subtract sphere cap of R_s from s_int to R_s that lies inside the hub
        h_cap = R_s - s_int
        v_cap = pi * h_cap * h_cap * (3.0 * R_s - h_cap) / 3.0
        vol += v_cone + v_tip - v_cap

    # 3. Transverse through pin hole (along Z through front and back walls of hollow sphere)
    if with_pin:
        r_p = plan['pin_diameter'] / 2.0

        def inner_y(x):
            ymax = sqrt(max(0.0, r_p * r_p - x * x))
            z_in = sqrt(max(0.0, r_b * r_b - x * x))
            return integrate(lambda y: max(0.0, sqrt(max(0.0, R_s * R_s - x * x - y * y)) - z_in), -ymax, ymax)

        v_pin = 2.0 * integrate(inner_y, -r_p, r_p)
        vol -= v_pin

    # 4. Approximate additive volume of R fillet at arm-sphere intersection (Guldin-Pappus)
    if with_fillet and plan.get('fillet_radius', 0.0) > 0:
        rf = plan['fillet_radius']
        _, r_int = _arm_sphere_intersection_s(R_s, plan['arm_length'], plan['tip_radius'], radians(plan['arm_taper_deg'] / 2.0))
        vol += (1.0 - pi / 4.0) * (rf ** 2) * (2.0 * pi * (r_int + 0.3 * rf))

    return vol


def lever_handle_part_plan(spec, data):
    """Validate and compile a PDF-driven spherical-hub lever handle into a native build plan."""
    require(isinstance(spec, dict) and set(spec) == SPEC_KEYS and spec['kind'] == 'lever_handle',
            'PDF 球头手柄零件方案字段缺失或类型不符。')
    d_hub = number(spec['hub_diameter'], '球头直径')
    h_hub = number(spec['hub_height'], '球头削平高度')
    d_bore = number(spec['bore_diameter'], '中心安装孔直径')
    d_pin = number(spec['pin_diameter'], '横向销孔直径')
    arm_len = number(spec['arm_length'], '手柄杆中心距')
    arm_angle = float(spec['arm_angle_deg'])
    arm_taper = number(spec['arm_taper_deg'], '手柄杆锥度角')
    r_tip = number(spec['tip_radius'], '球端半径')
    r_fillet = float(spec.get('fillet_radius') or 0.0)

    R_s = d_hub / 2.0
    h = h_hub / 2.0
    r_b = d_bore / 2.0
    r_p = d_pin / 2.0
    require(h < R_s - 0.5, f'球头削平高度 {h_hub:g} 须小于球径 SØ{d_hub:g}。')
    x_flat = sqrt(R_s * R_s - h * h)
    flat_d = 2.0 * x_flat
    require(d_bore < flat_d - 1.0,
            f'中心孔 Ø{d_bore:g} 超出 SØ{d_hub:g} 球头削平端面直径 Ø{flat_d:.2f}（无法留出端面壁厚）。')
    require(r_p < r_b - 0.5 and r_p < h - 1.0, f'横向销孔 Ø{d_pin:g} 与中心孔或球头高度冲突。')
    require(-60.0 <= arm_angle <= 60.0 and 0.1 <= arm_taper <= 20.0, '手柄杆倾角或锥度角超出支持范围。')
    require(arm_len > R_s + r_tip + 5.0, '手柄杆长度过短。')
    require(0.0 <= r_fillet <= 5.0, '圆角半径超出支持范围。')

    # Hub half-section outline (on Front Plane, revolved around vertical Y axis)
    hub_outline = [
        ((round(r_b, 6), round(-h, 6)), (round(x_flat, 6), round(-h, 6))),
        ((round(x_flat, 6), round(-h, 6)), (round(x_flat, 6), round(h, 6)), (0.0, 0.0), 1),
        ((round(x_flat, 6), round(h, 6)), (round(r_b, 6), round(h, 6))),
        ((round(r_b, 6), round(h, 6)), (round(r_b, 6), round(-h, 6))),
    ]

    # Arm half-section outline (on Front Plane, revolved around inclined arm axis)
    theta = radians(arm_angle)
    alpha = radians(arm_taper / 2.0)
    ux, uy = cos(theta), sin(theta)
    nx, ny = -sin(theta), cos(theta)
    s_tan = arm_len - r_tip * sin(alpha)
    r_tan = r_tip * cos(alpha)
    s_tip = arm_len + r_tip
    # Place arm root cleanly inside sphere wall and outside the vertical bore
    s_int, r_int = _arm_sphere_intersection_s(R_s, arm_len, r_tip, alpha)
    s_root = max(r_b / max(cos(theta), 0.5) + 2.5, s_int - 2.5)
    s_root = min(s_root, s_int - 0.8)
    r_root = r_tan - (s_tan - s_root) * tan(alpha)
    require(r_root > 1.0, '手柄杆根部直径无效。')

    def _pt(s, r):
        return (round(s * ux + r * nx, 6), round(s * uy + r * ny, 6))

    p_root_ax = _pt(s_root, 0.0)
    p_tip_ax = _pt(s_tip, 0.0)
    p_tip_c = _pt(arm_len, 0.0)
    p_tan = _pt(s_tan, r_tan)
    p_root_out = _pt(s_root, r_root)
    # Check root outer point stays strictly outside the vertical bore and inside sphere
    require(p_root_out[0] > r_b + 0.5 and hypot(*p_root_out) < R_s - 0.2,
            '手柄杆根部与中心孔或球面边界干涉。')

    arm_outline = [
        (p_root_ax, p_tip_ax),
        (p_tip_ax, p_tan, p_tip_c, 1),
        (p_tan, p_root_out),
        (p_root_out, p_root_ax),
    ]

    operations = [
        {'feature': f'球头主体回转（SØ{d_hub:g}，高 {h_hub:g}，中心通孔 Ø{d_bore:g}）'},
        {'feature': f'倾斜手柄杆回转（倾角 {arm_angle:g}°，长 {arm_len:g}，锥角 {arm_taper:g}°，端球 SR{r_tip:g}）'},
        {'feature': f'横向销通孔切除（Ø{d_pin:g}）'},
    ]
    if r_fillet > 0:
        operations.append({'feature': f'杆-球交界过渡圆角 R{r_fillet:g}'})

    ident = data['evidence'][0]['id']
    plan = {
        'kind': 'lever_handle',
        'coverage': 'complete_for_pdf_lever_handle',
        'source_sha256': data['source_sha256'],
        **({'page': data['page']} if data.get('page') is not None else {}),
        'unit': data['requested_unit'],
        'page_evidence_id': ident,
        'hub_diameter': d_hub, 'hub_height': h_hub, 'bore_diameter': d_bore, 'pin_diameter': d_pin,
        'arm_length': arm_len, 'arm_angle_deg': arm_angle, 'arm_taper_deg': arm_taper,
        'tip_radius': r_tip, 'fillet_radius': r_fillet,
        'hub_outline': hub_outline,
        'arm_outline': arm_outline,
        'drawing_geometry': spec,
        'ordered_operations': operations,
        'datum': {'references': [ident], 'source': 'SØ26 球心为原点，Y 轴为中心孔轴线，Z 轴为 Ø4 销孔轴线。'},
    }
    plan['expected_volume_no_fillet_mm3'] = round(expected_volume(plan, with_fillet=False), 6)
    plan['expected_volume_mm3'] = round(expected_volume(plan, with_fillet=r_fillet > 0), 6)
    require(plan['expected_volume_mm3'] > 0, '手柄实体体积无效。')
    return plan
