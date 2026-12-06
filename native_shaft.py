"""Native SolidWorks revolution and blind cuts for a dimensioned stepped shaft."""
from contextlib import ExitStack
from math import cos, dist, isclose, pi, sin, sqrt

from cad_sources import running_app
from drawing_layout import extremes
from native_sw import (active_check, features, new_document, open_model, part_metrics,
                       require, save_as, sketch_on_datum, template)
from sketch_constraints import dimension_input, sketch_record, xyz


def meters(point):
    return (*[n/1000 for n in point], 0.)


def sketch_path(doc, name, pieces, family):
    expected = [tuple(meters(point) for point in row[:3]) + row[3:] for row in pieces]

    def draw(manager):
        entities = [manager.invoke('CreateLine', *row[0], *row[1]) if len(row) == 2 else
                    manager.invoke('CreateArc', *row[2], *row[0], *row[1], row[3]) for row in expected]
        require(all(entities), f'无法建立「{name}」的全部草图图元。')
        return entities

    return expected, sketch_on_datum(doc, name, draw, expected, family)


def volume(plan, slots):
    from numpy.polynomial.legendre import leggauss

    nodes, weights = leggauss(32)

    def integrate(fn, left, right):
        half = (right-left)/2
        return float(half*sum(w*fn(left+half*(t+1)) for t, w in zip(nodes, weights, strict=True)))

    total = 0.
    for row in plan['outline'][:-1]:
        (x, y), (end, height) = row[:2]
        if end == x:
            continue
        if len(row) == 2:
            total += pi*(end-x)*(y*y+y*height+height*height)/3
        else:
            cx, cy = row[2]
            r = dist((x, y), (cx, cy))
            total += pi*integrate(lambda angle: (cy-r*sin(angle))**2*r*sin(angle), 0, pi/2)
    for slot in slots:
        r = slot['width']/2
        floor, radius = slot['floor'], slot['radius']
        total -= integrate(lambda theta: (sqrt(radius**2-(r*sin(theta))**2)-floor)
                           * (slot['length']-2*r+2*r*cos(theta))*r*cos(theta), -pi/2, pi/2)
    return total


def verify(doc, plan, slots):
    info = part_metrics(doc)
    body, = doc.invoke('GetBodies2', 0, False)
    bounds = [[1000*p for p in span] for span in extremes(body)]
    expected = volume(plan, slots)
    require(isclose(info['volume_mm3'], expected, rel_tol=1e-5, abs_tol=.003),
            f'回读轴实体体积 {info["volume_mm3"]:.3f} mm³ 与图纸计算 {expected:.3f} mm³ 不符。')
    close = lambda a, b: isclose(a, b, abs_tol=.003)
    outside = max(land['radius'] for land in plan['lands'])
    require(all(close(a, b) for got, row in zip(bounds, [(0, plan['lands'][-1]['end']),
                   (-outside, outside), (-outside, outside)], strict=True) for a, b in zip(got, row)),
            '回读轴向尺寸或最大外径不符。')
    axial, flat, cutters, rounds, cones = [], [], [], [], []
    for face in body.invoke('GetFaces'):
        surface = face.invoke('GetSurface')
        if surface.invoke('IsCylinder'):
            x, y, z, dx, dy, dz, radius = surface.invoke('CylinderParams')
            if abs(dx) > .999999 and abs(y)+abs(z) < 3e-6:
                lo, _, _, hi, _, _ = face.invoke('GetBox')
                axial.append((lo*1000, hi*1000, radius*1000))
            elif abs(dz) > .999999:
                cutters.append((x*1000, y*1000, radius*1000))
        elif surface.invoke('IsPlane'):
            lo, bottom, z, hi, top, zmax = [a*1000 for a in face.invoke('GetBox')]
            if close(z, zmax):
                flat.append((lo, hi, bottom, top, z, face.invoke('GetArea')*1e6))
        elif surface.invoke('IsTorus'):
            rounds.append(surface.invoke('TorusParams'))
        elif surface.invoke('IsCone'):
            cones.append(face)
    diameters = []
    for (lo, r), (hi, h), *arc in plan['outline'][:-1]:
        if not arc and r == h and hi > lo and r > 0:
            require(any(close(a, lo) and close(b, hi) and close(c, r) for a,b,c in axial),
                    f'回读轴面位置或直径不符，轴向 {lo:g}–{hi:g} mm，直径 {2*r:g} mm。')
            diameters.append({'from_mm': lo, 'to_mm': hi, 'diameter_mm': 2*r})
    expected_rounds = [(row[2], dist(row[0], row[2])) for row in plan['outline'] if len(row) == 4]
    require(len(rounds) == len(expected_rounds) and all(
        any(close(p[0]*1000, x) and close(p[6]*1000, y) and close(p[7]*1000, radius)
            for p in rounds) for (x, y), radius in expected_rounds), '轴肩圆角回读与半径或轴向位置不符。')
    require(len(cones) == len(plan['drawing_geometry']['chamfers']), '端面倒角数量回读不符。')
    checks = []
    for slot in slots:
        x, length, width, floor = (slot[k] for k in ('x', 'length', 'width', 'floor'))
        r = width/2
        expected_floor = (x, x+length, -r, r, floor, (length-width)*width + pi*r*r)
        require(any(all(close(a, b) for a,b in zip(row, expected_floor)) for row in flat),
                f'{slot["section"]} 键槽底面长度、宽度、深度或位置回读不符。')
        require(all(any(close(a, center) and close(b, 0) and close(c, r) for a,b,c in cutters)
                    for center in (x+r, x+length-r)), f'{slot["section"]} 键槽圆头回读不符。')
        checks.append({key: slot[key] for key in ('section', 'x', 'length', 'width', 'depth', 'floor')})
    return {**info, 'expected_volume_mm3': expected, 'envelope_mm': [b-a for a,b in bounds],
            'cylindrical_lands_mm': diameters, 'keyways_mm': checks, 'shoulder_fillet_count': len(rounds),
            'end_chamfer_count': len(cones)}


