"""End view and true axial profile of a circular base with one inclined boss."""

from math import acos, degrees, dist, isclose

from drawing_layout import HOLE_EPS, paper_point


def angled_boss(body):
    cylinders, planes = [], []
    for face in body.invoke('GetFaces') or ():
        surface = face.invoke('GetSurface')
        if surface.invoke('IsPlane'):
            planes.append((face.invoke('Normal'), face.invoke('GetBox')))
        elif surface.invoke('IsCylinder'):
            circles = []
            for edge in face.invoke('GetEdges') or ():
                curve = edge.invoke('GetCurve')
                if curve.invoke('IsCircle') and edge.invoke('GetStartVertex') is None:
                    circles.append(curve.invoke('CircleParams')[:3])
            cylinders.append((bool(face.invoke('FaceInSurfaceSense')), surface.invoke('CylinderParams'), circles))
        else:
            return None
    if len(cylinders) != 4:
        return None
    rings = [row for row in cylinders if len(row[2]) == 2]
    if len(rings) != 2 or len(planes) != 5:
        return None
    base, recess = sorted(rings, key=lambda row: -row[1][-1])
    if base[0] or not recess[0]:
        return None
    axis = next((i for i in range(3) if abs(base[1][i+3]) > .999999), None)
    if axis is None or abs(recess[1][axis+3]) < .999999:
        return None
    if any(abs(base[1][i]-recess[1][i]) > HOLE_EPS for i in range(3) if i != axis):
        return None
    bottom, top = sorted(p[axis] for p in base[2])
    recess_open, recess_floor = sorted(p[axis] for p in recess[2])
    if abs(bottom-recess_open) > HOLE_EPS or not bottom < recess_floor < top:
        return None
    tilted = [row for row in cylinders if row is not base and row is not recess]
    boss = next((row for row in tilted if not row[0]), None)
    hole = next((row for row in tilted if row[0]), None)
    if not boss or not hole or len(boss[2]) != 1 or len(hole[2]) != 1 or dist(boss[2][0],hole[2][0]) > HOLE_EPS:
        return None
    tip = boss[2][0]
    u = boss[1][3:6]
    if u[axis] < 0:
        u = tuple(-x for x in u)
    cut_axis = next((i for i in range(3) if i != axis and abs(u[i]) < 1e-7), None)
    hole_direction = hole[1][3:6]
    if cut_axis is None or abs(sum(x*y for x,y in zip(u,hole_direction))) < .999999 or not 0.25 < u[axis] < .985:
        return None
    if abs(tip[cut_axis]-base[1][cut_axis]) > HOLE_EPS or tip[axis] <= top or hole[1][-1] >= boss[1][-1]:
        return None
    height = (tip[axis]-top)/u[axis]
    foot = [p-height*d for p,d in zip(tip,u)]
    radial = 3-axis-cut_axis
    if not any(n[axis] > .999999 and abs(box[axis]-top) < HOLE_EPS and
               box[radial] < foot[radial] < box[radial+3] and box[cut_axis] <= foot[cut_axis] <= box[cut_axis+3]
               and 0 < box[radial+3]-box[radial] < 4*hole[1][-1] for n,box in planes):
        return None
    center = list(max(base[2], key=lambda p: p[axis]))
    return {'angled_boss': True, 'axis': axis, 'center_m': center, 'cut_normal_model_axis': cut_axis,
            'bottom_m': bottom, 'recess_floor_m': recess_floor, 'base_radius_m': base[1][-1],
            'recess_radius_m': recess[1][-1], 'boss_radius_m': boss[1][-1], 'hole_radius_m': hole[1][-1],
            'tip_m': tip, 'foot_m': foot, 'direction': u, 'height_m': height}


