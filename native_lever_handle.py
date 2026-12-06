"""Native SolidWorks builder and reopen verifier for PDF-driven spherical-hub lever handles."""
from __future__ import annotations

from contextlib import ExitStack
from math import degrees, isclose, pi

from cad_sources import running_app
from lever_handle_reconstruction import expected_volume
from native_sleeve import driving_values
from native_sw import (active_check, features, new_document, open_model, part_metrics,
                       require, save_as, sketch_on_datum, template)
from sketch_constraints import add_constraint, add_origin_dimensions, dimension_input, select, sketch_record


def meters(point):
    return (point[0] / 1000.0, point[1] / 1000.0, 0.0)


def _hub_sketch(doc, plan, name):
    loop = [tuple(meters(p) for p in row[:3]) + tuple(row[3:]) for row in plan['hub_outline']]
    h_m = (plan['hub_height'] / 2.0) / 1000.0
    axis = ((0.0, 0.0, 0.0), (0.0, h_m, 0.0))
    expected = [*loop, axis]

    def draw(manager):
        entities = [
            manager.invoke('CreateLine', *row[0], *row[1]) if len(row) == 2 else
            manager.invoke('CreateArc', *row[2], *row[0], *row[1], row[3])
            for row in loop
        ]
        centerline = manager.invoke('CreateCenterLine', *axis[0], *axis[1])
        require(all(entities) and centerline is not None, f'无法建立「{name}」的全部球头草图图元。')
        return [*entities, centerline]

    def drive(doc, segments, axis_seg, origin):
        # Constrain arc center to origin and centerline top endpoint horizontal with top flat
        add_constraint(doc, 'sgCOINCIDENT', segments[1].invoke('GetCenterPoint2'), origin)
        add_constraint(doc, 'sgHORIZONTALPOINTS2D', axis_seg.invoke('GetEndPoint2'), segments[2].invoke('GetEndPoint2'))

    return expected, sketch_on_datum(doc, name, draw, expected, 'ring_path', plane=0, drive=drive)


def _arm_sketch(doc, plan, name):
    expected = [tuple(meters(p) for p in row[:3]) + tuple(row[3:]) for row in plan['arm_outline']]

    def draw(manager):
        entities = [
            manager.invoke('CreateLine', *row[0], *row[1]) if len(row) == 2 else
            manager.invoke('CreateArc', *row[2], *row[0], *row[1], row[3])
            for row in expected
        ]
        require(all(entities), f'无法建立「{name}」的全部手柄杆草图图元。')
        return entities

    def drive(doc, segments, origin):
        # Segments: [0]=axis line, [1]=tip arc, [2]=taper line, [3]=root perpendicular line
        add_constraint(doc, 'sgCOINCIDENT', segments[1].invoke('GetCenterPoint2'), segments[0])
        add_constraint(doc, 'sgTANGENT', segments[1], segments[2])
        add_constraint(doc, 'sgPERPENDICULAR', segments[0], segments[3])
        add_origin_dimensions(doc, segments[0].invoke('GetStartPoint2'), origin)
        add_origin_dimensions(doc, segments[1].invoke('GetCenterPoint2'), origin)
        select(doc, segments[1])
        require(doc.invoke('AddDimension2', 0.105, 0.045, 0.0) is not None, '手柄端球半径尺寸未建立。')
        select(doc, segments[3])
        require(doc.invoke('AddDimension2', 0.004, 0.015, 0.0) is not None, '手柄杆根部半径尺寸未建立。')

    return expected, sketch_on_datum(doc, name, draw, expected, 'path', plane=0, drive=drive)


def _pin_sketch(doc, plan, name):
    r_m = (plan['pin_diameter'] / 2.0) / 1000.0
    expected = [(0.0, 0.0, 0.0, r_m)]

    def draw(manager):
        circle = manager.invoke('CreateCircleByRadius', 0.0, 0.0, 0.0, r_m)
        require(circle is not None, f'无法建立「{name}」的销孔圆草图。')
        return [circle]

    return expected, sketch_on_datum(doc, name, draw, expected, 'concentric_circles', plane=0)


def _apply_junction_fillet(doc, fm, radius_mm):
    """Apply native Constant-Radius Fillet on the Cone-Sphere intersection edge between arm and hub."""
    body, = doc.invoke('GetBodies2', 0, False)
    target_edges = []
    for edge in body.invoke('GetEdges') or ():
        faces = edge.invoke('GetTwoAdjacentFaces2') or ()
        if len(faces) != 2:
            continue
        kinds = set()
        for f in faces:
            s = f.invoke('GetSurface')
            if s.invoke('IsSphere'):
                kinds.add('sphere')
            elif s.invoke('IsCone'):
                kinds.add('cone')
        if kinds == {'sphere', 'cone'}:
            # Distinguish arm-hub junction (near hub radius ~13mm) from arm-tip tangent seam
            curve = edge.invoke('GetCurve')
            if curve.invoke('IsCircle'):
                cx, cy, cz, *_ = curve.invoke('CircleParams')
                if (cx * cx + cy * cy + cz * cz) ** 0.5 < 0.030:
                    target_edges.append(edge)
    require(len(target_edges) == 1, f'未能唯一定位杆-球交界边线（找到 {len(target_edges)} 条）。')
    data = doc.invoke('SelectionManager').invoke('CreateSelectData')
    doc.invoke('ClearSelection2', True, returns=False)
    require(target_edges[0].invoke('Select4', False, data.dispatch), '选中杆-球交界边线失败。')
    fillet = fm.invoke('FeatureFillet3', 195, radius_mm / 1000.0, 0.0, 0, 0, 0, 0,
                       None, None, None, None, None, None, None)
    require(fillet is not None, f'杆-球交界 R{radius_mm:g} 圆角特征生成失败。')
    doc.invoke('ClearSelection2', True, returns=False)
    return str(fillet.invoke('Name'))


