"""GB/T 17451/17452/4458.4 automated sectioning and B-Rep feature dimensioning for hollow housings/supports."""
from __future__ import annotations

from collections import defaultdict
from math import atan2, dist, isclose, pi, tau
import re

from drawing_layout import HOLE_EPS, paper_point
from native_shaft_evidence import _read_model_cosmetic_threads
from native_sw import require

def _match_thread_label(dia_mm, model_threads):
    for thread in model_threads:
        drill = thread.get('minor_diameter_mm') or thread.get('tap_drill_diameter_mm')
        label = thread.get('callout') or thread.get('designation')
        if drill and label and isclose(drill, dia_mm, abs_tol=.02):
            return label
    return None


def detect_housing(model, limits, bores, *, front_axis: int = 2, wizard_threads=()) -> dict | None:
    """Detect a hollow housing/support with a horizontal main through-bore suitable for longitudinal full section A-A."""
    if model.invoke('GetType') != 1 or not limits or not bores:
        return None
    bodies = model.invoke('GetBodies2', 0, False) or ()
    if len(bodies) != 1:
        return None
    body = bodies[0]
    faces = body.invoke('GetFaces') or ()
    if len(faces) < 12:
        return None

    # Standard First-Angle front view looking along front_axis (usually Z=2): horizontal axis is X=0, vertical is Y=1.
    horiz_axis = 0 if front_axis != 0 else 2
    vert_axis = 1 if front_axis != 1 else 2
    span_h = limits[horiz_axis][1] - limits[horiz_axis][0]
    span_v = limits[vert_axis][1] - limits[vert_axis][0]
    span_d = limits[front_axis][1] - limits[front_axis][0]
    if span_h < 0.04 or span_v < 0.03 or span_d < 0.02:
        return None

    # Find largest horizontal through-bore along horiz_axis (e.g. Ø62 barrel bore on tailstock body).
    horiz_bores = []
    for g in bores:
        if g['axis'] != horiz_axis or not g['segments']:
            continue
        seg_lo = min(s['limits_m'][0] for s in g['segments'])
        seg_hi = max(s['limits_m'][1] for s in g['segments'])
        max_r = max(s['radius_m'] for s in g['segments'])
        if max_r >= 0.010 and (seg_hi - seg_lo) >= span_h * 0.65:
            horiz_bores.append((max_r, seg_hi - seg_lo, seg_lo, seg_hi, g))
    if not horiz_bores:
        return None
    main_r, _, main_lo, main_hi, main_group = max(horiz_bores, key=lambda item: (item[0], item[1]))
    main_center = list(main_group['center_m'])

    # Require non-trivial housing structure (multiple bores or prismatic walls/ribs — not a simple sleeve/flange).
    other_axis_bores = [g for g in bores if g['axis'] != horiz_axis]
    ext_cyls = []
    horiz_planes = []
    vert_planes = []
    for face in faces:
        surf = face.invoke('GetSurface')
        if surf.invoke('IsCylinder') and not face.invoke('FaceInSurfaceSense'):
            cx, cy, cz, dx, dy, dz, rad = surf.invoke('CylinderParams')
            box = face.invoke('GetBox')
            dvec = (dx, dy, dz)
            c_axis = next((i for i in range(3) if abs(dvec[i]) > .999999), None)
            if c_axis is not None:
                ext_cyls.append({
                    'axis': c_axis, 'center_m': [cx, cy, cz], 'radius_m': rad,
                    'limits_m': [box[c_axis], box[c_axis + 3]], 'box': box,
                })
        elif surf.invoke('IsPlane'):
            nrm = face.invoke('Normal')
            box = face.invoke('GetBox')
            area_mm2 = face.invoke('GetArea') * 1e6
            if nrm and abs(nrm[vert_axis]) > .999999:
                horiz_planes.append({
                    'level_m': box[vert_axis], 'normal': nrm[vert_axis],
                    'box': box, 'area_mm2': area_mm2,
                })
            elif nrm and abs(nrm[horiz_axis]) > .999999:
                vert_planes.append({
                    'level_m': box[horiz_axis], 'normal': nrm[horiz_axis],
                    'box': box, 'area_mm2': area_mm2,
                })

    if len(horiz_planes) < 4 and not other_axis_bores:
        return None

    # Match coaxial outer barrel cylinder.
    barrel = None
    coax_outer = [
        c for c in ext_cyls
        if c['axis'] == horiz_axis and c['radius_m'] > main_r + 0.002
        and all(isclose(c['center_m'][k], main_center[k], abs_tol=0.001) for k in range(3) if k != horiz_axis)
    ]
    if coax_outer:
        barrel = max(coax_outer, key=lambda c: c['radius_m'])

    model_threads = [*_read_model_cosmetic_threads(model), *wizard_threads]

    # Detect bolt circles around main_bore on end faces (4/6/8 evenly spaced holes along horiz_axis).
    end_bolts = None
    by_ring = defaultdict(list)
    for g in bores:
        if g['axis'] != horiz_axis or g is main_group:
            continue
        r_pcd = dist(
            (g['center_m'][vert_axis], g['center_m'][front_axis]),
            (main_center[vert_axis], main_center[front_axis]),
        )
        if r_pcd > main_r:
            seg = min(g['segments'], key=lambda s: s['radius_m'])
            by_ring[(round(r_pcd * 2000.0, 1), round(seg['radius_m'] * 2000.0, 3))].append(g)
    for (pcd_mm, hole_dia_mm), groups in sorted(by_ring.items(), key=lambda kv: -len(kv[1])):
        # Group by unique angular positions (both ends of barrel may share the same 4 angles!).
        unique_pts = []
        for g in groups:
            pt2 = (g['center_m'][vert_axis], g['center_m'][front_axis])
            if not any(dist(pt2, u) < 0.001 for u in unique_pts):
                unique_pts.append(pt2)
        if len(unique_pts) in (4, 6, 8):
            angles = sorted(atan2(p[0] - main_center[vert_axis], p[1] - main_center[front_axis]) for p in unique_pts)
            if all(isclose(b - a, tau / len(unique_pts), abs_tol=0.02)
                   for a, b in zip(angles, (*angles[1:], angles[0] + tau))):
                # Count the holes at each end from the cylinder faces. Two complete circle
                # edges are unnecessary here because broken end rims can still meet the end plane.
                stations = limits[horiz_axis]
                end_depths = [defaultdict(float), defaultdict(float)]
                for face in faces:
                    surface = face.invoke('GetSurface')
                    if not surface.invoke('IsCylinder') or not face.invoke('FaceInSurfaceSense'):
                        continue
                    params = surface.invoke('CylinderParams')
                    if abs(params[3+horiz_axis]) < .999999 or not isclose(params[-1]*2000, hole_dia_mm, abs_tol=.001):
                        continue
                    point = params[vert_axis], params[front_axis]
                    hole = next((i for i, center in enumerate(unique_pts) if dist(point, center) <= HOLE_EPS), None)
                    if hole is None:
                        continue
                    box = face.invoke('GetBox')
                    span = box[horiz_axis+3] - box[horiz_axis]
                    if not HOLE_EPS < span < span_h * .45:
                        continue
                    for i, station in enumerate(stations):
                        if isclose(box[horiz_axis+i*3], station, abs_tol=HOLE_EPS):
                            end_depths[i][hole] = max(span, end_depths[i][hole])
                complete_ends = [depths for depths in end_depths if len(depths) == len(unique_pts)]
                if not complete_ends:
                    continue
                both_ends = len(complete_ends) == 2
                thread_lbl = _match_thread_label(hole_dia_mm, model_threads)
                depths_mm = {round(depth*1000, 2) for depths in complete_ends for depth in depths.values()}
                end_bolts = {
                    'pcd_mm': pcd_mm,
                    'per_end': len(unique_pts),
                    'both_ends': both_ends,
                    'hole_dia_mm': hole_dia_mm,
                    'callout': thread_lbl or f'Ø{hole_dia_mm:g}',
                    'centers_m': [group['center_m'] for group in groups],
                    'depth_mm': next(iter(depths_mm)) if len(depths_mm) == 1 else None,
                    'depths_by_end_mm': [sorted(round(d*1000, 2) for d in end.values()) for end in end_depths],
                }
                break

    # Detect transverse vertical bores (along vert_axis, e.g. clamp bore Ø24 & top oil hole M10).
    transverse = []
    for g in other_axis_bores:
        if g['axis'] != vert_axis or not g['segments']:
            continue
        seg = max(g['segments'], key=lambda s: s['radius_m'])
        dia_mm = round(seg['radius_m'] * 2000.0, 6)
        lo_m = min(s['limits_m'][0] for s in g['segments'])
        hi_m = max(s['limits_m'][1] for s in g['segments'])
        depth_mm = round((hi_m - lo_m) * 1000.0, 1)
        t_lbl = _match_thread_label(dia_mm, model_threads)
        # Match coaxial exterior vertical boss cylinder (if any).
        boss = None
        for c in ext_cyls:
            if (c['axis'] == vert_axis and c['radius_m'] > seg['radius_m'] + 0.002
                    and isclose(c['center_m'][horiz_axis], g['center_m'][horiz_axis], abs_tol=0.001)
                    and isclose(c['center_m'][front_axis], g['center_m'][front_axis], abs_tol=0.001)):
                boss = c
                break
        transverse.append({
            'center_m': list(g['center_m']),
            'dia_mm': dia_mm,
            'callout': t_lbl or f'Ø{dia_mm:g}',
            'is_thread': bool(t_lbl),
            'limits_m': [lo_m, hi_m],
            'depth_mm': depth_mm,
            'boss': boss,
            'is_top_entry': hi_m >= main_center[vert_axis] + main_r * 0.5,
            'from_bottom_m': lo_m - limits[vert_axis][0],
        })
    # Also detect vertical internal cylindrical holes that intersect curved barrel surfaces (so they lack planar circle edges).
    for face in faces:
        surf = face.invoke('GetSurface')
        if not (surf.invoke('IsCylinder') and face.invoke('FaceInSurfaceSense')):
            continue
        cx, cy, cz, dx, dy, dz, rad = surf.invoke('CylinderParams')
        dvec = (dx, dy, dz)
        if abs(dvec[vert_axis]) <= .999999:
            continue
        box = face.invoke('GetBox')
        lo_m, hi_m = box[vert_axis], box[vert_axis + 3]
        dia_mm = round(rad * 2000.0, 6)
        if not (3.0 <= dia_mm <= 30.0) or hi_m < main_center[vert_axis] + main_r * 0.5:
            continue
        c_pt = [cx, cy, cz]
        if any(isclose(c_pt[h_ax_i], tr['center_m'][h_ax_i], abs_tol=0.002)
               and isclose(c_pt[front_axis], tr['center_m'][front_axis], abs_tol=0.002)
               for h_ax_i in (horiz_axis,) for tr in transverse):
            continue
        t_lbl = _match_thread_label(dia_mm, model_threads)
        transverse.append({
            'center_m': c_pt,
            'dia_mm': dia_mm,
            'callout': t_lbl or f'Ø{dia_mm:g}',
            'is_thread': bool(t_lbl),
            'limits_m': [lo_m, hi_m],
            'depth_mm': round((hi_m - lo_m) * 1000.0, 1),
            'boss': None,
            'is_top_entry': True,
            'from_bottom_m': lo_m - limits[vert_axis][0],
        })
    # Keep distinct vertical bores sorted largest first (clamp bore first, then top oil hole, skip tiny base holes).
    transverse.sort(key=lambda item: (-item['dia_mm'], -item['limits_m'][1]))

    # Detect base geometry: bottom footprint length, base plate thickness, and bottom guideway channels/slots.
    lo_v, hi_v = limits[vert_axis]
    lo_h, hi_h = limits[horiz_axis]
    lo_d, hi_d = limits[front_axis]
    base_len_m = None
    bottom_planes = [p for p in horiz_planes if isclose(p['level_m'], lo_v, abs_tol=0.0015) and p['area_mm2'] >= 800.0]
    if bottom_planes:
        bx0 = min(p['box'][horiz_axis] for p in bottom_planes)
        bx1 = max(p['box'][horiz_axis + 3] for p in bottom_planes)
        if 0.004 < span_h - (bx1 - bx0) < span_h * 0.5:
            base_len_m = [bx0, bx1]

    base_thick_m = None
    step_candidates = [
        p for p in horiz_planes
        if 0.008 < (p['level_m'] - lo_v) < span_v * 0.35 and p['area_mm2'] >= 2000.0 and p['normal'] > 0
    ]
    if step_candidates:
        top_base = max(step_candidates, key=lambda p: p['area_mm2'])
        base_thick_m = top_base['level_m']

    # Bottom recessed guideway channels/slots: merge split coplanar faces at the same depth into full width!
    gw_by_depth = defaultdict(list)
    for p in horiz_planes:
        depth = p['level_m'] - lo_v
        if 0.002 <= depth <= 0.016 and p['normal'] < 0:
            len_p = p['box'][horiz_axis + 3] - p['box'][horiz_axis]
            wid_p = p['box'][front_axis + 3] - p['box'][front_axis]
            if len_p >= span_h * 0.35 and 0.006 <= wid_p <= span_d * 0.85:
                key = round(depth * 1000.0, 1)
                gw_by_depth[key].append((depth, p['level_m'], p['box'][front_axis], p['box'][front_axis + 3]))
    unique_gw = []
    for key in sorted(gw_by_depth):
        items = gw_by_depth[key]
        d_lo = min(it[2] for it in items)
        d_hi = max(it[3] for it in items)
        wid_mm = round((d_hi - d_lo) * 1000.0, 2)
        if 8.0 <= wid_mm <= span_d * 1000.0 * 0.85:
            unique_gw.append({
                'depth_m': items[0][0], 'level_m': items[0][1],
                'd_lo': d_lo, 'd_hi': d_hi,
                'width_mm': wid_mm, 'depth_mm': round(items[0][0] * 1000.0, 2),
            })

    # Detect central column cavity width along horiz_axis (large opposing internal vertical walls).
    cavity_span_m = None
    inner_walls = [
        p for p in vert_planes
        if lo_h + 0.012 < p['level_m'] < hi_h - 0.012 and p['area_mm2'] >= 1500.0
    ]
    pos_walls = [p for p in inner_walls if p['normal'] > 0]
    neg_walls = [p for p in inner_walls if p['normal'] < 0]
    best_pair = None
    for pw in pos_walls:
        for nw in neg_walls:
            span = nw['level_m'] - pw['level_m']
            if span_h * 0.35 <= span <= span_h * 0.85:
                score = min(pw['area_mm2'], nw['area_mm2'])
                if best_pair is None or score > best_pair[0]:
                    best_pair = (score, pw['level_m'], nw['level_m'])
    if best_pair is not None:
        cavity_span_m = [best_pair[1], best_pair[2]]

    base_holes = []
    for face in faces:
        surf = face.invoke('GetSurface')
        if not surf.invoke('IsCylinder') or not face.invoke('FaceInSurfaceSense'):
            continue
        params = surf.invoke('CylinderParams')
        box = face.invoke('GetBox')
        if (abs(params[3+vert_axis]) < .999999 or
                not isclose(params[front_axis], main_center[front_axis], abs_tol=HOLE_EPS) or
                box[vert_axis] > lo_v+.011 or box[vert_axis+3] > lo_v+span_v*.2):
            continue
        openings = set()
        for edge in face.invoke('GetEdges') or ():
            curve = edge.invoke('GetCurve')
            if curve.invoke('IsCircle'):
                circle = curve.invoke('CircleParams')
                if abs(circle[3+vert_axis]) > .999999 and isclose(circle[-1],params[-1],abs_tol=HOLE_EPS):
                    openings.add(round(circle[vert_axis],7))
        bounds = [box[vert_axis],box[vert_axis+3]]
        through = len(openings) >= 2 and any(
            isclose(min(openings),bounds[0],abs_tol=HOLE_EPS) and isclose(max(openings),plane['level_m'],abs_tol=HOLE_EPS)
            and isclose(bounds[1],plane['level_m'],abs_tol=HOLE_EPS) for plane in horiz_planes if plane['normal'] > 0)
        base_holes.append({'axis_position_m':params[horiz_axis], 'radius_m':params[-1], 'levels_m':bounds,
                           'through':through, 'has_two_end_edges':len(openings) >= 2})
    return {
        'kind': 'hollow_housing',
        'front_axis': front_axis,
        'horiz_axis': horiz_axis,
        'vert_axis': vert_axis,
        'limits_m': limits,
        'main_bore': {
            'center_m': main_center,
            'radius_m': main_r,
            'dia_mm': round(main_r * 2000.0, 2),
            'limits_m': [main_lo, main_hi],
            'center_height_mm': round((main_center[vert_axis] - lo_v) * 1000.0, 2),
        },
        'barrel': barrel,
        'end_bolts': end_bolts,
        'base_holes': sorted(base_holes, key=lambda row: row['axis_position_m']),
        'transverse': transverse,
        'base_len_m': base_len_m,
        'base_thick_m': base_thick_m,
        'guideways': unique_gw[:2],
        'cavity_span_m': cavity_span_m,
    }


