"""Read a turned-shaft/rod/center/screw drawing from a vector PDF page.

The stroked outlines of the horizontal symmetric main view give the outer silhouette topology,
steps, tapers, pointed cones, relief grooves, end chamfers, shoulder/end fillets, top keyways,
and transverse through holes. The vision model only transcribes printed callouts; each callout
is then bound to one observed feature and compiled via turned_shaft_reconstruction.
"""
from __future__ import annotations

from io import BytesIO
from math import hypot, isclose
import re

from connections import WorkbenchError
from sleeve_drawing import (SNAP, crop_image, fit, merged_rows, numeric,
                            orientation, outline_width, overlap, slot_width_view, within,
                            STANDARD_SUFFIXES)
from sleeve_reconstruction import TOL, require, taper_ratio, thread_callout
from turned_shaft_reconstruction import turned_shaft_part_plan

SAMPLES = 720


def _symmetric_oblique(edges, axis, tol=2.5):
    """Return oblique strokes that have a mirrored partner across y = axis."""
    oblique = [e for e in edges if e[5] is None and orientation(e) == 'o'
               and hypot(e[2] - e[0], e[3] - e[1]) >= 4.0]
    upper = [e for e in oblique if (e[1] + e[3]) / 2 <= axis + tol]
    lower = [e for e in oblique if (e[1] + e[3]) / 2 >= axis - tol]
    matched = []
    for ax, ay, bx, by, w, c in upper:
        ma, mb = 2 * axis - ay, 2 * axis - by
        for cx, cy, dx, dy, *_ in lower:
            same = (abs(ax - cx) <= tol and abs(ma - cy) <= tol and abs(bx - dx) <= tol and abs(mb - dy) <= tol)
            flip = (abs(ax - dx) <= tol and abs(ma - dy) <= tol and abs(bx - cx) <= tol and abs(mb - cy) <= tol)
            if same or flip:
                matched.append((ax, ay, bx, by, w, c))
                matched.append((cx, cy, dx, dy, w, c))
                break
    return matched


def register(edges, size_px):
    """Axis, end faces and outer envelope of the dominant horizontal turned shaft view, in pixels."""
    width_px, height_px = size_px
    threshold = outline_width(edges)
    thick = [edge for edge in edges if edge[4] >= threshold]
    horizontal = [row for row in merged_rows(thick, 'h') if row[2] - row[1] < .8 * width_px]
    vertical = [row for row in merged_rows(thick, 'v') if row[2] - row[1] < .8 * height_px]
    oblique = [e for e in thick if e[5] is None and orientation(e) == 'o' and hypot(e[2] - e[0], e[3] - e[1]) >= 12.0]

    axes = set()
    for i, (ya, a0, a1) in enumerate(horizontal):
        for yb, b0, b1 in horizontal[i + 1:]:
            if yb - ya >= 16 and overlap(a0, a1, b0, b1) >= 12:
                axes.add(round((ya + yb) / 2 * 2) / 2)
    for i, e0 in enumerate(oblique):
        for e1 in oblique[i + 1:]:
            if overlap(min(e0[0], e0[2]), max(e0[0], e0[2]), min(e1[0], e1[2]), max(e1[0], e1[2])) >= 20:
                y_mid = (e0[1] + e0[3] + e1[1] + e1[3]) / 4
                axes.add(round(y_mid * 2) / 2)

    scored = []
    for axis in axes:
        support = 0.0
        for y, a0, a1 in horizontal:
            if y < axis:
                support += sum(overlap(a0, a1, b0, b1) for m, b0, b1 in horizontal if abs(m - (2 * axis - y)) <= 1.2)
        sym_o = _symmetric_oblique(thick, axis)
        support += 0.5 * sum(hypot(e[2] - e[0], e[3] - e[1]) for e in sym_o)
        if support >= 30:
            scored.append((support, axis))
    require(scored, '未在 PDF 页上找到轴线水平、上下对称的回转轴主视图。')
    support, axis = max(scored)

    mirrored_h = [(y, a0, a1) for y, a0, a1 in horizontal
                  if any(abs(m - (2 * axis - y)) <= 1.2 and overlap(a0, a1, b0, b1) > 0 for m, b0, b1 in horizontal)]
    mirrored_o = _symmetric_oblique(thick, axis)
    require(mirrored_h or mirrored_o, '主视图缺少上下对称的外轮廓线。')

    xs, ys = [], []
    for y, a0, a1 in mirrored_h:
        xs.extend((a0, a1))
        ys.append(abs(y - axis))
    for ax, ay, bx, by, *_ in mirrored_o:
        xs.extend((ax, bx))
        ys.extend((abs(ay - axis), abs(by - axis)))
    radius = max(ys)
    x_min, x_max = min(xs), max(xs)
    reach = .04 * (x_max - x_min) + 4.0
    sym_v = [x for x, y0, y1 in vertical
             if abs((y0 + y1) / 2 - axis) <= 2.5 and y1 - y0 >= 8
             and y0 >= axis - radius - 4 and y1 <= axis + radius + 4
             and x_min - reach <= x <= x_max + reach]
    x_left = min([x_min, *sym_v])
    x_right = max([x_max, *sym_v])
    require(x_right - x_left >= 40 and radius >= 8, '主视图回转轮廓范围过小，无法配准。')
    frame = {
        'axis_px': axis,
        'x_left_px': x_left,
        'x_right_px': x_right,
        'radius_px': radius,
        'outline_threshold_pt': threshold,
        'symmetric_support_px': support,
    }
    frame['view_box_px'] = [x_left, axis - radius, x_right, axis + radius]
    return frame


def _half_pieces_clipped(edges, frame, sign):
    """Thick strokes clipped to one half-view (v >= 0): handles full-height vertical lines crossing the axis."""
    axis, x0, x1, r = frame['axis_px'], frame['x_left_px'], frame['x_right_px'], frame['radius_px']
    pieces = []
    for ax, ay, bx, by, width, curve in edges:
        if width < frame['outline_threshold_pt']:
            continue
        if min(ax, bx) < x0 - SNAP or max(ax, bx) > x1 + SNAP:
            continue
        va, vb = sign * (ay - axis), sign * (by - axis)
        if max(abs(va), abs(vb)) > r + SNAP:
            continue
        ua, ub = ax - x0, bx - x0
        if va >= -SNAP and vb >= -SNAP:
            pieces.append((ua, max(0.0, va), ub, max(0.0, vb), curve))
        elif va > SNAP and vb < -SNAP:
            t = va / (va - vb)
            pieces.append((ua, va, ua + t * (ub - ua), 0.0, curve))
        elif vb > SNAP and va < -SNAP:
            t = vb / (vb - va)
            pieces.append((ub + t * (ua - ub), 0.0, ub, vb, curve))
    return pieces


