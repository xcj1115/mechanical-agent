"""Native SolidWorks builder and reopen verifier for PDF-driven flanged covers."""
from __future__ import annotations

from contextlib import ExitStack
from math import degrees, isclose, pi

from cad_sources import running_app
from drawing_layout import extremes
from flange_cover_reconstruction import expected_volume
from native_sleeve import driving_values
from native_sw import (active_check, features, new_document, open_model, part_metrics,
                       require, save_as, sketch_on_datum, template)
from sketch_constraints import dimension_input, sketch_record

RIGHT_PLANE = 2


def meters(point):
    return (point[0] / 1000.0, point[1] / 1000.0, 0.0)


def _cover_profile_sketch(doc, plan, name):
    loop = [tuple(meters(p) for p in row[:3]) + tuple(row[3:]) for row in plan['outline']]
    axis = ((0.0, 0.0, 0.0), (plan['length'] / 1000.0, 0.0, 0.0))
    expected = [*loop, axis]

    def draw(manager):
        entities = [
            manager.invoke('CreateLine', *row[0], *row[1]) if len(row) == 2 else
            manager.invoke('CreateArc', *row[2], *row[0], *row[1], row[3])
            for row in loop
        ]
        centerline = manager.invoke('CreateCenterLine', *axis[0], *axis[1])
        require(all(entities) and centerline is not None, f'无法建立「{name}」的全部回转草图图元。')
        return [*entities, centerline]

    return expected, sketch_on_datum(doc, name, draw, expected, 'ring_path', plane=0)


def _bolt_holes_sketch(doc, centers, radius_mm, name):
    """Create pitch-circle bolt hole circles on Right Plane (sketch x = -Z, sketch y = +Y)."""
    r_m = radius_mm / 1000.0
    # ModelToSketchTransform on Right Plane: sketch (sx, sy) = (-z, y)
    expected = [(-c['z'] / 1000.0, c['y'] / 1000.0, 0.0, r_m) for c in centers]

    def draw(manager):
        circles = [manager.invoke('CreateCircleByRadius', sx, sy, 0.0, r_m) for sx, sy, _, _ in expected]
        require(all(circles), f'无法建立「{name}」的全部螺栓孔圆草图。')
        return circles

    return expected, sketch_on_datum(doc, name, draw, expected, 'bolt_holes', plane=RIGHT_PLANE)


