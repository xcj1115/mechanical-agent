"""Native SolidWorks builder and reopen verifier for PDF-driven turned shafts/rods."""
from __future__ import annotations

from contextlib import ExitStack
from math import degrees, isclose, pi

from cad_sources import running_app
from drawing_layout import extremes
from native_sleeve import TOP_PLANE, driving_values, slot_sketch
from native_sw import (active_check, features, new_document, open_model, part_metrics,
                       require, save_as, sketch_on_datum, template)
from sketch_constraints import dimension_input, sketch_record, xyz
from turned_shaft_reconstruction import expected_volume


def meters(point):
    return (point[0] / 1000.0, point[1] / 1000.0, 0.0)


def _profile_sketch(doc, plan, name):
    expected = [tuple(meters(p) for p in row[:3]) + tuple(row[3:]) for row in plan['outline']]

    def draw(manager):
        entities = [
            manager.invoke('CreateLine', *row[0], *row[1]) if len(row) == 2 else
            manager.invoke('CreateArc', *row[2], *row[0], *row[1], row[3])
            for row in expected
        ]
        require(all(entities), f'无法建立「{name}」的全部草图图元。')
        return entities

    return expected, sketch_on_datum(doc, name, draw, expected, 'path')


def _cross_hole_sketch(doc, hole, name):
    center = meters((hole['x'], 0.0))
    r_m = hole['radius'] / 1000.0
    expected = [(*center, r_m)]

    def draw(manager):
        circle = manager.invoke('CreateCircleByRadius', center[0], center[1], 0.0, r_m)
        require(circle is not None, f'无法建立「{name}」的横向孔圆草图。')
        return [circle]

    return expected, sketch_on_datum(doc, name, draw, expected, 'cross_hole', plane=0)


def _thread_edge(doc, row):
    """Select the circular edge on the external threaded cylinder to anchor a cosmetic thread."""
    body, = doc.invoke('GetBodies2', 0, False)
    r_nom = row['nominal'] / 2000.0
    x_left = (row['from'] + row['chamfer_left']) / 1000.0
    x_right = (row['to'] - row['chamfer_right']) / 1000.0
    # Prefer the left edge when thread starts at x=0 (or generally the edge closest to an outer end)
    targets = (x_left, x_right) if row['from'] <= 1e-6 else (x_right, x_left)
    for target_x in targets:
        found = []
        for face in body.invoke('GetFaces'):
            surf = face.invoke('GetSurface')
            if not surf.invoke('IsCylinder'):
                continue
            *_, dx, _, _, radius = surf.invoke('CylinderParams')
            if abs(dx) < .999999 or not isclose(radius, r_nom, abs_tol=1e-7):
                continue
            box = face.invoke('GetBox')
            if box[0] > x_left + 1e-5 or box[3] < x_right - 1e-5:
                continue
            for edge in face.invoke('GetEdges') or ():
                curve = edge.invoke('GetCurve')
                if not curve.invoke('IsCircle'):
                    continue
                cx, cy, cz, ex, _, _, cr = curve.invoke('CircleParams')
                if (abs(ex) > .999999 and abs(cy) + abs(cz) < 1e-7
                        and isclose(cr, r_nom, abs_tol=1e-7)
                        and isclose(cx, target_x, abs_tol=1e-6)):
                    found.append(edge)
        if len(found) == 1:
            return found[0], abs(x_right - x_left)
    raise RuntimeError(f'未能唯一定位外螺纹 {row["callout"]} 的圆柱端边。')


def _add_cosmetic_thread(doc, fm, row):
    try:
        edge, span_m = _thread_edge(doc, row)
    except RuntimeError as exc:
        require(False, str(exc))
    data = doc.invoke('SelectionManager').invoke('CreateSelectData')
    doc.invoke('ClearSelection2', True, returns=False)
    require(edge.invoke('Select4', False, data.dispatch), f'选中外螺纹 {row["callout"]} 端边失败。')
    feature = fm.invoke('InsertCosmeticThread2', 0, row['minor'] / 1000.0, span_m, row['callout'])
    require(feature is not None and feature.invoke('GetTypeName2') == 'CosmeticThread',
            f'外螺纹 {row["callout"]} 装饰螺纹线未生成。')
    doc.invoke('ClearSelection2', True, returns=False)
    return str(feature.invoke('Name'))


