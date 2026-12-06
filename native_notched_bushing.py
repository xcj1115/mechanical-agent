"""Native SolidWorks builder and reopen verifier for PDF-driven notched bushings."""
from __future__ import annotations

from contextlib import ExitStack
from math import isclose, pi

from cad_sources import running_app
from drawing_layout import extremes
from native_sleeve import driving_values
from native_sw import (active_check, features, new_document, open_model, part_metrics,
                       require, save_as, sketch_on_datum, template)
from notched_bushing_reconstruction import expected_volume
from sketch_constraints import dimension_input, sketch_record


def meters(point):
    return (point[0] / 1000.0, point[1] / 1000.0, 0.0)


def _bushing_profile_sketch(doc, plan, name):
    loop = [tuple(meters(p) for p in row) for row in plan['outline']]
    axis = ((0.0, 0.0, 0.0), (plan['length'] / 1000.0, 0.0, 0.0))
    expected = [*loop, axis]

    def draw(manager):
        entities = [manager.invoke('CreateLine', *row[0], *row[1]) for row in loop]
        centerline = manager.invoke('CreateCenterLine', *axis[0], *axis[1])
        require(all(entities) and centerline is not None, f'无法建立「{name}」的全部回转草图图元。')
        return [*entities, centerline]

    return expected, sketch_on_datum(doc, name, draw, expected, 'ring_path', plane=0)


def _notch_sketch(doc, notch, name):
    cx, cy, r = notch['cx'] / 1000.0, notch['cy'] / 1000.0, notch['radius'] / 1000.0
    expected = [(cx, cy, 0.0, r)]

    def draw(manager):
        circle = manager.invoke('CreateCircleByRadius', cx, cy, 0.0, r)
        require(circle is not None, f'无法建立「{name}」的偏心圆弧切除草图。')
        return [circle]

    return expected, sketch_on_datum(doc, name, draw, expected, 'eccentric_circle', plane=0)


def _add_bore_cosmetic_thread(doc, fm, row):
    body, = doc.invoke('GetBodies2', 0, False)
    r_minor = row['minor'] / 2000.0
    found = []
    for face in body.invoke('GetFaces'):
        surf = face.invoke('GetSurface')
        if not surf.invoke('IsCylinder'):
            continue
        *_, dx, _, _, r = surf.invoke('CylinderParams')
        if abs(dx) < .999999 or not isclose(r, r_minor, abs_tol=1e-7):
            continue
        for edge in face.invoke('GetEdges') or ():
            curve = edge.invoke('GetCurve')
            if not curve.invoke('IsCircle'):
                continue
            cx, cy, cz, ex, _, _, cr = curve.invoke('CircleParams')
            if abs(ex) > .999999 and abs(cy) + abs(cz) < 1e-7 and isclose(cr, r_minor, abs_tol=1e-7) and isclose(cx, 0.0, abs_tol=1e-6):
                found.append(edge)
    require(len(found) == 1, f'未能唯一定位内螺纹 {row["callout"]} 的孔口边线。')
    data = doc.invoke('SelectionManager').invoke('CreateSelectData')
    doc.invoke('ClearSelection2', True, returns=False)
    require(found[0].invoke('Select4', False, data.dispatch), f'选中内螺纹 {row["callout"]} 孔口边线失败。')
    span_m = (row['to'] - row['from']) / 1000.0
    feature = fm.invoke('InsertCosmeticThread2', 0, row['nominal'] / 1000.0, span_m, row['callout'])
    require(feature is not None and feature.invoke('GetTypeName2') == 'CosmeticThread',
            f'内螺纹 {row["callout"]} 装饰螺纹线未生成。')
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
        any(isclose(f['diameter_mm'], row['nominal'], abs_tol=1e-3) and f['callout'] == row['callout'] for f in found)
        for row in plan['threads']
    ), '重开后内螺纹装饰线的大径或代号与图纸不符。')
    return found