def verify(doc, plan, *, with_through=True, with_counterbore=True):
    info = part_metrics(doc)
    body, = doc.invoke('GetBodies2', 0, False)
    bounds = [[1000.0 * p for p in span] for span in extremes(body)]
    expected = expected_volume(plan, with_through=with_through, with_counterbore=with_counterbore)
    require(isclose(info['volume_mm3'], expected, rel_tol=1e-4, abs_tol=0.05),
            f'回读端盖实体体积 {info["volume_mm3"]:.3f} mm³ 与理论值 {expected:.3f} mm³ 不符。')
    close = lambda a, b, tol=.006: isclose(a, b, abs_tol=tol)
    length, max_r = plan['length'], plan['max_radius']
    require(all(close(a, b) for got, want in zip(bounds, [(0, length), (-max_r, max_r), (-max_r, max_r)], strict=True)
                for a, b in zip(got, want)),
            f'回读端盖总长或最大外径不符（实测 {[round(b - a, 3) for a, b in bounds]}）。')

    coaxial, bolt_cyls, cones, rounds = [], [], [], []
    for face in body.invoke('GetFaces'):
        surf = face.invoke('GetSurface')
        lo_x, lo_y, lo_z, hi_x, hi_y, hi_z = [v * 1000.0 for v in face.invoke('GetBox')]
        if surf.invoke('IsCylinder'):
            x, y, z, dx, dy, dz, r = surf.invoke('CylinderParams')
            if abs(dx) > .999999:
                if abs(y) + abs(z) < 3e-6:
                    coaxial.append((lo_x, hi_x, r * 1000.0))
                else:
                    bolt_cyls.append((lo_x, hi_x, y * 1000.0, z * 1000.0, r * 1000.0))
        elif surf.invoke('IsCone'):
            params = surf.invoke('ConeParams')
            cones.append({'from_mm': round(lo_x, 4), 'to_mm': round(hi_x, 4), 'half_angle_deg': round(degrees(params[7]), 6)})
        elif surf.invoke('IsTorus'):
            p = surf.invoke('TorusParams')
            rounds.append((p[0] * 1000.0, p[6] * 1000.0, p[7] * 1000.0))

    # Verify coaxial cylindrical surfaces
    cyl_faces = []
    for piece in plan['outline']:
        if len(piece) != 2:
            continue
        (x0, y0), (x1, y1) = piece
        xa, xb = min(x0, x1), max(x0, x1)
        if y0 > 1e-4 and isclose(y0, y1, abs_tol=1e-6) and xb > xa + 1e-4:
            require(any(a <= xa + .006 and b >= xb - .006 and close(r, y0) for a, b, r in coaxial),
                    f'回读端盖同轴圆柱面不符：轴向 {xa:g}–{xb:g} mm，直径 Ø{2 * y0:g} mm。')
            cyl_faces.append({'from_mm': xa, 'to_mm': xb, 'diameter_mm': round(2 * y0, 6)})

    tapers = [s for s in (*plan['outer'], *plan['bore']) if s['form'] == 'taper']
    require(len(cones) == len(tapers) + len(plan['chamfers']),
            f'回读端盖圆锥面数量（{len(cones)}）与锥段+倒角数（{len(tapers) + len(plan["chamfers"])}）不符。')
    require(len(rounds) == len(plan['fillets']), '端盖圆角数量回读不符。')

    bc = plan.get('bolt_circle')
    verified_bolts = []
    if bc and with_through:
        cb = bc.get('counterbore') if with_counterbore else None
        for c in bc['centers']:
            r_t = bc['through_radius']
            require(any(close(cy, c['y']) and close(cz, c['z']) and close(cr, r_t)
                        for _, _, cy, cz, cr in bolt_cyls),
                    f'螺栓通孔 {c["index"]}（Ø{bc["through_diameter"]:g}，y={c["y"]:g}，z={c["z"]:g}）回读不符。')
            if cb:
                r_cb = cb['radius']
                xa = cb['face_x'] - cb['depth'] if cb['from_face'] == 'right' else cb['face_x']
                xb = cb['face_x'] if cb['from_face'] == 'right' else cb['face_x'] + cb['depth']
                require(any(close(lo, xa) and close(hi, xb) and close(cy, c['y']) and close(cz, c['z']) and close(cr, r_cb)
                            for lo, hi, cy, cz, cr in bolt_cyls),
                        f'螺栓沉孔 {c["index"]}（Ø{cb["diameter"]:g}，深 {cb["depth"]:g} mm）回读不符。')
            verified_bolts.append({'index': c['index'], 'y_mm': c['y'], 'z_mm': c['z'],
                                   'through_diameter_mm': bc['through_diameter'],
                                   **({'counterbore_diameter_mm': cb['diameter'], 'counterbore_depth_mm': cb['depth']} if cb else {})})

    return {
        **info,
        'expected_volume_mm3': expected,
        'envelope_mm': [round(b - a, 4) for a, b in bounds],
        'cylindrical_faces_mm': cyl_faces,
        'taper_faces': [c for c in cones if c['half_angle_deg'] < 44.0],
        'chamfer_cone_count': len(cones) - len(tapers),
        'fillet_count': len(rounds),
        'bolt_holes_mm': verified_bolts,
    }


