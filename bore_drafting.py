"""SolidWorks cylindrical-face evidence, native section, and sheet-space dimension intent."""
from collections import defaultdict
from math import atan2, degrees, dist, hypot, isclose, pi, tau

from drawing_layout import HOLE_EPS, paper_point
from native_sw import require
from sheet_planning import SheetDoesNotFit


def bore_evidence(body, *, max_faces=None):
    groups = defaultdict(list)
    faces = body.invoke('GetFaces') or ()
    if max_faces is not None and len(faces) > max_faces:
        return []
    for index, face in enumerate(faces, 1):
        surface = face.invoke('GetSurface')
        if not surface.invoke('IsCylinder') or not face.invoke('FaceInSurfaceSense'):
            continue
        *center, dx, dy, dz, radius = surface.invoke('CylinderParams')
        direction = (dx, dy, dz)
        axis = max(range(3), key=lambda i: abs(direction[i]))
        if abs(direction[axis]) < .999999:
            continue
        centers = []
        for edge in face.invoke('GetEdges') or ():
            curve = edge.invoke('GetCurve')
            if not curve.invoke('IsCircle'):
                continue
            *point, ex, ey, ez, r = curve.invoke('CircleParams')
            if (abs((ex, ey, ez)[axis]) > .999999 and abs(r-radius) < HOLE_EPS
                and all(abs(point[i]-center[i]) < HOLE_EPS for i in range(3) if i != axis)
                and edge.invoke('GetStartVertex') is None):
                centers.append(round(point[axis], 8))
        if len(set(centers)) != 2:
            continue
        lo, hi = sorted(set(centers))
        center[axis] = 0.
        key = (axis, *(round(value, 8) for value in center))
        groups[key].append({'face': index, 'radius_m': radius, 'limits_m': [lo, hi]})
    return [{'axis': axis, 'center_m': list(center), 'segments': sorted(segments, key=lambda s: s['limits_m'])}
            for (axis, *center), segments in groups.items()]


def measured_pitch_patterns(bores, cylinders):
    """Verify equally spaced bores about their measured center, then compare the outer axis."""
    groups = defaultdict(list)
    for bore in bores:
        signature = tuple((round(seg['radius_m'], 7), *seg['limits_m']) for seg in bore['segments'])
        groups[bore['axis'], signature].append(bore)

    result = []
    for (axis, _), group in groups.items():
        if len(group) < 3:
            continue
        in_plane = [i for i in range(3) if i != axis]
        points = [tuple(bore['center_m'][i]*1000 for i in in_plane) for bore in group]
        center = tuple(sum(p[i] for p in points)/len(points) for i in range(2))
        radius = dist(points[0], center)
        if radius < .002 or any(abs(dist(p, center)-radius) > .002 for p in points):
            continue
        angles = sorted(atan2(y-center[1], x-center[0]) for x,y in points)
        if any(abs(b-a-tau/len(points))*radius > .002 for a,b in zip(angles, (*angles[1:], angles[0]+tau))):
            continue

        exterior = [row for row in cylinders if not row['interior'] and abs(row['direction'][axis]) > .999999]
        largest = max((row['diameter_mm'] for row in exterior), default=0.)
        origins = {tuple(row['axis_origin_mm'][i] for i in in_plane)
                   for row in exterior if abs(row['diameter_mm']-largest) < .002}
        offset = None
        if len(origins) == 1:
            outer, = origins
            offset = [round(a-b, 4) for a,b in zip(center, outer)]
        result.append({'axis': axis, 'in_plane_model_axes': in_plane, 'quantity': len(group),
                       'hole_faces': [[seg['face'] for seg in bore['segments']] for bore in group],
                       'pitch_mm': round(2*radius, 4), 'center_mm': [round(v, 4) for v in center],
                       'outer_axis_offset_mm': offset,
                       'offset_from_outer_axis': offset is not None and dist(offset, (0., 0.)) > .002})
    return result


def section_cut_options(group, bore_groups):
    """List straight axial planes through the target, with the actual parallel bores they cut."""
    axis = group['axis']
    options = []
    for normal in range(3):
        if normal == axis:
            continue
        offset = group['center_m'][normal]
        intersected = [bore for bore in bore_groups if bore['axis'] == axis
                       and isclose(bore['center_m'][normal], offset, abs_tol=HOLE_EPS)]
        profiles = {tuple((round(seg['radius_m'], 7), *seg['limits_m']) for seg in bore['segments'])
                    for bore in intersected}
        options.append({'normal_model_axis': normal, 'offset_mm': round(offset*1000, 6),
                        'distinct_bore_profiles': len(profiles),
                        'bore_faces': [[seg['face'] for seg in bore['segments']] for bore in intersected]})
    return sorted(options, key=lambda row: -row['distinct_bore_profiles'])


def choose_section(bore_groups):
    candidates = []
    for group in bore_groups:
        segments = group['segments']
        if len(segments) != 2:
            continue
        a, b = segments
        gap = b['limits_m'][0] - a['limits_m'][1]
        step = abs(a['radius_m'] - b['radius_m'])
        if (not isclose(a['radius_m'], b['radius_m'], abs_tol=HOLE_EPS)
                and -HOLE_EPS <= gap <= max(.005, step + 1e-4)):
            candidates.append(group)
    return max(candidates, key=lambda group: (
        section_cut_options(group, bore_groups)[0]['distinct_bore_profiles'],
        max(seg['radius_m'] for seg in group['segments'])), default=None)


def sleeve_slot(body, limits, target, signals):
    # A coaxial shell with a single round-ended slot needs the slot projection,
    # the cutting-plane end view, and the longitudinal cut.
    axis = target['axis']
    x, y = [i for i in range(3) if i != axis]
    length = limits[axis][1]-limits[axis][0]
    radial = [limits[i][1]-limits[i][0] for i in (x, y)]
    if not isclose(*radial, abs_tol=HOLE_EPS) or length < max(radial)*1.5:
        return None
    cylinders = signals.get('cylinders', ())
    outer = [c for c in cylinders if not c['interior']]
    if len(outer) != 1 or not (isclose(outer[0]['diameter_mm'], radial[0]*1000, abs_tol=.003)
            and abs(outer[0]['direction'][axis]) > .999999
            and all(isclose(outer[0]['axis_origin_mm'][i], target['center_m'][i]*1000, abs_tol=.003) for i in (x,y))):
        return None
    caps = [c for c in cylinders if c['interior'] and abs(c['direction'][axis]) < .000001]
    if len(caps) != 2:
        return None
    a, b = sorted(caps, key=lambda c: c['axis_origin_mm'][axis])
    slot_axis = next((i for i in (x,y) if abs(a['direction'][i]) > .999999), None)
    if slot_axis is None or a['direction'] != b['direction'] or a['diameter_mm'] != b['diameter_mm']:
        return None
    cross = next(i for i in (x,y) if i != slot_axis)
    if not all(isclose(c['axis_origin_mm'][cross], target['center_m'][cross]*1000, abs_tol=.003) for c in caps):
        return None
    r = a['diameter_mm']/2000
    c0, c1 = (c['axis_origin_mm'][axis]/1000 for c in (a,b))
    for face in body.invoke('GetFaces') or ():
        normal = face.invoke('Normal')
        if not normal or abs(normal[slot_axis]) < .999999:
            continue
        box = face.invoke('GetBox')
        floor = box[slot_axis]
        if (abs(floor - target['center_m'][slot_axis]) < radial[0]/2 - HOLE_EPS
                and isclose(box[slot_axis+3], floor, abs_tol=HOLE_EPS)
                and isclose(box[axis], c0-r, abs_tol=HOLE_EPS)
                and isclose(box[axis+3], c1+r, abs_tol=HOLE_EPS)
                and isclose(face.invoke('GetArea'), 2*r*(c1-c0)+pi*r*r, abs_tol=1e-9)):
            if floor > target['center_m'][slot_axis]:
                cross_center = target['center_m'][cross]
                left = list(target['center_m'])
                right = list(left)
                first = list(left)
                last = list(left)
                for point in (left, right, first, last):
                    point[slot_axis] = floor
                left[axis], right[axis] = c0-r, c1+r
                first[axis] = last[axis] = c0
                first[cross], last[cross] = cross_center-r, cross_center+r
                return {'axis': slot_axis, 'left': left, 'right': right, 'width_ends': (first,last),
                        'depth_mm': round((limits[slot_axis][1]-floor)*1000, 6),
                        'axial_limits_m': limits[axis]}
    return None


def coaxial_tapers(body, target):
    axis = target['axis']
    cross = [i for i in range(3) if i != axis]
    rows = []
    for face in body.invoke('GetFaces') or ():
        surface = face.invoke('GetSurface')
        if not surface.invoke('IsCone') or not face.invoke('FaceInSurfaceSense'):
            continue
        params = surface.invoke('ConeParams')
        if abs(params[3+axis]) < .999999 or any(not isclose(params[i],target['center_m'][i],abs_tol=HOLE_EPS) for i in cross):
            continue
        circles = []
        for edge in face.invoke('GetEdges') or ():
            curve = edge.invoke('GetCurve')
            if curve.invoke('IsCircle') and edge.invoke('GetStartVertex') is None:
                circle = curve.invoke('CircleParams')
                if abs(circle[3+axis]) > .999999 and all(isclose(circle[i],params[i],abs_tol=HOLE_EPS) for i in cross):
                    circles.append((circle[axis],circle[-1]))
        if len(circles) == 2:
            left, right = sorted(circles)
            if right[0]-left[0] > HOLE_EPS and abs(left[1]-right[1]) > HOLE_EPS:
                rows.append((left,right))
    return rows


