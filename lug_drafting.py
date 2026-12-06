"""Dimension a parallel-sided round-end lug on a solid rectangular base."""

from math import dist, isclose, sqrt


def base_lug(faces, limits):
    from native_shaft_evidence import axis_of
    from drawing_layout import HOLE_EPS

    if len(faces) != 12:
        return None
    planes, cylinders = [], []
    for face in faces:
        surface = face.invoke('GetSurface')
        if surface.invoke('IsPlane'):
            planes.append((face.invoke('Normal'), face.invoke('GetBox')))
        elif surface.invoke('IsCylinder'):
            cylinders.append((bool(face.invoke('FaceInSurfaceSense')), surface.invoke('CylinderParams'), face.invoke('GetBox')))
        else:
            return None
    if len(cylinders) != 2 or cylinders[0][0] == cylinders[1][0]:
        return None
    (_, rim, rim_box), (_, hole, hole_box) = sorted(cylinders)
    axis = axis_of(rim[3:6])
    if axis is None or axis_of(hole[3:6]) != axis or not 0 < hole[-1] < rim[-1]:
        return None
    radial = [i for i in range(3) if i != axis]
    if (dist([rim[i] for i in radial],[hole[i] for i in radial]) > HOLE_EPS or
            any(abs(rim_box[i]-hole_box[i]) > HOLE_EPS for i in (axis,axis+3))):
        return None
    heights = [i for i in radial if abs(rim_box[i+3]-limits[i][1]) <= HOLE_EPS and
               abs(rim_box[i+3]-rim[i]-rim[-1]) <= HOLE_EPS]
    if len(heights) != 1:
        return None
    height, = heights
    width = 3-axis-height
    close = lambda x,y: isclose(x,y,abs_tol=HOLE_EPS)
    if not close(rim[width],sum(limits[width])/2) or not close((rim_box[axis]+rim_box[axis+3])/2,sum(limits[axis])/2):
        return None
    base_lo = limits[height][0]
    mounting_planes = [b[height] for n,b in planes if abs(n[height]) > .999999 and
                       all(close(b[i],limits[i][0]) and close(b[i+3],limits[i][1]) for i in (axis,width))]
    if len(mounting_planes) != 2 or not close(min(mounting_planes),base_lo):
        return None
    base_top = max(mounting_planes)
    roots = [b for n,b in planes if abs(n[axis]) > .999999 and close(b[height],base_top) and
             close(b[height+3],limits[height][1])]
    if len(roots) != 2 or not all(close(b[width]+b[width+3],2*rim[width]) for b in roots):
        return None
    sides = sorted((n,b) for n,b in planes if abs(n[width]) > .001 and abs(n[height]) > .001 and abs(n[axis]) < 1e-6)
    if len(sides) != 2 or not close(abs(sides[0][0][width]),abs(sides[1][0][width])):
        return None
    return {'axis':axis,'height_axis':height,'width_axis':width,'limits_m':limits,'base_top_m':base_top,
            'center_m':rim[:3],'root_limits_m':(roots[0][width],roots[0][width+3]),
            'rim_radius_m':rim[-1],'hole_radius_m':hole[-1],
            'lug_limits_m':(rim_box[axis],rim_box[axis+3])}


def lug_dimensions(objects, records, model):
    from drawing_layout import paper_point

    front, side = [obj.invoke('ModelToViewTransform').invoke('ArrayData') for obj in objects]
    axis, h, w = (model[k] for k in ('axis','height_axis','width_axis'))
    limits = model['limits_m']
    base, tip = limits[h]
    top = model['base_top_m']
    root = model['root_limits_m']
    center = model['center_m']
    scale = front[12]
    u = 0 if abs(front[w*3]) > .999999 else 1
    v = 1-u
    su = 0 if abs(side[axis*3]) > .999999 else 1
    sv = 1-su
    main_bounds, side_bounds = ([r*1000 for r in row['bounds_m']] for row in records)

    def point(tf, a, z, y):
        p = list(center)
        p[axis],p[h],p[w] = a,z,y
        return [value*1000 for value in paper_point(tf,p)]

    def linear(role, i, a, b, lane):
        at = [(x+y)/2 for x,y in zip(a,b)]
        at[1-i] = lane
        return {'role':f'lug_{role}','kind':('horizontal','vertical')[i],'a':a,'b':b,'at':at,
                'mm':round(abs(a[i]-b[i])/scale,6),'scale':scale,'nominal':True}

    a = model['lug_limits_m'][1]
    # Outside dimensions start at the base; inside dimensions use the circular hole axis and lug flanks.
    p,q = sorted((point(front,a,base,y) for y in limits[w]),key=lambda p:p[u])
    t = point(front,a,tip,center[w])
    cap_side = 1 if t[v] > p[v] else -1
    bottom_lane = p[v]-cap_side*10
    rows = [linear('base_width',u,p,q,bottom_lane-10*cap_side)]
    p0,q0 = sorted((point(front,a,top,y) for y in root),key=lambda p:p[u])
    rows.append(linear('root_width',u,p0,q0,bottom_lane))
    mid = point(front,a,center[h],center[w])
    right = main_bounds[u+2] + 9
    left = main_bounds[u] - 9
    rows.append(linear('axis_from_base',v,q,mid,right))
    p_model_width = limits[w][0 if front[w*3+u]>0 else 1]
    rows.append(linear('base_thickness',v,p,point(front,a,top,p_model_width),left))
    off = model['hole_radius_m']*scale*1000/sqrt(2)
    p,q = [mid[0]-off,mid[1]+off], [mid[0]+off,mid[1]-off]
    rows.append({'role':'lug_hole_diameter','kind':'diameter','a':p,'b':q,'at':[p[0]-13,p[1]+13],
                 'center':mid,'scale':scale,'mm':round(model['hole_radius_m']*2000,6),'nominal':True,
                 'override':'<> 通'})
    # Point at the axial tip of the exposed round end, which lies on the material arc.
    rows.append({'role':'lug_round_end','kind':'radius','a':mid,'b':t,
                 'at':[t[0]+1.2*(t[0]-mid[0])+1.4*(t[1]-mid[1]),t[1]+1.2*(t[1]-mid[1])-1.4*(t[0]-mid[0])],
                 'mm':round(model['rim_radius_m']*1000,6),'scale':scale,'nominal':True})
    # The second view supplies the two widths across the base and lug.
    p,q = sorted((point(side,x,base,limits[w][0]) for x in limits[axis]),key=lambda p:p[su])
    b,c = sorted((point(side,x,top,root[0]) for x in model['lug_limits_m']),key=lambda p:p[su])
    away = -1 if b[sv] > p[sv] else 1
    low = side_bounds[sv] if away<0 else side_bounds[sv+2]
    other = side_bounds[sv+2] if away<0 else side_bounds[sv]
    rows.append(linear('base_cross',su,p,q,low+away*10))
    rows.append(linear('plate_thickness',su,b,c,other-away*9))
    axes = []
    for tf in (front,side):
        p,q = list(center),list(center)
        p[axis] = q[axis] = sum(model['lug_limits_m'])/2
        p[h],q[h] = base-.003/scale,tip+.003/scale
        axes.append(tuple([v*1000 for v in paper_point(tf,pt)] for pt in (p,q)))
    return rows, {'centerlines':axes}
