"""Drive, solve, and read back the sketch geometry used by reconstructed parts."""
from __future__ import annotations

from contextlib import contextmanager
from math import dist, isclose

import pythoncom
from win32com.client import VARIANT

from native_sw import features, require

SOLVED = 3  # swConstrainedStatus_e.swFullyConstrained
INPUT_DIM_VALUE = 10  # swUserPreferenceToggle_e.swInputDimValOnCreate
GEOMETRY_TOL_M = 2e-8
# ModelToSketchTransform of the template's Front, Top and Right planes.
# On Top, sketch (x, y) is model (X, -Z). On Right, sketch (x, y) is model (-Z, Y).
PLANE_TRANSFORMS = {0: (1., 0., 0., 0., 1., 0., 0., 0., 1., 0., 0., 0., 1.),
                    1: (1., 0., 0., 0., 0., 1., 0., -1., 0., 0., 0., 0., 1.),
                    2: (0., 0., 1., 0., 1., 0., -1., 0., 0., 0., 0., 0., 1.)}


@contextmanager
def dimension_input(app):
    old = bool(app.invoke('GetUserPreferenceToggle', INPUT_DIM_VALUE))
    if old:
        require(app.invoke('SetUserPreferenceToggle', INPUT_DIM_VALUE, False), '不能临时关闭输入尺寸对话框。')
    try:
        yield
    finally:
        if old:
            require(app.invoke('SetUserPreferenceToggle', INPUT_DIM_VALUE, True), '未恢复 SolidWorks 的尺寸输入偏好。')


def xyz(point):
    return tuple(point.invoke(key) for key in 'XYZ')


def template_origin(doc):
    origin = None
    for feat in features(doc):
        if feat.invoke('GetTypeName2') == 'OriginProfileFeature':
            origin = feat
            break
    require(origin is not None, '零件模板缺少原点特征。')
    doc.invoke('ClearSelection2', True, returns=False)
    ext = doc.invoke('Extension')
    require(ext.invoke('SelectByID2', 'Point1@'+origin.invoke('Name'), 'EXTSKETCHPOINT', 0., 0., 0.,
                       False, 0, VARIANT(pythoncom.VT_DISPATCH, None), 0), '不能选中零件原点。')
    point = doc.invoke('SelectionManager').invoke('GetSelectedObject6', 1, -1)
    require(point is not None and dist(xyz(point), (0., 0., 0.)) < 1e-12, '读取到的基准点不是零件原点。')
    return point


def select(doc, *objects):
    doc.invoke('ClearSelection2', True, returns=False)
    data = doc.invoke('SelectionManager').invoke('CreateSelectData')
    for i, obj in enumerate(objects):
        require(obj.invoke('Select4', bool(i), data.dispatch), '不能选择草图基准或待约束点。')


def add_constraint(doc, name, *objects):
    select(doc, *objects)
    doc.invoke('SketchAddConstraints', name, returns=False)


def add_origin_dimensions(doc, anchor, origin):
    x, y, _ = xyz(anchor)
    for method, xx, yy, expected in (('AddHorizontalDimension2', x/2, -.008, abs(x)),
                                     ('AddVerticalDimension2', -.008, y/2, abs(y))):
        select(doc, origin, anchor)
        display = doc.invoke(method, xx, yy, 0.)
        dim = display.invoke('GetDimension2', 0) if display else None
        require(dim is not None and dim.invoke('DrivenState') == 2 and
                isclose(dim.invoke('SystemValue'), expected, abs_tol=GEOMETRY_TOL_M), '孔位基准驱动尺寸未正确建立。')