def spoked_wheel(body, limits, signals):
    if not signals.get('feature_types', {}).get('CirPattern') or signals.get('surfaces', {}).get('torus') != 1:
        return None
    faces = [(face, face.invoke('GetSurface')) for face in body.invoke('GetFaces') or ()]
    torus, = (s.invoke('TorusParams') for _, s in faces if s.invoke('IsTorus'))
    cx, cy, cz, nx, ny, nz, ring_r, tube_r = torus
    if (abs(nx) < .999999 or hypot(cy, cz) > HOLE_EPS or not 0 < tube_r < ring_r
            or not all(isclose(limits[i][1], ring_r+tube_r, abs_tol=HOLE_EPS)
                       and isclose(limits[i][0], -ring_r-tube_r, abs_tol=HOLE_EPS) for i in (1,2))):
        return None
    hub, bore, rim_hole, spokes = [], [], [], []
    for face, surface in faces:
        if not surface.invoke('IsCylinder'):
            continue
        _, y, z, dx, dy, dz, radius = surface.invoke('CylinderParams')
        box = face.invoke('GetBox')
        inside = face.invoke('FaceInSurfaceSense')
        if abs(dx) < .999999:
            if not inside:
                spokes.append((dy, dz, radius))
        elif hypot(y, z) <= HOLE_EPS:
            (bore if inside else hub).append((radius, (box[0],box[3])))
        elif inside and isclose(hypot(y,z), ring_r, abs_tol=HOLE_EPS):
            rim_hole.append((radius, y, z))
    if not (len(hub) == len(bore) == len(rim_hole) == 1 and 3 <= len(spokes) <= 6):
        return None
    (hub_r, (lo, hi)), = hub
    (bore_r, depth), = bore
    (hole_r, hole_y, hole_z), = rim_hole
    spoke_r = spokes[0][2]
    if (not all(isclose(a,b,abs_tol=HOLE_EPS) for a,b in zip((lo,hi),depth))
            or not all(isclose(sr, spoke_r, abs_tol=HOLE_EPS) for _,_,sr in spokes)):
        return None
    # The three longitudinal keyway faces identify the opening, width and depth.
    flats = []
    for face, surface in faces:
        if surface.invoke('IsPlane'):
            normal = face.invoke('Normal')
            box = face.invoke('GetBox')
            if normal and abs(normal[0]) < .000001 and all(isclose(x,y,abs_tol=HOLE_EPS)
                                                           for x,y in zip((box[0],box[3]),(lo,hi))):
                flats.append((normal,box))
    floors = [b for n,b in flats if abs(n[1]) > .999999 and bore_r < b[1] < hub_r]
    sides = sorted(b[2] for n,b in flats if abs(n[2]) > .999999)
    if len(floors) != 1 or len(sides) != 2 or not isclose(sides[0],-sides[1],abs_tol=HOLE_EPS):
        return None
    floor, = floors
    v = max(spokes, key=lambda row: abs(row[0]))
    if abs(v[1]) > .000001:
        return None
    # The center cut midway between the spokes avoids hatching their length.
    if any(abs(y)/hypot(y,z)*hub_r <= 1.5*spoke_r for y,z,_ in spokes):
        return None
    angles = sorted(atan2(y,z) for y,z,_ in spokes)
    # Stored cylinder directions have a common axial orientation in the generating pattern.
    if any(not isclose(b-a,tau/len(spokes),abs_tol=.001) for a,b in zip(angles,(*angles[1:],angles[0]+tau))):
        return None
    return {'axis': 0, 'center_m': [cx, 0., 0.], 'cut_normal_model_axis': 1, 'spoked_wheel': True,
            'rim': (cx,ring_r,tube_r), 'hub': (lo,hi,hub_r,bore_r),
            'keyway': (floor[1], *sides), 'rim_hole': (hole_r,hole_y,hole_z),
            'spokes': (len(spokes),spoke_r), 'limits_m': limits}


def stepped_flange(body, limits, bores, *, allow_plain_ring=False, allow_single_envelope=False):
    """Recognize axisymmetric flanged covers, stepped sleeves, or plain rings (tolerating chamfers/fillets)."""
    faces = body.invoke('GetFaces') or ()
    if not limits or len(faces) > 80:
        return None
    outside, planes, inside_count, surface_axes = [], [], 0, []
    chamfer_sizes, fillet_radii = [], []
    for index, face in enumerate(faces, 1):
        surface = face.invoke('GetSurface')
        if surface.invoke('IsPlane'):
            planes.append((face.invoke('Normal'), face.invoke('GetBox')))
        elif surface.invoke('IsCylinder') and not face.invoke('FaceInSurfaceSense'):
            center = surface.invoke('CylinderParams')
            axis = max(range(3), key=lambda i: abs(center[3+i]))
            if abs(center[3+axis]) < .999999:
                return None
            levels = []
            for edge in face.invoke('GetEdges') or ():
                curve = edge.invoke('GetCurve')
                if (not curve.invoke('IsCircle') or edge.invoke('GetStartVertex') is not None):
                    continue
                params = curve.invoke('CircleParams')
                if (abs(params[-1]-center[-1]) < HOLE_EPS
                        and abs(params[3+axis]) > .999999
                        and all(abs(params[i]-center[i]) < HOLE_EPS for i in range(3) if i != axis)):
                    levels.append(round(params[axis], 8))
            if len(set(levels)) != 2:
                return None
            outside.append((axis, center, {'face': index, 'radius_m': center[-1], 'limits_m': sorted(set(levels))}))
        elif surface.invoke('IsCylinder'):
            inside_count += 1
        elif surface.invoke('IsCone'):
            cparams = surface.invoke('ConeParams')
            surface_axes.append(cparams)
            box = face.invoke('GetBox')
            if cparams and len(cparams) >= 8 and abs(abs(cparams[7]) - pi / 4) < 0.08:
                caxis = next((i for i in range(3) if abs(cparams[3 + i]) > .999999), None)
                if caxis is not None:
                    sz = round((box[caxis + 3] - box[caxis]) * 1000.0, 2)
                    if 0.2 <= sz <= 5.0:
                        chamfer_sizes.append(sz)
            else:
                chamfer_sizes.append(None)
        elif surface.invoke('IsTorus'):
            tparams = surface.invoke('TorusParams')
            surface_axes.append(tparams)
            if tparams and len(tparams) >= 8:
                fr = round(abs(tparams[7]) * 1000.0, 2)
                if 0.2 <= fr <= 10.0:
                    fillet_radii.append(fr)
            else:
                fillet_radii.append(None)
        else:
            return None
    close = lambda a, b: isclose(a, b, abs_tol=HOLE_EPS)
    if (allow_plain_ring and not chamfer_sizes and not fillet_radii
            and len(outside) == inside_count == len(bores) == 1 and len(planes) == 2):
        axis, center, outer = outside[0]
        group, = bores
        lo, hi = outer['limits_m']
        if (group['axis'] == axis and len(group['segments']) == 1
                and all(close(group['center_m'][i], center[i]) for i in range(3) if i != axis)
                and all(close(a, b) and close(a, c) for a, b, c in
                        zip((lo, hi), limits[axis], group['segments'][0]['limits_m']))
                and all(any(normal and abs(normal[axis]) > .999999 and close(box[axis], level)
                            and close(box[axis+3], level) for normal, box in planes) for level in (lo, hi))):
            return {**group, 'outside': [outer], 'simple_annulus': True}
    if not 1 <= len(outside) <= 4:
        return None
    outside.sort(key=lambda row: row[2]['limits_m'])
    axis, center = outside[0][0], outside[0][1]
    if any(a != axis or any(not close(center[i], c[i]) for i in range(3) if i != axis) for a, c, _ in outside):
        return None
    if len(outside) == 1 and not (allow_plain_ring or allow_single_envelope):
        return None
    if allow_single_envelope and any(abs(p[3+axis]) < .999999 or
                                     any(abs(p[i]-center[i]) > HOLE_EPS for i in range(3) if i != axis)
                                     for p in surface_axes):
        return None
    if any(group['axis'] != axis for group in bores):
        return None
    if any(not normal or abs(normal[axis]) <= .999999 for normal, _ in planes):
        return None
    # Allow chamfer/fillet setback up to 3.5 mm between outer cylinders and part end planes.
    CHAMFER_TOL = 0.0036
    outer_segs = [row[2] for row in outside]
    lo_all, hi_all = limits[axis]
    if (outer_segs[0]['limits_m'][0] - lo_all > CHAMFER_TOL
            or hi_all - outer_segs[-1]['limits_m'][1] > CHAMFER_TOL):
        return None
    for a_seg, b_seg in zip(outer_segs, outer_segs[1:]):
        gap = b_seg['limits_m'][0] - a_seg['limits_m'][1]
        if gap < -HOLE_EPS or gap > CHAMFER_TOL or close(a_seg['radius_m'], b_seg['radius_m']):
            return None
    # Find the coaxial central bore (1 to 4 steps).
    central = None
    for group in bores:
        if (group['axis'] == axis and 1 <= len(group['segments']) <= 4
                and all(close(group['center_m'][i], center[i]) for i in range(3) if i != axis)):
            b_lo = group['segments'][0]['limits_m'][0]
            b_hi = group['segments'][-1]['limits_m'][1]
            if allow_single_envelope:
                tapers = coaxial_tapers(body, group)
                b_lo = min([b_lo, *(a[0] for a,b in tapers)])
                b_hi = max([b_hi, *(b[0] for a,b in tapers)])
            if b_lo - lo_all <= CHAMFER_TOL and hi_all - b_hi <= CHAMFER_TOL:
                central = group
                break
    if central is None:
        return None
    # Record axial end-plane bounding radii so chamfered thickness witnesses snap to exact DXF vertices.
    end_radii = {}
    for normal, box in planes:
        if normal and abs(normal[axis]) > .999999 and close(box[axis], box[axis+3]):
            level = round(box[axis], 7)
            in_plane = [i for i in range(3) if i != axis]
            r_plane = max(abs(box[i+3] - center[i]) for i in in_plane)
            end_radii[level] = max(end_radii.get(level, 0.0), r_plane)
    tech_notes = []
    valid_chamfers = sorted({sz for sz in chamfer_sizes if sz is not None})
    if len(valid_chamfers) == 1:
        tech_notes.append(f'未注倒角 C{valid_chamfers[0]:g}。')
    elif valid_chamfers:
        tech_notes.append('倒角 ' + '、'.join(f'C{sz:g}' for sz in valid_chamfers) + '。')
    valid_fillets = sorted({fr for fr in fillet_radii if fr is not None})
    if len(valid_fillets) == 1:
        tech_notes.append(f'未注圆角为 R{valid_fillets[0]:g}。')
    elif valid_fillets:
        tech_notes.append('圆角 ' + '、'.join(f'R{fr:g}' for fr in valid_fillets) + '。')
    return {**central, 'outside': outer_segs, 'axial_limits_m': [lo_all, hi_all],
            'end_radii_m': end_radii, 'tech_notes': tech_notes}


