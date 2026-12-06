"""Native SolidWorks builder and reopen verifier for PDF-driven spoked handwheels."""
from __future__ import annotations

from contextlib import ExitStack
from math import dist, isclose, pi

from cad_sources import running_app
from drawing_layout import extremes
from handwheel_reconstruction import expected_volume
from native_sleeve import driving_values
from native_sw import (active_check, features, new_document, open_model, part_metrics,
                       require, save_as, sketch_on_datum, template)
from sketch_constraints import add_constraint, add_origin_dimensions, dimension_input, select, sketch_record, xyz

RIGHT_PLANE = 2


def meters(point):
    return (point[0] / 1000.0, point[1] / 1000.0, 0.0)


def _hub_sketch(doc, plan, name):
    loop = [tuple(meters(p) for p in row) for row in plan['hub_outline']]
    axis = ((0.0, 0.0, 0.0), (plan['overall_width'] / 1000.0, 0.0, 0.0))
    expected = [*loop, axis]

    def draw(manager):
        entities = [manager.invoke('CreateLine', *row[0], *row[1]) for row in loop]
        centerline = manager.invoke('CreateCenterLine', *axis[0], *axis[1])
        require(all(entities) and centerline is not None, f'无法建立「{name}」的全部轮毂草图图元。')
        return [*entities, centerline]

    def drive(doc, segments, axis_seg, origin):
        add_constraint(doc, 'sgHORIZONTAL2D', segments[0])
        add_constraint(doc, 'sgVERTICAL2D', segments[1])
        add_constraint(doc, 'sgHORIZONTAL2D', segments[2])
        add_constraint(doc, 'sgVERTICAL2D', segments[3])
        add_constraint(doc, 'sgVERTICALPOINTS2D', axis_seg.invoke('GetEndPoint2'), segments[0].invoke('GetEndPoint2'))
        add_origin_dimensions(doc, segments[0].invoke('GetStartPoint2'), origin)
        add_origin_dimensions(doc, segments[2].invoke('GetStartPoint2'), origin)

    return expected, sketch_on_datum(doc, name, draw, expected, 'ring_path', plane=0, drive=drive)


def _rim_sketch(doc, plan, name):
    sg = plan['spoke_geom']
    cx, cy, r = sg['x_rim'] / 1000.0, sg['r_rim'] / 1000.0, sg['r_tube'] / 1000.0
    axis = ((0.0, 0.0, 0.0), (cx, 0.0, 0.0))
    # Build rim circle as four 90-degree quadrant arcs so every arc has distinct endpoints in ring_path
    p_r = (cx + r, cy, 0.0)
    p_t = (cx, cy + r, 0.0)
    p_l = (cx - r, cy, 0.0)
    p_b = (cx, cy - r, 0.0)
    c_pt = (cx, cy, 0.0)
    loop = [(p_r, p_t, c_pt, 1), (p_t, p_l, c_pt, 1), (p_l, p_b, c_pt, 1), (p_b, p_r, c_pt, 1)]
    expected = [*loop, axis]

    def draw(manager):
        arcs = [manager.invoke('CreateArc', *c_pt, *row[0], *row[1], 1) for row in loop]
        centerline = manager.invoke('CreateCenterLine', *axis[0], *axis[1])
        require(all(arcs) and centerline is not None, f'无法建立「{name}」的轮缘圆环草图。')
        return [*arcs, centerline]

    def drive(doc, segments, axis_seg, origin):
        c0 = segments[0].invoke('GetCenterPoint2')
        for arc in segments[1:]:
            add_constraint(doc, 'sgCOINCIDENT', c0, arc.invoke('GetCenterPoint2'))
            add_constraint(doc, 'sgSAMELENGTH', segments[0], arc)
        add_constraint(doc, 'sgHORIZONTALPOINTS2D', segments[0].invoke('GetStartPoint2'), c0)
        add_constraint(doc, 'sgVERTICALPOINTS2D', segments[0].invoke('GetEndPoint2'), c0)
        add_constraint(doc, 'sgHORIZONTALPOINTS2D', segments[1].invoke('GetEndPoint2'), c0)
        add_constraint(doc, 'sgVERTICALPOINTS2D', segments[2].invoke('GetEndPoint2'), c0)
        add_constraint(doc, 'sgVERTICALPOINTS2D', axis_seg.invoke('GetEndPoint2'), c0)
        add_origin_dimensions(doc, c0, origin)
        select(doc, segments[0])
        require(doc.invoke('AddDimension2', cx + r + 0.008, cy + r + 0.008, 0.0) is not None, '轮缘截圆半径未建立。')

    return expected, sketch_on_datum(doc, name, draw, expected, 'ring_path', plane=0, drive=drive)