def solve(doc, manager, sketch, segments, family, name, plane=0, drive=None):
    transform = sketch.invoke('ModelToSketchTransform').invoke('ArrayData')
    require(plane in PLANE_TRANSFORMS and all(isclose(x, y, abs_tol=1e-10) for x, y in
                                              zip(transform[:13], PLANE_TRANSFORMS[plane], strict=True)),
            '选中的建模基准与图纸 XY、毫米坐标的映射不一致。')
    origin = template_origin(doc)
    if family == 'ring_path':
        *loop, axis = segments
        for entity, following in zip(loop, loop[1:] + loop[:1]):
            ends = [entity.invoke(m) for m in ('GetStartPoint2', 'GetEndPoint2')]
            starts = [following.invoke(m) for m in ('GetStartPoint2', 'GetEndPoint2')]
            gap, a, b = min(((dist(xyz(p), xyz(q)), p, q) for p in ends for q in starts), key=lambda row: row[0])
            require(gap <= GEOMETRY_TOL_M, '回转截面草图端点不闭合。')
            add_constraint(doc, 'sgMERGEPOINTS', a, b)
        p_start, p_end = axis.invoke('GetStartPoint2'), axis.invoke('GetEndPoint2')
        sx, sy, _ = xyz(p_start)
        ex, ey, _ = xyz(p_end)
        if abs(sy - ey) <= 1e-9:
            add_constraint(doc, 'sgCOINCIDENT', p_start, origin)
            add_constraint(doc, 'sgHORIZONTAL2D', axis)
        elif abs(sx - ex) <= 1e-9:
            add_constraint(doc, 'sgCOINCIDENT', p_start, origin)
            add_constraint(doc, 'sgVERTICAL2D', axis)
        else:
            add_constraint(doc, 'sgCOINCIDENT', origin, axis)
        if drive:
            drive(doc, loop, axis, origin)
        if sketch.invoke('GetConstrainedStatus') != SOLVED:
            doc.invoke('ClearSelection2', True, returns=False)
            manager.invoke('FullyDefineSketch', True, True, 2 | 4 | 8, True, 1, origin.dispatch, 1, origin.dispatch, 1, 1)
        require(sketch.invoke('GetConstrainedStatus') == SOLVED, f'草图「{name}」未完全定义，停止生成模型。')
        return
    if family == 'concentric_circles':
        for circle in segments:
            center = circle.invoke('GetCenterPoint2')
            add_constraint(doc, 'sgCOINCIDENT', center, origin)
            select(doc, circle)
            radius = circle.invoke('GetRadius')
            display = doc.invoke('AddDimension2', radius+.008, radius+.008, 0.)
            dim = display.invoke('GetDimension2', 0) if display else None
            require(dim is not None and dim.invoke('DrivenState') == 2, '圆环的驱动直径未建立。')
        require(sketch.invoke('GetConstrainedStatus') == SOLVED, f'草图「{name}」未完全定义。')
        return
    if family == 'cross_hole':
        circle, = segments
        center = circle.invoke('GetCenterPoint2')
        cx, _, _ = xyz(center)
        radius = circle.invoke('GetRadius')
        add_constraint(doc, 'sgHORIZONTALPOINTS2D', center, origin)
        select(doc, origin, center)
        display_x = doc.invoke('AddHorizontalDimension2', cx / 2, -.010, 0.)
        dim_x = display_x.invoke('GetDimension2', 0) if display_x else None
        require(dim_x is not None and dim_x.invoke('DrivenState') == 2, '横向孔轴向定位尺寸未建立。')
        select(doc, circle)
        display_d = doc.invoke('AddDimension2', cx + radius + .006, radius + .006, 0.)
        dim_d = display_d.invoke('GetDimension2', 0) if display_d else None
        require(dim_d is not None and dim_d.invoke('DrivenState') == 2, '横向孔直径驱动尺寸未建立。')
        require(sketch.invoke('GetConstrainedStatus') == SOLVED, f'草图「{name}」未完全定义。')
        return
    if family == 'eccentric_circle':
        circle, = segments
        center = circle.invoke('GetCenterPoint2')
        cx, cy, _ = xyz(center)
        radius = circle.invoke('GetRadius')
        add_origin_dimensions(doc, center, origin)
        select(doc, circle)
        display_d = doc.invoke('AddDimension2', cx + radius + .008, cy + radius + .008, 0.)
        dim_d = display_d.invoke('GetDimension2', 0) if display_d else None
        require(dim_d is not None and dim_d.invoke('DrivenState') == 2, '偏心圆弧切槽的直径驱动尺寸未建立。')
        require(sketch.invoke('GetConstrainedStatus') == SOLVED, f'草图「{name}」未完全定义。')
        return
    if family == 'bolt_holes':
        first = segments[0]
        for idx, circle in enumerate(segments):
            center = circle.invoke('GetCenterPoint2')
            cx, cy, _ = xyz(center)
            if abs(cx) < 1e-9:
                add_constraint(doc, 'sgVERTICALPOINTS2D', center, origin)
                select(doc, origin, center)
                disp = doc.invoke('AddVerticalDimension2', -.012, cy / 2, 0.)
                dim = disp.invoke('GetDimension2', 0) if disp else None
                require(dim is not None and dim.invoke('DrivenState') == 2, '螺栓孔竖向定位尺寸未建立。')
            elif abs(cy) < 1e-9:
                add_constraint(doc, 'sgHORIZONTALPOINTS2D', center, origin)
                select(doc, origin, center)
                disp = doc.invoke('AddHorizontalDimension2', cx / 2, -.012, 0.)
                dim = disp.invoke('GetDimension2', 0) if disp else None
                require(dim is not None and dim.invoke('DrivenState') == 2, '螺栓孔水平定位尺寸未建立。')
            else:
                add_origin_dimensions(doc, center, origin)
            if idx == 0:
                r = circle.invoke('GetRadius')
                select(doc, circle)
                disp = doc.invoke('AddDimension2', cx + r + .008, cy + r + .008, 0.)
                dim = disp.invoke('GetDimension2', 0) if disp else None
                require(dim is not None and dim.invoke('DrivenState') == 2, '螺栓孔直径驱动尺寸未建立。')
            else:
                add_constraint(doc, 'sgSAMELENGTH', first, circle)
        require(sketch.invoke('GetConstrainedStatus') == SOLVED, f'草图「{name}」未完全定义。')
        return
    if family in ('profile', 'path', 'slot', 'perforated_profile'):
        if family == 'perforated_profile':
            segments = [entity for entity in segments if entity.invoke('GetType') == 0]
        for line, next_line in zip(segments, segments[1:] + segments[:1]):
            end, next_start = line.invoke('GetEndPoint2'), next_line.invoke('GetStartPoint2')
            if end.dispatch != next_start.dispatch:
                require(dist(xyz(end), xyz(next_start)) <= GEOMETRY_TOL_M, '轮廓草图端点不闭合。')
                add_constraint(doc, 'sgMERGEPOINTS', end, next_start)
        pts = [line.invoke('GetStartPoint2') for line in segments]
        zero = next((p for p in pts if dist(xyz(p), (0.,0.,0.)) < 1e-11), None)
        if family == 'slot':
            for line in segments[::2]:
                add_constraint(doc, 'sgHORIZONTAL2D', line)
            for entity, following in zip(segments, segments[1:] + segments[:1]):
                add_constraint(doc, 'sgTANGENT', entity, following)
            right, left = (arc.invoke('GetCenterPoint2') for arc in segments[1::2])
            add_constraint(doc, 'sgHORIZONTALPOINTS2D', left, origin)
            lx, rx = xyz(left)[0], xyz(right)[0]
            for points, position in (((origin, left), lx/2), ((left, right), (lx+rx)/2)):
                select(doc, *points)
                require(doc.invoke('AddHorizontalDimension2', position, -.013, 0.) is not None,
                        '键槽的轴向尺寸未建立。')
            select(doc, segments[1])
            require(doc.invoke('AddDimension2', rx+.008, .009, 0.) is not None and
                    sketch.invoke('GetConstrainedStatus') == SOLVED, '键槽草图未完全定义。')
            return
        elif zero:
            add_constraint(doc, 'sgCOINCIDENT', zero, origin)
        elif drive is not None:
            drive(doc, segments, origin)
        else:
            add_constraint(doc, 'sgVERTICALPOINTS2D', min(pts, key=lambda p: xyz(p)[:2]), origin)
            add_constraint(doc, 'sgHORIZONTALPOINTS2D', min(pts, key=lambda p: xyz(p)[:2][::-1]), origin)
        relation_mask = 2 | 4  # Horizontal & vertical where the source entities establish them.
        if family == 'perforated_profile':
            relation_mask |= 1  # Equal diameters where the source geometry supports them.
        if family == 'path':
            relation_mask |= 8  # Tangency in the rounded profile.
    else:
        points = [curve.invoke('GetCenterPoint2') for curve in segments]
        add_origin_dimensions(doc, min(points, key=lambda p: xyz(p)[:2][::-1]), origin)
        relation_mask = 1 | 2 | 4  # Equal diameter and shared axes only when the sketch geometry supports them.
    if sketch.invoke('GetConstrainedStatus') != SOLVED:
        doc.invoke('ClearSelection2', True, returns=False)
        manager.invoke('FullyDefineSketch', True, True, relation_mask, True, 1, origin.dispatch, 1, origin.dispatch, 1, 1)
    require(sketch.invoke('GetConstrainedStatus') == SOLVED, f'草图「{name}」未完全定义，停止生成模型。')


