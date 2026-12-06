"""Axial sections for keyed, concentric sheaves and recessed discs."""

from math import atan2, degrees, dist, isclose

from drawing_layout import HOLE_EPS, paper_point


def keyed_disc(body, limits, bores, patterns):
    """Identify a hub keyway and concentric faces before suppressing duplicate side views."""
    axis = min(range(3), key=lambda i: limits[i][1]-limits[i][0])
    radial_axes = [i for i in range(3) if i != axis]
    spans = [(limits[i][1]-limits[i][0])/2 for i in radial_axes]
    if not isclose(*spans, abs_tol=HOLE_EPS) or limits[axis][1]-limits[axis][0] > spans[0]*1.25:
        return None
    center = [0.]*3
    for i in radial_axes:
        center[i] = sum(limits[i])/2
    od = spans[0]
    cylinders, cones, flats = [], [], []
    for face in body.invoke('GetFaces') or ():
        surface = face.invoke('GetSurface')
        bounds = face.invoke('GetBox')
        if surface.invoke('IsPlane'):
            flats.append((face.invoke('Normal'),bounds))
            continue
        if surface.invoke('IsCylinder'):
            params = surface.invoke('CylinderParams')
            output = cylinders
        elif surface.invoke('IsCone'):
            params = surface.invoke('ConeParams')
            output = cones
        else:
            return None
        if abs(params[3+axis]) < .999999:
            return None
        if any(abs(params[i]-center[i]) > HOLE_EPS for i in radial_axes):
            if output is cones or not face.invoke('FaceInSurfaceSense'):
                return None
            continue
        rims = []
        for edge in face.invoke('GetEdges') or ():
            curve = edge.invoke('GetCurve')
            if not curve.invoke('IsCircle'):
                continue
            circ = curve.invoke('CircleParams')
            if abs(circ[3+axis]) > .999999 and all(abs(circ[i]-center[i]) < HOLE_EPS for i in radial_axes):
                rims.append((circ[axis], circ[-1]))
        if len(rims) == 2:
            output.append((bool(face.invoke('FaceInSurfaceSense')), *sorted(rims)))

    bore_candidates = [row for row in cylinders if row[0] and isclose(row[1][1], row[2][1], abs_tol=HOLE_EPS)]
    if not bore_candidates:
        return None
    _, left_bore, right_bore = min(bore_candidates, key=lambda row: row[1][1])
    bore = left_bore[1]
    hub_faces = [row for row in cylinders if not row[0] and bore+HOLE_EPS < row[1][1] < od*.55]
    if not hub_faces:
        return None
    hub_radius = min(row[1][1] for row in hub_faces)
    candidates = []
    for normal, box in flats:
        radial = max(radial_axes, key=lambda i: abs(normal[i]))
        other, = (i for i in radial_axes if i != radial)
        height = box[radial]-center[radial]
        width = box[other+3]-box[other]
        if (abs(normal[radial]) > .999999 and isclose(box[radial],box[radial+3],abs_tol=HOLE_EPS)
                and bore < abs(height) < hub_radius and HOLE_EPS < width < 2*bore
                and isclose((box[other]+box[other+3])/2,center[other],abs_tol=HOLE_EPS)
                and box[axis] <= left_bore[0]+HOLE_EPS and box[axis+3] >= right_bore[0]-HOLE_EPS):
            candidates.append((radial,other,box))
    if len(candidates) != 1:
        return None
    key_axis, normal, key_floor = candidates[0]
    grooves = []
    for inside, left, right in cylinders:
        if inside or left[1] <= hub_radius or left[1] >= od-HOLE_EPS or not isclose(left[1],right[1],abs_tol=HOLE_EPS):
            continue
        start = next((a for sense,a,b in cones if not sense and dist(b,left)<HOLE_EPS and abs(a[1]-od)<HOLE_EPS), None)
        end = next((b for sense,a,b in cones if not sense and dist(a,right)<HOLE_EPS and abs(b[1]-od)<HOLE_EPS), None)
        if start and end:
            grooves.append((start,left,right,end))
    matching = [p for p in patterns if p['axis']==axis and p['quantity'] in (4,6,8)
                and p['outer_axis_offset_mm'] is not None and not p['offset_from_outer_axis']]
    pitch_faces = {f for p in matching for hole in p['hole_faces'] for f in hole}
    off_axis = [g for g in bores if any(abs(g['center_m'][i]-center[i])>HOLE_EPS for i in radial_axes)]
    if off_axis and (len(matching)!=1 or any(len(g['segments'])!=1 or g['segments'][0]['face'] not in pitch_faces
                                           for g in off_axis)):
        return None
    if not grooves and not matching:
        return None
    return {'axis':axis,'center_m':center,'cut_normal_model_axis':normal,'limits_m':limits,'outer_radius_m':od,
            'hub_radius_m':hub_radius,'bore_rims':(left_bore,right_bore),'key_axis':key_axis,'key_floor':key_floor,
            'grooves':sorted(grooves),'cylinders':cylinders,'cones':cones,'pitch_bores':off_axis}