def _outer_crossings(pieces, u):
    values = []
    for ua, va, ub, vb, curve in pieces:
        if abs(ub - ua) > 1e-6 and min(ua, ub) <= u <= max(ua, ub):
            v = va + (u - ua) / (ub - ua) * (vb - va)
            if v >= -0.5:
                values.append((max(0.0, v), curve))
    return values


def _has_through_bore(lower, length, radius):
    """Return True if the view looks like a full-section hollow sleeve with a continuous bore."""
    hits = 0
    total = 0
    for step in range(8, 92, 4):
        u = length * step / 100.0
        vs = sorted(v for v, _ in _outer_crossings(lower, u) if v > 2.5)
        if not vs:
            continue
        total += 1
        # A full-section sleeve always has BOTH an outer wall near radius AND a separate bore wall well below it.
        if len(vs) >= 2 and vs[-1] - vs[0] >= max(6.0, 0.12 * radius) and vs[0] < 0.85 * vs[-1]:
            hits += 1
    return total >= 12 and hits >= 0.8 * total


def _detect_end_chamfers(lower, length, radius):
    """Detect 45-degree straight chamfers at x=0 and x=length; return dict of size_px and shoulder u."""
    chamfers = {}
    chamfer_u = []
    max_c = max(6.0, min(0.08 * length, 0.45 * radius))
    for side, end_u in (('left', 0.0), ('right', length)):
        candidates = []
        for ua, va, ub, vb, curve in lower:
            if curve is not None or orientation((ua, va, ub, vb)) != 'o':
                continue
            du, dv = abs(ub - ua), abs(vb - va)
            if not (2.5 <= du <= max_c and 2.5 <= dv <= max_c and 0.55 <= dv / du <= 1.8):
                continue
            # Endpoint near end_u should have the smaller v (chamfered end face)
            if abs(ua - end_u) <= SNAP and vb > va + 2.0:
                candidates.append((du, dv, ub, vb))
            elif abs(ub - end_u) <= SNAP and va > vb + 2.0:
                candidates.append((du, dv, ua, va))
        if candidates:
            # Prefer a single straight chamfer stroke (not a polyline arc made of tiny segments)
            du, dv, u_in, v_in = max(candidates, key=lambda c: c[0] + c[1])
            # Verify it is not part of a curved arc (next oblique segment continuing monotonically)
            is_arc = any(
                curve is None and orientation((ua, va, ub, vb)) == 'o'
                and (hypot(ua - u_in, va - v_in) <= SNAP or hypot(ub - u_in, vb - v_in) <= SNAP)
                and min(abs(ua - end_u), abs(ub - end_u)) > SNAP
                and max(abs(ub - ua), abs(vb - va)) <= 1.5 * max(du, dv)
                for ua, va, ub, vb, curve in lower
            )
            if not is_arc:
                chamfers[side] = {'size_px': (du + dv) / 2.0, 'shoulder_px': u_in}
                chamfer_u.append(u_in)
    return chamfers, chamfer_u


def _detect_end_rounds(lower, length, radius, chamfers):
    """Detect convex end rounds (connected multi-segment polyline arcs) touching x=0 or x=length."""
    rounds = {}
    max_r = max(6.0, min(22.0, 0.04 * length, 0.30 * radius))
    oblique = [
        (ua, va, ub, vb) for ua, va, ub, vb, curve in lower
        if curve is None and orientation((ua, va, ub, vb)) == 'o'
        and 0.8 <= hypot(ub - ua, vb - va) <= max_r * 0.65
    ]
    for side, end_u in (('left', 0.0), ('right', length)):
        if side in chamfers:
            continue
        seeds = [i for i, (ua, va, ub, vb) in enumerate(oblique)
                 if min(abs(ua - end_u), abs(ub - end_u)) <= SNAP]
        if not seeds:
            continue
        cluster = set(seeds)
        queue = list(seeds)
        while queue:
            cur = oblique[queue.pop()]
            pts = ((cur[0], cur[1]), (cur[2], cur[3]))
            for idx, seg in enumerate(oblique):
                if idx in cluster:
                    continue
                if any(hypot(p[0] - q[0], p[1] - q[1]) <= SNAP for p in pts for q in ((seg[0], seg[1]), (seg[2], seg[3]))):
                    cluster.add(idx)
                    queue.append(idx)
        if len(cluster) >= 3:
            us = [u for i in cluster for u in (oblique[i][0], oblique[i][2])]
            vs = [v for i in cluster for v in (oblique[i][1], oblique[i][3])]
            span_u = max(us) - min(us)
            span_v = max(vs) - min(vs)
            if 2.0 <= span_u <= max_r and 0.6 <= span_v / span_u <= 1.6:
                rounds[side] = {'size_px': (span_u + span_v) / 2.0, 'station_px': end_u}
    return rounds


