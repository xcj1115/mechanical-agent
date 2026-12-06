"""Read a ribbed pedestal with a vertical bore and a cross-drilled port."""

from math import isclose, sqrt


def cross_bore_tee(faces, limits):
    """Match a transverse tube with a perpendicular branch sharing its bore."""
    from drawing_layout import HOLE_EPS
    from native_shaft_evidence import axis_of

    if len(faces) != 7:
        return None
    tubes = {}
    ends = []
    for face in faces:
        surface = face.invoke('GetSurface')
        box = face.invoke('GetBox')
        if surface.invoke('IsPlane'):
            axis = axis_of(face.invoke('Normal'))
            if axis is None:
                return None
            ends.append((axis, box))
        elif surface.invoke('IsCylinder'):
            p = surface.invoke('CylinderParams')
            axis = axis_of(p[3:6])
            inside = bool(face.invoke('FaceInSurfaceSense'))
            if axis is None or (axis, inside) in tubes:
                return None
            tubes[axis, inside] = (p,box)
        else:
            return None
    main, branch = 2, 1
    if sorted(axis for axis,_ in ends) != [branch,main,main] or len(tubes) != 4:
        return None
    close = lambda a,b: abs(a-b) <= HOLE_EPS
    if not all((axis, inside) in tubes for axis in (main,branch) for inside in (False,True)):
        return None
    center = [tubes[main,False][0][0], tubes[main,False][0][1], tubes[branch,False][0][2]]
    sizes = {}
    for axis in (main,branch):
        radius = []
        for inside in (False,True):
            p,box = tubes[axis,inside]
            if not (all(close(p[i],center[i]) for i in range(3) if i != axis) and
                    close(box[axis+3],limits[axis][1]) and box[axis] <= center[axis]+HOLE_EPS):
                return None
            if axis == main and not close(box[axis],limits[axis][0]):
                return None
            radius.append(p[-1])
        cap_levels = sorted(b[axis] for i,b in ends if i == axis)
        expected = limits[axis] if axis == main else limits[axis][1:]
        if not all(close(v,w) for v,w in zip(cap_levels,expected)) or radius[0] <= radius[1]:
            return None
        sizes[axis] = radius
    if not close(limits[branch][0],center[branch]-sizes[main][0]):
        return None
    return {'cross_bore_tee':True, 'axis':main, 'cut_normal_model_axis':0, 'center_m':center,
            'limits_m':limits, 'radii':(sizes[branch],sizes[main])}


def tee_dimensions(view, tee):
    from drawing_layout import paper_point

    tf = view.invoke('ModelToViewTransform').invoke('ArrayData')
    scale = tf[12]
    x0,y0,x1,y1 = (v*1000 for v in view.invoke('GetOutline'))
    cy,cz = tee['center_m'][1:]
    _, (floor, top), (lo, hi) = tee['limits_m']
    (branch_od,branch_id),(tube_od,tube_id) = tee['radii']
    p = lambda y,z: [v*1000 for v in paper_point(tf,(tee['center_m'][0],y,z))]
    dims = []

    def span(role, i, a,b, lane, diameter=False):
        at = [(a[k]+b[k])/2 for k in (0,1)]
        at[1-i] = lane
        dims.append({'role':role, 'kind':('horizontal','vertical')[i], 'a':a, 'b':b, 'at':at,
                     'mm':round(abs(a[i]-b[i])/scale,6), 'scale':scale, 'nominal':True,
                     **({'override':'%%c<>'} if diameter else {})})

    near, far = sorted((lo,hi), key=lambda z:p(cy,z)[0])
    branch_left = min((cz-branch_od, cz+branch_od), key=lambda z:p(cy,z)[0])
    span('tee_tube_length',0,p(floor,near),p(floor,far),y0-8)
    span('tee_height',1,p(floor,near),p(top,branch_left),x0-10)
    shoulder = cy+tube_od
    a,b = p(shoulder,near),p(shoulder,branch_left)
    span('tee_branch_location',0,a,b,a[1]+9)
    for i,(r1,r2) in enumerate(((branch_id,tube_id),(branch_od,tube_od))):
        span(f'tee_branch_diameter_{i}',0,p(top,cz-r1),p(top,cz+r1),y1+7+i*9,True)
        span(f'tee_tube_diameter_{i}',1,p(cy-r2,far),p(cy+r2,far),x1+7+i*9,True)
    return dims