def flange_pattern(view, target, bores):
    axis = target['axis']
    base = max(target['outside'], key=lambda seg: seg['radius_m'])
    holes = [g for g in bores if g['axis'] == axis and g['center_m'] != target['center_m']]
    if len(holes) not in ((3, 4, 5, 6, 7, 8) if target.get('end_section_pair') else (4, 6, 8)):
        return None
    # Support both plain through holes (1 segment) and counterbored bolt holes (2 coaxial segments).
    if any(len(g['segments']) not in (1, 2) for g in holes):
        return None
    transform = view.invoke('ModelToViewTransform').invoke('ArrayData')
    scale = transform[12]
    cx, cy = (v*1000 for v in paper_point(transform, target['center_m']))
    positions = [[v*1000 for v in paper_point(transform, g['center_m'])] for g in holes]
    r = dist((cx, cy), positions[0])
    hole_r = min(seg['radius_m'] for seg in holes[0]['segments'])
    cbore_r = max(seg['radius_m'] for seg in holes[0]['segments']) if len(holes[0]['segments']) == 2 else None
    if r <= 0 or any(not isclose(dist((cx, cy), p), r, abs_tol=.002) for p in positions) or any(
            not isclose(min(seg['radius_m'] for seg in g['segments']), hole_r, abs_tol=HOLE_EPS) for g in holes):
        return None
    angles = sorted(atan2(y-cy, x-cx) for x,y in positions)
    if any(not isclose(b-a, tau/len(positions), abs_tol=1e-5)
           for a,b in zip(angles, (*angles[1:], angles[0]+tau))):
        return None
    # The diametric witnesses must use measured opposing centers, including rotated patterns.
    outside = base['radius_m']*scale*1000
    a = min(positions, key=lambda p: p[0]-p[1])
    expected_b = [2*cx-a[0], 2*cy-a[1]]
    if len(holes) % 2:
        b = expected_b
    else:
        b = min(positions, key=lambda p: dist(expected_b, p))
        require(dist(expected_b, b) < .003, '分度圆未找到与实际孔心对应的对置孔。')
    hole_angles = [round(degrees(angle % tau) % 360., 5) % 360. for angle in angles]
    pitch = 360. / len(positions)
    phase = round(min(angle % pitch for angle in hole_angles), 5) % pitch
    if isclose(phase, pitch, abs_tol=.0001):
        phase = 0.
    label_x = cx - 22. if cbore_r is not None else cx - 14.
    text_radius = outside + 9.
    result = {'kind': 'diameter', 'face': base['face'], 'role': 'pitch_circle', 'center': [cx,cy], 'scale': scale,
              'mm': round(2*r/scale, 6), 'a': a, 'b': b, 'nominal': True,
              'at': [cx+(a[0]-cx)*text_radius/r, cy+(a[1]-cy)*text_radius/r],
              'label_at': [label_x, cy+outside+8.], 'quantity': len(holes),
              'phase_deg_from_view_right': phase, 'hole_angles_deg': sorted(hole_angles),
              'holes': [{'center': p, 'mm': round(hole_r*2000,6), 'scale': scale} for p in positions]}
    if cbore_r is not None and not isclose(cbore_r, hole_r, abs_tol=HOLE_EPS):
        cb_seg = max(holes[0]['segments'], key=lambda s: s['radius_m'])
        result['counterbore'] = {'mm': round(cbore_r * 2000, 6),
                                 'depth_mm': round((cb_seg['limits_m'][1] - cb_seg['limits_m'][0]) * 1000, 6)}
    return result


def section_setup(drawing, objects, records, target):
    import pythoncom
    from win32com.client import VARIANT
    from drawing_layout import selected_view

    parent_i = next((i for i, view in enumerate(objects[:3]) if
                     abs(view.invoke('ModelToViewTransform').invoke('ArrayData')[target['axis']*3+2]) > .999999), None)
    require(parent_i is not None, '无法从已对正的主投影视图定位剖切方向。')
    parent, pv = objects[parent_i], records[parent_i]
    # Use a detached section view in the fourth slot. The cutting line belongs to the parent sketch.
    transform = parent.invoke('ModelToViewTransform').invoke('ArrayData')
    screen_normal = 1
    normal = target.get('cut_normal_model_axis')
    if normal is not None and abs(transform[normal*3]) > .999999:
        screen_normal = 0
    cx, cy = paper_point(transform, target['center_m'])
    x0, y0, x1, y1 = pv['bounds_m']
    if screen_normal == 0:
        require(x0 < cx < x1, '剖切线未穿过父视图中的已核对孔轴。')
        start, end = (cx, y0-.003), (cx, y1+.003)
    else:
        require(y0 < cy < y1, '剖切线未穿过父视图中的已核对孔轴。')
        start, end = (x0-.003, cy), (x1+.003, cy)
    sx, sy = pv['position_m'][:2]
    scale = transform[12]
    require(isclose(scale, pv['scale'], abs_tol=1e-7), '父视图实际变换比例与视图比例不一致。')
    factor = lambda x, y: ((x-sx)/scale, (y-sy)/scale, 0.)
    select = selected_view(drawing, parent)
    cut = drawing.invoke('SketchManager').invoke('CreateLine', *factor(*start), *factor(*end))
    require(cut is not None and isclose(cut.invoke('GetLength')*scale, dist(start, end), abs_tol=1e-6),
            '剖切线原生长度回读失败。')
    drawing.invoke('ClearSelection2', True, returns=False)
    require(cut.invoke('Select4', False, select.dispatch), '无法选择父视图的剖切线。')
    x, y = records[-1]['position_m']
    section = drawing.invoke('CreateSectionViewAt5', x, y, 0., 'A', 9, VARIANT(pythoncom.VT_EMPTY, None), 0.)
    require(section is not None and section.invoke('Type') == 2, 'SolidWorks 未生成实际剖视。')
    if target.get('cross_bore_pedestal') or target.get('cross_bore_tee'):
        tf = section.invoke('ModelToViewTransform').invoke('ArrayData')
        if abs(tf[4]) < .999999 or tf[4] < 0:
            # Match the main elevation while preserving the original cut plane and arrow direction.
            section.put('Angle', atan2(tf[3],tf[4]))
            require(drawing.invoke('ForceRebuild3', False), '相交孔剖视未能转至正立方向。')
            tf = section.invoke('ModelToViewTransform').invoke('ArrayData')
            require(tf[4] > .999999, '相交孔剖视方向与主视图不一致。')
        section.put('Position', VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, (x, y)))
    # The existing fourth view was used only for trial layout; remove that view from this new drawing.
    drawing.invoke('ClearSelection2', True, returns=False)
    require(drawing.invoke('Extension').invoke('SelectByID2', objects[-1].invoke('GetName2'), 'DRAWINGVIEW',
            0., 0., 0., False, 0, VARIANT(pythoncom.VT_DISPATCH, None), 0), '无法选中试排的等轴测图。')
    require(drawing.invoke('Extension').invoke('DeleteSelection2', 0), '无法移除试排等轴测图。')
    require(drawing.invoke('ForceRebuild3', False), '剖视重建失败。')
    check = section_record(section)
    require(check['parent'] == pv['name'] and check['hatches'] > 0, '剖切未得到可回读的实体剖面线。')
    normal = max(range(3), key=lambda i: abs(transform[i*3+screen_normal]))
    check.update(cut_m=[start, end], axis=target['axis'], center_m=target['center_m'],
                 cut_normal_model_axis=normal if abs(transform[normal*3+screen_normal]) > .999999 else None)
    return (*objects[:-1], section), check


def section_record(section):
    base = section.invoke('GetBaseView')
    cut = section.invoke('GetSection')
    require(section.invoke('Type') == 2 and base is not None and cut is not None, '剖视没有原生切割关系。')
    return {'name': section.invoke('GetName2'), 'parent': base.invoke('GetName2'),
            'hatches': section.invoke('GetFaceHatchCount'), 'labels': list(base.invoke('GetSectionLineStrings') or ())}