def _detect_cross_holes(edges, frame, lower, upper, length):
    """Detect transverse through holes (vertical walls + outer intersection dip / removed section)."""
    axis = frame['axis_px']
    x0 = frame['x_left_px']
    rad = frame['radius_px']
    low_v = sorted(((ua + ub) / 2, min(va, vb), max(va, vb)) for ua, va, ub, vb, c in lower
                   if c is None and abs(ua - ub) < .8 and 4 * SNAP < (ua + ub) / 2 < length - 4 * SNAP)
    up_v = sorted(((ua + ub) / 2, min(va, vb), max(va, vb)) for ua, va, ub, vb, c in upper
                  if c is None and abs(ua - ub) < .8 and 4 * SNAP < (ua + ub) / 2 < length - 4 * SNAP)
    # Full-height vertical lines crossing the axis (from v <= SNAP up to cylinder wall)
    full_v = []
    for u, v0, v1 in low_v:
        if v0 <= SNAP and v1 >= 10:
            if any(abs(uu - u) <= 1.5 and uv0 <= SNAP and abs(uv1 - v1) <= 2.5 for uu, uv0, uv1 in up_v):
                if not any(abs(u - prev[0]) <= 1.5 for prev in full_v):
                    full_v.append((u, v1))

    # Also collect vertical lines in any auxiliary section view outside the main view
    aux_v = [x - x0 for x, y0, y1 in merged_rows([e for e in edges if e[4] >= frame['outline_threshold_pt']], 'v')
             if y1 < axis - rad - 8 or y0 > axis + rad + 8]

    holes = []
    used = set()
    for i, (ua, va) in enumerate(full_v):
        if i in used:
            continue
        for j in range(i + 1, len(full_v)):
            if j in used:
                continue
            ub, vb = full_v[j]
            span = ub - ua
            if not (6.0 <= span <= 0.2 * length and abs(va - vb) <= 2.5 and span < 1.6 * va):
                continue
            # Check outer boundary just outside [ua, ub] matches va on BOTH sides (same cylinder!)
            out_l = _outer_crossings(lower, ua - 2.0)
            out_r = _outer_crossings(lower, ub + 2.0)
            if not out_l or not out_r:
                continue
            rl, rr = max(v for v, _ in out_l), max(v for v, _ in out_r)
            if not (abs(rl - va) <= 2.5 and abs(rr - va) <= 2.5):
                continue
            # Inside (ua, ub), outer contour dips slightly below va (intersection curve) OR matches aux section
            mid_vals = _outer_crossings(lower, (ua + ub) / 2)
            dipped = bool(mid_vals) and max(v for v, _ in mid_vals) < va - 1.5 and max(v for v, _ in mid_vals) > 0.55 * va
            has_aux = (any(abs(ax - ua) <= 2.5 for ax in aux_v) and any(abs(ax - ub) <= 2.5 for ax in aux_v))
            if dipped or has_aux:
                holes.append({'from_px': ua, 'to_px': ub, 'center_px': (ua + ub) / 2.0,
                              'diameter_px': span, 'host_radius_px': va})
                used.update((i, j))
                break
    return holes


def _merge_half_h(pieces):
    """Merge collinear horizontal segments in a half-view into (v, u0, u1) rows."""
    raw = [(p[0], p[1], p[2], p[3], 1.0, p[4]) for p in pieces]
    return merged_rows(raw, 'h')


def _detect_slots(lower, upper, length, radius):
    """Detect top keyways (asymmetric horizontal floor in upper half, bounded by two vertical walls)."""
    lower_h = _merge_half_h(lower)
    upper_h = _merge_half_h(upper)
    upper_v = [((p[0] + p[2]) / 2, min(p[1], p[3]), max(p[1], p[3])) for p in upper
               if p[4] is None and orientation(p[:4]) == 'v']
    slots = []
    for v, u0, u1 in sorted(upper_h):
        if u1 - u0 < 10 or v <= 2 * SNAP or v >= radius - 2 * SNAP:
            continue
        if any(abs(lv - v) <= 1.5 and overlap(u0, u1, lu0, lu1) > 2.0 for lv, lu0, lu1 in lower_h):
            continue
        mid = _outer_crossings(lower, (u0 + u1) / 2)
        if not mid:
            continue
        local_r = max(mv for mv, _ in mid)
        if not (2 * SNAP < v < local_r - 2 * SNAP):
            continue
        walls = [x for x, w0, w1 in upper_v
                 if min(abs(x - u0), abs(x - u1)) <= SNAP and w0 <= v + SNAP and w1 >= local_r - 2.5 * SNAP]
        if len({round(x) for x in walls}) >= 2 and not any(abs(s['from_px'] - u0) <= SNAP for s in slots):
            slots.append({'from_px': u0, 'to_px': u1, 'floor_px': v, 'host_radius_px': local_r})
    return slots