def keyed_disc_dimensions(objects, records, target):
    views = [view.invoke('ModelToViewTransform').invoke('ArrayData') for view in objects]
    front, cut = views[0], views[-1]
    axis = target['axis']
    ax = 0 if abs(cut[3*axis])>.999999 else 1
    rad = 1-ax
    scale = cut[12]
    center = target['center_m']
    key_axis = target['key_axis']
    cross = target['cut_normal_model_axis']
    lo, hi = target['limits_m'][axis]
    od = target['outer_radius_m']
    x0,y0,x1,y1 = [v*1000 for v in records[-1]['bounds_m']]
    bounds = ((x0,x1),(y0,y1))
    pos = lambda i,along,across: [along,across] if i==0 else [across,along]

    def model_point(station, radius):
        p = list(center)
        p[axis] = station
        p[key_axis] += radius
        return p

    def plot(tf, p):
        return [v*1000 for v in paper_point(tf,p)]

    def witness(station, radius):
        return plot(cut,model_point(station,radius))

    def linear(role, a, b, along, across, override=None, i=ax):
        return {'role':role,'kind':('horizontal','vertical')[i],'a':a,'b':b,'at':pos(i,along,across),
                'scale':scale,'nominal':True,'mm':round(abs(a[i]-b[i])/scale,6),
                **({'override':override} if override else {})}

    def ring_span(role, at, radius, offset):
        a,b = witness(at,radius),witness(at,-radius)
        return linear(role,a,b,(a[rad]+b[rad])/2,offset,'%%c<>',rad)

    # Use the section's measured rim vertices for the overall size.
    rings = [a for _,p,q in (*target['cylinders'],*target['cones']) for a in (p,q)]
    a,b = (witness(station, max(r for x,r in rings if abs(x-station)<HOLE_EPS)) for station in (lo,hi))
    outside_at = next(x for sense,p,q in target['cylinders'] if not sense
                      for x,r in (p,q) if abs(r-od)<HOLE_EPS)
    rows = [linear('keyed_disc_width',a,b,(a[ax]+b[ax])/2,bounds[rad][0]-(21 if target['grooves'] else 16)),
            ring_span('keyed_disc_od',outside_at,od,bounds[ax][1]+11)]
    hub = target['hub_radius_m']
    hub_ends = sorted({p[0] for sense,a,b in target['cylinders'] if not sense
                       for p in (a,b) if abs(p[1]-hub)<HOLE_EPS})
    rows.append(ring_span('keyed_disc_hub',hub_ends[0],hub,bounds[ax][0]-10))
    hub_profile = sorted((x,r) for sense,a,b in (*target['cylinders'], *target['cones']) if not sense
                         for x,r in (a,b) if .8*hub <= r <= hub+HOLE_EPS)
    p,q = witness(*hub_profile[0]),witness(*hub_profile[-1])
    rows.append(linear('disc_hub_length',p,q,(p[ax]+q[ax])/2,witness(0,0)[rad]))
    bore = target['bore_rims'][0][1]
    station = target['bore_rims'][0][0]
    key_floor = target['key_floor']
    side = 1 if key_floor[key_axis]>center[key_axis] else -1
    bore_center = plot(front,model_point(station,0.))
    p = model_point(station,bore*.6*side)
    q = model_point(station,-bore*.6*side)
    p[cross] -= bore*.8
    q[cross] += bore*.8
    p,q = plot(front,p),plot(front,q)
    gap = (hub-bore)*scale*1000+(9 if target['grooves'] else 4.5)
    label_extension = gap/(bore*scale*2000)
    rows.append({'role':'keyed_disc_bore','kind':'diameter','a':p,'b':q,'center':bore_center,
                 'at':[q[i]+label_extension*(q[i]-p[i]) for i in (0,1)],
                 'scale':scale,'nominal':True,'mm':round(2*bore*1000,6)})
    key = model_point(station,key_floor[key_axis]-center[key_axis])
    p,q = list(key),list(key)
    p[cross],q[cross] = key_floor[cross],key_floor[cross+3]
    p,q = plot(front,p),plot(front,q)
    floor, opposite = plot(front,key),plot(front,model_point(station,-side*bore))
    width_axis = 0 if abs(front[cross*3])>.999999 else 1
    depth_axis = 1-width_axis
    key_side = 1 if floor[depth_axis] > opposite[depth_axis] else -1
    width_lane = bore_center[depth_axis]+key_side*(hub*scale*1000+(7 if target['grooves'] else 5))
    key_width = linear('keyed_disc_key_width',p,q,(p[width_axis]+q[width_axis])/2,width_lane,i=width_axis)
    if target['grooves'] and width_axis == 0:
        # The parent view's section line passes through the center of the key.
        key_width['external_text'] = True
        key_width['at'][0] = max(p[0],q[0])+7
    half_depth = (floor[depth_axis]+opposite[depth_axis])/2
    floor_dim = linear('keyed_disc_key_floor',floor,opposite,half_depth,
                       floor[width_axis]+hub*scale*1000+8,i=depth_axis)
    if target['grooves'] and depth_axis == 1:
        floor_dim['external_text'] = True
        floor_dim['at'][1] += key_side*12
    rows.extend((key_width,floor_dim))
    recesses = [row for row in target['cylinders'] if row[0] and hub < row[1][1] < od]
    for i, radius in enumerate(sorted({round(a[1], 7) for _,a,b in recesses})):
        station, r = next(a for _,a,b in recesses if abs(radius-a[1]) < HOLE_EPS)
        rows.append(ring_span('disc_recess_diameter',station,r,bounds[ax][0]-20-9*i))
    grooves = target['grooves']
    if grooves:
        rim_end = hi if abs(hi-hub_ends[-1]) > abs(lo-hub_ends[0]) else lo
        end_radius = max(r for x,r in rings if abs(x-rim_end)<HOLE_EPS)
        for i,(start,left,right,end) in enumerate(grooves):
            c = (left[0]+right[0])/2
            # Locate each groove independently from the same physical rim face.
            a,b = witness(rim_end,end_radius),witness(c,left[1])
            # The section shows the flat-bottom center between measured flanks.
            outer_edge = max(witness(rim_end, od)[rad], witness(rim_end, -od)[rad])
            rows.append(linear('pulley_groove_center',a,b,(a[ax]+b[ax])/2,outer_edge+6+6*(len(grooves)-1-i)))
        first = grooves[0]
        bottom_side = 1 if witness(*first[1])[rad] < witness(first[1][0],-first[1][1])[rad] else -1
        a,b = (witness(x,bottom_side*r) for x,r in first[1:3])
        widths = [g[2][0]-g[1][0] for g in grooves]
        angles = [degrees(atan2(l[0]-s[0],s[1]-l[1]) + atan2(e[0]-r[0],e[1]-r[1])) for s,l,r,e in grooves]
        if all(isclose(w,widths[0],abs_tol=HOLE_EPS) for w in widths) and all(isclose(t,angles[0],abs_tol=.005) for t in angles):
            label = f'{len(grooves)}×<> / {angles[0]:.3g}°'
            rows.append(linear('pulley_groove_bottom',a,b,(a[ax]+b[ax])/2,bounds[rad][0]-6,label))
        else:
            for i,(g,ang) in enumerate(zip(grooves,angles)):
                a,b = (witness(x,bottom_side*r) for x,r in g[1:3])
                rows.append(linear('pulley_groove_bottom',a,b,(a[ax]+b[ax])/2,bounds[rad][0]-6-7*i,
                                   f'<> / {ang:.3g}°'))
        rows.append(ring_span('pulley_groove_root',first[1][0],first[1][1],bounds[ax][0]-30))
        if len(recesses) == 2:
            (_, left_open, left_floor), (_, right_floor, right_open) = sorted(recesses, key=lambda row: row[1])
            inside_chamfers = [(a,b) for inside,a,b in target['cones'] if inside]
            left_mouth = next((a for a,b in inside_chamfers if dist(b,left_open)<HOLE_EPS), left_open)
            right_mouth = next((b for a,b in inside_chamfers if dist(a,right_open)<HOLE_EPS), right_open)
            p,q = witness(*left_mouth),witness(*right_mouth)
            rows.append(linear('pulley_rim_width',p,q,(p[ax]+q[ax])/2,bounds[rad][0]-13.5))
            for mouth, floor in ((left_mouth,left_floor),(right_mouth,right_floor)):
                p,q = witness(*mouth),witness(*floor)
                t = witness(floor[0], (floor[1]+hub)/2)
                rows.append(linear('disc_recess_depth',p,q,(p[ax]+q[ax])/2,t[rad]))
    elif target['pitch_bores']:
        if recesses:
            _,a,b = min(recesses, key=lambda row: row[1])
            p,q = witness(*a),witness(*b)
            rows.append(linear('disc_recess_depth',p,q,(p[ax]+q[ax])/2,bounds[rad][1]+8))
        s = target['pitch_bores'][0]['segments'][0]
        p,q = (witness(x,hub) for x in s['limits_m'])
        rows.append(linear('disc_web_thickness',p,q,(p[ax]+q[ax])/2,bounds[rad][0]-7))
        p = witness(lo, min(r for x,r in rings if abs(x-lo)<HOLE_EPS))
        q = witness(*hub_profile[0])
        t = witness(lo, (hub+od)/2)
        rows.append(linear('disc_hub_offset',p,q,(p[ax]+q[ax])/2,t[rad]))
    return rows