def equivalent(a, b, family):
    if family == 'ring_path':
        if len(a) != len(b):
            return False
        if len(a) == 2:
            return equivalent(a, b, 'profile')
        return dist(a[2], b[2]) <= GEOMETRY_TOL_M and equivalent(a[:2], b[:2], 'profile')
    if family == 'perforated_profile':
        return len(a) == len(b) and equivalent(a, b, 'profile' if len(a) == 2 else 'holes')
    if family in ('path', 'slot'):
        return (len(a) == len(b) and
                (equivalent(a, b, 'profile') if len(a) == 2 else
                 all(dist(p, q) <= GEOMETRY_TOL_M for p, q in zip(a[:3], b[:3])) and a[3] == b[3]))
    if family == 'profile':
        return all(dist(p,q) <= GEOMETRY_TOL_M for p,q in zip(a,b)) or all(
            dist(p,q) <= GEOMETRY_TOL_M for p,q in zip(a,b[::-1]))
    return dist(a[:3], b[:3]) <= GEOMETRY_TOL_M and isclose(a[3], b[3], abs_tol=GEOMETRY_TOL_M)


def verify_geometry(sketch, expected, family):
    found = []
    axes = []
    for entity in sketch.invoke('GetSketchSegments') or ():
        if family == 'ring_path' and entity.invoke('ConstructionGeometry'):
            require(entity.invoke('GetType') == 0, '回转草图的构造几何只能是回转中心线。')
            axes.append((xyz(entity.invoke('GetStartPoint2')), xyz(entity.invoke('GetEndPoint2'))))
            continue
        require(not entity.invoke('ConstructionGeometry'), '草图出现计划外构造几何。')
        if family in ('profile', 'path', 'slot', 'ring_path') or (family == 'perforated_profile' and entity.invoke('GetType') == 0):
            if family != 'profile' and entity.invoke('GetType') == 1:
                require(not entity.invoke('IsCircle'), '圆弧段被替换为整圆。')
                found.append((xyz(entity.invoke('GetStartPoint2')), xyz(entity.invoke('GetEndPoint2')),
                              xyz(entity.invoke('GetCenterPoint2')), entity.invoke('GetRotationDir')))
                continue
            require(entity.invoke('GetType') == 0, '外轮廓出现计划外曲线。')
            found.append((xyz(entity.invoke('GetStartPoint2')), xyz(entity.invoke('GetEndPoint2'))))
        else:
            require(entity.invoke('GetType') == 1 and entity.invoke('IsCircle'), '通孔草图出现非整圆实体。')
            found.append((*xyz(entity.invoke('GetCenterPoint2')), entity.invoke('GetRadius')))
    if family == 'ring_path':
        *expected, axis = expected
        require(len(axes) == 1 and equivalent(axis, axes[0], 'profile'), '回转中心线缺失或不在轴线上。')
    for wanted in expected:
        matches = [i for i, got in enumerate(found) if equivalent(wanted, got, family)]
        require(len(matches) == 1, '草图解算或重开后，轮廓端点、孔中心或半径与图纸不一致。')
        found.pop(matches[0])
    require(not found, '草图出现额外实体。')