def observe(edges, frame):
    """Observed solid shaft geometry in pixels: segments, grooves, slots, cross holes, chamfers, fillets."""
    length = frame['x_right_px'] - frame['x_left_px']
    radius = frame['radius_px']
    lower, upper = _half_pieces_clipped(edges, frame, 1), _half_pieces_clipped(edges, frame, -1)
    require(not _has_through_bore(lower, length, radius), '主视图存在贯通内孔，不属于实心回转轴类零件。')

    chamfers, chamfer_u = _detect_end_chamfers(lower, length, radius)
    end_rounds = _detect_end_rounds(lower, length, radius, chamfers)
    cross_holes = _detect_cross_holes(edges, frame, lower, upper, length)
    slots = _detect_slots(lower, upper, length, radius)

    # Collect symmetric vertical station lines (steps & thread terminations), excluding chamfer shoulders and cross holes
    low_v = sorted(((ua + ub) / 2, min(va, vb), max(va, vb)) for ua, va, ub, vb, c in lower
                   if c is None and abs(ua - ub) < .8 and 3 * SNAP < (ua + ub) / 2 < length - 3 * SNAP)
    up_v = sorted(((ua + ub) / 2, min(va, vb), max(va, vb)) for ua, va, ub, vb, c in upper
                  if c is None and abs(ua - ub) < .8 and 3 * SNAP < (ua + ub) / 2 < length - 3 * SNAP)

    def _skip_station(u):
        if any(abs(u - cu) <= 2.0 * SNAP for cu in chamfer_u):
            return True
        if any(abs(u - h['from_px']) <= 2.0 * SNAP or abs(u - h['to_px']) <= 2.0 * SNAP for h in cross_holes):
            return True
        return False

    stations = [0.0]
    for u, v0, v1 in low_v:
        if _skip_station(u) or v1 - v0 < 6.0:
            continue
        if not any(abs(uu - u) <= 2.0 and uv1 - uv0 >= 6.0 for uu, uv0, uv1 in up_v):
            continue
        if u - stations[-1] > 2.5 * SNAP:
            stations.append(u)
    stations.append(length)

    # Sample outer profile across the shaft, skipping inside cross-hole spans
    samples = []
    for step in range(1, SAMPLES):
        u = length * step / SAMPLES
        if any(h['from_px'] - SNAP <= u <= h['to_px'] + SNAP for h in cross_holes):
            continue
        vals = _outer_crossings(lower, u)
        if vals:
            samples.append((u, max(v for v, _ in vals)))
    require(len(samples) >= 50, '主视图外轮廓采样不足，无法判别各轴段。')

    lower_h_merged = _merge_half_h(lower)
    raw_intervals = []
    fillets = []
    for a, b in zip(stations, stations[1:]):
        pts = [(u, v) for u, v in samples if a + SNAP < u < b - SNAP]
        # Trim chamfer and end-round zones at extreme ends before linear fit
        fit_a = a + (chamfers['left']['size_px'] + SNAP if a == 0.0 and 'left' in chamfers else
                     end_rounds['left']['size_px'] + SNAP if a == 0.0 and 'left' in end_rounds else 0.0)
        fit_b = b - (chamfers['right']['size_px'] + SNAP if b == length and 'right' in chamfers else
                     end_rounds['right']['size_px'] + SNAP if b == length and 'right' in end_rounds else 0.0)
        # If this is a short cylinder flanked by fillets (e.g., R0.5 on 1-3 mm tail), use its explicit flat horizontal stroke
        flats = [(v, u0, u1) for v, u0, u1 in lower_h_merged
                 if v > 2 * SNAP and u0 >= a - SNAP and u1 <= b + SNAP and u1 - u0 >= 4.0]
        if flats and (b - a) <= 55.0:
            v_flat, u0_flat, u1_flat = max(flats, key=lambda row: row[2] - row[1])
            mu, mv, slope, residual = (u0_flat + u1_flat) / 2.0, v_flat, 0.0, 0.0
        else:
            margin = min(max(2.0 * SNAP, 0.08 * (fit_b - fit_a)), 0.25 * max(1.0, fit_b - fit_a))
            core = [p for p in pts if fit_a + margin <= p[0] <= fit_b - margin]
            if len(core) < 3:
                core = [p for p in pts if fit_a <= p[0] <= fit_b]
            require(len(core) >= 2, f'主视图 {a:.0f}–{b:.0f} px 段的外轮廓过短，无法判别。')
            mu, mv, slope, residual = fit(core)
            require(residual <= 1.8, f'主视图 {a:.0f}–{b:.0f} px 段的外轮廓不是直线或锥线，当前不支持。')
        line = lambda u, mu=mu, mv=mv, slope=slope: mv + slope * (u - mu)
        left_px = max(0.0, line(a))
        right_px = max(0.0, line(b))
        # Check concave shoulder fillets inside the shaft (where profile curves upward before reaching station)
        if pts:
            middle = min(range(len(pts)), key=lambda k: abs(pts[k][0] - mu))
            first = last = middle
            while first > 0 and abs(pts[first - 1][1] - line(pts[first - 1][0])) <= 1.0:
                first -= 1
            while last < len(pts) - 1 and abs(pts[last + 1][1] - line(pts[last + 1][0])) <= 1.0:
                last += 1
            for station, reach, inside in ((a, pts[first][0] - a, a > 0), (b, b - pts[last][0], b < length)):
                if inside and reach > 2.2 * SNAP:
                    edge_pt = pts[0] if station == a else pts[-1]
                    probe_u = station + 2.0 if station == a else station - 2.0
                    up_vals = _outer_crossings(upper, probe_u)
                    up_curved = bool(up_vals) and max(v for v, _ in up_vals) > line(probe_u) + 1.0
                    if edge_pt[1] > line(edge_pt[0]) + 1.0 or up_curved:
                        if not any(abs(f['station_px'] - station) <= 2.0 for f in fillets):
                            fillets.append({'station_px': station, 'size_px': reach, 'kind': 'shoulder'})
        sloped = abs(right_px - left_px) > max(1.8, 0.018 * (b - a))
        pointed = (left_px <= 2.5 and right_px > 6.0) or (right_px <= 2.5 and left_px > 6.0)
        raw_intervals.append({
            'from_px': a, 'to_px': b,
            'left_px': 0.0 if pointed and left_px <= 2.5 else left_px,
            'right_px': 0.0 if pointed and right_px <= 2.5 else right_px,
            'slope': slope, 'sloped': sloped, 'pointed': pointed,
            'fit_residual_px': residual,
        })

    for side, row in end_rounds.items():
        fillets.append({'station_px': row['station_px'], 'size_px': row['size_px'], 'kind': f'end_{side}'})

    # Identify narrow relief grooves recessed between two taller neighboring intervals and group into host segment
    grooves = []
    segments = []
    groove_indices = set()
    for idx in range(1, len(raw_intervals) - 1):
        cur = raw_intervals[idx]
        prev_i, next_i = raw_intervals[idx - 1], raw_intervals[idx + 1]
        span = cur['to_px'] - cur['from_px']
        if (not cur['sloped'] and span <= max(26.0, 0.03 * length)
                and cur['left_px'] < prev_i['right_px'] - 2.5
                and cur['right_px'] < next_i['left_px'] - 2.5):
            # Attach groove to the smaller-diameter neighbor (standard thread/grinding undercut side)
            host_side = 'left' if prev_i['right_px'] <= next_i['left_px'] else 'right'
            groove_indices.add(idx)
            grooves.append({
                'from_px': cur['from_px'], 'to_px': cur['to_px'],
                'width_px': span, 'radius_px': (cur['left_px'] + cur['right_px']) / 2.0,
                'host_side': host_side, 'raw_index': idx,
            })

    # Merge each relief groove into its host segment so segments match main diameter callouts 1-to-1
    idx = 0
    while idx < len(raw_intervals):
        if idx in groove_indices:
            # Should already be absorbed by left or right neighbor
            idx += 1
            continue
        seg = dict(raw_intervals[idx])
        # Check if immediately preceding interval was a right-hosted groove
        if idx - 1 in groove_indices:
            g = next(row for row in grooves if row['raw_index'] == idx - 1)
            if g['host_side'] == 'right':
                seg['from_px'] = g['from_px']
                g['host_seg_index'] = len(segments)
        # Check if immediately following interval is a left-hosted groove
        if idx + 1 in groove_indices:
            g = next(row for row in grooves if row['raw_index'] == idx + 1)
            if g['host_side'] == 'left':
                seg['to_px'] = g['to_px']
                g['host_seg_index'] = len(segments)
        segments.append(seg)
        idx += 1

    # Main segment stations (groove inner edges are derived from b×t groove callout, not required in axial chain)
    seg_stations = [0.0] + [seg['to_px'] for seg in segments]
    require(len(segments) >= 2 or any(s['sloped'] for s in segments) or slots or cross_holes,
            '未检测到阶梯、外锥、键槽或横向孔特征，不按复合回转轴专线处理。')
    return {
        'length_px': length,
        'radius_px': radius,
        'stations_px': seg_stations,
        'segments': segments,
        'grooves': grooves,
        'fillets': fillets,
        'chamfers': chamfers,
        'slots': slots,
        'cross_holes': cross_holes,
    }


