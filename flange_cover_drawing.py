"""Read a flanged-cover drawing (full-section main view + circular end view) from a vector PDF page."""
from __future__ import annotations

from collections import defaultdict
from io import BytesIO
from math import atan2, degrees, hypot, isclose
import re

from connections import WorkbenchError
from flange_cover_reconstruction import flange_cover_part_plan
from sleeve_drawing import (SNAP, fit, half_pieces, merged_rows, numeric, orientation,
                            outline_width, overlap, within)
from sleeve_reconstruction import TOL, require


def _cluster_polylines(strokes, tol=2.0):
    """Group connected oblique/short thick strokes into polylines (for circles & fillet arcs)."""
    n = len(strokes)
    used = [False] * n
    groups = []
    for i in range(n):
        if used[i]:
            continue
        used[i] = True
        stack = [i]
        comp = [strokes[i]]
        while stack:
            cur = strokes[stack.pop()]
            p0, p1 = (cur[0], cur[1]), (cur[2], cur[3])
            for j in range(n):
                if used[j]:
                    continue
                s = strokes[j]
                if any(hypot(p[0] - q[0], p[1] - q[1]) <= tol for p in (p0, p1) for q in ((s[0], s[1]), (s[2], s[3]))):
                    used[j] = True
                    stack.append(j)
                    comp.append(s)
        groups.append(comp)
    return groups


def _fit_circle(points):
    """Algebraic Kasa circle fit -> (cx, cy, r, max_residual)."""
    n = len(points)
    if n < 6:
        return None
    mx = sum(p[0] for p in points) / n
    my = sum(p[1] for p in points) / n
    u = [p[0] - mx for p in points]
    v = [p[1] - my for p in points]
    suu = sum(a * a for a in u)
    svv = sum(b * b for b in v)
    suv = sum(a * b for a, b in zip(u, v))
    suuu = sum(a * a * a for a in u)
    svvv = sum(b * b * b for b in v)
    suvv = sum(a * b * b for a, b in zip(u, v))
    svuu = sum(b * a * a for a, b in zip(u, v))
    det = 2.0 * (suu * svv - suv * suv)
    if abs(det) < 1e-6:
        return None
    uc = ((suuu + suvv) * svv - (svvv + svuu) * suv) / det
    vc = ((svvv + svuu) * suu - (suuu + suvv) * suv) / det
    cx, cy = mx + uc, my + vc
    r = sum(hypot(p[0] - cx, p[1] - cy) for p in points) / n
    res = max(abs(hypot(p[0] - cx, p[1] - cy) - r) for p in points)
    return cx, cy, r, res