def _read_threads(revolve, plan):
    found = []
    sub = revolve.invoke('GetFirstSubFeature')
    while sub is not None:
        if sub.invoke('GetTypeName2') == 'CosmeticThread':
            definition = sub.invoke('GetDefinition')
            found.append({
                'name': sub.invoke('Name'),
                'diameter_mm': round(definition.invoke('Diameter') * 1000.0, 6),
                'callout': definition.invoke('ThreadCallout'),
            })
        sub = sub.invoke('GetNextSubFeature')
    require(len(found) == len(plan['threads']) and all(
        any(isclose(f['diameter_mm'], row['minor'], abs_tol=1e-3) and f['callout'] == row['callout'] for f in found)
        for row in plan['threads']
    ), '重开后外螺纹装饰线的小径或代号与图纸不符。')
    return found


def verify(doc, plan, slots, cross_holes):
    info = part_metrics(doc)
    body, = doc.invoke('GetBodies2', 0, False)
    bounds = [[1000.0 * p for p in span] for span in extremes(body)]
    expected = expected_volume(plan, slots, cross_holes)
    require(isclose(info['volume_mm3'], expected, rel_tol=1e-4, abs_tol=0.05),
            f'回读回转轴实体体积 {info["volume_mm3"]:.3f} mm³ 与理论值 {expected:.3f} mm³ 不符。')
    close = lambda a, b, tol=.005: isclose(a, b, abs_tol=tol)
    length = plan['length']
    max_r = max(p[1] for piece in plan['outline'] for p in piece[:2])
    require(all(close(a, b) for got, want in zip(bounds, [(0, length), (-max_r, max_r), (-max_r, max_r)], strict=True)
                for a, b in zip(got, want)),
            f'回读回转轴总长或最大外径不符（实测 {[round(b - a, 3) for a, b in bounds]}，预期 {[length, round(2*max_r, 3), round(2*max_r, 3)]}）。')

    axial, cones, rounds, slot_cutters, slot_floors, cross_cyls = [], [], [], [], [], []
    for face in body.invoke('GetFaces'):
        surf = face.invoke('GetSurface')
        lo_x, lo_y, lo_z, hi_x, hi_y, hi_z = [v * 1000.0 for v in face.invoke('GetBox')]
        if surf.invoke('IsCylinder'):
            x, y, z, dx, dy, dz, r = surf.invoke('CylinderParams')
            if abs(dx) > .999999 and abs(y) + abs(z) < 3e-6:
                axial.append((lo_x, hi_x, r * 1000.0))
            elif abs(dy) > .999999:
                slot_cutters.append((x * 1000.0, z * 1000.0, r * 1000.0))
            elif abs(dz) > .999999:
                cross_cyls.append((x * 1000.0, y * 1000.0, r * 1000.0))
        elif surf.invoke('IsCone'):
            params = surf.invoke('ConeParams')
            cones.append({'from_mm': round(lo_x, 4), 'to_mm': round(hi_x, 4), 'half_angle_deg': round(degrees(params[7]), 6)})
        elif surf.invoke('IsTorus'):
            p = surf.invoke('TorusParams')
            rounds.append((p[0] * 1000.0, p[6] * 1000.0, p[7] * 1000.0))
        elif surf.invoke('IsPlane') and close(lo_y, hi_y) and lo_y > 0:
            slot_floors.append((lo_x, hi_x, lo_z, hi_z, lo_y, face.invoke('GetArea') * 1e6))

    # Verify every cylindrical/threaded/groove segment from outline
    cyl_faces = []
    for piece in plan['outline']:
        if len(piece) != 2:
            continue
        (x0, y0), (x1, y1) = piece
        if y0 > 1e-4 and isclose(y0, y1, abs_tol=1e-6) and x1 > x0 + 1e-4:
            require(any(a <= x0 + .005 and b >= x1 - .005 and close(r, y0) for a, b, r in axial),
                    f'回读圆柱面不符：轴向 {x0:g}–{x1:g} mm，直径 Ø{2 * y0:g} mm。')
            cyl_faces.append({'from_mm': x0, 'to_mm': x1, 'diameter_mm': round(2 * y0, 6)})

    tapers = [s for s in plan['profile_segments'] if s['form'] == 'taper']
    require(len(cones) == len(tapers) + len(plan['chamfers']),
            f'回读圆锥面数量（{len(cones)}）与锥段+倒角总数（{len(tapers) + len(plan["chamfers"])}）不符。')
    for seg in tapers:
        require(any(isclose(c['half_angle_deg'], seg['half_angle_deg'], abs_tol=1e-3) for c in cones),
                f'锥段 {seg["callout"] or "外锥"} 半锥角回读不符。')
    require(len(rounds) == len(plan['fillets']), '轴肩圆角数量回读不符。')

    keyways = []
    for slot in slots:
        x, span, width, floor = (slot[k] for k in ('x', 'length', 'width', 'floor'))
        r = width / 2
        want = (x, x + span, -r, r, floor, (span - width) * width + pi * r * r)
        require(any(all(close(a, b, .01 if i == 5 else .005) for i, (a, b) in enumerate(zip(row, want))) for row in slot_floors),
                f'{slot["section"]} 键槽底面尺寸或位置回读不符。')
        require(all(any(close(a, c) and close(b, 0) and close(rr, r) for a, b, rr in slot_cutters) for c in (x + r, x + span - r)),
                f'{slot["section"]} 键槽圆头回读不符。')
        keyways.append({key: slot[key] for key in ('section', 'x', 'length', 'width', 'depth', 'floor')})

    verified_holes = []
    for hole in cross_holes:
        require(any(close(cx, hole['x']) and close(cy, 0.0) and close(cr, hole['radius']) for cx, cy, cr in cross_cyls),
                f'横向通孔 Ø{hole["diameter"]:g}（x={hole["x"]:g} mm）回读不符。')
        verified_holes.append({'x_mm': hole['x'], 'diameter_mm': hole['diameter']})

    return {
        **info,
        'expected_volume_mm3': expected,
        'envelope_mm': [round(b - a, 4) for a, b in bounds],
        'cylindrical_faces_mm': cyl_faces,
        'taper_faces': [c for c in cones if c['half_angle_deg'] < 44.0],
        'chamfer_cone_count': len(cones) - len(tapers),
        'fillet_count': len(rounds),
        'keyways_mm': keyways,
        'cross_holes_mm': verified_holes,
    }