def tee_centerlines(view, tee):
    from drawing_layout import paper_point

    tf = view.invoke('ModelToViewTransform').invoke('ArrayData')
    x,y,z = tee['center_m']
    _, (floor,top), (left,right) = tee['limits_m']
    project = lambda p: [v*1000 for v in paper_point(tf, p)]
    a,b = sorted(project(p) for p in ((x,y,left),(x,y,right)))
    c,d = sorted((project(p) for p in ((x,floor,z),(x,top,z))), key=lambda p:p[1])
    return [([a[0]-4,a[1]],[b[0]+4,b[1]]), ([c[0],c[1]-4],[d[0],d[1]+4])]


def pedestal_centerlines(objects, target):
    from drawing_layout import paper_point

    front, top = objects[:2]
    x, floor, z = target['center_m']
    project = lambda view, p: [v*1000 for v in paper_point(view.invoke('ModelToViewTransform').invoke('ArrayData'), p)]
    fx, floor_y = project(front, (x,floor,z))
    _, slot_y = project(front, (x,target['slot_bottom'],z))
    _, y_top = project(front, (x,target['limits_m'][1][1],z))
    tx, _ = project(top, (x,floor,z))
    _, ty0, _, ty1 = (v*1000 for v in top.invoke('GetOutline'))
    # Keep the axial symmetry visible while leaving a gap for the slot width below its edge.
    return [([fx,slot_y],[fx,y_top+4]), ([fx,floor_y-2],[fx,slot_y-12]), ([tx,ty0],[tx,ty1])]