def coaxial_cut_grooves(body, target):
    """Group negative torus patches that form the same two repeated cuts."""
    axis = target['axis']
    pattern = target['section_pattern']
    centers = dict(zip(pattern['in_plane_model_axes'], (v/1000 for v in pattern['center_mm'])))
    groups = defaultdict(int)
    for face in body.invoke('GetFaces') or ():
        surface = face.invoke('GetSurface')
        if not surface.invoke('IsTorus') or not face.invoke('FaceInSurfaceSense'):
            continue
        *p, u, v, w, major, minor = surface.invoke('TorusParams')
        if (abs((u, v, w)[axis]) > .999999 and
                all(abs(p[i]-value) < HOLE_EPS for i,value in centers.items())):
            groups[tuple(round(x, 8) for x in (p[axis], major, minor))] += 1
    if len(groups) == 2 and len({row[1:] for row in groups}) == 1 and all(
            count == pattern['quantity'] for count in groups.values()):
        return sorted(groups)
    return []


def radial_ear_geometry(body, target):
    from math import sqrt

    axis = target['axis']
    cut_normal = target['cut_normal_model_axis']
    radial = 3-axis-cut_normal
    pattern = target['section_pattern']
    center = [0., 0., 0.]
    for i,value in zip(pattern['in_plane_model_axes'], pattern['center_mm']):
        center[i] = value/1000
    inner = defaultdict(int)
    inner_base = defaultdict(int)
    outer = defaultdict(int)
    rim = target['outer_diameter_mm']/2000
    _, h = target['axial_limits_m']
    for face in body.invoke('GetFaces') or ():
        s = face.invoke('GetSurface')
        torus = s.invoke('IsTorus')
        inside = bool(face.invoke('FaceInSurfaceSense'))
        if torus and not inside:
            data = s.invoke('TorusParams')
        elif not torus and s.invoke('IsCylinder'):
            data = s.invoke('CylinderParams')
        else:
            continue
        if abs(data[axis+3]) < .999999 or any(abs(data[i]-center[i]) > HOLE_EPS for i in (radial,cut_normal)):
            continue
        if torus and isclose(sum(data[-2:]), rim, abs_tol=HOLE_EPS) and isclose(data[axis]+data[-1], h, abs_tol=HOLE_EPS):
            outer[tuple(round(v,8) for v in (data[axis],*data[-2:]))] += 1
        if not torus and data[-1] < rim:
            (inner if inside else inner_base)[round(data[-1],8)] += 1
    count = pattern['quantity']
    roots = sorted(r for r,n in inner.items() if n == count)
    tips = [row for row,n in outer.items() if n == count]
    if len(roots) != 1 or len(tips) != 1:
        return None
    root, = roots
    tip, = tips
    base_radii = [r for r,n in inner_base.items() if n == count and r < root]
    if len(base_radii) != 1:
        return None
    for face in body.invoke('GetFaces') or ():
        if not face.invoke('GetSurface').invoke('IsPlane') or abs(face.invoke('Normal')[cut_normal]) < .999999:
            continue
        box = face.invoke('GetBox')
        width = abs(box[cut_normal]-center[cut_normal])
        if not 0 < width < root:
            continue
        near = sqrt(root**2-width**2)
        far = sqrt(rim**2-width**2)
        a,b = (box[k]-center[radial] for k in (radial,radial+3))
        if isclose(b,near,abs_tol=HOLE_EPS) or isclose(a,-near,abs_tol=HOLE_EPS):
            sign = 1 if b > 0 else -1
            witness = list(center)
            witness[axis] = box[axis]
            witness[radial] += sign*(far+near)/2
            return {'center':center, 'root':root, 'base':base_radii[0], 'tip':tip, 'width':width, 'radial':radial,
                    'normal':cut_normal, 'axis':axis, 'end':witness, 'sign':sign, 'count':count}
    return None


def radial_ear_dimensions(objects, ears):
    front, cut = [view.invoke('ModelToViewTransform').invoke('ArrayData') for view in objects]
    plot = lambda tf,p: [v*1000 for v in paper_point(tf,p)]
    scale = front[12]
    axis, normal, radial = (ears[k] for k in ('axis','normal','radial'))
    center = ears['center']
    p,q = (list(ears['end']) for _ in range(2))
    p[normal] -= ears['width']
    q[normal] += ears['width']
    a,b = sorted((plot(front,p),plot(front,q)))
    screen = 0 if abs(front[normal*3]) > .999999 else 1
    x,y = ((a[0]+b[0])/2, (a[1]+b[1])/2)
    if screen == 0:
        y += -4 if y < plot(front,center)[1] else 4
    else:
        x += -4 if x < plot(front,center)[0] else 4
    rows = [{'role':'radial_ear_width','kind':('horizontal','vertical')[screen],'a':a,'b':b,'at':[x,y],
             'mm':round(2*ears['width']*1000,6),'scale':scale,'nominal':True,'override':f"{ears['count']}×<>"}]
    a = plot(front,center)
    root = list(center)
    # Use the narrow inner arc visible between the two ear flanks.
    root[radial] += ears['sign']*ears['base']
    b = plot(front,root)
    label = [b[0]+.6*(b[0]-a[0]), b[1]+.6*(b[1]-a[1])]
    rows.append({'role':'radial_ear_base','kind':'radius','a':a,'b':b,'at':label,
                 'mm':round(ears['base']*1000,6),'scale':scale,'nominal':True})
    station, major, minor = ears['tip']
    p = list(center)
    p[axis] = station
    p[radial] += ears['sign']*major
    # The section only shows one arc at full size, on the side occupied by a cut ear.
    datum = plot(cut,center)
    i = 0 if abs(cut[radial*3]) > .999999 else 1
    return rows, {'center':plot(cut,p),'minor':minor,'scale':cut[12], 'radial_paper_axis':i,
                  'root_mm':round(ears['root']*1000,6),'datum':datum}


def cut_groove_projection(view, target):
    tf = view.invoke('ModelToViewTransform').invoke('ArrayData')
    axis, normal = target['axis'], target['cut_normal_model_axis']
    radial = 3-axis-normal
    center = [0., 0., 0.]
    pattern = target['section_pattern']
    for i,value in zip(pattern['in_plane_model_axes'], pattern['center_mm']):
        center[i] = value/1000
    origin, _ = target['axial_limits_m']
    project = lambda p: [v*1000 for v in paper_point(tf, p)]
    positions = []
    for sign in (1, -1):
        points = []
        for station, major, minor in target['cut_grooves']:
            p = list(center)
            p[radial] += sign*major
            p[axis] = station
            points.append(project(p))
        positions.append(points)
    datum = list(center)
    datum[axis] = origin
    major, minor = target['cut_grooves'][0][1:]
    return {'centers': positions, 'datum': project(datum), 'major_mm': major*1000, 'minor_mm': minor*1000,
            'outer_mm': target['outer_diameter_mm']/2,
            'axial_paper_axis': 0 if abs(tf[axis*3]) > .999999 else 1, 'scale': tf[12]}


def cut_groove_dimensions(model, projection):
    i = projection['axial_paper_axis']
    j = 1-i
    scale = projection['scale']
    mm = projection['minor_mm']
    pairs = [points for points in projection['centers'] if all(
        circle_matches(model, {'center': point, 'mm': 2*mm, 'scale': scale}) for point in points)]
    require(len(pairs) == 1, '剖视未找到一组与回转切槽相符的圆截面。')
    a, b = pairs[0]
    datum = projection['datum']
    side = 1 if a[j] > datum[j] else -1
    pos = lambda x,y: [x,y] if i == 0 else [y,x]
    base = pos(datum[i], a[j] - side*2*mm*scale)
    lane = a[j] - side*(2*mm*scale+6)
    rows = [{'role': role, 'kind': ('horizontal','vertical')[i], 'a': p, 'b': q, 'at': pos((p[i]+q[i])/2, lane),
             'nominal': True, 'mm': round(abs(p[i]-q[i])/scale,6), 'scale': scale}
            for role,p,q in (('cut_groove_first',base,a), ('cut_groove_spacing',a,b))]
    radial_lane = b[i] + (1 if b[i] > a[i] else -1)*22
    outside = datum[j] + side*projection['outer_mm']*scale
    rows.append({'role':'cut_groove_offset_from_rim','kind':('horizontal','vertical')[j],
                 'a':pos(b[i],outside),'b':b, 'at':pos(radial_lane,(b[j]+outside)/2),
                 'nominal':True,'mm':round(projection['outer_mm']-projection['major_mm'], 6),'scale':scale})
    # Use the exact circular intersection of the cutting plane and the torus.
    rim = pos(b[i]+.6*mm*scale, b[j]-side*.8*mm*scale)
    text = pos(b[i]+16., b[j]-side*18.)
    rows.append({'role':'cut_groove_radius','kind':'radius','a':b,'b':rim,'at':text,'scale':scale,'mm':mm,
                 'override':'2×<>','nominal':True})
    return rows