def make_turned_shaft_pdf(plan, output, steps, *, preview=None):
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
            name = 'Shaft Profile'
            geometry, record = _profile_sketch(doc, plan, name)
            sketches.append(record)
            s_actual = record['name']
            specifications.append((s_actual, geometry, 'path'))
            profile = doc.invoke('FeatureByName', s_actual).invoke('GetSpecificFeature2')
            axes = [seg for seg in profile.invoke('GetSketchSegments') if seg.invoke('GetType') == 0
                    and all(abs(xyz(seg.invoke(m))[1]) < 1e-10 for m in ('GetStartPoint2', 'GetEndPoint2'))]
            require(len(axes) == 1, '无法唯一定位回转轴草图的中心轴线。')
            axis_data = doc.invoke('SelectionManager').invoke('CreateSelectData')
            axis_data.put('Mark', 4)
            require(axes[0].invoke('Select4', True, axis_data.dispatch), '选中回转轴线失败。')
            active_check(app, doc)
            revolve = fm.invoke('FeatureRevolve2', True, True, False, False, False, False, 0, 0, 2 * pi, 0.0,
                                False, False, 0.0, 0.0, 0, 0.0, 0.0, True, True, True)
            require(revolve is not None, 'SolidWorks 无法回转轴截面。')
            solid.append(str(revolve.invoke('Name')))
            verify(doc, plan, [], [])
            threads = [_add_cosmetic_thread(doc, fm, row) for row in plan['threads']]
            if preview:
                preview('SolidWorks', app, doc, '回转成形')
            step['summary'] = ('回转轴圆柱、锥段、退刀槽、倒角和圆角已回读。'
                               + (f'已加 {len(threads)} 处外螺纹装饰线。' if threads else ''))

        if plan['slots'] or plan['cross_holes']:
            with steps.step('features') as step:
                built_slots, built_holes = [], []
                for slot in plan['slots']:
                    sname = f"Keyway {slot['section']} Profile"
                    geometry, record = slot_sketch(doc, slot, sname)
                    sketches.append(record)
                    specifications.append((record['name'], geometry, 'slot'))
                    clearance = (slot['radius'] + 2.0) / 1000.0
                    depth = clearance - slot['floor'] / 1000.0
                    active_check(app, doc)
                    cut = fm.invoke('FeatureCut4', True, False, False, 0, 0, depth, 0.0,
                                    False, False, False, False, 0.0, 0.0, False, False, False, False,
                                    False, True, True, False, False, False, 3, clearance, False, False)
                    require(cut is not None, f'{slot["section"]} 键槽盲切除失败。')
                    solid.append(str(cut.invoke('Name')))
                    built_slots.append(slot)
                    verify(doc, plan, built_slots, built_holes)
                    if preview:
                        preview('SolidWorks', app, doc, f'切除键槽 {slot["section"]}')
                for idx, hole in enumerate(plan['cross_holes'], 1):
                    hname = f'Cross Hole {idx} Profile'
                    geometry, record = _cross_hole_sketch(doc, hole, hname)
                    sketches.append(record)
                    specifications.append((record['name'], geometry, 'cross_hole'))
                    active_check(app, doc)
                    # EndCond1=1 (Through All), EndCond2=1 (Through All), SingleEnded=False
                    cut = fm.invoke('FeatureCut4', False, False, False, 1, 1, 0.0, 0.0,
                                    False, False, False, False, 0.0, 0.0, False, False, False, False,
                                    False, True, True, True, True, False, 0, 0.0, False, False)
                    require(cut is not None, f'横向通孔 {idx} 贯穿切除失败。')
                    solid.append(str(cut.invoke('Name')))
                    built_holes.append(hole)
                    verify(doc, plan, built_slots, built_holes)
                    if preview:
                        preview('SolidWorks', app, doc, f'切除横向孔 {idx}')
                step['summary'] = f'已核验 {len(built_slots)} 个键槽与 {len(built_holes)} 个横向通孔。'
        else:
            steps.omit('features', '源图无键槽或横向孔。')

        with steps.step('save'):
            require(doc.invoke('ForceRebuild3', False), '回转轴零件强制重建失败。')
            evidence = verify(doc, plan, plan['slots'], plan['cross_holes'])
            save_as(doc, part)

    with steps.step('reopen'):
        with open_model(app, part) as (doc, _):
            persisted = verify(doc, plan, plan['slots'], plan['cross_holes'])
            tree = {f.invoke('Name'): f for f in features(doc)}
            order = [n for sketch, feature in zip(specifications, solid, strict=True) for n in (sketch[0], feature)]
            require([name for name in tree if name in order] == order, '回读到的回转轴草图与特征树顺序不符。')
            persisted['sketches'] = [sketch_record(tree[name], geometry, family)
                                     for name, geometry, family in specifications]
            persisted['cosmetic_threads'] = _read_threads(tree[solid[0]], plan)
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
        'threads': plan['threads'],
        'cosmetic_threads': persisted['cosmetic_threads'],
        'driving_dimension_values': driving_values(sketches),
    }