def cross_bore_pedestal(body, limits, bores):
    from drawing_layout import HOLE_EPS
    from native_shaft_evidence import axis_of

    if len(bores) != 2 or not all(group['axis'] == 1 and len(group['segments']) == 1 for group in bores):
        return None
    segments = [group['segments'][0] for group in bores]
    floor = limits[1][0]
    mount = sorted((group['center_m'],seg['radius_m']) for group,seg in zip(bores,segments))
    if segments[0]['limits_m'] != segments[1]['limits_m'] or not isclose(segments[0]['limits_m'][0],floor,abs_tol=HOLE_EPS):
        return None
    base = segments[0]['limits_m'][1]
    cylinders, planes = [], []
    for face in body.invoke('GetFaces') or ():
        surface = face.invoke('GetSurface')
        if surface.invoke('IsPlane'):
            planes.append((face.invoke('Normal'),face.invoke('GetBox')))
            continue
        if not surface.invoke('IsCylinder'):
            return None
        params = surface.invoke('CylinderParams')
        cylinders.append((axis_of(params[3:6]),bool(face.invoke('FaceInSurfaceSense')),params,face.invoke('GetBox')))
    axial = [c for c in cylinders if c[0] == 1 and c[1] and c[3][4] > base+HOLE_EPS]
    cross = [c for c in cylinders if c[0] == 2 and c[1]]
    if len(axial) != 1 or len(cross) != 1:
        return None
    _,_,main, main_box = axial[0]
    _,_,port, port_box = cross[0]
    outer = [c for c in cylinders if c[0] == 1 and not c[1] and c[3][4] > base+HOLE_EPS]
    if len(outer) != 1:
        return None
    _,_,rim,rim_box = outer[0]
    close = lambda a,b: isclose(a,b,abs_tol=HOLE_EPS)
    if not (close(main[0],port[0]) and close(main[0],rim[0]) and close(main[2],rim[2]) and
            close(main_box[1],floor) and close(main_box[4],limits[1][1]) and close(rim_box[1],base) and
            close(port_box[2],limits[2][0]) and port_box[5] < main[2] and
            port_box[5] >= main[2]-main[-1]-HOLE_EPS and
            close(mount[0][0][2],mount[1][0][2]) and close(mount[0][1],mount[1][1])):
        return None
    slot_x = sorted(b[0] for n,b in planes if abs(n[0]) > .999999 and close(b[4],rim_box[4]) and
                    base < b[1] < b[4] and abs(b[0]-main[0]) < main[-1])
    if len(slot_x) != 2:
        return None
    x0,x1 = slot_x
    step = rim_box[4]
    bottom = next(b[1] for n,b in planes if abs(n[0]) > .999999 and close(b[0],x0) and close(b[4],step))
    # The back face and the cylinder intersection are both represented in the center section.
    radii = {round(c[2][-1],8) for c in cylinders if c[0] == 1 and c[3][4] <= base+HOLE_EPS and not c[1]}
    if len(radii) != 1:
        return None
    arcs = [(c[2][:3], c[3]) for c in cylinders if c[0] == 1 and c[3][4] <= base+HOLE_EPS and not c[1]]
    inside = [(c[2][:3],c[2][-1],c[3]) for c in cylinders if c[0] == 1 and c[1] and
              close(c[3][4],base) and c[2][-1] < mount[0][1]]
    if len(inside) != 2 or not close(inside[0][1],inside[1][1]):
        return None
    corner, = radii
    corner_center, corner_box = max(arcs,key=lambda row:row[0][2])
    corner_edge = list(corner_center)
    for i in (0,2):
        sign = 1 if corner_box[i+3]-corner_center[i] > corner_center[i]-corner_box[i] else -1
        corner_edge[i] += sign*corner/sqrt(2)
    fillet_center, fillet_radius, fillet_box = min(inside,key=lambda row:row[0][0])
    fillet_edge = list(fillet_center)
    for i in (0,2):
        sign = 1 if fillet_box[i+3]-fillet_center[i] > fillet_center[i]-fillet_box[i] else -1
        fillet_edge[i] += sign*fillet_radius/sqrt(2)
    shoulder = min(origin[2]-r for origin,r,_ in inside)
    necks = [b for n,b in planes if abs(n[0]) > .999999 and close(b[1],floor) and close(b[4],base)
             and b[2] > shoulder and close(b[5],limits[2][1]-corner)]
    ribs = [b for n,b in planes if abs(n[0]) > HOLE_EPS and n[1] > HOLE_EPS and abs(n[2]) < HOLE_EPS
            and close(b[1],base) and b[4] < bottom and b[2] < main[2] < b[5]]
    rib_geometry = None
    if len(necks) == len(ribs) == 2:
        lhs, rhs = sorted(ribs, key=lambda b:b[0])
        if all(close(lhs[i], rhs[i]) for i in (1,2,4,5)) and close(lhs[0]+rhs[3],2*main[0]):
            # At the planar wall the measured rib plane is truncated by the round boss.
            contact_y = None
            for face in body.invoke('GetFaces') or ():
                if not face.invoke('GetSurface').invoke('IsPlane'):
                    continue
                n = face.invoke('Normal')
                if n[0] < HOLE_EPS or n[1] < HOLE_EPS or abs(n[2]) > HOLE_EPS:
                    continue
                for edge in face.invoke('GetEdges') or ():
                    for endpoint in ('GetStartVertex', 'GetEndVertex'):
                        if vertex := edge.invoke(endpoint):
                            x,y,z = vertex.invoke('GetPoint')
                            if close(x,main[0]+rim[-1]) and close(z,rhs[2]) and y > base:
                                contact_y = y
            if contact_y is not None:
                rib_geometry = {'toes':(lhs[0],rhs[3]), 'z':(rhs[2],rhs[5]), 'contact_y':contact_y,
                                'neck':[(b[0],b[5]) for b in necks], 'shoulder_z':shoulder}
    return {'cross_bore_pedestal':True,'axis':1,'cut_normal_model_axis':0,'center_m':[main[0],floor,main[2]],
            'limits_m':limits,'main_radius':main[-1],'rim_radius':rim[-1],'port_radius':port[-1],
            'base_top':base,'step':step,'slot_bottom':bottom,'slot_x':(x0,x1),'mount':mount,
            'port_center':[port[0],port[1],port_box[2]], 'base_corner':[corner_center,corner_edge,corner,len(arcs)],
            'base_fillet':[fillet_center,fillet_edge,fillet_radius,len(inside)], 'rib_geometry':rib_geometry}