def _spoke_sketch(doc, plan, name):
    expected = [tuple(meters(p) for p in row) for row in plan['spoke_outline']]

    def draw(manager):
        entities = [manager.invoke('CreateLine', *row[0], *row[1]) for row in expected]
        require(all(entities), f'无法建立「{name}」的轮辐草图图元。')
        return entities

    def drive(doc, segments, origin):
        # Rectangle: [0]=axis line, [1]=end cap, [2]=outer line, [3]=root cap
        add_constraint(doc, 'sgPERPENDICULAR', segments[0], segments[1])
        add_constraint(doc, 'sgPARALLEL', segments[0], segments[2])
        add_constraint(doc, 'sgPERPENDICULAR', segments[0], segments[3])
        add_origin_dimensions(doc, segments[0].invoke('GetStartPoint2'), origin)
        add_origin_dimensions(doc, segments[0].invoke('GetEndPoint2'), origin)
        select(doc, segments[1])
        require(doc.invoke('AddDimension2', 0.025, 0.065, 0.0) is not None, '轮辐半径尺寸未建立。')

    return expected, sketch_on_datum(doc, name, draw, expected, 'path', plane=0, drive=drive)


def _keyway_sketch(doc, plan, name):
    kw = plan['keyway']
    hw = (kw['width'] / 2.0) / 1000.0
    y_top = kw['top_y'] / 1000.0
    # Rectangle on Right Plane (sx = -Z, sy = Y) spanning [-hw, +hw] x [0, y_top]
    pts = [(-hw, 0.0, 0.0), (hw, 0.0, 0.0), (hw, y_top, 0.0), (-hw, y_top, 0.0)]
    expected = [(pts[i], pts[(i + 1) % 4]) for i in range(4)]

    def draw(manager):
        entities = [manager.invoke('CreateLine', *row[0], *row[1]) for row in expected]
        require(all(entities), f'无法建立「{name}」的轮毂键槽草图。')
        return entities

    def drive(doc, segments, origin):
        add_constraint(doc, 'sgHORIZONTAL2D', segments[0])
        add_constraint(doc, 'sgVERTICAL2D', segments[1])
        add_constraint(doc, 'sgHORIZONTAL2D', segments[2])
        add_constraint(doc, 'sgVERTICAL2D', segments[3])
        add_constraint(doc, 'sgCOINCIDENT', origin, segments[0])
        select(doc, origin, segments[0].invoke('GetStartPoint2'))
        require(doc.invoke('AddHorizontalDimension2', -hw / 2, -0.008, 0.0) is not None, '键槽左侧偏距未建立。')
        select(doc, origin, segments[0].invoke('GetEndPoint2'))
        require(doc.invoke('AddHorizontalDimension2', hw / 2, -0.008, 0.0) is not None, '键槽右侧偏距未建立。')
        select(doc, origin, segments[2].invoke('GetStartPoint2'))
        require(doc.invoke('AddVerticalDimension2', hw + 0.008, y_top / 2, 0.0) is not None, '键槽槽底高度未建立。')

    return expected, sketch_on_datum(doc, name, draw, expected, 'profile', plane=RIGHT_PLANE, drive=drive)