def section_dimensions(section, group):
    if group.get('cross_bore_tee'):
        from cross_bore_drafting import tee_dimensions

        return tee_dimensions(section, group)
    if group.get('hollow_revolution'):
        return hollow_revolution_dimensions(section, group)
    tf = section.invoke('ModelToViewTransform').invoke('ArrayData')
    scale = tf[12]
    axis = group['axis']
    axial = 0 if abs(tf[axis*3]) > .999999 else 1
    radial = 1 - axial
    require(abs(tf[axis*3+axial]) > .999999 and (axial == 1 or 'outside' not in group),
            '主孔方向与剖视标注平面不一致。')
    x = paper_point(tf, group['center_m'])[radial]
    outline = section.invoke('GetOutline')
    bounds = [outline[i] for i in (radial, axial, radial+2, axial+2)]
    rows = []
    if 'outside' in group:
        ax_lo, ax_hi = group.get('axial_limits_m') or (
            min(s['limits_m'][0] for s in group['outside']),
            max(s['limits_m'][1] for s in group['outside']),
        )
        end_radii = group.get('end_radii_m') or {}

        def _py(level):
            pt = list(group['center_m'])
            pt[axis] = level
            return paper_point(tf, pt)[1]

        py_lo, py_hi = _py(ax_lo), _py(ax_hi)
        top_is_hi = py_hi > py_lo
        above_tier, below_tier = 0, 0
        # 1. Outer cylindrical step diameters (staggered on top/bottom away from view outlines)
        for idx, seg in enumerate(group['outside']):
            lo, hi = seg['limits_m']
            p_lo, p_hi = _py(lo), _py(hi)
            r = seg['radius_m'] * scale
            # Place first step toward its closer end face, second toward opposite end face
            place_top = (idx % 2 == 1) if len(group['outside']) > 1 else True
            y_end = max(p_lo, p_hi) if place_top else min(p_lo, p_hi)
            if place_top:
                dim_y = bounds[3] + .010 + above_tier * .009
                above_tier += 1
            else:
                dim_y = bounds[1] - .010 - below_tier * .009
                below_tier += 1
            rows.append({'kind': 'diameter_between', 'a': [x-r, y_end], 'b': [x+r, y_end],
                         'at': [x, dim_y], 'mm': seg['radius_m']*2000, 'face': seg['face'], 'nominal': True})

        # 2. Central bore diameter(s) — supports both single through bore and stepped multi-segment bores!
        bore_segs = group['segments']
        if len(bore_segs) > 1 or len(group['outside']) == 1:
            for b_idx, bseg in enumerate(bore_segs):
                blo, bhi = bseg['limits_m']
                bp_lo, bp_hi = _py(blo), _py(bhi)
                br = bseg['radius_m'] * scale
                # Place smaller/earlier bore opposite to the first outer diameter to keep tiers balanced
                place_top = (b_idx == 0) if len(group['outside']) == 1 else (b_idx % 2 == 0)
                y_end = max(bp_lo, bp_hi) if place_top else min(bp_lo, bp_hi)
                if place_top:
                    dim_y = bounds[3] + .010 + above_tier * .009
                    above_tier += 1
                else:
                    dim_y = bounds[1] - .010 - below_tier * .009
                    below_tier += 1
                rows.append({'kind': 'diameter_between', 'a': [x-br, y_end], 'b': [x+br, y_end],
                             'at': [x, dim_y], 'mm': bseg['radius_m']*2000, 'face': bseg['face'], 'nominal': True})

        # 3. Axial thicknesses: main flange thickness + overall thickness on RIGHT; inner bore step depth on LEFT!
        base = max(group['outside'], key=lambda item: item['radius_m'])
        thicknesses = []
        if len(group['outside']) >= 2:
            # Prefer dimensioning the main largest-OD flange thickness (e.g. 13 mm on Ø95 flange) cleanly on the right.
            b_lo, b_hi = base['limits_m']
            if isclose(ax_hi, b_hi, abs_tol=0.004) and b_lo - ax_lo > 1e-4:
                r0 = base['radius_m']
                r1 = end_radii.get(round(ax_hi, 7), base['radius_m'])
                thicknesses.append(((b_lo, ax_hi), (r0, r1), .010))
            else:
                first_seg = group['outside'][0]
                step_lo, step_hi = ax_lo, first_seg['limits_m'][1]
                if step_hi - step_lo > 1e-4:
                    r0 = end_radii.get(round(step_lo, 7), first_seg['radius_m'])
                    r1 = first_seg['radius_m']
                    thicknesses.append(((step_lo, step_hi), (r0, r1), .010))
        r_start = end_radii.get(round(ax_lo, 7), group['outside'][0]['radius_m'])
        r_end = end_radii.get(round(ax_hi, 7), group['outside'][-1]['radius_m'])
        thicknesses.append(((ax_lo, ax_hi), (r_start, r_end), .010 + .011 * len(thicknesses)))
        for levels, rs, offset in thicknesses:
            points = [[x + rad * scale, _py(lvl)] for lvl, rad in zip(levels, rs)]
            rows.append({'kind': 'vertical', 'a': points[0], 'b': points[1],
                         'at': [bounds[2]+offset, (points[0][1]+points[1][1])/2],
                         'mm': (levels[1]-levels[0])*1000, 'face': base['face'], 'nominal': True})
        # Inner stepped bore depth(s) on the LEFT side of A-A (pure model-geometry X anchor, invariant on reopen!).
        if len(bore_segs) >= 2:
            left_edge = x - base['radius_m'] * scale
            for b_idx, bseg in enumerate(bore_segs[:-1]):
                blo, bhi = (ax_lo, bseg['limits_m'][1]) if b_idx == 0 else tuple(bseg['limits_m'])
                if bhi - blo <= 1e-4:
                    continue
                br = bseg['radius_m'] * scale
                p0, p1 = [x - br, _py(blo)], [x - br, _py(bhi)]
                rows.append({'kind': 'vertical', 'a': p0, 'b': p1,
                             'at': [left_edge - .010 - .010 * b_idx, (p0[1] + p1[1]) / 2],
                             'mm': (bhi - blo) * 1000, 'face': bseg['face'], 'nominal': True})
    for index, seg in enumerate(() if 'outside' in group else group['segments']):
        lo, hi = seg['limits_m']
        points = []
        for value in (lo, hi):
            point = list(group['center_m'])
            point[axis] = value
            points.append(paper_point(tf, point)[axial])
        segment_y = sorted(points)
        r = seg['radius_m']*scale
        above = (index == 0) == (tf[axis*3+axial] < 0)
        diameter_y = segment_y[int(above)]
        dim_y = bounds[3]+.019 if above else bounds[1]-.009
        diameter = {'kind': 'diameter_between', 'a': [x-r, diameter_y], 'b': [x+r, diameter_y],
                    'at': [x, dim_y], 'mm': seg['radius_m']*2000, 'face': seg['face'], 'nominal': True}
        depth_at = bounds[2]+.007+int(not above)*.008
        depth_edge = x+r
        if group.get('external_slot') and not above:
            # The enlarged bore is readable across its straight walls, away from the taper-mouth labels.
            diameter['a'][1] = diameter['b'][1] = sum(segment_y)/2
            diameter['at'][1] = sum(segment_y)/2
        if pattern := group.get('section_pattern'):
            suffix = ' 均布' if index == 0 else ''
            diameter['override'] = f"{pattern['quantity']}×%%c<>{suffix}"
            if axial == 0:
                diameter['at'][1] = bounds[1] - .009 - .011*index
                depth_edge, depth_at = x-r, bounds[0]-.007-.008*index
        rows.extend([diameter, {'kind': 'linear', 'a': [depth_edge, segment_y[0]], 'b': [depth_edge, segment_y[1]],
                               'at': [depth_at, sum(segment_y)/2],
                               'mm': (hi-lo)*1000, 'face': seg['face'], 'nominal': True}])
    paper_order = (1, 0) if axial == 0 else (0, 1)
    result = [{'face': row['face'], 'kind': row['kind'], 'mm': round(row['mm'], 6), 'scale': scale,
               'nominal': bool(row.get('nominal', True)), **({'override': row['override']} if 'override' in row else {}),
               **{k: [row[k][i]*1000 for i in paper_order] for k in ('a','b','at')}} for row in rows]
    for taper in group.get('coaxial_tapers', ()):
        (p0, r0), (p1, r1) = taper
        to_paper = lambda span, radius: tuple(
            paper_point(tf, [span if i == axis else c for i,c in enumerate(group['center_m'])])[axial]
            if j == axial else x+radius*scale for j in range(2))
        end0, end1 = (to_paper(span, radius) for span,radius in taper)
        taper_length = (p1-p0)*1000
        reference = max(taper,key=lambda row: row[1])
        far = 1 if to_paper(*reference)[axial] > (end0[axial]+end1[axial])/2 else -1
        a = list(to_paper(*reference))
        b = list(a)
        b[radial] = 2*x-a[radial]
        at = list(a)
        at[radial] = x
        at[axial] += far*.009
        ratio = (p1-p0)/(2*abs(r1-r0))
        result.append({'kind':'diameter_between','mm':round(2*reference[1]*1000,6),'scale':scale,
                       'nominal':True,'role':'sleeve_taper_diameter','override':f'%%c<>  1:{ratio:.5g}',
                       **{k:[v*1000 for v in pts] for k,pts in (('a',a),('b',b),('at',at))}})
        a, b = list(end0), list(end1)
        at = list(a)
        at[radial] = bounds[0]-.008
        at[axial] = (a[axial]+b[axial])/2
        result.append({'kind':'horizontal' if axial == 0 else 'vertical','mm':round(taper_length,6),'scale':scale,
                       'nominal':True,'role':'sleeve_taper_length',
                       **{k:[v*1000 for v in pts] for k,pts in (('a',a),('b',b),('at',at))}})
    return result


