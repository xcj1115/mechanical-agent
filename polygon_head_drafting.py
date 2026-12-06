"""Two orthographic views for solid parts with concentric polygonal heads."""

from collections import defaultdict
from math import atan2, dist, isclose, tau


EPS = 2e-6


def polygon_head(faces, limits):
    from native_shaft_evidence import axis_of

    planes, circles, cylinder, cones = [], set(), None, []
    for face in faces:
        surface = face.invoke('GetSurface')
        if surface.invoke('IsCylinder'):
            if cylinder is not None or face.invoke('FaceInSurfaceSense'):
                return None
            cylinder = surface.invoke('CylinderParams')
        elif surface.invoke('IsCone'):
            if face.invoke('FaceInSurfaceSense'):
                return None
            cones.append(surface.invoke('ConeParams'))
        elif not surface.invoke('IsPlane'):
            return None
        points = set()
        for edge in face.invoke('GetEdges') or ():
            for method in ('GetStartVertex', 'GetEndVertex'):
                if vertex := edge.invoke(method):
                    points.add(tuple(round(v, 9) for v in vertex.invoke('GetPoint')))
            curve = edge.invoke('GetCurve')
            if curve.invoke('IsCircle'):
                circles.add(tuple(round(v, 9) for v in curve.invoke('CircleParams')))
        if surface.invoke('IsPlane'):
            planes.append((face.invoke('Normal'), points))
    if cylinder is None or (axis := axis_of(cylinder[3:6])) is None:
        return None
    center = cylinder[:3]
    radial = [i for i in range(3) if i != axis]
    if any(abs(sum(limits[i])/2-center[i]) > EPS for i in radial) or any(
            axis_of(cone[3:6]) != axis or dist([cone[i] for i in radial], [center[i] for i in radial]) > EPS
            for cone in cones):
        return None
    if any(axis_of(c[3:6]) != axis or dist([c[i] for i in radial], [center[i] for i in radial]) > EPS for c in circles):
        return None
    rings = sorted({(c[axis], c[-1]) for c in circles if abs(c[-1]-cylinder[-1]) < EPS})
    if len(rings) != 2:
        return None
    lo, hi = limits[axis]
    flats, slopes = defaultdict(list), defaultdict(list)
    for normal, points in planes:
        if abs(normal[axis]) > .999999:
            continue
        if not points:
            return None
        span = tuple(round(ext(p[axis] for p in points), 8) for ext in (min, max))
        if abs(normal[axis]) < 1e-6:
            flats[span].append((normal, points))
        elif isclose(abs(normal[axis]), 2**-.5, abs_tol=1e-5):
            slopes[span].append(normal)
        else:
            return None
    if not 1 <= len(flats) <= 2:
        return None

    stages = []
    screen_x = 2 if axis == 0 else 0
    for span, faces in sorted(flats.items()):
        count = len(faces)
        if count not in (6, 8):
            return None
        angles = sorted(atan2(n[radial[1]], n[radial[0]]) for n,_ in faces)
        radii = [sum((next(iter(points))[i]-center[i])*n[i] for i in radial) for n,points in faces]
        if min(radii) <= 0 or max(radii)-min(radii) > EPS or any(
                abs(b-a-tau/count) > 1e-4 for a,b in zip(angles, (*angles[1:], angles[0]+tau))):
            return None
        sides = [points for normal,points in faces if abs(normal[screen_x]) > .999999]
        if len(sides) != 2:
            return None
        witnesses = []
        for points in sides:
            level = [p for p in points if abs(p[axis]-span[1]) < EPS]
            if len(level) != 2:
                return None
            witnesses.append([sum(p[i] for p in level)/2 for i in range(3)])
        vertex = max((p for _,pts in faces for p in pts if abs(p[axis]-span[1]) < EPS),
                     key=lambda p: dist([p[i] for i in radial],[center[i] for i in radial]))
        stages.append({'span': span, 'width_witnesses': witnesses, 'radius': sum(radii)/count,
                       'count': count, 'vertex': vertex})

    start, end = (ring[0] for ring in rings)
    head = max(stages, key=lambda row: row['radius'])
    head_lo, head_hi = head['span']
    if len(stages) == 1:
        if cones or slopes or not (isclose(end,head_lo,abs_tol=EPS) and isclose(start,lo,abs_tol=EPS)
                                   and isclose(head_hi,hi,abs_tol=EPS) and cylinder[-1] < head['radius']):
            return None
        cone_chamfer = None
        positive = False
    else:
        if head is not stages[0] or head['count'] != stages[1]['count'] or not (
                isclose(head_lo,lo,abs_tol=EPS) and isclose(head_hi,start,abs_tol=EPS) and
                isclose(stages[1]['span'][0],end,abs_tol=EPS) and stages[1]['radius'] < cylinder[-1] < head['radius']):
            return None
        tip = stages[1]['span'][1]
        if len(slopes) != 1 or len(next(iter(slopes.values()))) != head['count'] or not (
                isclose(next(iter(slopes))[0],tip,abs_tol=EPS) and isclose(next(iter(slopes))[1],hi,abs_tol=EPS)):
            return None
        cone_chamfer = None
        if cones:
            start_ring = [c for c in circles if abs(c[axis]-lo) < EPS and c[-1] > cylinder[-1]]
            if len(cones) != head['count'] or not start_ring or not all(
                    isclose(cone[-1],tau/8,abs_tol=1e-6) for cone in cones):
                return None
            cone_chamfer = start_ring[0][-1]
        positive = True
    return {'axis': axis, 'front_positive': positive, 'center_m': center, 'ends_m': [lo, hi],
            'rings': sorted({(c[axis],c[-1]) for c in circles}), 'cylinder': (start,end,cylinder[-1]),
            'vertices': sorted(set().union(*(points for _,points in planes))), 'stages': stages,
            'tip_chamfer': (tip, hi) if positive else None,'head_chamfer_radius':cone_chamfer}


