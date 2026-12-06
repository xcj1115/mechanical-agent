"""Recognize a turned solid shaft with optional coplanar radial keyways."""

from collections import Counter, defaultdict
from math import degrees, isclose, pi, sqrt
import re

from connections import WorkbenchError
from drawing_layout import extremes
from native_shaft import volume
from shaft_reconstruction import require, shaft_part_plan


def close(a, b):
    return isclose(a, b, rel_tol=0., abs_tol=.003)


def axis_of(direction):
    return next((i for i, value in enumerate(direction) if abs(value) > .999999), None)


def read_faces(body):
    faces = []
    for face in body.invoke('GetFaces'):
        surface = face.invoke('GetSurface')
        kind = surface.invoke('Identity')
        parameter = {4001: 'Normal', 4002: 'CylinderParams', 4003: 'ConeParams', 4005: 'TorusParams'}.get(kind)
        require(parameter, '存在精简轴图尚未覆盖的曲面。')
        params = (face if kind == 4001 else surface).invoke(parameter)
        box = face.invoke('GetBox')
        faces.append({'kind': kind, 'params': params, 'inside': bool(face.invoke('FaceInSurfaceSense')),
                      'box': tuple((box[i], box[i+3]) for i in range(3)),
                      'area': face.invoke('GetArea')*1e6})
    return faces


def basis(faces, limits):
    groups = defaultdict(list)
    for face in faces:
        if face['kind'] != 4002 or face['inside']:
            continue
        point, direction = face['params'][:3], face['params'][3:6]
        axis = axis_of(direction)
        if axis is not None:
            center = tuple(round(p, 7) if i != axis else 0. for i, p in enumerate(point))
            groups[axis, center].append(face)
    candidates = [key for key, rows in groups.items() if len(rows) >= 2]
    require(len(candidates) == 1, '缺少唯一的多段同轴圆柱外表面。')
    axis, center = candidates[0]
    origin = list(center)
    origin[axis] = limits[axis][0]
    openings = set()
    for face in faces:
        if face['kind'] != 4001:
            continue
        normal = face['params']
        radial = axis_of(normal)
        require(radial is not None, '存在精简轴图尚未覆盖的斜面。')
        if radial == axis:
            continue
        coordinate = face['box'][radial][0]-origin[radial]
        if coordinate*normal[radial] > 3e-6:
            openings.add((radial, 1 if normal[radial] > 0 else -1))
    require(len(openings) <= 1, '键槽开口方向无法用同一主视图表达。')
    normal, sign = next(iter(openings), (2 if axis != 2 else 1, 1))
    up = 3-axis-normal
    up_sign = sign if (axis+1) % 3 == up else -sign
    return {'axes': (axis, up, normal), 'signs': (1, up_sign, sign), 'origin_m': tuple(origin)}


def in_basis(faces, frame):
    axes, signs, origin = (frame[k] for k in ('axes', 'signs', 'origin_m'))
    for face in faces:
        raw = face['params']
        offset = tuple(round((raw[i]-origin[i])*sign*1000, 6) for i, sign in zip(axes, signs)) if len(raw) > 3 else ()
        raw_direction = raw[3:6] if offset else raw
        direction = tuple(raw_direction[i]*sign for i, sign in zip(axes, signs))
        box = tuple(tuple(sorted(round((p-origin[i])*sign*1000, 6) for p in face['box'][i]))
                    for i, sign in zip(axes, signs))
        yield {**face, 'box': box, 'point': offset, 'axis': axis_of(direction)}


def _parse_thread_major_mm(callout):
    m = re.search(r'(?:M|Tr|G|R|Rp|Rc)\s*(\d+(?:\.\d+)?)', str(callout or ''), re.IGNORECASE)
    return float(m.group(1)) if m else None