def hollow_revolution_dimensions(section, group):
    tf = section.invoke('ModelToViewTransform').invoke('ArrayData')
    scale = tf[12]
    axis = group['axis']
    axial = 0 if abs(tf[axis*3]) > .999999 else 1
    radial = 1-axial
    cross = 3-axis-group['cut_normal_model_axis']
    outline = [v*1000 for v in section.invoke('GetOutline')]
    bounds = ((outline[0],outline[2]), (outline[1],outline[3]))
    def point(station, offset):
        p = list(group['center_m'])
        p[axis] = station
        p[cross] += offset
        return [v*1000 for v in paper_point(tf,p)]

    def size(role, a,b, i, lane, override=None):
        p = [(x+y)/2 for x,y in zip(a,b)]
        p[1-i] = lane
        return {'role':role,'kind':('horizontal','vertical')[i], 'a':a, 'b':b, 'at':p,
                'mm':round(abs(a[i]-b[i])/scale,6),'scale':scale,'nominal':True,
                **({'override':override} if override else {})}

    lo,hi = group['axial_limits_m']
    outer, = group['outside']
    radius = outer['radius_m']
    near = [(station, group['end_radii_m'].get(round(station,7),radius)) for station in (lo,hi)]
    a,b = [max((point(x,r),point(x,-r)),key=lambda p:p[radial]) for x,r in near]
    rows = [size('hollow_length', a,b,axial,bounds[radial][1]+13)]
    ext = max(outer['limits_m'],key=lambda v:point(v,0)[axial])
    outer_a,outer_b = point(ext,radius),point(ext,-radius)
    rows.append(size('hollow_outer_diameter', outer_a,outer_b,radial,outer_a[axial]+9,'%%c<>'))
    cut = group.get('thread')
    for index, seg in enumerate(group['segments']):
        first,last = seg['limits_m']
        r = seg['radius_m']
        threaded = cut and seg is group['segments'][-1]
        at_end = first if threaded else last
        a,b = point(at_end,r),point(at_end,-r)
        lane = (bounds[axial][0]-11 if a[axial] < sum(bounds[axial])/2 else bounds[axial][1]+23) if threaded else a[axial]+13
        override = f"{cut['designation']} 深 {cut['thread_depth_mm']:g}" if threaded else '%%c<>'
        rows.append(size('hollow_thread' if threaded else 'hollow_bore_diameter',a,b,radial,lane,override))
        if not threaded:
            rim = [min((point(x,r),point(x,-r)),key=lambda p:p[radial]) for x in (first,last)]
            rows.append(size('hollow_bore_depth',*rim,axial,bounds[radial][0]-14-9*index))
    for (first,r0),(last,r1) in group['coaxial_tapers']:
        station,r = max(((first,r0),(last,r1)),key=lambda p:p[1])
        if (cut and abs(station-hi) < HOLE_EPS and
                abs(last-first) < .003 and abs(2*r*1000-cut['thread_diameter_mm']) < .15):
            continue  # This short entry cone is the thread lead-in.
        a,b = point(station,r),point(station,-r)
        lane = a[axial]-14 if a[axial] < sum(bounds[axial])/2 else a[axial]+17
        cone = (last-first)/(2*abs(r0-r1))
        rows.append(size('hollow_taper_diameter',a,b,radial,lane,f'%%c<>  1:{cone:.4g}'))
        witnesses = [min((point(x,r),point(x,-r)),key=lambda p:p[radial]) for x,r in ((first,r0),(last,r1))]
        rows.append(size('hollow_taper_length',*witnesses,axial,bounds[radial][0]-14))
    return rows


def wheel_dimensions(objects, records, wheel):
    front_tf, cut_tf = (view.invoke('ModelToViewTransform').invoke('ArrayData') for view in objects)
    scale = front_tf[12]
    left, bottom, right, top = (v*1000 for v in records[-1]['bounds_m'])
    fx0 = records[0]['bounds_m'][0]*1000
    cx, ring, tube = wheel['rim']
    lo, hi, hub, bore = wheel['hub']
    floor, z0, z1 = wheel['keyway']
    hr, hy, hz = wheel['rim_hole']
    count, sr = wheel['spokes']
    fc = lambda p: [v*1000 for v in paper_point(front_tf, p)]
    sc = lambda p: [v*1000 for v in paper_point(cut_tf, p)]

    def linear(role, a, b, at, kind, override=None):
        axis = int(kind == 'vertical')
        return {'role': role, 'kind': kind, 'a': a, 'b': b, 'at': at, 'scale': scale, 'nominal': True,
                'mm': round(abs(a[axis]-b[axis])/scale, 6), **({'override':override} if override else {})}

    axial = 0 if abs(cut_tf[0]) > .999999 else 1
    cross = 1-axial
    kinds = ('horizontal', 'vertical')
    pos = lambda axis, value, opposite: [value,opposite] if axis == 0 else [opposite,value]
    a = sc((cx-tube,0.,ring))
    b = sc((hi,0.,hub))
    h0 = sc((lo,0.,hub))
    h1 = sc((hi,0.,-hub))
    ot = sc((cx,0.,ring+tube))
    ob = sc((cx,0.,-ring-tube))
    outer = [(left,right),(bottom,top)]
    overall_at = pos(axial,(a[axial]+b[axial])/2,outer[cross][1]+10)
    hub_at = pos(axial,(h0[axial]+b[axial])/2,outer[cross][0]-9)
    rad_at = pos(cross,(ot[cross]+ob[cross])/2,outer[axial][0]-11)
    hub_od_at = pos(cross,(b[cross]+h1[cross])/2,outer[axial][1]+10)
    k0, k1 = fc((hi,floor,z0)), fc((hi,floor,z1))
    kn = fc((hi,-bore,0.))
    kcenter = fc((hi,floor,0.))
    spoke_station = hub + (ring-tube-hub)*.40
    sx0 = fc((hi,spoke_station,-sr))
    sx1 = fc((hi,spoke_station,sr))
    pc = fc((hi,hy,hz))
    face_center = fc((hi,0.,0.))
    # Offset the small hole label away from the cutting arrows and spoke width.
    hx, hy_p = pc
    off = hr*scale*1000 / 2**.5
    hand_hole = {'role':'wheel_handle_bore', 'kind':'diameter', 'a':[hx+off,hy_p+off], 'b':[hx-off,hy_p-off],
                 'at':[hx+27,hy_p+24], 'center':pc, 'scale':scale, 'nominal':True, 'mm':round(hr*2000,6)}
    rim_center = min((sc((cx,0.,r)) for r in (-ring,ring)), key=lambda p: p[0])
    rim_edge = [rim_center[0]-tube*scale*1000 / 2**.5, rim_center[1]+tube*scale*1000 / 2**.5]
    return [
        linear('wheel_overall_width', a,b,overall_at,kinds[axial]),
        linear('wheel_hub_length', h0,b,hub_at,kinds[axial]),
        linear('wheel_od', ot,ob,rad_at,kinds[cross],'%%c<>'),
        linear('wheel_hub_od', b,h1,hub_od_at,kinds[cross],'%%c<>'),
        {'role':'wheel_bore','kind':'diameter','a':fc((hi,-bore*.8,-bore*.6)),
         'b':fc((hi,bore*.8,bore*.6)), 'at':fc((hi,-bore*2,-bore*1.5)),
         'center':fc((hi,0.,0.)), 'scale':scale, 'nominal':True, 'mm':round(bore*2000,6)},
        linear('wheel_key_width',k0,k1,[kcenter[0],kcenter[1]+7],'horizontal'),
        linear('wheel_key_floor',kn,kcenter,[face_center[0]+hub*scale*1000+9,(kn[1]+kcenter[1])/2],'vertical'),
        linear('wheel_spokes',sx0,sx1,[(sx0[0]+sx1[0])/2,sx0[1]+5],'horizontal',f'{count}×%%c<>'),
        linear('wheel_handle_position', face_center,pc,[fx0-9,(face_center[1]+pc[1])/2],'vertical'),
        hand_hole,
        {'role':'wheel_rim_radius','kind':'radius','a':rim_center,'b':rim_edge,
         'at':[rim_edge[0]-11,rim_edge[1]+11],'scale':scale,'nominal':True,'mm':round(tube*1000,6)},
    ]