def _handle_hole_sketch(doc, plan, name):
    th = plan['handle_thread']
    r_m = (th['minor'] / 2.0) / 1000.0
    cy_m = th['radius'] / 1000.0
    expected = [(0.0, cy_m, 0.0, r_m)]

    def draw(manager):
        circle = manager.invoke('CreateCircleByRadius', 0.0, cy_m, 0.0, r_m)
        require(circle is not None, f'无法建立「{name}」的手柄螺纹底孔草图。')
        return [circle]

    return expected, sketch_on_datum(doc, name, draw, expected, 'bolt_holes', plane=RIGHT_PLANE)


def _select_hub_bore_face(doc, plan):
    """Select the cylindrical hub bore face (coaxial with X axis) as circular pattern axis."""
    body, = doc.invoke('GetBodies2', 0, False)
    r_bore = (plan['bore_diameter'] / 2.0) / 1000.0
    for face in body.invoke('GetFaces'):
        surf = face.invoke('GetSurface')
        if surf.invoke('IsCylinder'):
            _, y, z, dx, _, _, r = surf.invoke('CylinderParams')
            if abs(dx) > .999999 and abs(y) + abs(z) < 3e-6 and isclose(r, r_bore, abs_tol=1e-5):
                return face
    require(False, '未能找到轮毂中心圆柱面作为轮辐阵列轴。')


def verify(doc, plan, *, with_rim=True, with_spokes=True, with_keyway=True, with_handle_hole=True):
    info = part_metrics(doc)
    body, = doc.invoke('GetBodies2', 0, False)
    bounds = [[1000.0 * p for p in span] for span in extremes(body)]
    expected = expected_volume(plan, with_rim=with_rim, with_spokes=with_spokes,
                               with_keyway=with_keyway, with_handle_hole=with_handle_hole)
    require(isclose(info['volume_mm3'], expected, rel_tol=2e-3, abs_tol=5.0),
            f'回读手轮实体体积 {info["volume_mm3"]:.2f} mm³ 与理论值 {expected:.2f} mm³ 不符。')
    if with_rim:
        close = lambda a, b, tol=.05: isclose(a, b, abs_tol=tol)
        r_out = plan['rim_od'] / 2.0
        require(all(close(a, b) for got, want in zip(bounds, [(0, plan['overall_width']), (-r_out, r_out), (-r_out, r_out)], strict=True)
                    for a, b in zip(got, want)),
                f'回读手轮总宽或外径不符（实测 {[round(b - a, 3) for a, b in bounds]}）。')
    return {
        **info,
        'expected_volume_mm3': expected,
        'envelope_mm': [round(b - a, 4) for a, b in bounds],
    }