def verify(doc, plan, *, with_notch=True):
    info = part_metrics(doc)
    body, = doc.invoke('GetBodies2', 0, False)
    bounds = [[1000.0 * p for p in span] for span in extremes(body)]
    expected = expected_volume(plan, with_notch=with_notch)
    require(isclose(info['volume_mm3'], expected, rel_tol=1e-4, abs_tol=0.05),
            f'回读衬套实体体积 {info["volume_mm3"]:.3f} mm³ 与理论值 {expected:.3f} mm³ 不符。')
    close = lambda a, b, tol=.006: isclose(a, b, abs_tol=tol)
    length, r_out, r_in = plan['length'], plan['outer_radius'], plan['bore_radius']
    require(all(close(a, b) for got, want in zip(bounds, [(0, length), (-r_out, r_out), (-r_out, r_out)], strict=True)
                for a, b in zip(got, want)),
            f'回读衬套总长或外径不符（实测 {[round(b - a, 3) for a, b in bounds]}）。')

    coaxial, z_cyls, cones = [], [], []
    for face in body.invoke('GetFaces'):
        surf = face.invoke('GetSurface')
        lo_x, lo_y, lo_z, hi_x, hi_y, hi_z = [v * 1000.0 for v in face.invoke('GetBox')]
        if surf.invoke('IsCylinder'):
            x, y, z, dx, dy, dz, r = surf.invoke('CylinderParams')
            if abs(dx) > .999999 and abs(y) + abs(z) < 3e-6:
                coaxial.append((lo_x, hi_x, r * 1000.0))
            elif abs(dz) > .999999:
                z_cyls.append((x * 1000.0, y * 1000.0, r * 1000.0))
        elif surf.invoke('IsCone'):
            cones.append((lo_x, hi_x))

    require(any(close(r, r_out) for _, _, r in coaxial), f'回读外圆面 Ø{2*r_out:g} 不符。')
    require(any(close(lo, 0.0) and close(hi, length) and close(r, r_in) for lo, hi, r in coaxial),
            f'回读贯通内孔 Ø{2*r_in:g} 不符。')
    require(len(cones) >= len(plan['chamfers']), '回读衬套端部倒角锥面缺失。')
    if with_notch:
        n = plan['notch']
        require(any(close(cx, n['cx']) and close(cy, n['cy']) and close(cr, n['radius']) for cx, cy, cr in z_cyls),
                f'回读偏心圆柱缺口 R{n["radius"]:g}（x={n["cx"]:g}，y={n["cy"]:g}）不符。')

    return {
        **info,
        'expected_volume_mm3': expected,
        'envelope_mm': [round(b - a, 4) for a, b in bounds],
        'outer_diameter_mm': round(2 * r_out, 6),
        'bore_diameter_mm': round(2 * r_in, 6),
        'notch_mm': plan['notch'] if with_notch else None,
    }


def make_notched_bushing(plan, output, steps, *, preview=None):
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
            name = 'Bushing Profile'
            geometry, record = _bushing_profile_sketch(doc, plan, name)
            sketches.append(record)
            b_actual = record['name']
            specifications.append((b_actual, geometry, 'ring_path'))
            profile = doc.invoke('FeatureByName', b_actual).invoke('GetSpecificFeature2')
            axes = [seg for seg in profile.invoke('GetSketchSegments') if seg.invoke('ConstructionGeometry')]
            require(len(axes) == 1, '无法唯一定位衬套草图的回转中心线。')
            axis_data = doc.invoke('SelectionManager').invoke('CreateSelectData')
            axis_data.put('Mark', 4)
            require(axes[0].invoke('Select4', True, axis_data.dispatch), '选中衬套回转中心线失败。')
            active_check(app, doc)
            revolve = fm.invoke('FeatureRevolve2', True, True, False, False, False, False, 0, 0, 2 * pi, 0.0,
                                False, False, 0.0, 0.0, 0, 0.0, 0.0, True, True, True)
            require(revolve is not None, 'SolidWorks 无法回转衬套截面。')
            solid.append(str(revolve.invoke('Name')))
            verify(doc, plan, with_notch=False)
            threads = [_add_bore_cosmetic_thread(doc, fm, row) for row in plan['threads']]
            if preview:
                preview('SolidWorks', app, doc, '衬套回转成形')
            step['summary'] = '衬套主体回转及内孔回读通过。' + (f'已加内螺纹装饰线 {threads[0]}。' if threads else '')

        with steps.step('notch') as step:
            nname = 'Eccentric Notch Profile'
            geometry, record = _notch_sketch(doc, plan['notch'], nname)
            sketches.append(record)
            specifications.append((record['name'], geometry, 'eccentric_circle'))
            active_check(app, doc)
            cut = fm.invoke('FeatureCut4', False, False, False, 1, 1, 0.0, 0.0,
                            False, False, False, False, 0.0, 0.0, False, False, False, False,
                            False, True, True, True, True, False, 0, 0.0, False, False)
            require(cut is not None, '偏心圆弧缺口双向贯穿切除失败。')
            solid.append(str(cut.invoke('Name')))
            verify(doc, plan, with_notch=True)
            if preview:
                preview('SolidWorks', app, doc, '偏心圆柱缺口切除')
            step['summary'] = f'已核验 R{plan["notch"]["radius"]:g} 偏心圆柱面切除。'

        with steps.step('save'):
            require(doc.invoke('ForceRebuild3', False), '衬套零件强制重建失败。')
            evidence = verify(doc, plan, with_notch=True)
            save_as(doc, part)

    with steps.step('reopen'):
        with open_model(app, part) as (doc, _):
            persisted = verify(doc, plan, with_notch=True)
            tree = {f.invoke('Name'): f for f in features(doc)}
            order = [n for sketch, feature in zip(specifications, solid, strict=True) for n in (sketch[0], feature)]
            require([name for name in tree if name in order] == order, '回读到的衬套草图与特征树顺序不符。')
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