def verify(doc, plan, *, with_arm=True, with_pin=True, with_fillet=False):
    info = part_metrics(doc)
    body, = doc.invoke('GetBodies2', 0, False)
    expected = expected_volume(plan, with_arm=with_arm, with_pin=with_pin, with_fillet=with_fillet)
    rel = 0.005 if with_fillet and plan.get('fillet_radius', 0) > 0 else 1e-4
    require(isclose(info['volume_mm3'], expected, rel_tol=rel, abs_tol=0.1),
            f'回读手柄实体体积 {info["volume_mm3"]:.3f} mm³ 与理论值 {expected:.3f} mm³ 不符。')
    close = lambda a, b, tol=.01: isclose(a, b, abs_tol=tol)

    spheres, cones, y_cyls, z_cyls = [], [], [], []
    for face in body.invoke('GetFaces'):
        surf = face.invoke('GetSurface')
        if surf.invoke('IsSphere'):
            cx, cy, cz, r = surf.invoke('SphereParams')
            spheres.append((cx * 1000.0, cy * 1000.0, cz * 1000.0, r * 1000.0))
        elif surf.invoke('IsCone'):
            params = surf.invoke('ConeParams')
            cones.append(degrees(params[7]))
        elif surf.invoke('IsCylinder'):
            x, y, z, dx, dy, dz, r = surf.invoke('CylinderParams')
            if abs(dy) > .999999:
                y_cyls.append((x * 1000.0, z * 1000.0, r * 1000.0))
            elif abs(dz) > .999999:
                z_cyls.append((x * 1000.0, y * 1000.0, r * 1000.0))

    r_hub = plan['hub_diameter'] / 2.0
    r_bore = plan['bore_diameter'] / 2.0
    require(any(close(cx, 0) and close(cy, 0) and close(cz, 0) and close(r, r_hub) for cx, cy, cz, r in spheres),
            f'回读球头 SØ{plan["hub_diameter"]:g} 球面不符。')
    require(any(close(x, 0) and close(z, 0) and close(r, r_bore) for x, z, r in y_cyls),
            f'回读中心通孔 Ø{plan["bore_diameter"]:g} 不符。')
    if with_arm:
        require(any(close(r, plan['tip_radius']) for _, _, _, r in spheres),
                f'回读端球 SR{plan["tip_radius"]:g} 球面不符。')
        require(any(isclose(ang, plan['arm_taper_deg'] / 2.0, abs_tol=1e-2) for ang in cones),
                f'回读手柄杆锥角 {plan["arm_taper_deg"]:g}° 不符。')
    if with_pin:
        require(any(close(x, 0) and close(y, 0) and close(r, plan['pin_diameter'] / 2.0) for x, y, r in z_cyls),
                f'回读横向销通孔 Ø{plan["pin_diameter"]:g} 不符。')

    return {
        **info,
        'expected_volume_mm3': expected,
        'sphere_count': len(spheres),
        'cone_half_angles_deg': [round(a, 4) for a in cones],
    }