def polygon_head_dimensions(objects, part, outlines):
    from drawing_layout import paper_point

    front, side = [view.invoke('ModelToViewTransform').invoke('ArrayData') for view in objects]
    scale = side[12]
    axis = part['axis']
    _, fy0, _, _ = outlines[0]
    sx0, sy0, sx1, sy1 = outlines[1]
    plot = lambda tf,p: [v*1000 for v in paper_point(tf,p)]
    center = part['center_m']
    rows = []

    def linear(role, kind, a, b, at, override=None):
        i = 0 if kind == 'horizontal' else 1
        rows.append({'role': role, 'kind': kind, 'a': a, 'b': b, 'at': at, 'nominal': True,
                     'mm': round(abs(a[i]-b[i])/scale, 6), 'scale': scale,
                     **({'override': override} if override else {})})

    stages = part['stages']
    for index, stage in enumerate(stages):
        a,b = sorted(plot(front,p) for p in stage['width_witnesses'])
        y = fy0-19 if index == 0 and len(stages) == 2 else fy0-10 if index == 0 else fy0-9
        linear('polygon_head_flats', 'horizontal', a,b,[(a[0]+b[0])/2,y])
    axial = 0 if abs(side[axis*3]) > .999999 else 1
    radial = 1-axial
    cross = max(range(3), key=lambda i: abs(side[i*3+radial]))
    axis_kind, radial_kind = (('horizontal', 'vertical') if axial == 0 else ('vertical', 'horizontal'))
    axes = lambda x,y: [x,y] if axial == 0 else [y,x]
    bounds = ((sx0,sx1),(sy0,sy1))

    def point(station, offset):
        p = list(center)
        p[axis] = station
        p[cross] += offset
        return plot(side,p)

    def level(station, direction=None):
        pts = [plot(side,p) for p in part['vertices'] if abs(station-p[axis]) < EPS]
        pts.extend(point(station, r*sign) for x,r in part['rings'] if abs(station-x) < EPS for sign in (-1,1))
        if direction is None:
            direction = -1 if axial == 1 else 1
        return max(pts, key=lambda p: direction*p[radial])

    a,b = [level(s) for s in part['ends_m']]
    opposite = bounds[radial][0] if axial == 1 else bounds[radial][1]
    outward = -1 if axial == 1 else 1
    linear('polygon_head_length', axis_kind, a,b,axes((a[axial]+b[axial])/2,opposite+17*outward))
    lo,hi = stages[0]['span']
    a,b = level(lo),level(hi)
    linear('polygon_head_height', axis_kind, a,b,axes((a[axial]+b[axial])/2,opposite+8*outward))
    label_side = bounds[radial][1]+10 if axial == 1 else bounds[radial][0]-10
    start,end,r = part['cylinder']
    station = (start+end)/2
    a,b = point(station,-r),point(station,r)
    if len(stages) > 1:
        # Put the thin collar's diameter on its full circle in the end view.
        tf = front
        plane = list(center)
        plane[axis] = end
        c = plot(tf,plane)
        dx,dy = .8*r*scale*1000,.6*r*scale*1000
        a,b = [c[0]-dx,c[1]+dy],[c[0]+dx,c[1]-dy]
        rows.append({'role':'polygon_head_collar_diameter','kind':'diameter','a':a,'b':b,'center':c,
                     'at':[a[0]-13,a[1]+10],'mm':round(2000*r,6),'scale':scale,'nominal':True})
        a,b = level(start,-outward),level(end,-outward)
        linear('polygon_head_collar_height', axis_kind, a,b,axes((a[axial]+b[axial])/2,label_side))
    else:
        extent = min if abs(a[axial]-bounds[axial][1]) >= abs(a[axial]-bounds[axial][0]) else max
        lane = extent(bounds[axial]) + (10 if extent is max else -10)
        linear('polygon_head_pin_diameter',radial_kind,a,b,axes(lane,(a[radial]+b[radial])/2),'%%c<>')
    if chamfer := part['tip_chamfer']:
        a,b = [level(s,-outward) for s in chamfer]
        linear('polygon_head_tip_chamfer',axis_kind,a,b,axes((a[axial]+b[axial])/2,label_side),'<>×45°')
    if r := part['head_chamfer_radius']:
        p = stages[0]['vertex']
        offset = dist([p[i] for i in range(3) if i != axis], [center[i] for i in range(3) if i != axis])-r
        a,b = level(lo,-outward),level(lo+offset,-outward)
        linear('polygon_head_edge_chamfer',axis_kind,a,b,axes((a[axial]+b[axial])/2,label_side-10*outward),'<>×45°')
    return rows