def _read_model_cosmetic_threads(model):
    """Read CosmeticThread features (top-level or sub-features) from a SolidWorks part."""
    found = []

    def _collect(feat):
        if feat is None or feat.invoke('GetTypeName2') != 'CosmeticThread':
            return
        defn = feat.invoke('GetDefinition')
        if defn is None:
            return
        minor_dia = round(float(defn.invoke('Diameter')) * 1000.0, 6)
        callout = str(defn.invoke('ThreadCallout') or '').strip()
        major_dia = _parse_thread_major_mm(callout)
        if minor_dia > 0 or major_dia:
            found.append({'minor_diameter_mm': minor_dia, 'major_diameter_mm': major_dia, 'callout': callout})

    try:
        top = model.invoke('FirstFeature')
        while top is not None:
            try:
                _collect(top)
                sub = top.invoke('GetFirstSubFeature')
                while sub is not None:
                    _collect(sub)
                    sub = sub.invoke('GetNextSubFeature')
            except Exception:
                pass
            top = top.invoke('GetNextFeature')
    except Exception:
        pass
    return found


def profile(faces, length):
    cylinders = sorted((f['box'][0][0], f['box'][0][1], round(f['params'][6]*1000, 6))
                       for f in faces if f['kind'] == 4002 and f['axis'] == 0 and not f['inside']
                       and close(f['point'][1], 0) and close(f['point'][2], 0))
    require(2 <= len(cylinders) <= 15 and all(a < b for a,b,_ in cylinders),
            '圆柱段数量或轴向跨度超出精简轴图范围。')
    lands = [list(row) for row in cylinders]
    chamfers, blends, grooves, end_rounds = [], [], [], []
    cones = [f for f in faces if f['kind'] == 4003]
    rounds = [f for f in faces if f['kind'] == 4005]
    for side, index, station in [('left', 0, 0.), ('right', -1, length)]:
        land = lands[index]
        endpoint = land[0 if side == 'left' else 1]
        size = round(abs(station-endpoint), 6)
        if size > .003:
            matches = [f for f in cones if f['axis'] == 0 and all(close(c, 0) for c in f['point'][1:])
                       and f['box'][0] == tuple(sorted((station, endpoint)))
                       and all(close(b-a, 2*land[2]) for a,b in f['box'][1:])]
            if len(matches) == 1:
                f, = matches
                chamfers.append({'end': side, 'size': size, 'angle': round(abs(degrees(f['params'][7])), 6)})
                cones.remove(f)
            else:
                # Allow convex end fillet (torus) at shaft end (e.g. R1 end round on leadscrews).
                r_matches = [f for f in rounds if f['axis'] == 0 and f['box'][0] == tuple(sorted((station, endpoint)))
                             and all(close(a, b) for a, b in zip(f['point'], (endpoint, 0., 0.)))
                             and close(f['params'][6]*1000, land[2] - size)
                             and close(f['params'][7]*1000, size)]
                require(len(r_matches) == 1, '截面端部缺少对应的圆锥倒角或端面倒圆角。')
                rounds.remove(r_matches[0])
                end_rounds.append({'end': side, 'radius': size, 'land_radius': land[2]})
        land[0 if index == 0 else 1] = station
    require(not cones, '存在未覆盖的内圆锥或外锥面。')
    for i, (left, right) in enumerate(zip(lands, lands[1:]), 1):
        end, start = left[1], right[0]
        require(end <= start and not close(left[2], right[2]), '相邻圆柱段不能唯一定位轴肩。')
        if end < start:
            minor = round(start-end, 6)
            smaller = min(left[2], right[2])
            center = end if left[2] < right[2] else start
            matches = [f for f in rounds if f['axis'] == 0 and f['box'][0] == (end, start)
                       and all(close(a,b) for a,b in zip(f['point'], (center, 0., 0.)))
                       and close(f['params'][6]*1000, smaller+minor) and close(f['params'][7]*1000, minor)
                       and isclose(f['area'], 2*pi*minor*(pi*(smaller+minor)/2-minor), abs_tol=.003)]
            require(len(matches) == 1, '圆柱段间存在未覆盖的轴向形状。')
            rounds.remove(matches[0])
            blends.append({'shoulder': i, 'radius': minor})
            left[1] = right[0] = start if left[2] < right[2] else end
    require(not rounds, '存在未覆盖的圆角。')

    # A short undersize land at an unequal shoulder can use one width × depth callout.
    for i in range(len(lands)-2, 0, -1):
        left, middle, right = lands[i-1:i+2]
        lo, hi, radius = middle
        width = hi-lo
        if (radius >= min(left[2],right[2]) or close(left[2],right[2])
                or width >= min(left[1]-left[0],right[1]-right[0])
                or any(row['shoulder'] in (i,i+1) for row in blends)
                or any(row['land'] in (i-1,i,i+1) for row in grooves)):
            continue
        use_left = left[2] < right[2]
        neighbor = left if use_left else right
        neighbor[1 if use_left else 0] = hi if use_left else lo
        for row in blends:
            row['shoulder'] -= int(row['shoulder'] > i)
        for row in grooves:
            row['land'] -= int(row['land'] > i)
        grooves.append({'land': i-1 if use_left else i, 'from': 'right' if use_left else 'left',
                        'width': round(width, 6), 'depth': round(neighbor[2]-radius, 6)})
        lands.pop(i)
    return lands, chamfers, blends, grooves, end_rounds