def make_lever_handle(plan, output, steps, *, preview=None):
    part = output / '可编辑零件.SLDPRT'
    with steps.step('setup'):
        app = running_app('SolidWorks')
        seed = template(app, 'gb_part.prtdot')
    sketches, specifications, solid = [], [], []
    with ExitStack() as opened:
        with steps.step('hub') as step:
            doc = opened.enter_context(new_document(app, seed, preview=preview))
            opened.enter_context(dimension_input(app))
            fm = doc.invoke('FeatureManager')
            hname = 'Hub Profile'
            geometry, record = _hub_sketch(doc, plan, hname)
            sketches.append(record)
            h_actual = record['name']
            specifications.append((h_actual, geometry, 'ring_path'))
            profile = doc.invoke('FeatureByName', h_actual).invoke('GetSpecificFeature2')
            axes = [seg for seg in profile.invoke('GetSketchSegments') if seg.invoke('ConstructionGeometry')]
            require(len(axes) == 1, '无法唯一定位球头回转中心线。')
            axis_data = doc.invoke('SelectionManager').invoke('CreateSelectData')
            axis_data.put('Mark', 4)
            require(axes[0].invoke('Select4', True, axis_data.dispatch), '选中球头回转中心线失败。')
            active_check(app, doc)
            rev = fm.invoke('FeatureRevolve2', True, True, False, False, False, False, 0, 0, 2 * pi, 0.0,
                            False, False, 0.0, 0.0, 0, 0.0, 0.0, True, True, True)
            require(rev is not None, 'SolidWorks 无法回转球头主体。')
            solid.append(str(rev.invoke('Name')))
            verify(doc, plan, with_arm=False, with_pin=False, with_fillet=False)
            step['summary'] = f'球头 SØ{plan["hub_diameter"]:g}×{plan["hub_height"]:g} 及 Ø{plan["bore_diameter"]:g} 通孔回读通过。'

        with steps.step('arm') as step:
            aname = 'Arm Profile'
            geometry, record = _arm_sketch(doc, plan, aname)
            sketches.append(record)
            a_actual = record['name']
            specifications.append((a_actual, geometry, 'path'))
            profile = doc.invoke('FeatureByName', a_actual).invoke('GetSpecificFeature2')
            # First straight segment (longest straight line along the arm axis) is the revolve axis
            p0, p1 = geometry[0]
            axes = [seg for seg in profile.invoke('GetSketchSegments') if seg.invoke('GetType') == 0
                    and isclose(seg.invoke('GetLength'), ((p1[0]-p0[0])**2 + (p1[1]-p0[1])**2)**0.5, abs_tol=1e-6)]
            require(len(axes) == 1, '无法唯一定位手柄杆回转轴线。')
            axis_data = doc.invoke('SelectionManager').invoke('CreateSelectData')
            axis_data.put('Mark', 4)
            require(axes[0].invoke('Select4', True, axis_data.dispatch), '选中手柄杆回转轴线失败。')
            active_check(app, doc)
            rev_a = fm.invoke('FeatureRevolve2', True, True, False, False, False, False, 0, 0, 2 * pi, 0.0,
                              False, False, 0.0, 0.0, 0, 0.0, 0.0, True, True, True)
            require(rev_a is not None, 'SolidWorks 无法回转倾斜手柄杆。')
            solid.append(str(rev_a.invoke('Name')))
            verify(doc, plan, with_arm=True, with_pin=False, with_fillet=False)
            step['summary'] = f'倾斜 {plan["arm_angle_deg"]:g}°、长 {plan["arm_length"]:g} 手柄杆及 SR{plan["tip_radius"]:g} 回读通过。'

        with steps.step('features') as step:
            pname = 'Pin Hole Profile'
            geometry, record = _pin_sketch(doc, plan, pname)
            sketches.append(record)
            specifications.append((record['name'], geometry, 'concentric_circles'))
            active_check(app, doc)
            cut = fm.invoke('FeatureCut4', False, False, False, 1, 1, 0.0, 0.0,
                            False, False, False, False, 0.0, 0.0, False, False, False, False,
                            False, True, True, True, True, False, 0, 0.0, False, False)
            require(cut is not None, '横向销通孔贯穿切除失败。')
            solid.append(str(cut.invoke('Name')))
            verify(doc, plan, with_arm=True, with_pin=True, with_fillet=False)
            fillet_name = None
            if plan.get('fillet_radius', 0.0) > 0:
                fillet_name = _apply_junction_fillet(doc, fm, plan['fillet_radius'])
                solid.append(fillet_name)
                verify(doc, plan, with_arm=True, with_pin=True, with_fillet=True)
            if preview:
                preview('SolidWorks', app, doc, '手柄成形')
            step['summary'] = f'已核验 Ø{plan["pin_diameter"]:g} 横向销通孔' + (f'与 R{plan["fillet_radius"]:g} 过渡圆角。' if fillet_name else '。')

        with steps.step('save'):
            require(doc.invoke('ForceRebuild3', False), '手柄零件强制重建失败。')
            evidence = verify(doc, plan, with_arm=True, with_pin=True, with_fillet=plan.get('fillet_radius', 0.0) > 0)
            save_as(doc, part)

    with steps.step('reopen'):
        with open_model(app, part) as (doc, _):
            persisted = verify(doc, plan, with_arm=True, with_pin=True, with_fillet=plan.get('fillet_radius', 0.0) > 0)
            tree = {f.invoke('Name'): f for f in features(doc)}
            sketch_names = [s[0] for s in specifications]
            expected_order = []
            for idx, feat in enumerate(solid):
                if idx < len(sketch_names):
                    expected_order.append(sketch_names[idx])
                expected_order.append(feat)
            require([n for n in tree if n in expected_order] == expected_order, '回读到的手柄草图与特征树顺序不符。')
            persisted['sketches'] = [sketch_record(tree[name], geometry, family)
                                     for name, geometry, family in specifications]
            types = [tree[name].invoke('GetTypeName2') for name in solid]

    return {
        **evidence,
        'reopened': persisted,
        'native_feature_types': types,
        'feature_names': expected_order,
        'solidworks_version': app.invoke('RevisionNumber'),
        'template': seed.name,
        'constraint_status': 'all_sketches_fully_defined',
        'sketches': sketches,
        'solid_feature_count': len(types),
        'ordered_operations': plan['ordered_operations'],
        'driving_dimension_values': driving_values(sketches),
    }