def view_bundle(drawing, objects, records, source, config, paper, ratio, iso_ratio, area, target, bores, *, frame=None):
    if target is None:
        return objects, records, None
    from drawing_layout import verify_layout, view_record

    objects, section = section_setup(drawing, objects, records, target)
    records = [view_record(view, source, config) for view in objects]
    flange = 'outside' in target
    hollow = bool(target.get('hollow_revolution'))
    pair = bool(target.get('end_section_pair'))
    wheel = bool(target.get('spoked_wheel'))
    keyed = bool(target.get('keyed_disc'))
    angled = bool(target.get('angled_boss'))
    pedestal = bool(target.get('cross_bore_pedestal'))
    tee = bool(target.get('cross_bore_tee'))
    if not verify_layout(records, paper, ratio, iso_ratio, bool(target.get('slot_view')), area, section['name'],
                         flange=flange or pair or wheel or keyed or angled or tee, plate_top=pedestal, frame=frame):
        spans = {v['name']: [round(p*1000, 1) for p in v['bounds_m']] for v in records}
        allowed = [round(p*1000, 1) for p in area]
        raise SheetDoesNotFit(f'剖视与其他视图重叠或超出可用区域。视图范围 {spans}，可用范围 {allowed} mm。')
    section['dimensions'] = [] if wheel or keyed or angled or pedestal else section_dimensions(objects[-1], target)
    if pedestal:
        from cross_bore_drafting import pedestal_centerlines, pedestal_dimensions

        section.update(cross_bore_pedestal=True, pedestal_dimensions=pedestal_dimensions(objects, records, target),
                       centerlines=pedestal_centerlines(objects, target))
    if angled:
        from angled_boss_drafting import angled_boss_dimensions

        rows, axes = angled_boss_dimensions(objects, target)
        section.update(angled_boss=True, angled_boss_dimensions=rows, centerlines=axes)
    if keyed:
        from keyed_disc_drafting import keyed_disc_dimensions

        section.update(keyed_disc=True, keyed_disc_dimensions=keyed_disc_dimensions(objects, records, target),
                       pitch_bores=target['pitch_bores'])
    if wheel:
        section.update(spoked_wheel=True, wheel_dimensions=wheel_dimensions(objects, records, target))
    if slot := target.get('external_slot'):
        main_tf = objects[0].invoke('ModelToViewTransform').invoke('ArrayData')
        cut_tf = objects[-1].invoke('ModelToViewTransform').invoke('ArrayData')
        scale = main_tf[12]
        mx0, my0, mx1, my1 = (v*1000 for v in records[0]['bounds_m'])
        _pt = lambda tf, p: [v*1000 for v in paper_point(tf, p)]
        left, right, first, last = (_pt(main_tf, p) for p in (slot['left'], slot['right'], *slot['width_ends']))
        center = list(slot['left'])
        center[target['axis']] = sum(p[target['axis']] for p in slot['width_ends'])/2
        upper = list(center)
        upper[slot['axis']] += slot['depth_mm']/1000
        a, b = _pt(cut_tf, center), _pt(cut_tf, upper)
        tx0, _, _, _ = (v*1000 for v in records[-1]['bounds_m'])
        end = list(slot['left'])
        near = min(slot['axial_limits_m'], key=lambda pos: abs(pos-end[target['axis']]))
        end[target['axis']] = near
        base = _pt(main_tf, end)
        slot_rows = [
            {'role': 'slot_length', 'kind': 'horizontal', 'a': left, 'b': right,
             'at': [(left[0]+right[0])/2, my0-9], 'mm': abs(right[0]-left[0])/scale},
            {'role': 'slot_width', 'kind': 'vertical', 'a': first, 'b': last,
             'at': [mx0-9, (first[1]+last[1])/2], 'mm': abs(last[1]-first[1])/scale},
            {'role': 'slot_end_offset', 'kind': 'horizontal', 'a': base, 'b': left,
             'at': [(base[0]+left[0])/2, my0-9], 'mm': abs(left[0]-base[0])/scale},
            {'role': 'slot_depth', 'kind': 'horizontal' if abs(b[0]-a[0]) > abs(b[1]-a[1]) else 'vertical',
            'a': a, 'b': b, 'at': [(a[0]+b[0])/2, (a[1]+b[1])/2+12] if abs(b[0]-a[0]) > abs(b[1]-a[1])
             else [tx0-14, (a[1]+b[1])/2], 'mm': slot['depth_mm']},
        ]
        section['slot_dimensions'] = [{**row, 'mm': round(row['mm'], 6), 'scale': scale, 'nominal': True}
                                      for row in slot_rows]
    section['stepped_flange'] = flange
    section['hollow_revolution'] = hollow
    if tee:
        from cross_bore_drafting import tee_centerlines

        section.update(cross_bore_tee=True, centerlines=tee_centerlines(objects[-1], target))
    if pair:
        lo, hi = target['axial_limits_m']
        tf = objects[-1].invoke('ModelToViewTransform').invoke('ArrayData')
        section.update(end_section_pair=True, axial_paper_axis=0 if abs(tf[target['axis']*3]) > .999999 else 1,
                       overall_thickness_mm=round((hi-lo)*1000, 6), outer_diameter_mm=target['outer_diameter_mm'],
                       view_bounds_mm=[v*1000 for v in records[-1]['bounds_m']], view_scale=tf[12])
        if target.get('cut_grooves'):
            section['cut_groove_projection'] = cut_groove_projection(objects[-1], target)
        if ears := target.get('radial_ears'):
            rows, tip = radial_ear_dimensions(objects, ears)
            section.update(radial_ear_dimensions=rows, radial_ear_tip=tip)
    section['tech_notes'] = list(target.get('tech_notes') or ())
    if flange and not hollow and len(target['outside']) == 1:
        section['plain_ring'] = True
    pitch_target, pitch_bores = target, bores
    if pair:
        pattern = target['section_pattern']
        center = [0., 0., 0.]
        for axis, mm in zip(pattern['in_plane_model_axes'], pattern['center_mm']):
            center[axis] = mm/1000
        faces = {face for hole in pattern['hole_faces'] for face in hole}
        pitch_target = {**target, 'center_m': center,
                        'outside': [{'face': min(faces), 'radius_m': target['outer_diameter_mm']/2000}]}
        pitch_bores = [b for b in bores if any(s['face'] in faces for s in b['segments'])]
    if keyed:
        pitch_target = {**target, 'outside':[{'face':None,'radius_m':target['outer_radius_m']}]}
        pitch_bores = target['pitch_bores']
    section['pitch_circle'] = flange_pattern(objects[0], pitch_target, pitch_bores) if flange or pair or keyed else None
    if pair:
        require(section['pitch_circle'] is not None, '端面未能匹配实测分度圆。')
        section['pitch_circle'].pop('counterbore', None)
    section['mounting_candidates'] = [] if flange or wheel or keyed or angled or pedestal or tee else mounting_candidates(objects[:1] if pair else objects[:2], bores, target)
    if pair:
        for candidate in section['mounting_candidates']:
            candidate['label_side'] = -1
    x0, y0, _, y1 = records[-1]['bounds_m']
    tf = objects[-1].invoke('ModelToViewTransform').invoke('ArrayData')
    # Place A-A caption cleanly clear of all stacked top diameter tiers.
    top_dims = sum(1 for row in section['dimensions'] if row['kind'] == 'diameter_between' and row['at'][1] > y1*1000)
    caption_y = y0*1000-6. if abs(tf[target['axis']*3]) > .999999 else y1*1000+(12. + 9.*top_dims if flange else 14.)
    if pedestal:
        section['cad_caption_mm'] = [x0*1000+3., y1*1000+14.]
    elif tee:
        section['cad_caption_mm'] = [x0*1000+1., y0*1000-17.]
    elif hollow:
        section['cad_caption_mm'] = [x0*1000-14., y1*1000+9.]
    elif angled:
        section['cad_caption_mm'] = [x0*1000+4., y1*1000+6.]
    elif keyed:
        x1 = records[-1]['bounds_m'][2]
        section['cad_caption_mm'] = ([x1*1000+4., y1*1000+7.] if target['grooves']
                                     else [(x0+x1)*500-3., y0*1000-25.])
    elif wheel:
        x1 = records[-1]['bounds_m'][2]
        section['cad_caption_mm'] = [(x0+x1)*500-3., y1*1000+25.]
    elif pair and section['axial_paper_axis'] == 0:
        x1 = records[-1]['bounds_m'][2]
        section['cad_caption_mm'] = [(x0+x1)*500-3., y1*1000+16.]
    else:
        section['cad_caption_mm'] = [x0*1000+2., caption_y]
    return objects, records, section


def mounting_candidates(views, groups, target):
    """Only propose complete cylindrical faces seen along the hole axis."""
    rows = []
    for group in groups:
        if group is target or len(group['segments']) != 1:
            continue
        segment, = group['segments']
        for i, view in enumerate(views):
            tf = view.invoke('ModelToViewTransform').invoke('ArrayData')
            if abs(tf[group['axis']*3+2]) <= .999999:
                continue
            x, y = (v*1000 for v in paper_point(tf, group['center_m'])[:2])
            rows.append({'face': segment['face'], 'kind': 'diameter', 'view': view.invoke('GetName2'),
                         'center': [x,y], 'scale': tf[12], 'mm': round(segment['radius_m']*2000, 6),
                         'label_side': 1 if i == 0 else -1})
            break
    return rows


def circle_matches(model, intent):
    return any(e.dxf.layer in ('轮廓实线层', '1轮廓实线层') and
               dist(tuple(e.dxf.center)[:2], intent['center']) < .005 and
               isclose(e.dxf.radius, intent['mm']*intent['scale']/2, abs_tol=.005)
               for e in model.query('CIRCLE'))


def mounting_dimensions(model, candidates):
    by_view = defaultdict(list)
    for row in candidates:
        if circle_matches(model, row):
            by_view[row['view']].append(row)
    result = []
    for rows in by_view.values():
        # Dense patterns need a coordinate table or a separate detail view.
        if len(rows) > 2:
            continue
        for i, row in enumerate(sorted(rows, key=lambda r: r['center'][0])):
            x, y = row['center']
            dx, dy = (1 if i else -1), row['label_side']
            r = row['mm']*row['scale']/2 * .7071067811865476
            reach = max(13., row['mm']*row['scale']/2 + 9.)
            result.append({**row, 'a': [x+dx*r, y+dy*r], 'b': [x-dx*r, y-dy*r],
                           'at': [x+dx*reach, y+dy*reach]})
    return result


def dimension_intents(section):
    pitch = section.get('pitch_circle')
    return (section['dimensions'] + section.get('mounting_dimensions', []) +
            section.get('envelope_dimensions', []) + section.get('slot_dimensions', []) +
            section.get('wheel_dimensions', []) + section.get('keyed_disc_dimensions', []) +
            section.get('angled_boss_dimensions', []) +
            section.get('pedestal_dimensions', []) +
            section.get('radial_ear_dimensions', []) +
            section.get('cut_groove_dimensions', []) + ([pitch] if pitch else []))