def pedestal_dimensions(objects, records, target):
    from drawing_layout import paper_point

    front, top, cut = [v.invoke('ModelToViewTransform').invoke('ArrayData') for v in objects]
    plot = lambda tf,p: [x*1000 for x in paper_point(tf,p)]
    bounds = [[x*1000 for x in row['bounds_m']] for row in records]
    center = target['center_m']
    limits = target['limits_m']
    base, step, bottom = (target[k] for k in ('base_top','step','slot_bottom'))
    height = limits[1][1]
    scale = cut[12]
    rows = []

    def dim(role, i, a, b, lane, *, label=None, center_witness=False):
        at = [(x+y)/2 for x,y in zip(a,b)]
        at[1-i] = lane
        rows.append({'role':f'pedestal_{role}','kind':('horizontal','vertical')[i],'a':a,'b':b,'at':at,
                     'mm':round(abs(a[i]-b[i])/scale,6),'scale':scale,'nominal':True,
                     **({'override':label} if label else {}),**({'center_witness':True} if center_witness else {})})

    def rim(role, tf, p, radius, angle, label=None):
        from math import cos, radians, sin

        c = plot(tf,p)
        u,v = cos(radians(angle)),sin(radians(angle))
        a,b = ([c[0]+sign*u*radius*scale*1000,c[1]+sign*v*radius*scale*1000] for sign in (1,-1))
        rows.append({'role':f'pedestal_{role}','kind':'diameter','a':a,'b':b,'center':c,
                     'at':[a[0]+u*26,a[1]+v*26],'scale':scale,'mm':round(radius*2000,6),'nominal':True,
                     **({'override':label} if label else {})})

    # Front view: width, height and the interrupted slot. Start the dimensions on actual solid edges.
    back = limits[2][0]
    a,b = sorted(plot(front,(x,center[1],back)) for x in limits[0])
    rib = target['rib_geometry']
    dim('base_width',0,a,b,bounds[0][1]-(21 if rib else 7))
    extreme = lambda x,y: plot(front,(x,y,back))
    p = min(limits[0],key=lambda x:extreme(x,center[1])[0])
    side = 1 if front[0] > 0 else -1
    lane = a[0]-18
    outer = target['rim_radius']
    dim('height',1,extreme(p,center[1]),extreme(center[0]-side*outer,height),lane)
    dim('base_thickness',1,extreme(p,center[1]),extreme(p,base),lane+8)
    x0,x1 = target['slot_x']
    reach = sqrt(outer**2-(x1-center[0])**2)
    slot_z = center[2]+reach
    p,q = sorted(plot(front,(x,bottom,slot_z)) for x in (x0,x1))
    dim('slot_width',0,p,q,p[1]-7)
    p = plot(front,(x1,bottom,slot_z))
    q = plot(front,(x1,step,slot_z))
    dim('slot_depth',1,p,q,p[0]+9)

    # Top view: derive the mount spacing from two complete hole centers, no coordinate table needed.
    (m1,r),(m2,_) = target['mount']
    p,q = sorted((plot(top,m1),plot(top,m2)))
    dim('mount_spacing',0,p,q,bounds[1][1]-17,center_witness=True)
    rim('mount_diameter',top,m1,r,206,'2×<> 通')
    p = plot(top,m1)
    q = plot(top,(limits[0][0],center[1],back))
    dim('mount_from_back',1,q,p,bounds[1][0]-9,center_witness=True)
    p,q = [plot(top,(center[0],center[1],z)) for z in limits[2]]
    dim('base_depth',1,p,q,bounds[1][2]+15)
    if rib:
        p,q = sorted(plot(front,(x,center[1],z)) for x,z in rib['neck'])
        dim('base_neck_width',0,p,q,bounds[0][1]-5)
        p,q = sorted(plot(front,(x,base,rib['z'][0])) for x in rib['toes'])
        dim('rib_span',0,p,q,bounds[0][1]-13)
        a = max(plot(front,(x,center[1],back)) for x in limits[0])
        b = max(plot(front,(center[0]+sign*outer,rib['contact_y'],rib['z'][0])) for sign in (-1,1))
        dim('rib_height',1,a,b,a[0]+9)

        p = min(plot(top,(x,base,back)) for x in limits[0])
        b = min(plot(top,(center[0]+sign*outer,base,back)) for sign in (-1,1))
        dim('base_lateral_offset',0,p,b,bounds[1][3]-2)
        # Use the right-hand toe as the thickness witness and set it back from the rear face.
        toe = max(rib['toes'], key=lambda x:plot(top,(x,base,back))[0])
        p,q = (plot(top,(toe,base,z)) for z in rib['z'])
        dim('rib_thickness',1,p,q,p[0]+16,label='2×<>')
        dim('rib_from_back',1,plot(top,(toe,base,back)),p,p[0]+16)
        a = max(plot(top,(x,base,back)) for x in limits[0])
        bx = target['base_fillet'][0][0]
        b = max(plot(top,(x,base,rib['shoulder_z'])) for x in (bx,2*center[0]-bx))
        dim('base_shoulder_depth',1,a,b,bounds[1][2]+6)
    for role in ('base_corner','base_fillet'):
        origin, edge, radius, count = target[role]
        a,b = plot(top,origin),plot(top,edge)
        if role == 'base_corner':
            label = [b[0]+(20 if b[0]>a[0] else -20),b[1]+(20 if b[1]>a[1] else -20)]
        else:
            label = [b[0]+12,b[1]-9]
        rows.append({'role':f'pedestal_{role}','kind':'radius','a':a,'b':b,'at':label,'scale':scale,
                     'mm':round(radius*1000,6),'nominal':True,'override':f'{count}×<>'})

    # Right-hand center section: a diameter across the main bore and the height of the radial port.
    axes = (0,1) if abs(cut[2*3]) > .999999 else (1,0)
    radial, axial = axes
    def pt(y,z):
        return plot(cut,(center[0],y,z))
    rr = target['main_radius']
    p,q = (pt(center[1],center[2]+sign*rr) for sign in (-1,1))
    lane = min(p[axial],q[axial])-9 if pt(height,back)[axial] > p[axial] else max(p[axial],q[axial])+9
    dim('main_bore_diameter',radial,p,q,lane,label='%%c<>')
    port = target['port_center']
    rr = target['port_radius']
    p,q = pt(port[1]-rr,back),pt(port[1]+rr,back)
    face = pt(port[1],back)
    left_or_right = -1 if pt(port[1],center[2])[radial]>face[radial] else 1
    dim('cross_bore_diameter',axial,p,q,face[radial]+left_or_right*20,label='%%c<>')
    dim('cross_bore_height',axial,pt(center[1],back),face,face[radial]+left_or_right*9,center_witness=True)
    a,b = pt(step,center[2]),pt(height,center[2])
    dim('upper_step',axial,a,b,b[radial]-left_or_right*(outer*scale*1000+14))
    if rib:
        a,b = pt(height,back),pt(height,center[2])
        dim('main_axis_from_back',radial,a,b,b[axial]+10)
    # Aim at the half-round away from the central slot and the mounting holes.
    a = plot(top,center)
    x = center[0]+side*outer/sqrt(2)
    b = plot(top,(x,base,center[2]+outer/sqrt(2)))
    rows.append({'role':'pedestal_raised_radius', 'kind':'radius', 'a':a, 'b':b,
                 'at':[b[0]+11,b[1]-11], 'scale':scale, 'mm':round(outer*1000,6), 'nominal':True})
    return rows