def angled_boss_dimensions(objects, target):
    front, tf = [view.invoke('ModelToViewTransform').invoke('ArrayData') for view in objects]
    scale = tf[12]
    axis = target['axis']
    radial = 3-axis-target['cut_normal_model_axis']
    center, foot, tip, u = (target[k] for k in ('center_m','foot_m','tip_m','direction'))
    station = 0 if abs(tf[axis*3]) > .999999 else 1
    transverse = 1-station
    at = lambda a,b: [a,b] if station == 0 else [b,a]

    def plot(point):
        return [x*1000 for x in paper_point(tf,point)]

    def rim(level, offset):
        point = list(center)
        point[axis] = level
        point[radial] += offset
        return plot(point)

    def dim(role, kind, a, b, position, override=None):
        if kind == 'aligned':
            length = dist(a,b)
        else:
            i = 0 if kind == 'horizontal' else 1
            length = abs(b[i]-a[i])
        return {'role':role,'kind':kind,'a':a,'b':b,'at':position,'scale':scale,'nominal':True,
                'mm':round(length/scale,6), **({'override':override} if override else {})}

    base = target['base_radius_m']
    recess = target['recess_radius_m']
    bottom = target['bottom_m']
    top = center[axis]
    vertical = ('horizontal','vertical')[station]
    horizontal = ('horizontal','vertical')[transverse]
    a,b = sorted((rim(bottom,-base),rim(bottom,base)), key=lambda p: p[transverse])
    p,q = sorted((rim(bottom,-recess),rim(bottom,recess)), key=lambda p: p[transverse])
    tip_p, foot_p, center_p = map(plot, (tip,foot,center))
    down = 1 if a[station]>tip_p[station] else -1
    left_model = -1 if rim(bottom,-base)[transverse] < rim(bottom,base)[transverse] else 1
    rows = [
        dim('angled_base_diameter',horizontal,a,b,at(a[station]+down*16,center_p[transverse]),'%%c<>'),
        dim('angled_recess_diameter',horizontal,p,q,at(a[station]+down*7,center_p[transverse]),'%%c<>'),
        dim('angled_base_thickness',vertical,a,rim(top,left_model*base),at((a[station]+center_p[station])/2,a[transverse]-8)),
        dim('angled_recess_depth',vertical,q,rim(target['recess_floor_m'],-left_model*recess),
            at((q[station]+rim(target['recess_floor_m'],0)[station])/2,b[transverse]+8)),
    ]

    def along(point, offset, normal=False):
        d = list(u)
        if normal:
            d[radial], d[axis] = u[axis], -u[radial]
        return [v + offset*n for v,n in zip(point,d)]

    for role, radius, extension in (('angled_boss_diameter','boss_radius_m',21.), ('angled_hole_diameter','hole_radius_m',10.)):
        r = target[radius]
        rows.append(dim(role,'aligned',plot(along(tip,-r,True)),plot(along(tip,r,True)),
                        plot(along(tip,extension/(1000*scale))), '%%c<>'))
    boss_radius = target['boss_radius_m']
    sign = 1 if plot(along(tip,boss_radius,True))[transverse] > tip_p[transverse] else -1
    rows.append(dim('angled_boss_axis_length','aligned',foot_p,tip_p,
                    plot(along(tip,sign*(boss_radius+10/(scale*1000)),True))))
    # Locate the inclined axis by its top-face center on the spacious end view.
    base_center, tip_center = ([v*1000 for v in paper_point(front, p)] for p in (center, tip))
    i = 0 if abs(front[radial*3]) > .999999 else 1
    location = [(a+b)/2 for a,b in zip(base_center,tip_center)]
    location[1-i] -= target['boss_radius_m']*scale*1000+12
    rows.append(dim('angled_boss_offset',('horizontal','vertical')[i],base_center,tip_center,location))

    reference = list(foot)
    reference[axis] += .018/scale
    a,b = plot(reference),plot(along(foot,.018/scale))
    if (a[0]-foot_p[0])*(b[1]-foot_p[1]) < (a[1]-foot_p[1])*(b[0]-foot_p[0]):
        a,b = b,a
    angular_at = [foot_p[i]+1.32*(a[i]+b[i]-2*foot_p[i]) for i in (0,1)]
    rows.append({'role':'angled_boss_slope','kind':'angle','vertex':foot_p,'a':a,'b':b,'at':angular_at,
                 'degrees':round(degrees(acos(u[axis])),6),'scale':scale,'nominal':True})
    marks = []
    for i in (0,1):
        ends = [tip_center.copy(), tip_center.copy()]
        for p,sign in zip(ends,(-1,1)):
            p[i] += sign*(target['boss_radius_m']*scale*1000+2)
        marks.append(ends)
    axes = [*marks, (plot(along(foot,-.004/scale)),plot(along(tip,.005/scale))),
            (plot(rim_point(center, axis, bottom-.003/scale)),plot(rim_point(center, axis, top+.003/scale)))]
    return rows, axes


def rim_point(center, axis, level):
    point = list(center)
    point[axis] = level
    return point