def _detect_end_view(edges, threshold, main_right, axis, main_radius):
    """Detect circular end view to the right of the full-section main view and its bolt-hole circles."""
    right_strokes = [e for e in edges if e[4] >= threshold and min(e[0], e[2]) > main_right + 15]
    # Polyline circles in CAD PDFs consist of many small oblique/short segments
    short = [e for e in right_strokes if hypot(e[2] - e[0], e[3] - e[1]) <= 60.0]
    circles = []
    for comp in _cluster_polylines(short, tol=2.5):
        if len(comp) < 8:
            continue
        pts = [(e[0], e[1]) for e in comp]
        res = _fit_circle(pts)
        if res is None:
            continue
        cx, cy, r, err = res
        if err <= max(1.8, 0.03 * r) and r >= 8.0:
            # Verify angular coverage is a full circle (> 300 deg)
            angs = sorted(atan2(p[1] - cy, p[0] - cx) for p in pts)
            gaps = [(angs[(k + 1) % len(angs)] - angs[k]) % (2 * 3.141592653589793) for k in range(len(angs))]
            if max(gaps) < 1.1:
                circles.append((cx, cy, r))
    require(circles, '未在主视图右侧找到端视图圆形轮廓。')
    # Largest circle near axis height matching main_radius is the flange outer circle
    outer_cands = [c for c in circles if abs(c[1] - axis) <= 25.0 and abs(c[2] - main_radius) <= max(12.0, 0.08 * main_radius)]
    require(outer_cands, '端视图外圆与主视图最大外径不匹配。')
    ecx, ecy, er = max(outer_cands, key=lambda c: c[2])

    # Off-center circles inside the end view are bolt holes
    off_center = [c for c in circles if 15.0 < hypot(c[0] - ecx, c[1] - ecy) < er - 5.0 and c[2] < 0.35 * er]
    require(len(off_center) >= 2, '端视图中未检测到分度圆上的螺栓孔阵列。')
    # Group concentric bolt circles (through hole + counterbore at same center)
    clusters = []
    for cx, cy, r in off_center:
        placed = False
        for grp in clusters:
            if hypot(cx - grp['cx'], cy - grp['cy']) <= 4.0:
                grp['radii'].append(r)
                placed = True
                break
        if not placed:
            clusters.append({'cx': cx, 'cy': cy, 'radii': [r]})
    count = len(clusters)
    require(count >= 2, '分度圆螺栓孔数量不足。')
    pcds = [2.0 * hypot(g['cx'] - ecx, g['cy'] - ecy) for g in clusters]
    pcd_px = sum(pcds) / count
    require(max(pcds) - min(pcds) <= max(6.0, 0.04 * pcd_px), '端视图螺栓孔不在同一分度圆上。')
    # Measure phase angle relative to top (+Y in model = -Y in image: atan2(cx - ecx, -(cy - ecy)))
    angles = sorted((degrees(atan2(g['cx'] - ecx, -(g['cy'] - ecy))) % 360.0) for g in clusters)
    phase_deg = min(angles, key=lambda a: min(a, 360.0 - a))
    if phase_deg > 355.0:
        phase_deg = 0.0
    # Snap near-standard phase angles (0, 30, 45, 60)
    for std in (0.0, 15.0, 22.5, 30.0, 45.0, 60.0):
        if abs(phase_deg - std) <= 3.0:
            phase_deg = std
            break
    min_rs = [min(g['radii']) for g in clusters]
    through_r_px = sum(min_rs) / count
    return {
        'center_px': [ecx, ecy], 'outer_radius_px': er,
        'count': count, 'pcd_px': pcd_px, 'phase_deg': phase_deg,
        'through_r_px': through_r_px,
    }


def _find_main_section(edges, size_px):
    """Find the left-side horizontal full-section view of the flanged cover."""
    width_px, height_px = size_px
    threshold = outline_width(edges)
    thick = [e for e in edges if e[4] >= threshold]
    # Keep strokes in left 60% of the page (excluding the right circular end view)
    left_thick = [e for e in thick if max(e[0], e[2]) <= 0.62 * width_px]
    horizontal = [r for r in merged_rows(left_thick, 'h') if r[2] - r[1] < 0.55 * width_px]
    vertical = [r for r in merged_rows(left_thick, 'v') if r[2] - r[1] < 0.85 * height_px]

    axes = set()
    for i, (ya, a0, a1) in enumerate(horizontal):
        for yb, b0, b1 in horizontal[i + 1:]:
            if yb - ya >= 40 and overlap(a0, a1, b0, b1) >= 10:
                axes.add(round((ya + yb) / 2 * 2) / 2)
    scored = []
    for axis in axes:
        support = 0.0
        for y, a0, a1 in horizontal:
            if y < axis:
                support += sum(overlap(a0, a1, b0, b1) for m, b0, b1 in horizontal if abs(m - (2 * axis - y)) <= 1.5)
        if support >= 40:
            scored.append((support, axis))
    require(scored, '未在 PDF 页左侧找到轴线水平、上下对称的端盖全剖主视图。')
    support, axis = max(scored)

    mirrored_h = [(y, a0, a1) for y, a0, a1 in horizontal
                  if any(abs(m - (2 * axis - y)) <= 1.5 and overlap(a0, a1, b0, b1) > 0 for m, b0, b1 in horizontal)]
    radius = max(abs(y - axis) for y, _, _ in mirrored_h)
    xs = [x for _, a0, a1 in mirrored_h for x in (a0, a1)]
    x_min, x_max = min(xs), max(xs)
    reach = 0.06 * (x_max - x_min) + 8.0
    sym_v = [x for x, y0, y1 in vertical
             if y0 >= axis - radius - 5 and y1 <= axis + radius + 5
             and x_min - reach <= x <= x_max + reach]
    x_left = min([x_min, *sym_v])
    x_right = max([x_max, *sym_v])
    require(x_right - x_left >= 40 and radius >= 60, '端盖主视图轮廓范围无效。')
    frame = {
        'axis_px': axis, 'x_left_px': x_left, 'x_right_px': x_right, 'radius_px': radius,
        'outline_threshold_pt': threshold, 'symmetric_support_px': support,
        'view_box_px': [x_left, axis - radius, x_right, axis + radius],
    }
    return frame, left_thick