def make_stepped_shaft(plan, output, steps, *, preview=None):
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
            geometry, record = sketch_path(doc, name, [tuple(piece) for piece in plan['outline']], 'path')
            sketches.append(record)
            s_actual = record['name']
            specifications.append((s_actual, geometry, 'path'))
            profile = doc.invoke('FeatureByName', s_actual).invoke('GetSpecificFeature2')
            axes = [seg for seg in profile.invoke('GetSketchSegments') if seg.invoke('GetType') == 0
                    and all(abs(xyz(seg.invoke(method))[1]) < 1e-10 for method in ('GetStartPoint2', 'GetEndPoint2'))]
            require(len(axes) == 1, '无法唯一定位轴草图的回转边。')
            axis_data = doc.invoke('SelectionManager').invoke('CreateSelectData')
            axis_data.put('Mark', 4)
            require(axes[0].invoke('Select4', True, axis_data.dispatch), '选中轴回转线失败。')
            active_check(app, doc)
            revolve = fm.invoke('FeatureRevolve2', True, True, False, False, False, False, 0, 0, 2*pi, 0.,
                                False, False, 0., 0., 0, 0., 0., True, True, True)
            require(revolve is not None, 'SolidWorks 无法回转轴截面。')
            solid.append(str(revolve.invoke('Name')))
            verify(doc, plan, [])
            if preview:
                preview('SolidWorks', app, doc, '回转成形')
            step['summary'] = '回转体的圆柱、环槽、倒角和圆角已验证。'
        if plan['slots']:
            with steps.step('keyways') as step:
                for index, slot in enumerate(plan['slots']):
                    x, length, width, floor = (slot[k] for k in ('x','length','width','floor'))
                    r = width/2
                    a, b = x+r, x+length-r
                    lo, hi, upper_hi, upper_lo = (a,-r), (b,-r), (b,r), (a,r)
                    path = [(lo, hi), (hi, upper_hi, (b,0.), 1), (upper_hi, upper_lo), (upper_lo, lo, (a,0.), 1)]
                    name = f"Keyway {slot['section']} Profile"
                    geometry, record = sketch_path(doc, name, path, 'slot')
                    sketches.append(record)
                    specifications.append((record['name'], geometry, 'slot'))
                    clearance = (slot['radius']+2)/1000
                    depth = clearance-floor/1000
                    active_check(app, doc)
                    cut = fm.invoke('FeatureCut4', True, False, False, 0, 0, depth, 0.,
                                    False, False, False, False, 0., 0., False, False, False, False,
                                    False, True, True, False, False, False, 3, clearance, False, False)
                    require(cut is not None, f'{slot["section"]} 键槽盲切除失败。')
                    solid.append(str(cut.invoke('Name')))
                    verify(doc, plan, plan['slots'][:index+1])
                    if preview:
                        preview('SolidWorks', app, doc, f'切除键槽 {slot["section"]}')
                step['summary'] = f'{len(plan["slots"])} 个键槽已按移出断面核对。'
        else:
            steps.omit('keyways', '源图无键槽。')
        with steps.step('save'):
            require(doc.invoke('ForceRebuild3', False), '轴零件强制重建失败。')
            evidence = verify(doc, plan, plan['slots'])
            save_as(doc, part)
    with steps.step('reopen'):
        with open_model(app, part) as (doc, _):
            persisted = verify(doc, plan, plan['slots'])
            tree = {f.invoke('Name'): f for f in features(doc)}
            order = [n for sketch, feature in zip(specifications, solid, strict=True) for n in (sketch[0], feature)]
            require([name for name in tree if name in order] == order, '回读到的轴草图和特征树顺序不符。')
            persisted['sketches'] = [sketch_record(tree[name], geometry, family)
                                     for name, geometry, family in specifications]
            require(persisted['sketches'] == sketches, '保存重开后的轴草图或驱动尺寸发生变化。')
            types = [tree[name].invoke('GetTypeName2') for name in solid]
    return {**evidence, 'reopened': persisted, 'native_feature_types': types, 'feature_names': order,
            'solidworks_version': app.invoke('RevisionNumber'), 'template': seed.name,
            'constraint_status': 'all_sketches_fully_defined', 'sketches': sketches,
            'solid_feature_count': len(types), 'ordered_operations': plan['ordered_operations']}