def callout_box(edges, frame, observed, px_per_pt):
    """Crop for the main-view callouts (dimensions chained above and below the shaft)."""
    threshold = frame['outline_threshold_pt']
    axis, radius, x0, x1 = frame['axis_px'], frame['radius_px'], frame['x_left_px'], frame['x_right_px']
    marks = [x0 + u for u in observed['stations_px']]
    marks += [x0 + u for slot in observed['slots'] for u in (slot['from_px'], slot['to_px'])]
    marks += [x0 + h['center_px'] for h in observed['cross_holes']]
    arrow = 6 * px_per_pt * 72 / 25.4
    gap = 18 * px_per_pt * 72 / 25.4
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
    return [x0 - .18 * span, top - 56, x1 + .18 * span, bottom + 28]


CALLOUTS = """这是一张回转轴/杆类零件图的主视图局部。抄录图中标注，输出一个 JSON 对象：
{"segments":[],"grooves":[],"cross_holes":[],"axial":[],"overall":null}
segments：主视图从左到右逐段列出主轴段（不含窄退刀槽），每段为：
{"form":"cylinder、thread 或 taper","callout":"原样文本","diameter":"锥段所注端径或 null","diameter_end":"small、large 或 null"}。
- 圆柱段：form 写 "cylinder"，callout 写直径（如 Ø22、Ø16h6），diameter 和 diameter_end 写 null。
- 外螺纹段：form 写 "thread"，callout 逐字抄螺纹代号（如 M10、M12、M24-LE），diameter 和 diameter_end 写 null。
- 尖锥段（一端收尖至轴线）：form 写 "taper"，callout 写 "尖锥"，diameter 写大端直径（如 Ø22），diameter_end 写 "large"。
- 外圆锥台段（标有锥度如 1:20）：form 写 "taper"，callout 写锥度（如 1:20），diameter 写该锥段端部所注直径（如 Ø14 或 Ø20），diameter_end 写该直径在锥段小端("small")还是大端("large")。
注意：直径标注文字有时会引出到相邻轴段上方或右侧（例如窄凸缘的较大直径标在右侧细轴段旁），请务必沿尺寸界线核对每条直径实际属于哪一段实体轮廓，严格按实体轮廓从左到右的顺序填入 segments。
grooves：主视图中标注的退刀槽/环槽列表，从左到右原样抄写（如 ["2×2","2×2"]）；没有写 []。
cross_holes：横向通孔直径列表，从左到右原样抄写（如 ["Ø4"]）；没有写 []。
axial：逐个抄录图中所有水平轴向尺寸数字（包括主视图下方每一层尺寸，以及键槽局部视图上方的键槽长度和键槽距轴肩的定位尺寸；不含总长，不含退刀槽 2×2）。若相同数字在不同部位出现多次（如两处标了 4 或两处标了 16），必须按出现次数重复写入，不可去重。
overall：最下方从最左端到最右端的总长数字。
逐个看竖排和横排文字。数字读不清写 null，禁止编造。只返回 JSON。"""

DETAILS = """读这张回转轴/杆类零件图全页，只输出一个 JSON 对象：
{"slot":{"width":null,"opposite_to_floor":null},"threads":[],"notes":{"fillet":null,"chamfer":null}}
slot：若有键槽断面或局部视图，抄录槽宽（如 "5H6" 或 5）以及断面上「圆最远侧外缘到槽底」的尺寸（不是槽深）；没有键槽时两个字段都写 null。
threads：图中所有外螺纹代号，从左到右逐字照抄（如 ["M12","M24-LE"]），区分字母 L、数字 1 和字母 I；没有外螺纹写 []。
notes：技术要求中未注圆角、未注倒角的原文（如 "未注圆角R1"、"未注倒角C2"）；没有写 null。
数字读不清写 null，禁止编造。只返回 JSON。"""


def _parse_groove(raw):
    """Parse relief groove callout like '2×2', '2x2', '2*2' -> (width, radial_depth)."""
    require(isinstance(raw, str) and raw.strip(), '退刀槽标注缺失。')
    m = re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s*[×xX*]\s*(\d+(?:\.\d+)?)\s*', raw)
    require(m, f'退刀槽标注「{raw}」格式应为 宽×深（如 2×2）。')
    return float(m[1]), float(m[2])