def keyways(faces, lands):
    floors = sorted((f for f in faces if f['kind'] == 4001 and f['axis'] == 2), key=lambda f: f['box'][0])
    ends = [f for f in faces if f['kind'] == 4002 and f['axis'] == 2 and f['inside']]
    walls = [f for f in faces if f['kind'] == 4001 and f['axis'] == 1]
    slots, sections = [], []
    require(len(floors) <= 6, '键槽数量超出精简轴图范围。')
    for index, f in enumerate(floors):
        (lo, hi), (bottom, top), (floor, _) = f['box']
        half = top
        width, length = round(top-bottom, 6), round(hi-lo, 6)
        require(half > 0 and close(bottom, -half) and floor > 0 and length > width
                and isclose(f['area'], (length-width)*width+pi*half**2, abs_tol=.003),
                '键槽底面不符合居中直圆槽。')
        candidates = [(i, row) for i, row in enumerate(lands) if row[0] < lo < hi < row[1]]
        require(len(candidates) == 1, '键槽跨越轴肩或缺少定位端。')
        (i, (left, right, radius)), = candidates
        cap_start, cap_end = lo+half, hi-half
        for center in (cap_start, cap_end):
            matches = [cap for cap in ends if close(cap['point'][0], center) and close(cap['point'][1], 0)
                       and close(cap['params'][6]*1000, half) and close(cap['box'][2][0], floor)
                       and close(cap['box'][2][1], radius)]
            require(len(matches) == 1, '键槽圆头位置或切入深度不符。')
            ends.remove(matches[0])
        for side in (bottom, top):
            matches = [w for w in walls if all(close(a,b) for a,b in zip(w['box'][0], (cap_start, cap_end)))
                       and all(close(v, side) for v in w['box'][1]) and close(w['box'][2][0], floor)
                       and radius > half and close(w['box'][2][1], sqrt(radius**2-half**2))]
            require(len(matches) == 1, '键槽侧壁位置或切入深度不符。')
            walls.remove(matches[0])
        tag = chr(ord('A')+index)
        from_left = lo-left <= right-hi
        slots.append({'section': tag, 'land': i, 'from': 'left' if from_left else 'right',
                      'offset': round(lo-left if from_left else right-hi, 6), 'length': length})
        sections.append({'section': tag, 'width': width, 'opposite_to_floor': round(floor+radius, 6),
                         'opening': 'right'})
    require(not ends and not walls, '存在精简轴图尚未覆盖的切除侧壁。')
    return slots, sections