def sketch_record(feature, expected, family):
    name = feature.invoke('Name')
    sketch = feature.invoke('GetSpecificFeature2')
    status = sketch.invoke('GetConstrainedStatus')
    require(status == SOLVED, f'草图「{name}」的 SolidWorks 状态不是完全定义（{status}）。')
    verify_geometry(sketch, expected, family)
    relations = sketch.invoke('RelationManager').invoke('GetRelations', 0) or ()
    types = sorted(r.invoke('GetRelationType') for r in relations)
    require(not ({17, 70, 74} & set(types)), f'草图「{name}」包含固定约束，需要可编辑驱动尺寸。')
    driving = []
    display = feature.invoke('GetFirstDisplayDimension')
    while display is not None:
        dim = display.invoke('GetDimension2', 0)
        if dim is not None and dim.invoke('DrivenState') == 2:
            driving.append({'display_type': display.invoke('Type2'), 'system_value': round(dim.invoke('SystemValue'), 10)})
        display = feature.invoke('GetNextDisplayDimension', display.dispatch)
    require(driving, f'草图「{name}」没有可编辑驱动尺寸。')
    return {'name': name, 'status': 'fully_defined', 'solidworks_status': status, 'entities': len(expected),
            'relation_types': types, 'driving_dimensions': driving, 'geometry_matches_plan': True}