def same_dimension_layout(before, after):
    if len(before) != len(after):
        return False
    for expected, actual in zip(before, after):
        if expected.keys() != actual.keys():
            return False
        for field, value in expected.items():
            if field in ('a', 'b', 'at', 'center', 'vertex'):
                matches = dist(value, actual[field]) <= .005  # paper mm
            elif field in ('mm', 'degrees'):
                matches = isclose(value, actual[field], abs_tol=.001)
            else:
                matches = value == actual[field]
            if not matches:
                return False
    return True


def verify_exchange_section(model, section, normalize=False, hatch_layer="剖面线层"):
    from ezdxf.lldxf.encoding import decode_dxf_unicode
    from drawing_templates import rectangle

    if normalize:
        section['mounting_dimensions'] = mounting_dimensions(model, section.get('mounting_candidates', []))
    if grooves := section.get('cut_groove_projection'):
        groove_dims = cut_groove_dimensions(model, grooves)
        if normalize:
            section['cut_groove_dimensions'] = groove_dims
        else:
            require(groove_dims == section['cut_groove_dimensions'], '回转切槽的剖视标注回读不符。')
    if tip := section.get('radial_ear_tip'):
        a,r,scale = (tip[k] for k in ('center','minor','scale'))
        arc = next((e for e in model.query('ARC') if e.dxf.layer in ('轮廓实线层','1轮廓实线层') and
                    dist(tuple(e.dxf.center)[:2],a) < .005 and abs(e.dxf.radius-r*scale*1000)<.005), None)
        require(arc is not None, '耳端剖视圆角与实体回转面不符。')
        # Aim at the middle of the actual arc, away from the groove annotations.
        start = arc.dxf.start_angle
        angle = (start + (arc.dxf.end_angle-start)%360/2) * pi/180
        from math import cos, sin

        radial = [cos(angle),sin(angle)]
        edge = [u+v*r*scale*1000 for u,v in zip(a,radial)]
        label = [u+v*(r*scale*1000+13) for u,v in zip(a,radial)]
        row = {'role':'radial_ear_tip','kind':'radius','a':a,'b':edge,'at':label,
               'mm':round(r*1000,6),'scale':scale,'nominal':True}
        i = tip['radial_paper_axis']
        datum = tip['datum']
        radius = tip['root_mm']
        k = datum[i] + (1 if a[i] > datum[i] else -1)*radius*scale
        # Only use the planar section, stopping at its junction with the tip taper.
        segment = max((e for e in model.query('LINE') if e.dxf.layer in ('轮廓实线层','1轮廓实线层') and
                       all(abs((p.x,p.y)[i]-k) < .005 for p in (e.dxf.start,e.dxf.end))),
                      key=lambda e: dist(e.dxf.start,e.dxf.end), default=None)
        require(segment is not None, '回读未找到耳部内壁与剖面的交线。')
        witness = min((tuple(p)[:2] for p in (segment.dxf.start,segment.dxf.end)), key=lambda p: abs(p[1-i]-datum[1-i]))
        ref = list(witness)
        ref[i] = datum[i]
        at = [(u+v)/2 for u,v in zip(ref,witness)]
        at[1-i] += (1 if datum[1-i] > a[1-i] else -1)*14
        root = {'role':'radial_ear_root','kind':('horizontal','vertical')[i],'a':ref,'b':witness,'at':at,
                'mm':radius,'scale':scale,'nominal':True,'override':'R<>'}
        if normalize:
            section['radial_ear_dimensions'].extend((row,root))
        else:
            require(same_dimension_layout(section['radial_ear_dimensions'][-2:],[row,root]), '耳部圆弧标注复核失败。')
    require(all(circle_matches(model, row) for row in section.get('mounting_dimensions', [])),
            '安装孔标注的圆心或孔径与导出轮廓不符。')
    if pitch := section.get('pitch_circle'):
        require(all(circle_matches(model, row) for row in pitch['holes']) and
                any(dist(pitch['a'], row['center']) < .003 for row in pitch['holes']) and
                (pitch['quantity'] % 2 or any(dist(pitch['b'], row['center']) < .003 for row in pitch['holes'])) and
                dist(pitch['center'], [(a+b)/2 for a,b in zip(pitch['a'], pitch['b'])]) < .003,
                '分度圆位置或直径端点与实际安装孔圆心不符。')
    endpoints = [tuple(p)[:2] for e in model.query('LINE') if e.dxf.get('lineweight') == 50
                 or e.dxf.layer in ('轮廓实线层', '1轮廓实线层') for p in (e.dxf.start, e.dxf.end)]
    if normalize and section.get('end_section_pair'):
        axis = section['axial_paper_axis']
        cross = 1-axis
        x0, y0, x1, y1 = section['view_bounds_mm']
        pts = [p for p in endpoints if x0 <= p[0] <= x1 and y0 <= p[1] <= y1]
        require(bool(pts), '轴向剖视没有可关联的厚度尺寸端点。')
        lo, hi = min(p[axis] for p in pts), max(p[axis] for p in pts)
        a, b = (max((p for p in pts if isclose(p[axis], v, abs_tol=.004)), key=lambda p: p[cross])
                for v in (lo, hi))
        thickness, scale = section['overall_thickness_mm'], section['view_scale']
        require(isclose((hi-lo)/scale, thickness, abs_tol=.01), '剖视轴向尺寸与源实体不一致。')
        at = [(x0+x1)/2, (y0+y1)/2]
        at[axis] = (lo+hi)/2
        at[cross] = max(p[cross] for p in pts) + 10
        radial_ends = [min(p[cross] for p in pts), max(p[cross] for p in pts)]
        p, q = (max((p for p in pts if isclose(p[cross], v, abs_tol=.004)), key=lambda p: p[axis])
                for v in radial_ends)
        diameter = section['outer_diameter_mm']
        require(isclose((radial_ends[1]-radial_ends[0])/scale, diameter, abs_tol=.01),
                '剖视径向尺寸与源实体外径不一致。')
        across = [(x0+x1)/2, (y0+y1)/2]
        across[cross] = sum(radial_ends)/2
        across[axis] = max(p[axis] for p in pts) + 25
        section['envelope_dimensions'] = [
            {'role': 'disc_overall_thickness', 'kind': 'horizontal' if axis == 0 else 'vertical',
             'mm': thickness, 'scale': scale, 'nominal': True, 'a': a, 'b': b, 'at': at},
            {'role': 'disc_outer_diameter', 'kind': 'vertical' if axis == 0 else 'horizontal',
             'mm': diameter, 'scale': scale, 'nominal': True, 'a': p, 'b': q, 'at': across, 'override': '%%c<>'},
        ]
    from reconstruction import segment_distance

    lines = list(zip(endpoints[::2],endpoints[1::2]))
    require(all(any(segment_distance(row[key], a, b) < .005 for a,b in lines)
                for row in section['dimensions'] + section.get('envelope_dimensions', []) for key in ('a', 'b')),
            '剖视尺寸的端点在交换后的实体轮廓上无法复核。')
    contour_dimensions = (section.get('wheel_dimensions', []) + section.get('keyed_disc_dimensions', []) +
                          section.get('pedestal_dimensions', []) +
                          section.get('angled_boss_dimensions', []) + section.get('radial_ear_dimensions', []))
    if contour_dimensions:
        from ezdxf.path import make_path
        outlines = [list(make_path(e).flattening(.003))
                    for e in model.query('LINE ARC CIRCLE ELLIPSE SPLINE LWPOLYLINE')
                    if e.dxf.layer in ('轮廓实线层', '1轮廓实线层')]
        edges = [(tuple(a)[:2],tuple(b)[:2]) for path in outlines for a,b in zip(path,path[1:]) if a != b]
        for row in contour_dimensions:
            if row['role'] in ('wheel_handle_position', 'angled_boss_axis_length', 'angled_boss_offset', 'angled_boss_slope'):
                continue  # These dimensions use measured centerlines.
            keys = ('b',) if row['kind'] == 'radius' or row['role'] == 'radial_ear_root' else (
                   () if row['role'] == 'pedestal_mount_spacing' else ('b',) if row['role'] == 'pedestal_raised_radius'
                   else ('a',) if row.get('center_witness') else ('a','b'))
            require(all(any(segment_distance(row[key], a, b) < .035 for a,b in edges) for key in keys),
                    f"尺寸 {row['role']} 的界线未落在导出轮廓。")
    hatches = [e for e in model.query('HATCH') if e.dxf.pattern_name.upper() == 'ANSI31']
    require(len(hatches) == section['hatches'] and all(rectangle([e]) for e in hatches), '剖面线交换后缺失。')
    if normalize:
        if hatch_layer not in model.doc.layers:
            model.doc.layers.new(hatch_layer, dxfattribs={'linetype': 'Continuous', 'lineweight': 25, 'color': 7})
        for e in hatches:
            e.dxf.layer = hatch_layer
            e.dxf.lineweight = -1
            e.dxf.linetype = 'ByLayer'
            e.dxf.color = 256
    require(all(e.dxf.layer == hatch_layer and e.dxf.lineweight == -1 and
                e.dxf.linetype.casefold() == 'bylayer' for e in hatches), '剖面线未继承细实线图层。')
    texts = [(decode_dxf_unicode(e.plain_text()).strip(), e) for e in model.query('MTEXT')]
    captions = [e for label, e in texts if label == 'A-A']
    require(sum(label == 'A' for label, _ in texts) == 2 and len(captions) == 1, '剖切标记或剖视标题在交换时丢失。')
    caption, = captions
    if normalize:
        caption.set_location(section['cad_caption_mm'], rotation=0., attachment_point=1)
        caption.dxf.width = 0.
    require(dist(tuple(caption.dxf.insert)[:2], section['cad_caption_mm']) < .005,
            '剖视代号未位于避开尺寸的核对位置。')