def verified_shaft(model, geometry, digest):
    """Return a nominal plan and its model basis when every solid face is accounted for."""
    if geometry.get('body_count') != 1:
        return None
    body, = model.invoke('GetBodies2', 0, False)
    if not 5 <= body.invoke('GetFaceCount') <= 60:
        return None
    try:
        raw = read_faces(body)
        limits = extremes(body)
        frame = basis(raw, limits)
        axis = frame['axes'][0]
        length = round((limits[axis][1]-limits[axis][0])*1000, 6)
        faces = list(in_basis(raw, frame))
        lands, chamfers, blends, grooves, end_rounds = profile(faces, length)
        slots, sections = keyways(faces, lands)
        # GB/T 4458.4 open chain: total length + N-1 segment lengths uniquely define all N lands without () reference dims!
        omit_idx = len(lands) - 1 if len(lands) >= 2 else -1
        chain = [[0, len(lands), length], *([i, i + 1, round(b - a, 6)] for i, (a, b, _) in enumerate(lands) if i != omit_idx)]
        spec = {'kind': 'stepped_shaft', 'diameters': [f'{r*2:.6f}'.rstrip('0').rstrip('.') for _,_,r in lands],
                'chain': chain, 'grooves': grooves, 'blends': blends, 'chamfers': chamfers,
                'slots': slots, 'sections': sections}
        plan = shaft_part_plan(spec, {'source_sha256': digest, 'requested_unit': 'mm',
                                     'evidence': [{'id': 'native_solid_faces'}]})
        outline = plan['outline'][:-1]
        planes = sorted((round(f['box'][0][0], 6), f['area']) for f in faces if f['kind'] == 4001 and f['axis'] == 0)
        end_round_by_side = {row['end']: row for row in end_rounds}
        expected_planes = []
        for (x, a), (end, b), *arc in outline:
            if x == end:
                if isclose(x, 0.0, abs_tol=1e-6) and 'left' in end_round_by_side:
                    er = end_round_by_side['left']
                    expected_planes.append((x, pi * (er['land_radius'] - er['radius']) ** 2))
                elif isclose(x, length, abs_tol=1e-6) and 'right' in end_round_by_side:
                    er = end_round_by_side['right']
                    expected_planes.append((x, pi * (er['land_radius'] - er['radius']) ** 2))
                else:
                    expected_planes.append((x, pi * abs(b * b - a * a)))
        expected_planes.sort()
        require(len(planes) == len(expected_planes) and
                all(close(x,y) and isclose(a,b,abs_tol=.05) for (x,a),(y,b) in zip(planes, expected_planes)),
                '实体端面或轴肩和轴向轮廓不符。')
        count = Counter(f['kind'] for f in faces)
        cylindrical = sum(len(row) == 2 and x != end and a == b and a > 0 for row in outline
                          for (x,a),(end,b) in [row[:2]])
        require(count[4002] == cylindrical+2*len(slots), '存在精简轴图尚未覆盖的圆柱面。')
        expected = volume(plan, plan['slots'])
        for er in end_rounds:
            r_l, r_f = er['land_radius'], er['radius']
            expected -= 2.0 * pi * (r_f ** 2) * (r_l * (1.0 - pi / 4.0) + r_f * (pi / 4.0 - 5.0 / 6.0))
        require(isclose(geometry['volume_mm3'], expected, rel_tol=2e-4, abs_tol=.5),
                '名义截面和键槽计算体积与源实体不符。')
        radius = max(r for _,_,r in lands)
        for i in frame['axes'][1:]:
            require(all(close((p-frame['origin_m'][i])*1000, end) for p,end in zip(limits[i], (-radius, radius))),
                    '轴径和实体的径向极值不符。')
    except WorkbenchError:
        return None
    # Match SolidWorks CosmeticThread callouts (e.g. M12, M24-LE) to lands by nominal major or minor diameter.
    model_threads = _read_model_cosmetic_threads(model)
    for land in plan['lands']:
        dia = round(land['radius'] * 2.0, 6)
        match = next(
            (t for t in model_threads
             if (t.get('major_diameter_mm') is not None and isclose(t['major_diameter_mm'], dia, abs_tol=0.15))
             or (t.get('major_diameter_mm') is None and t.get('minor_diameter_mm', 0) > 0
                 and 0.72 * dia <= t['minor_diameter_mm'] <= 0.96 * dia)),
            None,
        )
        if match:
            land['has_cosmetic_thread'] = True
            if match.get('callout'):
                land['thread_callout'] = match['callout']
    plan.update(coverage='native_shaft_nominal_geometry', frame=frame, end_rounds=end_rounds)
    return plan, {**geometry, 'envelope_mm': [length, 2*radius, 2*radius],
                  'expected_volume_mm3': expected, 'verified_faces': len(faces)}
