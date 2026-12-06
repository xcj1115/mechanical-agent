"""Face and thickness views of a shallow faceted insert in a circular rim."""

from math import cos, dist, isclose, radians, sin, sqrt


def thin_emblem(bodies):
    from drawing_layout import HOLE_EPS, extremes
    from native_shaft_evidence import axis_of

    if len(bodies) != 2:
        return None
    lists = [list(body.invoke('GetFaces') or ()) for body in bodies]
    rings = [rows for rows in lists if len(rows) == 3]
    inserts = [rows for rows in lists if len(rows) == 7]
    if len(rings) != 1 or len(inserts) != 1:
        return None
    rim, insert = rings[0], inserts[0]
    if not all(f.invoke('GetSurface').invoke('IsPlane') for f in insert):
        return None
    cones = [(f, f.invoke('GetSurface')) for f in rim if f.invoke('GetSurface').invoke('IsCone')]
    if len(cones) != 2 or sum(f.invoke('GetSurface').invoke('IsPlane') for f in rim) != 1:
        return None
    cones.sort(key=lambda row: bool(row[0].invoke('FaceInSurfaceSense')))
    if cones[0][0].invoke('FaceInSurfaceSense') or not cones[1][0].invoke('FaceInSurfaceSense'):
        return None
    params = [f.invoke('ConeParams') for _,f in cones]
    axis = axis_of(params[0][3:6])
    if axis is None or axis_of(params[1][3:6]) != axis:
        return None
    stations = []
    for face,_ in cones:
        levels = set()
        for edge in face.invoke('GetEdges') or ():
            curve = edge.invoke('GetCurve')
            if curve.invoke('IsCircle'):
                circ = curve.invoke('CircleParams')
                if any(abs(circ[i]-params[0][i]) > HOLE_EPS for i in range(3) if i != axis):
                    return None
                levels.add((round(circ[axis],9),round(circ[-1],9)))
        if len(levels) != 2:
            return None
        stations.append(sorted(levels))
    outer, inner = stations
    lo,rim_radius = outer[0]
    hi,joint = outer[1]
    if not (lo < hi and rim_radius > joint > inner[0][1] and outer[1] == inner[1] and inner[0][0] == lo):
        return None
    rim_body = bodies[lists.index(rim)]
    insert_body = bodies[lists.index(insert)]
    limits = extremes(rim_body)
    z0,z1 = extremes(insert_body)[axis]
    if not isclose(z0,lo,abs_tol=HOLE_EPS) or not isclose(z1,hi,abs_tol=HOLE_EPS):
        return None
    points = set()
    for face in insert:
        for edge in face.invoke('GetEdges') or ():
            for attr in ('GetStartVertex','GetEndVertex'):
                if vertex := edge.invoke(attr):
                    points.add(tuple(round(v,9) for v in vertex.invoke('GetPoint')))
    center = list(params[0][:3])
    center[axis] = lo
    axes = [i for i in range(3) if i != axis]
    radial = lambda p: dist([p[i] for i in axes],[center[i] for i in axes])
    ends = [p for p in points if isclose(radial(p),inner[0][1],abs_tol=HOLE_EPS)]
    roots = [p for p in points if p[axis] == lo and radial(p) < inner[0][1]-HOLE_EPS]
    if len(ends) != 3 or len(roots) != 3 or not all(isclose(radial(roots[0]),radial(p),abs_tol=HOLE_EPS) for p in roots):
        return None
    for vertices in (ends,roots):
        length = sqrt(3)*radial(vertices[0])
        if not all(isclose(dist(a,b),length,abs_tol=HOLE_EPS) for a,b in zip(vertices,(*vertices[1:],vertices[0]))):
            return None
    # A triangular insert with a single raised central point needs only one thickness projection.
    apex = [p for p in points if p[axis] > lo and radial(p) < HOLE_EPS]
    if len(apex) != 1 or len(points) != 7 or not isclose(apex[0][axis],hi,abs_tol=HOLE_EPS):
        return None
    return {'axis':axis,'limits_m':limits,'center':center,'outer':outer,'inner':inner,'ends':ends,'roots':roots}


def emblem_dimensions(objects, records, emblem):
    from drawing_layout import paper_point

    front, side = [v.invoke('ModelToViewTransform').invoke('ArrayData') for v in objects]
    plot = lambda tf,p: [x*1000 for x in paper_point(tf,p)]
    model_center = emblem['center']
    center = plot(front,model_center)
    scale = front[12]
    axis = emblem['axis']
    outer, inner = emblem['outer'], emblem['inner']
    front_rows = []

    def diameter(role, radius, angle):
        rr = radius*scale*1000
        u,v = cos(radians(angle)),sin(radians(angle))
        a,b = ([center[0]+sign*u*rr,center[1]+sign*v*rr] for sign in (1,-1))
        at = [a[0]+13*u,a[1]+13*v]
        return {'role':f'emblem_{role}','kind':'diameter','a':a,'b':b,'at':at,'center':center,
                'mm':round(2000*radius,6),'scale':scale,'nominal':True}

    front_rows.append(diameter('rim_id',inner[0][1],28))
    c0 = plot(side,model_center)
    p = list(model_center)
    p[axis] = outer[1][0]
    c1 = plot(side,p)
    direction = 0 if abs(side[axis*3]) > .999999 else 1
    length = 1-direction
    a,b = c0.copy(),c1.copy()
    a[length] -= outer[0][1]*scale*1000
    b[length] -= outer[1][1]*scale*1000
    pt = [(x+y)/2 for x,y in zip(a,b)]
    pt[length] = min(a[length],b[length])-10
    front_rows.append({'role':'emblem_height','kind':('horizontal','vertical')[direction],'a':a,'b':b,'at':pt,
                       'mm':round(abs(c1[direction]-c0[direction])/scale,6),'scale':scale,'nominal':True})
    for role, projected, radius, offset in (('rim_od',c0,outer[0][1],24),('rim_joint_diameter',c1,outer[1][1],10)):
        a,b = projected.copy(),projected.copy()
        a[length] -= radius*scale*1000
        b[length] += radius*scale*1000
        at = projected.copy()
        at[direction] += offset if c1[direction] < c0[direction] else -offset
        front_rows.append({'role':f'emblem_{role}','kind':('horizontal','vertical')[length],
                           'a':a,'b':b,'at':at,'scale':scale,'nominal':True,'override':'%%c<>',
                           'mm':round(2000*radius,6)})
    a,b = sorted((plot(front,p) for p in sorted(emblem['roots'],key=lambda p:plot(front,p)[1])[:2]))
    at = [(a[0]+b[0])/2,a[1]-12]
    front_rows.append({'role':'emblem_arm_width','kind':'horizontal','a':a,'b':b,
                       'at':at,'mm':round(abs(a[0]-b[0])/scale,6),'scale':scale,'nominal':True,'override':'3×<>'})
    return front_rows