def _section_base_hole_groups(holes):
    groups = defaultdict(list)
    for hole in holes:
        lo, hi = hole['levels_m']
        depth = round((hi-lo)*1000,3) if hole['has_two_end_edges'] and not hole['through'] else None
        groups[(round(hole['radius_m'],8),depth,hole['through'])].append(hole)
    return tuple(sorted(groups.items(), key=lambda pair:pair[1][-1]['axis_position_m'], reverse=True))


def housing_dimensions(housing: dict, objects, views, outline_bounds_mm, sw_dimensions) -> dict:
    """Build complete, non-overlapping GB/T dimensions, centerlines, and callouts for a hollow housing."""
    if not housing or len(objects) < 3 or len(outline_bounds_mm) < 3:
        return {'dimensions': (), 'centerlines': (), 'pitch_circles': (), 'callouts': (), 'tech_notes': ()}

    f_obj, t_obj, l_obj = objects[0], objects[1], objects[2]
    f_tf = f_obj.invoke('ModelToViewTransform').invoke('ArrayData')
    t_tf = t_obj.invoke('ModelToViewTransform').invoke('ArrayData')
    l_tf = l_obj.invoke('ModelToViewTransform').invoke('ArrayData')
    f_scale, t_scale, l_scale = f_tf[12], t_tf[12], l_tf[12]

    fx0, fy0, fx1, fy1 = outline_bounds_mm[0]
    tx0, ty0, tx1, _ = outline_bounds_mm[1]
    lx0, ly0, lx1, ly1 = outline_bounds_mm[2]

    h_ax, v_ax, d_ax = housing['horiz_axis'], housing['vert_axis'], housing['front_axis']
    limits = housing['limits_m']
    lo_h, hi_h = limits[h_ax]
    lo_v, hi_v = limits[v_ax]
    lo_d, hi_d = limits[d_ax]

    def _pt(tf, coords):
        p = paper_point(tf, coords)
        return [p[0] * 1000.0, p[1] * 1000.0]

    def _has_sw_linear(view_name, mm_val):
        return any(v == view_name and kind == 'linear' and isclose(val, mm_val, abs_tol=0.2)
                   for v, kind, val, _ in sw_dimensions)

    def _has_sw_dia(view_name, mm_val):
        return any(v == view_name and kind == 'diameter' and isclose(val, mm_val, abs_tol=0.2)
                   for v, kind, val, _ in sw_dimensions)

    dims = []
    centerlines = []
    pitch_circles = []
    callouts = []

    len_mm = round((fx1 - fx0) / f_scale, 4)
    hgt_mm = round((fy1 - fy0) / f_scale, 4)
    wid_mm = round((lx1 - lx0) / l_scale, 4)

    # ── 1. FRONT VIEW (Full Section A-A) ─────────────────────────────────────
    if housing.get('cavity_span_m') and housing.get('base_thick_m') is not None:
        cx0, cx1 = housing['cavity_span_m']
        cav_mm = round((cx1 - cx0) * 1000.0, 4)
        p0_m = [0.0, 0.0, 0.0]
        p1_m = [0.0, 0.0, 0.0]
        level = housing['base_thick_m']
        p0_m[h_ax], p0_m[v_ax], p0_m[d_ax] = cx0, level, (lo_d + hi_d) / 2
        p1_m[h_ax], p1_m[v_ax], p1_m[d_ax] = cx1, level, (lo_d + hi_d) / 2
        pa, pb = _pt(f_tf, p0_m), _pt(f_tf, p1_m)
        dims.append({
            'role': 'housing_cavity_length', 'kind': 'linear', 'scale': f_scale, 'mm': cav_mm, 'nominal': True,
            'a': pa, 'b': pb, 'at': [(pa[0] + pb[0]) / 2.0, pa[1] + 10.0],
        })
    if housing.get('base_len_m'):
        bx0, bx1 = housing['base_len_m']
        base_len_mm = round((bx1 - bx0) * 1000.0, 4)
        p0_m = [0.0, 0.0, 0.0]
        p1_m = [0.0, 0.0, 0.0]
        p0_m[h_ax], p0_m[v_ax], p0_m[d_ax] = bx0, lo_v, (lo_d + hi_d) / 2
        p1_m[h_ax], p1_m[v_ax], p1_m[d_ax] = bx1, lo_v, (lo_d + hi_d) / 2
        pa, pb = _pt(f_tf, p0_m), _pt(f_tf, p1_m)
        dims.append({
            'role': 'housing_base_length', 'kind': 'linear', 'scale': f_scale, 'mm': base_len_mm, 'nominal': True,
            'a': [pa[0], fy0], 'b': [pb[0], fy0], 'at': [(pa[0] + pb[0]) / 2.0, fy0 - 8.0],
        })

    if len_mm > 1.0 and not _has_sw_linear(views[0]['name'], len_mm):
        dims.append({
            'role': 'overall_length', 'kind': 'linear', 'scale': f_scale, 'mm': len_mm, 'nominal': True,
            'a': [fx0, fy1], 'b': [fx1, fy1], 'at': [(fx0 + fx1) / 2.0, fy1 + 7.5],
        })

    # Left of Front View: clamp boss height (tier 1) + overall height (tier 2).
    f_left_tier = 0
    clamp_bore = next((tr for tr in housing['transverse'] if tr.get('boss') is not None), None)
    if clamp_bore and clamp_bore['boss']:
        boss = clamp_bore['boss']
        boss_h_mm = round((boss['limits_m'][1] - lo_v) * 1000.0, 4)
        if 12.0 < boss_h_mm < hgt_mm - 12.0:
            pb_top = [0.0, 0.0, 0.0]
            pb_top[h_ax], pb_top[v_ax], pb_top[d_ax] = boss['center_m'][h_ax], boss['limits_m'][1], boss['center_m'][d_ax]
            py_top = _pt(f_tf, pb_top)[1]
            dims.append({
                'role': 'housing_boss_height', 'kind': 'vertical', 'scale': f_scale, 'mm': boss_h_mm, 'nominal': True,
                'a': [fx0, fy0], 'b': [fx0, py_top], 'at': [fx0 - 8.5, (fy0 + py_top) / 2.0],
            })
            f_left_tier += 1

    if hgt_mm > 1.0 and not _has_sw_linear(views[0]['name'], hgt_mm):
        dims.append({
            'role': 'overall_height', 'kind': 'vertical', 'scale': f_scale, 'mm': hgt_mm, 'nominal': True,
            'a': [fx0, fy0], 'b': [fx0, fy1], 'at': [fx0 - 9.0 - 9.0 * f_left_tier, (fy0 + fy1) / 2.0],
        })

    # Right of Front View: base thickness (tier 1) + main bore diameter Ø62 (if sectioned & not on Left).
    if housing.get('base_thick_m') is not None:
        thick_mm = round((housing['base_thick_m'] - lo_v) * 1000.0, 4)
        pt_top = [0.0, 0.0, 0.0]
        pt_top[h_ax], pt_top[v_ax], pt_top[d_ax] = hi_h, housing['base_thick_m'], (lo_d + hi_d) / 2
        py_thk = _pt(f_tf, pt_top)[1]
        if py_thk > fy0 + 2.0:
            dims.append({
                'role': 'housing_base_thickness', 'kind': 'vertical', 'scale': f_scale, 'mm': thick_mm, 'nominal': True,
                'a': [fx1, fy0], 'b': [fx1, py_thk], 'at': [fx1 + 8.5, (fy0 + py_thk) / 2.0],
            })

    # Horizontal barrel centerline on the section and cutting view.
    mb_f = _pt(f_tf, housing['main_bore']['center_m'])
    centerlines.append(([fx0 - 4.0, mb_f[1]], [fx1 + 4.0, mb_f[1]]))

    for index, (key, holes) in enumerate(_section_base_hole_groups(housing.get('base_holes', ()))):
        radius, depth, through = key
        # The common axis lies in A-A. Place one specification on sectioned walls of each hole group.
        hole = max(holes, key=lambda row: row['axis_position_m'])
        level = hole['levels_m'][0]
        ends = []
        for station in (hole['axis_position_m']-radius,hole['axis_position_m']+radius):
            p = list(housing['main_bore']['center_m'])
            p[h_ax], p[v_ax] = station, level
            ends.append(_pt(f_tf,p))
        suffix = ' 通' if through else f' 深 {depth:g}' if depth else ''
        qty = f'{len(holes)}×' if len(holes) > 1 else ''
        a,b = ends
        dims.append({'role':'housing_base_holes', 'kind':'horizontal','scale':f_scale, 'mm':radius*2000,
                     'nominal':True,'a':a,'b':b,'at':[(a[0]+b[0])/2,fy0-16-7*index],
                     'override':f'{qty}%%c<>{suffix}'})

    # ── 2. LEFT VIEW ─────────────────────────────────────────────────────────
    if wid_mm > 1.0 and not _has_sw_linear(views[2]['name'], wid_mm):
        dims.append({
            'role': 'overall_width', 'kind': 'linear', 'scale': l_scale, 'mm': wid_mm, 'nominal': True,
            'a': [lx0, ly0], 'b': [lx1, ly0], 'at': [(lx0 + lx1) / 2.0, ly0 - 26.0],
        })

    # Left of Left View: main bore center height (150 mm).
    mb_l = _pt(l_tf, housing['main_bore']['center_m'])
    ctr_h_mm = housing['main_bore']['center_height_mm']
    if 10.0 < ctr_h_mm < hgt_mm - 5.0:
        dims.append({
            'role': 'housing_center_height', 'kind': 'vertical', 'scale': l_scale, 'mm': ctr_h_mm, 'nominal': True,
            'a': [lx0, ly0], 'b': [lx0, mb_l[1]], 'at': [lx0 - 9.0, (ly0 + mb_l[1]) / 2.0],
        })

    # Reserve the lower lanes for guideways. Keep barrel diameter on the end-view rim.
    for idx, gw in enumerate(housing.get('guideways') or ()):
        p_a = [0.0, 0.0, 0.0]
        p_b = [0.0, 0.0, 0.0]
        p_a[h_ax], p_a[v_ax], p_a[d_ax] = lo_h, gw['level_m'], gw['d_lo']
        p_b[h_ax], p_b[v_ax], p_b[d_ax] = lo_h, gw['level_m'], gw['d_hi']
        pa, pb = _pt(l_tf, p_a), _pt(l_tf, p_b)
        if abs(pb[0] - pa[0]) > 2.5:
            dims.append({
                'role': f'housing_guideway_w_{idx}', 'kind': 'linear', 'scale': l_scale, 'mm': gw['width_mm'],
                'nominal': True, 'a': [pa[0], ly0], 'b': [pb[0], ly0],
                'at': [(pa[0] + pb[0]) / 2.0, ly0 - 8.5 - 8.5 * idx],
            })
        # Guideway depth on Right side of Left View (staggered cleanly outside right edge).
        dims.append({
            'role': f'housing_guideway_d_{idx}', 'kind': 'vertical', 'scale': l_scale, 'mm': gw['depth_mm'],
            'nominal': True, 'a': [lx1, ly0], 'b': [lx1, pa[1]],
            'at': [lx1 + 8.5 + 8.5 * idx, (ly0 + pa[1]) / 2.0],
        })

    if housing.get('barrel'):
        od_mm = round(housing['barrel']['radius_m'] * 2000.0, 4)
        if not _has_sw_dia(views[2]['name'], od_mm):
            radius = housing['barrel']['radius_m'] * l_scale * 1000.0
            x,y = mb_l
            dims.append({
                'role': 'housing_barrel_od', 'kind': 'horizontal', 'scale': l_scale, 'mm': od_mm, 'nominal': True,
                'a': [x-radius,y], 'b': [x+radius,y], 'at': [x,ly0-17], 'override': '%%c<>',
            })

    # Main bore Ø62 on Left View (if SolidWorks didn't already annotate it).
    mb_dia_mm = housing['main_bore']['dia_mm']
    if not _has_sw_dia(views[2]['name'], mb_dia_mm):
        r_mb = housing['main_bore']['radius_m'] * l_scale * 1000.0
        dims.append({
            'role': 'housing_main_bore', 'kind': 'diameter', 'scale': l_scale, 'mm': mb_dia_mm, 'nominal': True,
            'center': mb_l, 'a': [mb_l[0] - r_mb * 0.7071, mb_l[1] - r_mb * 0.7071],
            'b': [mb_l[0] + r_mb * 0.7071, mb_l[1] + r_mb * 0.7071],
            'at': [lx1 + 14.0, ly1 + 6.0],
        })

    # End-face bolt circle PCD Ø78 + threaded bolt callout on Left View!
    if eb := housing.get('end_bolts'):
        r_pcd_paper = (eb['pcd_mm'] / 2.0) * l_scale
        pitch_circles.append({'center': mb_l, 'radius': r_pcd_paper})
        # Diametric dimension for PCD Ø78 placed cleanly outside the slanted rib on the right!
        from math import cos, sin
        ang = -pi / 6.0
        dims.append({
            'role': 'housing_bolt_pcd', 'kind': 'diameter', 'scale': l_scale, 'mm': eb['pcd_mm'], 'nominal': True,
            'center': mb_l, 'leader_len': 20.0,
            'a': [mb_l[0] + r_pcd_paper * cos(ang), mb_l[1] + r_pcd_paper * sin(ang)],
            'b': [mb_l[0] - r_pcd_paper * cos(ang), mb_l[1] - r_pcd_paper * sin(ang)],
            'at': [lx1 + 18.0, mb_l[1] - 15.0],
        })
        # Bolt callout cleanly right of Left View (clear of Ø62 leader above and Ø78 below).
        depth_txt = f" 深 {eb['depth_mm']:g}" if eb.get('depth_mm') else ''
        # Read the hole diameter from its center, with a leader independent of the pitch diameter.
        sector = max((view_hole for view_hole in eb['centers_m']), key=lambda p: _pt(l_tf,p)[0])
        hx,hy = _pt(l_tf,sector)
        radius = eb['hole_dia_mm']*l_scale/2
        identity = eb['callout'] if not eb['callout'].startswith('Ø') else '<>'
        prefix = '两端各 ' if eb['both_ends'] else ''
        dims.append({'role':'housing_bolt_holes','kind':'diameter','scale':l_scale,'mm':eb['hole_dia_mm'],
                     'nominal':True,'center':[hx,hy],'a':[hx+radius,hy],'b':[hx-radius,hy],
                     'at':[lx1+10,hy], 'horizontal_text':True,
                     'override':f"{prefix}{eb['per_end']}×{identity}{depth_txt} 均布"})
        if eb['both_ends'] and not depth_txt:
            for side, depths in enumerate(eb['depths_by_end_mm']):
                if len(set(depths)) == 1:
                    probe = list(housing['main_bore']['center_m'])
                    probe[h_ax] = limits[h_ax][side]
                    end = '左端' if _pt(f_tf,probe)[0] < (fx0+fx1)/2 else '右端'
                    callouts.append({'text':f"{end}深 {depths[0]:g}", 'at':[lx1+8.,mb_l[1]-6.], 'height':3.2})

    # Extend the axis below the end view's center mark.
    centerlines.append(([mb_l[0], ly0 + 6.0], [mb_l[0], mb_l[1]]))

    # ── 3. TOP VIEW ──────────────────────────────────────────────────────────
    mb_t = _pt(t_tf, housing['main_bore']['center_m'])
    centerlines.append(([tx0 - 4.0, mb_t[1]], [tx1 + 4.0, mb_t[1]]))

    # Locating dimensions for clamp bore & top oil hole on Top View!
    top_x_items = []
    for tr in housing['transverse']:
        if tr['dia_mm'] < 6.0:
            continue
        # Only locate major top/clamp features (boss bore or top-entry threaded hole).
        if not (tr.get('boss') or tr.get('is_top_entry')):
            continue
        p_tr = _pt(t_tf, tr['center_m'])
        dx_mm = round(abs(p_tr[0] - tx0) / t_scale, 4)
        if dx_mm > 3.0 and not any(isclose(dx_mm, prev[0], abs_tol=0.5) for prev in top_x_items):
            top_x_items.append((dx_mm, p_tr, tr))
    top_x_items.sort(key=lambda item: item[0])
    for idx, (dx_mm, p_tr, tr) in enumerate(top_x_items[:3]):
        dims.append({
            'role': f'housing_hole_x_{idx}', 'kind': 'horizontal', 'scale': t_scale, 'mm': dx_mm, 'nominal': True,
            'a': [tx0, ty0], 'b': p_tr,
            'at': [(tx0 + p_tr[0]) / 2.0, ty0 - 8.5 - 8.5 * idx],
        })

    if clamp_bore:
        p_cb = _pt(t_tf, clamp_bore['center_m'])
        dz_mm = round(abs(p_cb[1] - mb_t[1]) / t_scale, 4)
        if dz_mm > 3.0:
            dims.append({
                'role': 'housing_clamp_z_offset', 'kind': 'vertical', 'scale': t_scale, 'mm': dz_mm, 'nominal': True,
                'a': [tx1, mb_t[1]], 'b': p_cb,
                    'at': [tx1 + 28.0, (mb_t[1] + p_cb[1]) / 2.0],
            })
        if boss := clamp_bore.get('boss'):
            radius = boss['radius_m']
            offset = radius*t_scale*1000/2**.5
            x,y = p_cb
            # Point into the exposed arc, opposite the clamp diameter leader.
            dims.append({'role':'housing_clamp_radius', 'kind':'radius', 'scale':t_scale, 'mm':radius*1000,
                         'nominal':True, 'a':p_cb, 'b':[x-offset,y+offset], 'at':[x-offset-9,y+offset+9]})

    top_oil = next((tr for tr in housing['transverse'] if tr.get('is_top_entry') and tr is not clamp_bore), None)
    if top_oil:
        x,y = _pt(t_tf, top_oil['center_m'])
        offset = top_oil['dia_mm']*t_scale/(2*2**.5)
        dims.append({'role':'housing_oil_hole', 'kind':'diameter','scale':t_scale,'mm':top_oil['dia_mm'],
                     'nominal':True,'center':[x,y],'a':[x+offset,y-offset],'b':[x-offset,y+offset],
                     'at':[x+offset+14,y-offset-14],
                     **({'override':top_oil['callout']} if top_oil['is_thread'] else {})})

    return {
        'dimensions': tuple(dims),
        'centerlines': tuple(centerlines),
        'pitch_circles': tuple(pitch_circles),
        'callouts': tuple(callouts),
        'tech_notes': (),
    }