def _trace_boundary(pieces, x_stations, mode, bolt_band=None):
    """Trace outer (max v) or bore (min v) profile across vertical stations."""
    intervals = []
    for a, b in zip(x_stations, x_stations[1:]):
        if b - a < 3.0:
            continue
        pts = []
        for k in range(1, 30):
            u = a + (b - a) * k / 30.0
            vs = []
            for ua, va, ub, vb, _ in pieces:
                if abs(ub - ua) > 1e-6 and min(ua, ub) <= u <= max(ua, ub):
                    v = va + (u - ua) / (ub - ua) * (vb - va)
                    if v > 2.0:
                        if bolt_band and bolt_band[0] <= v <= bolt_band[1]:
                            continue
                        vs.append(v)
            if vs:
                pts.append((u, max(vs) if mode == 'outer' else min(vs)))
        if len(pts) < 4:
            continue
        # Trim end 15% (chamfers/fillets) before fitting line
        trim = max(1, len(pts) // 6)
        core = pts[trim:-trim] if len(pts) > 2 * trim + 2 else pts
        mu, mv, slope, res = fit(core)
        line = lambda u, mu=mu, mv=mv, slope=slope: mv + slope * (u - mu)
        l_px, r_px = line(a), line(b)
        sloped = abs(r_px - l_px) > max(2.0, 0.04 * (b - a))
        intervals.append({'from_px': a, 'to_px': b, 'left_px': l_px, 'right_px': r_px,
                          'slope': slope, 'sloped': sloped, 'residual_px': res})
    # Merge adjacent collinear intervals (e.g. a bore station that didn't change the outer radius, or vice versa)
    merged = []
    for iv in intervals:
        if merged:
            prev = merged[-1]
            same_slope = (not prev['sloped'] and not iv['sloped'] and abs(prev['right_px'] - iv['left_px']) <= 2.5)
            same_taper = (prev['sloped'] and iv['sloped'] and abs(prev['right_px'] - iv['left_px']) <= 3.0
                          and abs(prev['slope'] - iv['slope']) <= 0.05)
            if same_slope or same_taper:
                prev['to_px'] = iv['to_px']
                prev['right_px'] = iv['right_px']
                continue
        merged.append(iv)
    return merged


def observe(edges, frame, end_view):
    """Extract outer profile, bore profile, bolt-hole counterbore section, chamfers, and fillets."""
    length = frame['x_right_px'] - frame['x_left_px']
    radius = frame['radius_px']
    upper = half_pieces(edges, frame, -1)
    lower = half_pieces(edges, frame, 1)

    # All vertical strokes in upper half give candidate axial stations
    up_v = sorted(((ua + ub) / 2.0, min(va, vb), max(va, vb)) for ua, va, ub, vb, c in upper
                  if c is None and abs(ua - ub) < 1.0 and abs(vb - va) >= 8.0)

    # Identify bolt-hole radial band from end view PCD so bolt section lines don't confuse outer/bore tracing
    pcd_r = end_view['pcd_px'] / 2.0
    # Detect counterbore / through-hole horizontal lines in upper half around pcd_r
    up_h = merged_rows([(p[0], p[1], p[2], p[3], 1.0, p[4]) for p in upper], 'h')
    # Bolt hole lines sit symmetric around pcd_r within +/- 0.35 * radius
    bolt_lines = [row for row in up_h if abs(row[0] - pcd_r) <= max(20.0, 0.25 * radius)
                  and row[0] < radius - 4.0 and row[2] - row[1] >= 8.0]
    # Find pairs of horizontal bolt lines symmetric around pcd_r
    bolt_pairs = []
    for i, (va, a0, a1) in enumerate(bolt_lines):
        for vb, b0, b1 in bolt_lines[i + 1:]:
            if abs((va + vb) / 2.0 - pcd_r) <= 5.0 and abs(a0 - b0) <= 3.0 and abs(a1 - b1) <= 3.0:
                bolt_pairs.append({'from_px': (a0 + b0) / 2.0, 'to_px': (a1 + b1) / 2.0,
                                   'radius_px': (vb - va) / 2.0, 'v_lo': va, 'v_hi': vb})
    bolt_pairs.sort(key=lambda r: r['radius_px'])
    bolt_band = None
    cb_obs = None
    flange_from_px = flange_to_px = None
    if bolt_pairs:
        bolt_band = (min(p['v_lo'] for p in bolt_pairs) - 2.0, max(p['v_hi'] for p in bolt_pairs) + 2.0)
        flange_from_px = min(p['from_px'] for p in bolt_pairs)
        flange_to_px = max(p['to_px'] for p in bolt_pairs)
        if len(bolt_pairs) >= 2:
            cb_p = bolt_pairs[-1]
            from_face = 'right' if abs(cb_p['to_px'] - flange_to_px) <= 3.0 else 'left'
            cb_obs = {
                'from_px': cb_p['from_px'], 'to_px': cb_p['to_px'],
                'depth_px': cb_p['to_px'] - cb_p['from_px'],
                'radius_px': cb_p['radius_px'],
                'from_face': from_face,
            }

    # Build axial stations (excluding chamfer shoulders within 14 px of a major step, and counterbore floor)
    raw_u = [0.0, length]
    for u, v0, v1 in up_v:
        # Ignore counterbore vertical step inside bolt band
        if bolt_band and v0 >= bolt_band[0] - 2.0 and v1 <= bolt_band[1] + 2.0:
            continue
        if 12.0 < u < length - 12.0:
            raw_u.append(u)
    raw_u.sort()
    stations = [raw_u[0]]
    for u in raw_u[1:]:
        if u - stations[-1] > 10.0:
            stations.append(u)

    outer_segs = _trace_boundary(upper, stations, 'outer', bolt_band=bolt_band)
    bore_segs = _trace_boundary(upper, stations, 'bore', bolt_band=bolt_band)
    require(outer_segs and bore_segs, '无法从全剖主视图提取端盖外轮廓和内孔轮廓。')

    # Snap outer and bore endpoints cleanly to [0, length]
    outer_segs[0]['from_px'] = 0.0
    outer_segs[-1]['to_px'] = length
    bore_segs[0]['from_px'] = 0.0
    bore_segs[-1]['to_px'] = length

    # Detect 45-degree straight chamfers in upper half
    chamfers = []
    all_u = sorted({0.0, length, *(s['from_px'] for s in outer_segs), *(s['to_px'] for s in outer_segs),
                    *(s['from_px'] for s in bore_segs), *(s['to_px'] for s in bore_segs)})
    for ua, va, ub, vb, c in upper:
        if c is not None or orientation((ua, va, ub, vb)) != 'o':
            continue
        du, dv = abs(ub - ua), abs(vb - va)
        if not (4.0 <= du <= 22.0 and 4.0 <= dv <= 22.0 and 0.55 <= dv / du <= 1.8):
            continue
        # Reject short polyline arc pieces (if connected to >= 2 other tiny oblique strokes)
        nbrs = sum(1 for xa, ya, xb, yb, cc in upper
                   if cc is None and orientation((xa, ya, xb, yb)) == 'o'
                   and hypot(xb - xa, yb - ya) <= 22.0
                   and (hypot(xa - ua, ya - va) <= SNAP or hypot(xb - ua, yb - va) <= SNAP
                        or hypot(xa - ub, ya - vb) <= SNAP or hypot(xb - ub, yb - vb) <= SNAP))
        if nbrs >= 3:
            continue
        # Match to nearest station and side (outer vs bore)
        near_u = min(all_u, key=lambda u: min(abs(ua - u), abs(ub - u)))
        if min(abs(ua - near_u), abs(ub - near_u)) > 3.5:
            continue
        mid_v = (va + vb) / 2.0
        # Compare mid_v with local outer and bore radii
        r_out = max(s['left_px'] if abs(s['from_px'] - near_u) < abs(s['to_px'] - near_u) else s['right_px']
                    for s in outer_segs if s['from_px'] - 4 <= near_u <= s['to_px'] + 4)
        r_in = min(s['left_px'] if abs(s['from_px'] - near_u) < abs(s['to_px'] - near_u) else s['right_px']
                   for s in bore_segs if s['from_px'] - 4 <= near_u <= s['to_px'] + 4)
        side = 'outer' if abs(mid_v - r_out) < abs(mid_v - r_in) else 'bore'
        if not any(ch['side'] == side and abs(ch['station_px'] - near_u) <= 3.0 for ch in chamfers):
            chamfers.append({'side': side, 'station_px': near_u, 'size_px': (du + dv) / 2.0})

    # Detect concave fillets (clusters of >= 3 tiny oblique polyline segments inside (0, length))
    tiny_o = [(ua, va, ub, vb) for ua, va, ub, vb, c in upper
              if c is None and orientation((ua, va, ub, vb)) == 'o' and 1.5 <= hypot(ub - ua, vb - va) <= 14.0]
    fillets = []
    for comp in _cluster_polylines(tiny_o, tol=2.0):
        if len(comp) < 3:
            continue
        us = [u for ua, _, ub, _ in comp for u in (ua, ub)]
        vs = [v for _, va, _, vb in comp for v in (va, vb)]
        near_u = min(all_u, key=lambda u: min(abs(min(us) - u), abs(max(us) - u)))
        if not (4.0 < near_u < length - 4.0) or min(abs(min(us) - near_u), abs(max(us) - near_u)) > 4.0:
            continue
        mid_v = (min(vs) + max(vs)) / 2.0
        r_out = min(s['left_px'] if abs(s['from_px'] - near_u) < abs(s['to_px'] - near_u) else s['right_px']
                    for s in outer_segs if s['from_px'] - 4 <= near_u <= s['to_px'] + 4)
        r_in = max(s['left_px'] if abs(s['from_px'] - near_u) < abs(s['to_px'] - near_u) else s['right_px']
                   for s in bore_segs if s['from_px'] - 4 <= near_u <= s['to_px'] + 4)
        side = 'outer' if abs(mid_v - r_out) < abs(mid_v - r_in) else 'bore'
        if not any(f['side'] == side and abs(f['station_px'] - near_u) <= 3.0 for f in fillets):
            fillets.append({'side': side, 'station_px': near_u, 'size_px': max(max(us) - min(us), max(vs) - min(vs))})

    return {
        'length_px': length, 'radius_px': radius,
        'outer': outer_segs, 'bore': bore_segs,
        'chamfers': chamfers, 'fillets': fillets,
        'bolt_circle': {
            **end_view,
            'flange_from_px': flange_from_px,
            'flange_to_px': flange_to_px,
            'counterbore': cb_obs,
        },
    }


def prepare(path, page, size_px):
    """Vector-only pass: no model calls. Raises when the page is not a two-view flanged cover."""
    from pdf_vectors import page_strokes

    edges, px_per_pt = page_strokes(path, page, size_px)
    frame, _ = _find_main_section(edges, size_px)
    end_view = _detect_end_view(edges, frame['outline_threshold_pt'], frame['x_right_px'], frame['axis_px'], frame['radius_px'])
    observed = observe(edges, frame, end_view)
    require(observed['bolt_circle']['flange_from_px'] is not None, '主视图中未配准到法兰螺栓孔剖面。')
    return {'frame': frame, 'observed': observed}


COVER_PROMPT = """这是一张带分度圆螺栓孔的端盖/法兰零件图（左侧为全剖主视图，右侧为端视图）。请严格抄录图中所有尺寸标注，输出一个 JSON 对象：
{
  "overall_length": null,
  "outer": [{"form": "cylinder 或 taper", "callout": "原样文本", "left_diameter": null, "right_diameter": null, "length": null}],
  "bore": [{"form": "cylinder", "callout": "原样文本", "diameter": null, "length": null}],
  "bolt_circle": {
    "count": null,
    "pcd": null,
    "through_diameter": null,
    "counterbore_diameter": null,
    "counterbore_depth": null
  },
  "notes": {"chamfer": null, "fillet": null}
}
填写规则：
1. overall_length：最下方从最左端面到最右端面的总长数字。
2. outer：从左到右逐段列出外轮廓。圆柱段写 form="cylinder"、callout="Ø62h6"、left_diameter=62、right_diameter=62、length=该段轴向长度（若某段长度由总长减去其他段推得，直接填减法结果）。外圆锥台段写 form="taper"、callout="Ø55/Ø34"、left_diameter=左端直径、right_diameter=右端直径、length=锥段轴向长度。所有 outer 段的 length 之和必须等于 overall_length。
3. bore：从左到右逐段列出中心贯通内孔的台阶段，每段写 diameter 与 length，所有 bore 段的 length 之和必须等于 overall_length。
4. bolt_circle：从端视图与全剖主视图读取螺栓孔数量 count（如 4）、分度圆直径 pcd（如 78）、通孔直径 through_diameter（如 9）；若有沉孔，填 counterbore_diameter（如 14）和沉孔深度 counterbore_depth（如 9，注意沿尺寸界线核对，不要与法兰厚混淆）；无沉孔填 null。
5. notes：抄录右下角技术要求中的未注倒角（如 "未注倒角C1"）和未注圆角（如 "未注圆角R2"）；没有写 null。
禁止编造尺寸。只返回 JSON。"""


def bind_cover(observed, raw):
    """Cross-check printed callouts against vector section & end view, then return spec."""
    overall = numeric(raw.get('overall_length'), '总长')
    scale = observed['length_px'] / overall
    mm = lambda px: px / scale

    outer_in = raw.get('outer')
    bore_in = raw.get('bore')
    require(isinstance(outer_in, list) and len(outer_in) == len(observed['outer']),
            f'外轮廓标注 {len(outer_in) if isinstance(outer_in, list) else 0} 段，主视图检测到 {len(observed["outer"])} 段。')
    require(isinstance(bore_in, list) and len(bore_in) == len(observed['bore']),
            f'内孔标注 {len(bore_in) if isinstance(bore_in, list) else 0} 段，主视图检测到 {len(observed["bore"])} 段。')

    outer_rows, pos = [], 0.0
    outer_station_map = [(0.0, 0.0)]
    for printed, seen in zip(outer_in, observed['outer'], strict=True):
        seg_len = numeric(printed.get('length'), '外轮廓段长度')
        a, b = round(pos, 6), round(pos + seg_len, 6)
        require(within(mm(seen['to_px'] - seen['from_px']), seg_len, .08, 1.8),
                f'外轮廓段 {a:g}–{b:g} mm 长度 {seg_len:g} 与图形（约 {mm(seen["to_px"] - seen["from_px"]):.1f}）不符。')
        form = printed.get('form')
        require(form in ('cylinder', 'taper'), '外轮廓段 form 须为 cylinder 或 taper。')
        ld = numeric(printed.get('left_diameter'), '外轮廓左径')
        rd = numeric(printed.get('right_diameter'), '外轮廓右径')
        require(within(2 * mm(seen['left_px']), ld, .08, 2.0) and within(2 * mm(seen['right_px']), rd, .08, 2.0),
                f'外轮廓段 {a:g}–{b:g} mm 直径 Ø{ld:g}/Ø{rd:g} 与图形不符。')
        if form == 'cylinder':
            require(isclose(ld, rd, abs_tol=1e-4) and not seen['sloped'], '圆柱外轮廓段两端直径须相等。')
            outer_rows.append({'form': 'cylinder', 'callout': str(printed.get('callout') or f'Ø{ld:g}').strip(),
                               'from': a, 'to': b, 'diameter': ld})
        else:
            require(seen['sloped'], '锥段标注与图形不符。')
            outer_rows.append({'form': 'taper', 'callout': str(printed.get('callout') or f'Ø{ld:g}/Ø{rd:g}').strip(),
                               'from': a, 'to': b, 'left_diameter': ld, 'right_diameter': rd})
        pos = b
        outer_station_map.append((seen['to_px'], b))
    require(isclose(pos, overall, abs_tol=1e-4), f'外轮廓分段总和 {pos:g} 与总长 {overall:g} 不符。')

    bore_rows, pos = [], 0.0
    bore_station_map = [(0.0, 0.0)]
    for printed, seen in zip(bore_in, observed['bore'], strict=True):
        seg_len = numeric(printed.get('length'), '内孔段长度')
        a, b = round(pos, 6), round(pos + seg_len, 6)
        require(within(mm(seen['to_px'] - seen['from_px']), seg_len, .08, 1.8),
                f'内孔段 {a:g}–{b:g} mm 长度 {seg_len:g} 与图形不符。')
        d = numeric(printed.get('diameter'), '内孔直径')
        require(within(2 * mm(seen['left_px']), d, .08, 1.8),
                f'内孔段 {a:g}–{b:g} mm 直径 Ø{d:g} 与图形（约 Ø{2*mm(seen["left_px"]):.1f}）不符。')
        bore_rows.append({'form': 'cylinder', 'callout': str(printed.get('callout') or f'Ø{d:g}').strip(),
                          'from': a, 'to': b, 'diameter': d})
        pos = b
        bore_station_map.append((seen['to_px'], b))
    require(isclose(pos, overall, abs_tol=1e-4), f'内孔分段总和 {pos:g} 与总长 {overall:g} 不符。')

    def _map_station(side, u_px):
        table = outer_station_map if side == 'outer' else bore_station_map
        best_px, best_mm = min(table, key=lambda row: abs(row[0] - u_px))
        require(abs(best_px - u_px) <= 6.0, f'{side} 侧 {u_px:.1f} px 未匹配到已定尺寸站位。')
        return best_mm

    notes = raw.get('notes') if isinstance(raw.get('notes'), dict) else {}

    def note(key, letter):
        text = notes.get(key)
        if not text:
            return None
        m = re.search(letter + r'\s*(\d+(?:\.\d+)?)', str(text).upper())
        require(m, f'技术要求「{text}」中未读出 {letter} 值。')
        return float(m[1]), str(text).strip()

    ch_note, fi_note = note('chamfer', 'C'), note('fillet', 'R')
    chamfers = []
    for ch in observed['chamfers']:
        require(ch_note is not None, '主视图画有倒角，但未读出未注倒角要求。')
        station = _map_station(ch['side'], ch['station_px'])
        require(0.35 * ch_note[0] - 0.3 <= mm(ch['size_px']) <= 2.0 * ch_note[0] + 0.6,
                f'{ch["side"]} 侧 x={station:g} mm 倒角图形与「{ch_note[1]}」不符。')
        chamfers.append({'side': ch['side'], 'station': station, 'size': ch_note[0], 'source': ch_note[1]})

    fillets = []
    for fi in observed['fillets']:
        require(fi_note is not None, '主视图画有圆角，但未读出未注圆角要求。')
        station = _map_station(fi['side'], fi['station_px'])
        require(0.35 * fi_note[0] - 0.3 <= mm(fi['size_px']) <= 2.2 * fi_note[0] + 0.6,
                f'{fi["side"]} 侧 x={station:g} mm 圆角图形与「{fi_note[1]}」不符。')
        fillets.append({'side': fi['side'], 'station': station, 'radius': fi_note[0], 'source': fi_note[1]})

    bc_in = raw.get('bolt_circle')
    require(isinstance(bc_in, dict), '螺栓孔参数缺失。')
    bc_obs = observed['bolt_circle']
    count = int(numeric(bc_in.get('count'), '螺栓孔数量'))
    require(count == bc_obs['count'], f'螺栓孔数量标注 {count} 与端视图检测到的 {bc_obs["count"]} 个不符。')
    pcd = numeric(bc_in.get('pcd'), '分度圆直径')
    require(within(mm(bc_obs['pcd_px']), pcd, .06, 2.0), f'分度圆 Ø{pcd:g} 与端视图（约 Ø{mm(bc_obs["pcd_px"]):.1f}）不符。')
    d_thru = numeric(bc_in.get('through_diameter'), '螺栓通孔直径')
    require(within(2 * mm(bc_obs['through_r_px']), d_thru, .12, 1.5),
            f'螺栓通孔 Ø{d_thru:g} 与端视图（约 Ø{2*mm(bc_obs["through_r_px"]):.1f}）不符。')

    # Map flange axial span from vector bolt-hole bounds
    flange_from = _map_station('outer', bc_obs['flange_from_px'])
    flange_to = _map_station('outer', bc_obs['flange_to_px'])
    cb_spec = None
    if bc_obs['counterbore'] is not None:
        cb_d = numeric(bc_in.get('counterbore_diameter'), '螺栓沉孔直径')
        cb_depth = numeric(bc_in.get('counterbore_depth'), '螺栓沉孔深度')
        require(within(2 * mm(bc_obs['counterbore']['radius_px']), cb_d, .12, 1.5),
                f'螺栓沉孔 Ø{cb_d:g} 与主视图（约 Ø{2*mm(bc_obs["counterbore"]["radius_px"]):.1f}）不符。')
        require(within(mm(bc_obs['counterbore']['depth_px']), cb_depth, .12, 1.5),
                f'螺栓沉孔深度 {cb_depth:g} 与主视图（约 {mm(bc_obs["counterbore"]["depth_px"]):.1f}）不符。')
        cb_spec = {'diameter': cb_d, 'depth': cb_depth, 'from_face': bc_obs['counterbore']['from_face']}

    spec = {
        'kind': 'flanged_cover',
        'overall_length': overall,
        'outer': outer_rows,
        'bore': bore_rows,
        'chamfers': chamfers,
        'fillets': fillets,
        'bolt_circle': {
            'count': count, 'pcd': pcd, 'phase_deg': bc_obs['phase_deg'],
            'through_diameter': d_thru, 'flange_from': flange_from, 'flange_to': flange_to,
            'counterbore': cb_spec,
        },
        'evidence': {'scale_px_per_mm': scale, 'phase_deg': bc_obs['phase_deg']},
    }
    return spec, []


def read_cover(prepared, jpeg, routes, cancel, data, attempts):
    from PIL import Image
    from shaft_photo import shaft_profiles, visual_json

    reader = routes['interpret'][0]
    obs = prepared['observed']

    def check(raw):
        require(isinstance(raw, dict) and {'overall_length', 'outer', 'bore', 'bolt_circle', 'notes'} <= set(raw),
                '模型未返回完整的端盖外轮廓、内孔、螺栓孔和技术要求。')
        spec, questions = bind_cover(obs, raw)
        return raw, questions, flange_cover_part_plan(spec, data)

    max_r = max(max(s['left_px'], s['right_px']) for s in obs['outer']) or 1.0
    tot_l = obs['length_px'] or 1.0
    out_parts = []
    for idx, s in enumerate(obs['outer'], 1):
        pct_l = round(100 * (s['to_px'] - s['from_px']) / tot_l)
        if s['sloped']:
            rl, rr = round(100 * s['left_px'] / max_r), round(100 * s['right_px'] / max_r)
            out_parts.append(f'第{idx}段[外圆锥台，左径约占最大外径 {rl}%、右径约 {rr}%，长度约占总长 {pct_l}%]')
        else:
            rd = round(100 * s['left_px'] / max_r)
            tag = '最大外径凸缘' if rd >= 99 else f'外径约占最大外径 {rd}%'
            out_parts.append(f'第{idx}段[外圆柱，{tag}，长度约占总长 {pct_l}%]')
    bore_parts = []
    for idx, s in enumerate(obs['bore'], 1):
        pct_l = round(100 * (s['to_px'] - s['from_px']) / tot_l)
        rd = round(100 * s['left_px'] / max_r)
        bore_parts.append(f'第{idx}段[圆柱孔，孔径约占最大外径 {rd}%，长度约占总长 {pct_l}%]')
    cb_hint = '含沉孔（请抄沉孔直径与深度，注意沉孔深度通常标在法兰上方而非法兰总厚）' if obs['bolt_circle']['counterbore'] else '无沉孔'
    prompt = (COVER_PROMPT
              + f'\n矢量轮廓提示（百分比仅帮你把每条标注对应到正确的段，具体数值必须原样抄自图中文字）：'
              f'\n- 外轮廓从左到右共 {len(obs["outer"])} 段：{"；".join(out_parts)}。'
              f'\n- 中心通孔从左到右共 {len(obs["bore"])} 段：{"；".join(bore_parts)}。'
              f'\n- 端视图共有 {obs["bolt_circle"]["count"]} 个均布螺栓孔（{cb_hint}）。')
    page = Image.open(BytesIO(jpeg)).convert('RGB')
    return visual_json(page, prompt, reader, shaft_profiles(reader, routes), cancel, check,
                       attempts=attempts, purpose='端盖主视图与端视图标注', tries=3, max_tokens=2800)