def make_flanged_cover(plan, output, steps, *, preview=None):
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
            name = 'Cover Profile'
            geometry, record = _cover_profile_sketch(doc, plan, name)
            sketches.append(record)
            sname = record['name']
            specifications.append((sname, geometry, 'ring_path'))
            profile = doc.invoke('FeatureByName', sname).invoke('GetSpecificFeature2')
            axes = [seg for seg in profile.invoke('GetSketchSegments') if seg.invoke('ConstructionGeometry')]
            require(len(axes) == 1, '无法唯一定位端盖草图的回转中心线。')
            axis_data = doc.invoke('SelectionManager').invoke('CreateSelectData')
            axis_data.put('Mark', 4)
            require(axes[0].invoke('Select4', True, axis_data.dispatch), '选中端盖回转中心线失败。')
            active_check(app, doc)
            revolve = fm.invoke('FeatureRevolve2', True, True, False, False, False, False, 0, 0, 2 * pi, 0.0,
                                False, False, 0.0, 0.0, 0, 0.0, 0.0, True, True, True)
            require(revolve is not None, 'SolidWorks 无法回转端盖截面。')
            solid.append(str(revolve.invoke('Name')))
            verify(doc, plan, with_through=False, with_counterbore=False)
            if preview:
                preview('SolidWorks', app, doc, '端盖回转成形')
            step['summary'] = '端盖外圆、锥段、阶梯孔、倒角和圆角回转回读通过。'

        bc = plan.get('bolt_circle')
        if bc:
            with steps.step('holes') as step:
                # 1. Through bolt holes on Right Plane (Through All Both along X)
                tname = 'Bolt Through Profile'
                geometry, record = _bolt_holes_sketch(doc, bc['centers'], bc['through_radius'], tname)
                sketches.append(record)
                specifications.append((record['name'], geometry, 'bolt_holes'))
                active_check(app, doc)
                cut_t = fm.invoke('FeatureCut4', False, False, False, 1, 1, 0.0, 0.0,
                                  False, False, False, False, 0.0, 0.0, False, False, False, False,
                                  False, True, True, True, True, False, 0, 0.0, False, False)
                require(cut_t is not None, '螺栓通孔阵列切除失败。')
                solid.append(str(cut_t.invoke('Name')))
                verify(doc, plan, with_through=True, with_counterbore=False)
                if preview:
                    preview('SolidWorks', app, doc, '螺栓通孔阵列')

                # 2. Optional counterbore cut on Right Plane with offset start condition
                cb = bc.get('counterbore')
                if cb:
                    cname = 'Bolt Counterbore Profile'
                    geometry, record = _bolt_holes_sketch(doc, bc['centers'], cb['radius'], cname)
                    sketches.append(record)
                    specifications.append((record['name'], geometry, 'bolt_holes'))
                    active_check(app, doc)
                    # On Right Plane (normal +X): StartOffset moves along +X to x = face_x;
                    # FeatureCut4 default Dir=False cuts in -X (from right face inward), Dir=True cuts in +X (from left face inward).
                    face_m = cb['face_x'] / 1000.0
                    depth_m = cb['depth'] / 1000.0
                    flip_dir = (cb['from_face'] == 'left')
                    cut_cb = fm.invoke('FeatureCut4', True, False, flip_dir, 0, 0, depth_m, 0.0,
                                       False, False, False, False, 0.0, 0.0, False, False, False, False,
                                       False, True, True, True, True, False,
                                       3 if face_m > 1e-9 else 0, face_m, False, False)
                    require(cut_cb is not None, '螺栓沉孔阵列切除失败。')
                    solid.append(str(cut_cb.invoke('Name')))
                    verify(doc, plan, with_through=True, with_counterbore=True)
                    if preview:
                        preview('SolidWorks', app, doc, '螺栓沉孔阵列')
                step['summary'] = f'已核验 {bc["count"]} 处分度圆螺栓孔' + ('及沉孔。' if cb else '。')
        else:
            steps.omit('holes', '源图无分度圆螺栓孔阵列。')

        with steps.step('save'):
            require(doc.invoke('ForceRebuild3', False), '端盖零件强制重建失败。')
            evidence = verify(doc, plan, with_through=True, with_counterbore=True)
            save_as(doc, part)

    with steps.step('reopen'):
        with open_model(app, part) as (doc, _):
            persisted = verify(doc, plan, with_through=True, with_counterbore=True)
            tree = {f.invoke('Name'): f for f in features(doc)}
            order = [n for sketch, feature in zip(specifications, solid, strict=True) for n in (sketch[0], feature)]
            require([name for name in tree if name in order] == order, '回读到的端盖草图与特征树顺序不符。')
            persisted['sketches'] = [sketch_record(tree[name], geometry, family)
                                     for name, geometry, family in specifications]
            types = [tree[name].invoke('GetTypeName2') for name in solid]

    return {
        **evidence,
        'reopened': persisted,
        'native_feature_types': types,
        'feature_names': order,
        'solidworks_version': app.invoke('RevisionNumber'),
        'template': seed.name,
        'constraint_status': 'all_sketches_fully_defined',
        'sketches': sketches,
        'solid_feature_count': len(types),
        'ordered_operations': plan['ordered_operations'],
        'driving_dimension_values': driving_values(sketches),
    }