def bind_main(observed, callouts):
    """Bind main-view transcription to observed outer silhouette: scale, axial chain, segments, grooves, cross holes."""
    overall = numeric(callouts['overall'], '总长')
    scale = observed['length_px'] / overall
    mm = lambda px: px / scale

    segs_in = callouts['segments']
    require(isinstance(segs_in, list) and len(segs_in) == len(observed['segments']),
            f'轴段标注 {len(segs_in) if isinstance(segs_in, list) else 0} 段，主视图外轮廓 {len(observed["segments"])} 段，'
            '请逐段核对圆柱、外锥与外螺纹段。')
    grooves_in = callouts['grooves']
    require(isinstance(grooves_in, list) and len(grooves_in) == len(observed['grooves']),
            f'退刀槽标注 {len(grooves_in) if isinstance(grooves_in, list) else 0} 处，主视图检测到 {len(observed["grooves"])} 处退刀槽。')
    holes_in = callouts['cross_holes']
    require(isinstance(holes_in, list) and len(holes_in) == len(observed['cross_holes']),
            f'横向孔标注 {len(holes_in) if isinstance(holes_in, list) else 0} 处，主视图检测到 {len(observed["cross_holes"])} 处横向孔。')

    # Build axial station graph: end faces + segment junctions + slot ends + cross-hole centers
    stations = [(0.0, 'end'), (observed['length_px'], 'end')]
    stations += [(u, 'step') for u in observed['stations_px'][1:-1]]
    for slot in observed['slots']:
        stations += [(slot['from_px'], 'slot'), (slot['to_px'], 'slot')]
    for hole in observed['cross_holes']:
        stations.append((hole['center_px'], 'cross_hole'))
    stations.sort()

    # Deduplicate near-coincident stations (within 1.5 px)
    dedup = [stations[0]]
    for u, kind in stations[1:]:
        if u - dedup[-1][0] > 1.5:
            dedup.append((u, kind))
    stations = dedup

    chain = [[0, len(stations) - 1, overall]]
    # Allow slightly wider matching tolerance (3.5% or 2.2 mm) because exam PDFs occasionally draw a slight visual scale drift
    used_edges = {(0, len(stations) - 1)}
    for raw in callouts['axial']:
        value = numeric(raw, '轴向尺寸')
        candidates = sorted(
            (abs(mm(b[0] - a[0]) - value), i, j)
            for i, a in enumerate(stations)
            for j, b in enumerate(stations)
            if j > i and within(mm(b[0] - a[0]), value, .035, 2.2)
        )
        # Filter out already-used edge when a duplicate number appears (e.g. two segments both length 4 mm)
        fresh = [c for c in candidates if (c[1], c[2]) not in used_edges]
        # Do not let a duplicate transcription jump onto a poorly fitting unrelated edge (e.g. 16 stealing an 18 mm span)
        if fresh and candidates and (candidates[0][1], candidates[0][2]) in used_edges:
            if candidates[0][0] <= 0.35 and fresh[0][0] > max(0.95, 3.0 * candidates[0][0]):
                fresh = []
        pick_pool = fresh if fresh else candidates
        require(pick_pool, f'轴向尺寸 {value:g} 无法对应主视图上的端面、台阶、键槽端或横向孔心。')
        if len(pick_pool) > 1 and pick_pool[1][0] - pick_pool[0][0] <= 0.35:
            # Break ties ONLY among near-equal candidates, preferring an edge that extends the component rooted at 0
            tied = [c for c in pick_pool if c[0] - pick_pool[0][0] <= 0.35]
            reached, bfs = {0}, [0]
            for cur in bfs:
                for a, b, _ in chain:
                    nxt = b if a == cur else (a if b == cur else None)
                    if nxt is not None and nxt not in reached:
                        reached.add(nxt)
                        bfs.append(nxt)
            connecting = [c for c in tied if (c[1] in reached) ^ (c[2] in reached)]
            pick = connecting[0] if connecting else tied[0]
        else:
            pick = pick_pool[0]
        if (pick[1], pick[2]) not in used_edges:
            chain.append([pick[1], pick[2], value])
            used_edges.add((pick[1], pick[2]))

    positions, queue = {0: 0.0}, [0]
    for node in queue:
        for a, b, value in chain:
            for here, there, sign in ((a, b, 1), (b, a, -1)):
                if here != node:
                    continue
                target = round(positions[node] + sign * value, 6)
                if there in positions:
                    require(abs(positions[there] - target) <= 1e-4, '轴向尺寸链闭合冲突，请核对标注。')
                else:
                    positions[there] = target
                    queue.append(there)
    missing_hints = []
    for i, (u, _) in enumerate(stations):
        if i not in positions:
            span_hint = ''
            if i > 0:
                span_hint = f'（与左邻约 {mm(u - stations[i - 1][0]):.0f} mm）'
            missing_hints.append(f'距左端约 {mm(u):.0f} mm{span_hint}')
    require(not missing_hints,
            '主视图' + '、'.join(missing_hints) + ' 处缺少轴向定位尺寸，请检查是否漏抄该处或重复出现的轴向数字。')
    for i in range(len(stations) - 1):
        if positions[i + 1] <= positions[i] + TOL:
            u0, k0 = stations[i]
            u1, k1 = stations[i + 1]
            require(
                False,
                f'轴向站位顺序冲突：距左端约 {mm(u0):.1f} mm（{k0}）与约 {mm(u1):.1f} mm（{k1}）'
                f'推得相同或倒置坐标（{positions[i]:g} mm vs {positions[i + 1]:g} mm），'
                '请检查是否漏抄了键槽/孔距相邻轴肩的小定位尺寸（如 2），或多抄了重复的轴向数字。',
            )
    for i, (u, _) in enumerate(stations):
        require(within(mm(u), positions[i], .04, 2.8),
                f'距左端约 {mm(u):.1f} mm 的轮廓位置与尺寸链推得的 {positions[i]:g} mm 不符。')

    def pos_for(u_px):
        idx = min(range(len(stations)), key=lambda i: abs(stations[i][0] - u_px))
        require(abs(stations[idx][0] - u_px) <= 2.5, f'无法为位置 {u_px:.1f} px 匹配轴向站位。')
        return positions[idx]

    rows, record = [], []
    for index, (printed, seen) in enumerate(zip(segs_in, observed['segments'], strict=True)):
        require(isinstance(printed, dict) and printed.get('form') in ('taper', 'cylinder', 'thread')
                and isinstance(printed.get('callout'), str), f'第 {index + 1} 段轴的形式或标注未读出。')
        a, b = pos_for(seen['from_px']), pos_for(seen['to_px'])
        left_mm, right_mm = 2 * mm(seen['left_px']), 2 * mm(seen['right_px'])
        where = f'距左端 {a:g}–{b:g} mm 的轴段'
        if printed['form'] == 'taper':
            require(seen['sloped'], f'{where}标注为外锥段，主视图轮廓却是圆柱。')
            if seen['pointed']:
                d = numeric(printed.get('diameter') or printed.get('callout'), '尖锥大端直径')
                big_is_right = seen['right_px'] > seen['left_px']
                drawn_big = right_mm if big_is_right else left_mm
                require(within(drawn_big, d, .1, 1.8), f'{where}尖锥大端 Ø{d:g} 与图形（约 Ø{drawn_big:.1f}）不符。')
                left_d, right_d = (0.0, d) if big_is_right else (d, 0.0)
                rows.append({'form': 'taper', 'callout': '', 'from': a, 'to': b,
                             'left_diameter': left_d, 'right_diameter': right_d,
                             'printed_diameter': d, 'printed_end': 'right' if big_is_right else 'left'})
                record.append({'printed': f'尖锥 Ø{d:g}', 'drawn_mm': [round(left_mm, 2), round(right_mm, 2)], 'from': a, 'to': b})
            else:
                ratio = taper_ratio(printed['callout'])
                d = numeric(printed.get('diameter'), '外锥端径')
                end = printed.get('diameter_end')
                small_side = 'left' if left_mm < right_mm else 'right'
                fits = [side for side, drawn in (('left', left_mm), ('right', right_mm)) if within(drawn, d, .1, 1.8)]
                require(fits, f'{where}所注 Ø{d:g} 与两端图形（约 Ø{left_mm:.1f}、Ø{right_mm:.1f}）都不符。')
                if len(fits) == 1:
                    side = fits[0]
                else:
                    require(end in ('small', 'large'), f'{where}的端径未注明属于小端还是大端。')
                    side = small_side if end == 'small' else ('right' if small_side == 'left' else 'left')
                on_left = side == 'left'
                end_kind = 'small' if side == small_side else 'large'
                other = d + (b - a) / ratio if end_kind == 'small' else d - (b - a) / ratio
                require(other > 0, f'{where}的锥度与长度推得的端径无效。')
                left_d, right_d = (d, other) if on_left else (other, d)
                rows.append({'form': 'taper', 'callout': printed['callout'].strip(), 'from': a, 'to': b,
                             'left_diameter': round(left_d, 6), 'right_diameter': round(right_d, 6),
                             'printed_diameter': d, 'printed_end': 'left' if on_left else 'right'})
                record.append({'printed': f'{printed["callout"]}，{end_kind == "small" and "小端" or "大端"} Ø{d:g}',
                               'drawn_mm': [round(left_mm, 2), round(right_mm, 2)], 'from': a, 'to': b})
        elif printed['form'] == 'cylinder':
            require(not seen['sloped'], f'{where}标注为圆柱段，主视图轮廓却是锥线。')
            d = numeric(printed.get('diameter') or printed['callout'], '轴段外径')
            require(within(left_mm, d, .08, 1.5), f'{where}所注 Ø{d:g} 与图形（约 Ø{left_mm:.1f}）不符。')
            rows.append({'form': 'cylinder', 'callout': printed['callout'].strip(), 'diameter': d, 'from': a, 'to': b})
            record.append({'printed': printed['callout'].strip(), 'drawn_mm': round(left_mm, 2), 'from': a, 'to': b})
        else:
            require(not seen['sloped'], f'{where}标注为外螺纹，主视图轮廓却是锥线。')
            thread = thread_callout(printed['callout'])
            require(within(left_mm, thread['nominal'], .08, 1.5),
                    f'{where}外螺纹 {printed["callout"]} 与图形（约 Ø{left_mm:.1f}）不符。')
            rows.append({'form': 'thread', 'callout': printed['callout'].strip(), 'from': a, 'to': b})
            record.append({'printed': printed['callout'].strip(), 'drawn_mm': round(left_mm, 2), 'from': a, 'to': b})

    # Bind relief grooves to their host segment end
    groove_rows = []
    for raw_g, seen_g in zip(grooves_in, observed['grooves'], strict=True):
        gw, gd_depth = _parse_groove(raw_g)
        require(within(mm(seen_g['width_px']), gw, .35, .8),
                f'退刀槽宽 {gw:g} mm 与图形（约 {mm(seen_g["width_px"]):.1f} mm）不符。')
        host_idx = seen_g['host_seg_index']
        host = rows[host_idx]
        host_d = host['diameter'] if host['form'] == 'cylinder' else thread_callout(host['callout'])['nominal']
        groove_d = round(host_d - 2 * gd_depth, 6)
        require(groove_d > 1.0, f'退刀槽「{raw_g}」槽底直径无效。')
        if seen_g['host_side'] == 'left':
            ga, gb = round(host['to'] - gw, 6), host['to']
        else:
            ga, gb = host['from'], round(host['from'] + gw, 6)
        groove_rows.append({'from': ga, 'to': gb, 'diameter': groove_d, 'callout': raw_g.strip()})

    # Bind transverse cross holes
    hole_rows = []
    for raw_h, seen_h in zip(holes_in, observed['cross_holes'], strict=True):
        hd = numeric(raw_h, '横向孔直径')
        require(within(mm(seen_h['diameter_px']), hd, .15, .8),
                f'横向孔 Ø{hd:g} 与图形（约 Ø{mm(seen_h["diameter_px"]):.1f}）不符。')
        hx = pos_for(seen_h['center_px'])
        hole_rows.append({'x': hx, 'diameter': hd})

    return {
        'overall': overall, 'scale': scale, 'stations': stations, 'positions': positions,
        'chain': chain, 'segments': rows, 'grooves': groove_rows, 'cross_holes': hole_rows,
        'record': record,
    }