def apply_housing_section(drawing, objects, records, source, config, housing):
    """Replace temporary Front view (slot 0) with a native SolidWorks full longitudinal section A-A cut from Top view."""
    import pythoncom
    from win32com.client import VARIANT
    from drawing_layout import selected_view, view_record

    front_obj, top_obj, left_obj = objects[0], objects[1], objects[2]
    front_rec, top_rec = records[0], records[1]
    tf = top_obj.invoke('ModelToViewTransform').invoke('ArrayData')
    scale = tf[12]
    _, cy = paper_point(tf, housing['main_bore']['center_m'])
    x0, y0, x1, y1 = top_rec['bounds_m']
    require(y0 < cy < y1, '箱体纵向剖切线未穿过主孔轴线。')
    start, end = (x0 - .004, cy), (x1 + .004, cy)
    sx, sy = top_rec['position_m'][:2]
    to_view = lambda px, py: ((px - sx) / scale, (py - sy) / scale, 0.)

    select = selected_view(drawing, top_obj)
    cut = drawing.invoke('SketchManager').invoke('CreateLine', *to_view(*start), *to_view(*end))
    require(cut is not None, '无法在俯视图中绘制箱体剖切线。')
    drawing.invoke('ClearSelection2', True, returns=False)
    require(cut.invoke('Select4', False, select.dispatch), '无法选中箱体剖切线。')

    fx, fy = front_rec['position_m'][:2]
    # Options=9 (swCreateSectionView_NotAligned | swCreateSectionView_AutoHatch)
    sec = drawing.invoke('CreateSectionViewAt5', fx, fy, 0., 'A', 9, VARIANT(pythoncom.VT_EMPTY, None), 0.)
    require(sec is not None and sec.invoke('Type') == 2, 'SolidWorks 未生成箱体纵向全剖视图。')

    # Ensure upright orientation (vertical model axis points +Y on screen, matching Left view!).
    sec_tf = sec.invoke('ModelToViewTransform').invoke('ArrayData')
    v_ax = housing['vert_axis']
    if sec_tf[v_ax * 3 + 1] < 0:
        sec_obj = sec.invoke('GetSection')
        if sec_obj is not None:
            sec_obj.invoke('SetReversedCutDirection', True)
            require(drawing.invoke('ForceRebuild3', False), '箱体剖视图方向翻转重建失败。')
    sec.put('Position', VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, (fx, fy)))

    # Remove the temporary unsectioned Front view (Top and Left are independent views so they remain intact).
    drawing.invoke('ClearSelection2', True, returns=False)
    require(drawing.invoke('Extension').invoke('SelectByID2', front_obj.invoke('GetName2'), 'DRAWINGVIEW',
            0., 0., 0., False, 0, VARIANT(pythoncom.VT_DISPATCH, None), 0), '无法选中临时主视图。')
    require(drawing.invoke('Extension').invoke('DeleteSelection2', 0), '无法删除临时主视图。')
    require(drawing.invoke('ForceRebuild3', False), '箱体全剖视图重建失败。')

    # Re-align Section A-A EXACTLY to Top view's model X and Left view's model Y via main_bore center!
    # SolidWorks offsets CreateSectionViewAt5 relative to Position; matching projected model points is exact to <0.001 mm.
    mb_pt = housing['main_bore']['center_m']
    sec_pos = list(sec.invoke('Position'))
    sec_tf2 = sec.invoke('ModelToViewTransform').invoke('ArrayData')
    top_tf2 = top_obj.invoke('ModelToViewTransform').invoke('ArrayData')
    left_tf2 = left_obj.invoke('ModelToViewTransform').invoke('ArrayData')
    dx = paper_point(top_tf2, mb_pt)[0] - paper_point(sec_tf2, mb_pt)[0]
    dy = paper_point(left_tf2, mb_pt)[1] - paper_point(sec_tf2, mb_pt)[1]
    if abs(dx) > 1e-6 or abs(dy) > 1e-6:
        sec.put('Position', VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, (sec_pos[0] + dx, sec_pos[1] + dy)))
        require(drawing.invoke('ForceRebuild3', False), '箱体全剖视图对齐重建失败。')

    sec_rec = view_record(sec, source, config)
    hatches = sec.invoke('GetFaceHatchCount')
    require(hatches > 0, '箱体纵向全剖未生成实体剖面线。')
    new_objects = (sec, top_obj, left_obj)
    new_records = [sec_rec, view_record(top_obj, source, config), view_record(left_obj, source, config)]
    return new_objects, new_records, {'name': sec_rec['name'], 'parent': top_rec['name'], 'hatches': hatches}