def make_handwheel(plan, output, steps, *, preview=None):
    part = output / '可编辑零件.SLDPRT'
    with steps.step('setup'):
        app = running_app('SolidWorks')
        seed = template(app, 'gb_part.prtdot')
    sketches, specifications, solid = [], [], []
    with ExitStack() as opened:
        with steps.step('base') as step:
            doc = opened.enter_context(new_document(app, seed, preview=preview))
            opened.enter_context(dimension_input(app))
            fm = doc.invoke('FeatureManager')

            # 1. Hub Revolution
            hname = 'Hub Profile'
            geometry, record = _hub_sketch(doc, plan, hname)
            sketches.append(record)
            h_actual = record['name']
            specifications.append((h_actual, geometry, 'ring_path'))
            profile = doc.invoke('FeatureByName', h_actual).invoke('GetSpecificFeature2')
            axis_seg, = [s for s in profile.invoke('GetSketchSegments') if s.invoke('ConstructionGeometry')]
            axis_data = doc.invoke('SelectionManager').invoke('CreateSelectData')
            axis_data.put('Mark', 4)
            require(axis_seg.invoke('Select4', True, axis_data.dispatch), '选中轮毂回转中心线失败。')
            active_check(app, doc)
            rev_hub = fm.invoke('FeatureRevolve2', True, True, False, False, False, False, 0, 0, 2 * pi, 0.0,
                                False, False, 0.0, 0.0, 0, 0.0, 0.0, True, True, True)
            require(rev_hub is not None, '轮毂回转失败。')
            solid.append(str(rev_hub.invoke('Name')))
            verify(doc, plan, with_rim=False, with_spokes=False, with_keyway=False, with_handle_hole=False)

            # 2. Rim Torus Revolution (separate body until bridged by spokes -> Merge=False)
            rname = 'Rim Profile'
            geometry, record = _rim_sketch(doc, plan, rname)
            sketches.append(record)
            r_actual = record['name']
            specifications.append((r_actual, geometry, 'ring_path'))
            profile = doc.invoke('FeatureByName', r_actual).invoke('GetSpecificFeature2')
            axis_seg, = [s for s in profile.invoke('GetSketchSegments') if s.invoke('ConstructionGeometry')]
            axis_data = doc.invoke('SelectionManager').invoke('CreateSelectData')
            axis_data.put('Mark', 4)
            require(axis_seg.invoke('Select4', True, axis_data.dispatch), '选中轮缘回转中心线失败。')
            active_check(app, doc)
            rev_rim = fm.invoke('FeatureRevolve2', True, True, False, False, False, False, 0, 0, 2 * pi, 0.0,
                                False, False, 0.0, 0.0, 0, 0.0, 0.0, False, True, True)
            require(rev_rim is not None, '轮缘圆环回转失败。')
            solid.append(str(rev_rim.invoke('Name')))
            step['summary'] = f'轮毂 Ø{plan["hub_diameter"]:g}×{plan["hub_length"]:g} 与轮缘 Ø{plan["rim_od"]:g}/Ø{plan["rim_id"]:g} 回转完成。'

        with steps.step('spokes') as step:
            # 3. Single Spoke Revolution (Merge=True unites Hub + Rim + Spoke into ONE single solid body!)
            sname = 'Spoke Profile'
            geometry, record = _spoke_sketch(doc, plan, sname)
            sketches.append(record)
            s_actual = record['name']
            specifications.append((s_actual, geometry, 'path'))
            profile = doc.invoke('FeatureByName', s_actual).invoke('GetSpecificFeature2')
            p0, p1 = geometry[0]
            axis_seg, = [s for s in profile.invoke('GetSketchSegments') if s.invoke('GetType') == 0
                         and ((dist(xyz(s.invoke('GetStartPoint2')), p0) < 1e-6 and dist(xyz(s.invoke('GetEndPoint2')), p1) < 1e-6)
                              or (dist(xyz(s.invoke('GetStartPoint2')), p1) < 1e-6 and dist(xyz(s.invoke('GetEndPoint2')), p0) < 1e-6))]
            axis_data = doc.invoke('SelectionManager').invoke('CreateSelectData')
            axis_data.put('Mark', 4)
            require(axis_seg.invoke('Select4', True, axis_data.dispatch), '选中轮辐回转轴线失败。')
            active_check(app, doc)
            rev_sp = fm.invoke('FeatureRevolve2', True, True, False, False, False, False, 0, 0, 2 * pi, 0.0,
                               False, False, 0.0, 0.0, 0, 0.0, 0.0, True, True, True)
            require(rev_sp is not None, '轮辐回转合并失败。')
            solid.append(str(rev_sp.invoke('Name')))

            # 4. Circular Pattern of Spoke Revolution (count instances, equal spacing 360°)
            count = plan['spokes']['count']
            if count > 1:
                bore_face = _select_hub_bore_face(doc, plan)
                sel_mgr = doc.invoke('SelectionManager')
                doc.invoke('ClearSelection2', True, returns=False)
                d_axis = sel_mgr.invoke('CreateSelectData')
                d_axis.put('Mark', 1)
                require(bore_face.invoke('Select4', False, d_axis.dispatch), '选中阵列基准圆柱面失败。')
                d_feat = sel_mgr.invoke('CreateSelectData')
                d_feat.put('Mark', 4)
                require(rev_sp.invoke('Select4', True, d_feat.dispatch), '选中轮辐特征进行圆周阵列失败。')
                active_check(app, doc)
                # FeatureCircularPattern4(Number, Spacing, FlipDirection, DName, GeometryPattern, EqualSpacing, VaryInstance)
                pat = fm.invoke('FeatureCircularPattern4', count, 2 * pi, False, 'NULL', False, True, False)
                require(pat is not None, '轮辐圆周阵列生成失败。')
                solid.append(str(pat.invoke('Name')))
            verify(doc, plan, with_rim=True, with_spokes=True, with_keyway=False, with_handle_hole=False)
            if preview:
                preview('SolidWorks', app, doc, '轮辐圆周阵列')
            step['summary'] = f'已生成并核验 {count}×Ø{plan["spokes"]["diameter"]:g} 倾斜轮辐。'

        with steps.step('features') as step:
            if plan.get('keyway'):
                kname = 'Hub Keyway Profile'
                geometry, record = _keyway_sketch(doc, plan, kname)
                sketches.append(record)
                specifications.append((record['name'], geometry, 'profile'))
                active_check(app, doc)
                cut_k = fm.invoke('FeatureCut4', False, False, False, 1, 1, 0.0, 0.0,
                                  False, False, False, False, 0.0, 0.0, False, False, False, False,
                                  False, True, True, True, True, False, 0, 0.0, False, False)
                require(cut_k is not None, '轮毂键槽贯通切除失败。')
                solid.append(str(cut_k.invoke('Name')))
                verify(doc, plan, with_rim=True, with_spokes=True, with_keyway=True, with_handle_hole=False)

            if plan.get('handle_thread'):
                tname = 'Handle Hole Profile'
                geometry, record = _handle_hole_sketch(doc, plan, tname)
                sketches.append(record)
                specifications.append((record['name'], geometry, 'bolt_holes'))
                active_check(app, doc)
                cut_h = fm.invoke('FeatureCut4', False, False, False, 1, 1, 0.0, 0.0,
                                  False, False, False, False, 0.0, 0.0, False, False, False, False,
                                  False, True, True, True, True, False, 0, 0.0, False, False)
                require(cut_h is not None, '轮缘手柄螺纹底孔贯穿切除失败。')
                solid.append(str(cut_h.invoke('Name')))
                verify(doc, plan, with_rim=True, with_spokes=True, with_keyway=True, with_handle_hole=True)
            if preview:
                preview('SolidWorks', app, doc, '键槽与手柄孔完成')
            step['summary'] = '轮毂键槽与轮缘手柄螺纹孔回读通过。'

        with steps.step('save'):
            require(doc.invoke('ForceRebuild3', False), '手轮零件强制重建失败。')
            evidence = verify(doc, plan)
            save_as(doc, part)

    with steps.step('reopen'):
        with open_model(app, part) as (doc, _):
            persisted = verify(doc, plan)
            tree = {f.invoke('Name'): f for f in features(doc)}
            persisted['sketches'] = [sketch_record(tree[name], geometry, family)
                                     for name, geometry, family in specifications]
            types = [tree[name].invoke('GetTypeName2') for name in solid]

    return {
        **evidence,
        'reopened': persisted,
        'native_feature_types': types,
        'feature_names': solid,
        'solidworks_version': app.invoke('RevisionNumber'),
        'template': seed.name,
        'constraint_status': 'all_sketches_fully_defined',
        'sketches': sketches,
        'solid_feature_count': len(types),
        'ordered_operations': plan['ordered_operations'],
        'driving_dimension_values': driving_values(sketches),
    }