def bind_details(observed, main, details, slot_views):
    """Bind slot section, thread confirmation and general notes; return spec and open questions."""
    mm = lambda px: px / main['scale']
    questions = []
    rows = [dict(row) for row in main['segments']]

    def pos_for(u_px):
        stations = main['stations']
        idx = min(range(len(stations)), key=lambda i: abs(stations[i][0] - u_px))
        return main['positions'][idx]

    # Cross-check threads
    thread_rows = [row for row in rows if row['form'] == 'thread']
    detail_threads = details.get('threads') if isinstance(details.get('threads'), list) else []
    for idx, row in enumerate(thread_rows):
        if idx < len(detail_threads) and isinstance(detail_threads[idx], str) and detail_threads[idx].strip():
            text = detail_threads[idx].strip()
            again, first = thread_callout(text), thread_callout(row['callout'])
            require(again['nominal'] == first['nominal'] and again['pitch'] == first['pitch'],
                    f'两次识读的外螺纹规格不一致：{row["callout"]}、{text}。')
            if again['suffix'] != first['suffix']:
                questions.append(f'外螺纹代号两次识读分别为「{row["callout"]}」和「{text}」，请核对原图后缀。')
            elif not first['suffix'] and again['suffix']:
                row['callout'] = text
        suffix = thread_callout(row['callout'])['suffix']
        if suffix not in STANDARD_SUFFIXES:
            questions.append(f'外螺纹代号「{row["callout"]}」的后缀「{suffix}」不是 GB/T 197 标准标记（左旋为 LH），'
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
    for side, info in sorted(observed['chamfers'].items()):
        label = '左' if side == 'left' else '右'
        require(chamfer is not None, f'{label}端画有倒角，但未读出倒角尺寸或未注倒角要求。')
        # Exam drawings occasionally draw a 1 mm schematic chamfer even when the note says C2; accept up to 2.2x ratio
        drawn_c = mm(info['size_px'])
        require(0.35 * chamfer[0] - 0.3 <= drawn_c <= 1.8 * chamfer[0] + 0.6,
                f'{label}端倒角图形（约 {drawn_c:.1f}）与「{chamfer[1]}」不符。')
        chamfers.append({'end': side, 'size': chamfer[0], 'source': chamfer[1]})

    fillets = []
    seen_f = set()
    for row in observed['fillets']:
        station = 0.0 if row['kind'] == 'end_left' else (main['overall'] if row['kind'] == 'end_right' else pos_for(row['station_px']))
        if round(station, 6) in seen_f:
            continue
        require(fillet is not None, f'距左端 {station:g} mm 处画有圆角，但未读出圆角要求。')
        drawn_r = mm(row['size_px'])
        require(0.3 * fillet[0] - 0.2 <= drawn_r <= 2.5 * fillet[0] + 0.6,
                f'距左端 {station:g} mm 处的圆角图形（约 R{drawn_r:.1f}）与「{fillet[1]}」不符。')
        seen_f.add(round(station, 6))
        fillets.append({'station': station, 'radius': fillet[0], 'source': fillet[1]})

    slots = []
    require(len(observed['slots']) <= 1, '当前回转轴读图只支持单个顶部键槽，多键槽请分项确认。')
    printed = details.get('slot') if isinstance(details.get('slot'), dict) else {}
    for slot, view in zip(observed['slots'], slot_views, strict=True):
        width = numeric(printed.get('width'), '键槽宽度')
        opposite = numeric(printed.get('opposite_to_floor'), '键槽对边至槽底尺寸')
        require(within(mm(view['width_px']), width, .12, .7),
                f'键槽宽 {width:g} 与局部视图（约 {mm(view["width_px"]):.1f}）不符。')
        start, end = pos_for(slot['from_px']), pos_for(slot['to_px'])
        host = next((s for s in rows if s['form'] == 'cylinder' and s['from'] - TOL <= start and end <= s['to'] + TOL), None)
        require(host is not None, f'键槽 {start:g}–{end:g} mm 未匹配到圆柱轴段。')
        floor = opposite - host['diameter'] / 2
        require(within(mm(slot['floor_px']), floor, .1, .8),
                f'对边至槽底 {opposite:g} 与主视图槽底位置不符。')
        slots.append({'section': 'A', 'x': start, 'length': round(end - start, 6),
                      'width': width, 'opposite_to_floor': opposite})

    positions = main['positions']
    spec = {
        'kind': 'turned_shaft_pdf',
        'overall_length': main['overall'],
        'segments': rows,
        'grooves': main['grooves'],
        'chamfers': chamfers,
        'fillets': fillets,
        'slots': slots,
        'cross_holes': main['cross_holes'],
        'evidence': {
            'axial_chain': [[positions[a], positions[b], value] for a, b, value in main['chain']],
            'stations_mm': [{'position': positions[i], 'kind': kind} for i, (_, kind) in enumerate(main['stations'])],
            'segment_binding': main['record'],
            'scale_px_per_mm': main['scale'],
        },
    }
    return spec, questions


def _slot_width_view(edges, frame, slot):
    """Width of a top keyway from its projected outline (two parallel strokes aligned with slot ends)."""
    axis, x0 = frame['axis_px'], frame['x_left_px']
    clearance = slot['host_radius_px'] + 6.0
    rows = [row for row in merged_rows([e for e in edges if e[4] >= frame['outline_threshold_pt']], 'h')
            if abs(row[0] - axis) > clearance]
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


def prepare(path, page, size_px):
    """Vector-only pass: no model calls. Raises when the page has no registrable solid turned shaft view."""
    from pdf_vectors import page_strokes

    edges, px_per_pt = page_strokes(path, page, size_px)
    frame = register(edges, size_px)
    observed = observe(edges, frame)
    frame['callout_box_px'] = callout_box(edges, frame, observed, px_per_pt)
    slot_views = [_slot_width_view(edges, frame, slot) for slot in observed['slots']]
    return {'frame': frame, 'observed': observed, 'slot_views': slot_views}


def read_main(prepared, jpeg, size_px, routes, cancel, attempts):
    from shaft_photo import shaft_profiles, visual_json

    reader = routes['interpret'][0]
    obs = prepared['observed']

    def check(raw):
        require(isinstance(raw, dict) and raw.keys() == {'segments', 'grooves', 'cross_holes', 'axial', 'overall'}
                and isinstance(raw['axial'], list), '模型未返回轴段、退刀槽、横向孔、轴向尺寸和总长。')
        return raw, bind_main(obs, raw)

    crop = crop_image(jpeg, prepared['frame']['callout_box_px'], size_px)
    segs = obs['segments']
    widest = max(max(s['left_px'], s['right_px']) for s in segs) or 1.0
    length = obs['length_px'] or 1.0
    labels = []
    for idx, s in enumerate(segs):
        base = '尖锥' if s['pointed'] else '外锥台' if s['sloped'] else '圆柱或外螺纹'
        rel_d = round(100 * max(s['left_px'], s['right_px']) / widest)
        rel_l = round(100 * (s['to_px'] - s['from_px']) / length)
        tag = '全轴最粗' if rel_d >= 99 else f'粗细约为最粗段的 {rel_d}%'
        labels.append(f'第{idx + 1}段[{base}，{tag}，轴向长度约占总长 {rel_l}%]')
    desc = '；'.join(labels)
    extra = []
    if obs['grooves']:
        extra.append(f'另有 {len(obs["grooves"])} 处窄退刀槽（请填入 grooves，如 ["2×2"]，不要列入 segments）')
    if obs['cross_holes']:
        extra.append(f'另有 {len(obs["cross_holes"])} 处横向通孔（请填入 cross_holes，如 ["Ø4"]）')
    if obs['slots']:
        extra.append('主视图上方有键槽长度，且键槽左端或右端距相邻轴肩的小定位尺寸（如 2、3，常标在轴段内部或箭头旁）也必须一并列入 axial')
    prompt = (CALLOUTS + f'\n主视图矢量轮廓从左到右共有 {len(segs)} 段主轴段：{desc}。'
              f'segments 必须恰好 {len(segs)} 项，每项的 form 与 callout 都不能为空；'
              '上述粗细比例仅用于帮你把每条直径标注对应到正确的轴段，数值必须原样抄自图中文字。'
              + ('；'.join(extra) + '。' if extra else ''))
    return visual_json(crop, prompt, reader, shaft_profiles(reader, routes), cancel, check,
                       attempts=attempts, purpose='主视图回转轴标注', tries=4, max_tokens=3000)


def read_details(prepared, main, jpeg, routes, cancel, data, attempts):
    from PIL import Image
    from shaft_photo import shaft_profiles, visual_json

    reader = routes['classify_views'][0]

    def check(raw):
        require(isinstance(raw, dict) and raw.keys() == {'slot', 'threads', 'notes'},
                '模型未返回键槽、外螺纹和技术要求。')
        spec, questions = bind_details(prepared['observed'], main, raw, prepared['slot_views'])
        return raw, questions, turned_shaft_part_plan(spec, data)

    page = Image.open(BytesIO(jpeg)).convert('RGB')
    return visual_json(page, DETAILS, reader, shaft_profiles(reader, routes), cancel, check,
                       attempts=attempts, purpose='断面、外螺纹与技术要求', tries=3, max_tokens=2400)
