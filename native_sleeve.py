"""Native SolidWorks revolution and keyway cuts for a turned sleeve, with readback after reopening."""
from contextlib import ExitStack
from math import atan, degrees, hypot, isclose, pi

from cad_sources import running_app
from connections import WorkbenchError
from drawing_layout import extremes
from native_sw import (active_check, features, new_document, open_model, part_metrics,
                       require, save_as, sketch_on_datum, template)
from sketch_constraints import dimension_input, sketch_record
from sleeve_reconstruction import expected_volume

TOP_PLANE = 1


def meters(point):
    return (point[0] / 1000, point[1] / 1000, 0.)


def arc_direction(start, end, center):
    cross = (start[0] - center[0]) * (end[1] - center[1]) - (start[1] - center[1]) * (end[0] - center[0])
    return 1 if cross > 0 else -1


def ring_sketch(doc, plan, name):
    pieces = [(meters(row[0]), meters(row[1])) if len(row) == 2 else
              (meters(row[0]), meters(row[1]), meters(row[2]), arc_direction(*row)) for row in plan['outline']]
    axis = (meters((0., 0.)), meters((plan['length'], 0.)))

    def draw(manager):
        entities = [manager.invoke('CreateLine', *row[0], *row[1]) if len(row) == 2 else
                    manager.invoke('CreateArc', *row[2], *row[0], *row[1], row[3]) for row in pieces]
        require(all(entities), f'无法建立「{name}」的全部草图图元。')
        center = manager.invoke('CreateCenterLine', *axis[0], *axis[1])
        require(center is not None, '无法建立回转中心线。')
        return [*entities, center]

    expected = [*pieces, axis]
    return expected, sketch_on_datum(doc, name, draw, expected, 'ring_path', drive=section_drive(plan))


def design_dimensions(plan):
    """Driving values that mirror the drawing: radii for printed diameters, the taper angle and axial lengths."""
    length, radius = plan['length'], plan['outer_radius']
    values = [('外径', 'Ø', radius), ('总长', '', length)]
    for row in plan['bore']:
        if row['form'] == 'taper':
            values += [(f'锥孔 {row["callout"]} 所注端', 'Ø', row['printed_diameter'] / 2),
                       (f'锥孔 {row["callout"]} 半锥角', '°', row['half_angle_deg'])]
        else:
            values.append((f'内孔 {row["callout"]}' + ('（螺纹小径）' if row['form'] == 'thread' else ''), 'Ø',
                           row['left_diameter'] / 2))
    for a, b in zip(plan['bore'], plan['bore'][1:]):
        station = a['to']
        from_right = station_from_right(plan, station)
        values.append((f'内孔台阶 {station:g} mm', '', length - station if from_right else station))
    values += [(f'{row["station"]:g} mm 处圆角', 'R', row['radius']) for row in plan['fillets']]
    for edge, size in plan['chamfers'].items():
        values.append(('左端倒角' if edge == 'outer_left' else '右端倒角', 'C', size))
    return values


def station_from_right(plan, station):
    chain = plan['drawing_geometry'].get('evidence', {}).get('axial_chain', [])
    pairs = {(round(a, 6), round(b, 6)) for a, b, _ in chain}
    return (round(station, 6), round(plan['length'], 6)) in pairs and (0., round(station, 6)) not in pairs


def section_drive(plan):
    from sketch_constraints import add_constraint, select, xyz

    length, radius = plan['length'], plan['outer_radius']
    m = lambda v: v / 1000

    def drive(doc, loop, axis, origin):
        rows = list(zip(plan['outline'], loop))

        def line(test):
            found = [entity for piece, entity in rows if len(piece) == 2 and test(*piece)]
            require(len(found) == 1, '回转截面草图的端面或台阶不能唯一定位。')
            return found[0]

        def point(entity, x, y):
            for method in ('GetStartPoint2', 'GetEndPoint2'):
                p = entity.invoke(method)
                if hypot(xyz(p)[0] - m(x), xyz(p)[1] - m(y)) < 1e-9:
                    return p
            raise WorkbenchError('回转截面草图缺少所需端点。')

        def dimension(objects, where, method='AddDimension2'):
            select(doc, *objects)
            display = doc.invoke(method, m(where[0]), m(where[1]), 0.)
            dim = display.invoke('GetDimension2', 0) if display else None
            require(dim is not None and dim.invoke('DrivenState') == 2, '回转截面的设计驱动尺寸未建立。')

        for piece, entity in rows:
            if len(piece) == 2:
                (x0, y0), (x1, y1) = piece
                if isclose(y0, y1, abs_tol=1e-9):
                    add_constraint(doc, 'sgHORIZONTAL2D', entity)
                elif isclose(x0, x1, abs_tol=1e-9):
                    add_constraint(doc, 'sgVERTICAL2D', entity)
        for (piece, entity), (following_piece, following) in zip(rows, rows[1:] + rows[:1]):
            if len(piece) == 3 or len(following_piece) == 3:
                add_constraint(doc, 'sgTANGENT', entity, following)
        left = line(lambda p, q: isclose(p[0], 0, abs_tol=1e-9) and isclose(q[0], 0, abs_tol=1e-9))
        right = line(lambda p, q: isclose(p[0], length, abs_tol=1e-9) and isclose(q[0], length, abs_tol=1e-9))
        add_constraint(doc, 'sgCOINCIDENT', origin, left)
        add_constraint(doc, 'sgCOINCIDENT', axis.invoke('GetEndPoint2'), right)
        outer = line(lambda p, q: isclose(p[1], radius, abs_tol=1e-9) and isclose(q[1], radius, abs_tol=1e-9))
        dimension((outer, axis), (length / 2, -radius - 12))
        dimension((left, right), (length / 2, radius + 14))
        for index, row in enumerate(plan['bore']):
            a, b = row['from'], row['to']
            if row['form'] == 'taper':
                taper = line(lambda p, q: {round(p[0], 6), round(q[0], 6)} == {round(a, 6), round(b, 6)}
                             and not isclose(p[1], q[1], abs_tol=1e-9))
                end_x = a if row['printed_end'] == 'left' else b
                dimension((point(taper, end_x, row['printed_diameter'] / 2), axis), (end_x, -6 - 4 * index))
                dimension((taper, axis), ((a + b) / 2 - 8, (row['left_diameter'] + row['right_diameter']) / 8))
            else:
                r = row['left_diameter'] / 2
                bore = line(lambda p, q: isclose(p[1], r, abs_tol=1e-9) and isclose(q[1], r, abs_tol=1e-9)
                            and min(p[0], q[0]) >= a - 1e-6 and max(p[0], q[0]) <= b + 1e-6)
                dimension((bore, axis), ((a + b) / 2, -6 - 4 * index))
        for a, b in zip(plan['bore'], plan['bore'][1:]):
            station = a['to']
            step = line(lambda p, q: isclose(p[0], station, abs_tol=1e-9) and isclose(q[0], station, abs_tol=1e-9))
            reference = right if station_from_right(plan, station) else left
            dimension((reference, step), (station, radius + 6))
        for piece, entity in rows:
            if len(piece) == 3:
                cx, cy = piece[2]
                dimension((entity,), (cx + 3, cy + 3))
        for edge, size in plan['chamfers'].items():
            x = 0. if edge == 'outer_left' else length
            sign = 1 if edge == 'outer_left' else -1
            chamfer = line(lambda p, q: {round(p[0], 6), round(q[0], 6)} == {round(x, 6), round(x + sign * size, 6)}
                           and not isclose(p[1], q[1], abs_tol=1e-9))
            ends = (point(chamfer, x, radius - size), point(chamfer, x + sign * size, radius))
            dimension(ends, (x + sign * size / 2, radius + 3), 'AddHorizontalDimension2')
            dimension(ends, (x - sign * 4, radius - size / 2), 'AddVerticalDimension2')

    return drive


def slot_sketch(doc, slot, name):
    x, length, width = slot['x'], slot['length'], slot['width']
    r = width / 2
    a, b = x + r, x + length - r
    lo, hi, upper_hi, upper_lo = (a, -r), (b, -r), (b, r), (a, r)
    path = [(lo, hi), (hi, upper_hi, (b, 0.), 1), (upper_hi, upper_lo), (upper_lo, lo, (a, 0.), 1)]
    expected = [tuple(meters(p) for p in row[:3]) + row[3:] for row in path]

    def draw(manager):
        entities = [manager.invoke('CreateLine', *row[0], *row[1]) if len(row) == 2 else
                    manager.invoke('CreateArc', *row[2], *row[0], *row[1], row[3]) for row in expected]
        require(all(entities), f'无法建立「{name}」的全部草图图元。')
        return entities

    return expected, sketch_on_datum(doc, name, draw, expected, 'slot', plane=TOP_PLANE)


def verify(doc, plan, slots):
    info = part_metrics(doc)
    body, = doc.invoke('GetBodies2', 0, False)
    bounds = [[1000 * p for p in span] for span in extremes(body)]
    expected = expected_volume(plan, slots)
    require(isclose(info['volume_mm3'], expected, rel_tol=1e-5, abs_tol=.01),
            f'回读轴套实体体积 {info["volume_mm3"]:.3f} mm³ 与图纸计算 {expected:.3f} mm³ 不符。')
    close = lambda a, b, tol=.003: isclose(a, b, abs_tol=tol)
    length, radius = plan['length'], plan['outer_radius']
    require(all(close(a, b) for got, want in zip(bounds, [(0, length), (-radius, radius), (-radius, radius)], strict=True)
                for a, b in zip(got, want)), '回读轴套总长或外径不符。')
    axial, cones, rounds, cutters, floors = [], [], [], [], []
    for face in body.invoke('GetFaces'):
        surface = face.invoke('GetSurface')
        lo_x, lo_y, lo_z, hi_x, hi_y, hi_z = [v * 1000 for v in face.invoke('GetBox')]
        if surface.invoke('IsCylinder'):
            x, y, z, dx, dy, dz, r = surface.invoke('CylinderParams')
            if abs(dx) > .999999 and abs(y) + abs(z) < 3e-6:
                axial.append((lo_x, hi_x, r * 1000))
            elif abs(dy) > .999999:
                cutters.append((x * 1000, z * 1000, r * 1000))
        elif surface.invoke('IsCone'):
            params = surface.invoke('ConeParams')
            cones.append({'from_mm': lo_x, 'to_mm': hi_x, 'half_angle_deg': degrees(params[7])})
        elif surface.invoke('IsTorus'):
            p = surface.invoke('TorusParams')
            rounds.append((p[0] * 1000, p[6] * 1000, p[7] * 1000))
        elif surface.invoke('IsPlane') and close(lo_y, hi_y) and lo_y > 0:
            floors.append((lo_x, hi_x, lo_z, hi_z, lo_y, face.invoke('GetArea') * 1e6))
    c_left, c_right = plan['chamfers'].get('outer_left', 0.), plan['chamfers'].get('outer_right', 0.)
    lands = [(c_left, length - c_right, radius)]
    fillet_at = {row['station']: row['radius'] for row in plan['fillets']}
    for segment in plan['bore']:
        if segment['form'] == 'taper':
            continue
        lo, hi = segment['from'], segment['to']
        lo += fillet_at.get(lo, 0.) if segment['form'] == 'cylinder' and lo else 0.
        hi -= fillet_at.get(hi, 0.) if segment['form'] == 'cylinder' and hi != length else 0.
        lands.append((lo, hi, segment['left_diameter'] / 2))
    faces = []
    for lo, hi, r in lands:
        require(any(close(a, lo) and close(b, hi) and close(c, r) for a, b, c in axial),
                f'回读圆柱面位置或直径不符，轴向 {lo:g}–{hi:g} mm，直径 {2 * r:g} mm。')
        faces.append({'from_mm': lo, 'to_mm': hi, 'diameter_mm': 2 * r})
    tapers = [s for s in plan['bore'] if s['form'] == 'taper']
    require(len(cones) == len(tapers) + len(plan['chamfers']), '锥孔与端部倒角的锥面数量回读不符。')
    for segment in tapers:
        require(any(close(c['from_mm'], segment['from']) and close(c['to_mm'], segment['to'])
                    and isclose(c['half_angle_deg'], segment['half_angle_deg'], abs_tol=1e-4) for c in cones),
                f'锥孔 {segment["callout"]} 的轴向范围或半锥角回读不符。')
    require(len(rounds) == len(plan['fillets']), '内孔台阶圆角数量回读不符。')
    for row in plan['fillets']:
        station, rho = row['station'], row['radius']
        require(any(close(abs(x - station), rho) and close(minor, rho) for x, major, minor in rounds),
                f'{station:g} mm 处的内孔圆角回读不符。')
    keyways = []
    for slot in slots:
        x, span, width, floor = (slot[k] for k in ('x', 'length', 'width', 'floor'))
        r = width / 2
        want = (x, x + span, -r, r, floor, (span - width) * width + pi * r * r)
        require(any(all(close(a, b, .005 if i == 5 else .003) for i, (a, b) in enumerate(zip(row, want))) for row in floors),
                f'{slot["section"]} 键槽底面长度、宽度、深度或位置回读不符。')
        require(all(any(close(a, c) and close(b, 0) and close(rr, r) for a, b, rr in cutters) for c in (x + r, x + span - r)),
                f'{slot["section"]} 键槽圆头回读不符。')
        keyways.append({key: slot[key] for key in ('section', 'x', 'length', 'width', 'depth', 'floor')})
    return {**info, 'expected_volume_mm3': expected, 'envelope_mm': [b - a for a, b in bounds],
            'cylindrical_faces_mm': faces, 'taper_faces': [c for c in cones if c['half_angle_deg'] < 40],
            'chamfer_cone_count': len(cones) - len(tapers), 'bore_fillet_count': len(rounds), 'keyways_mm': keyways}


def make_turned_sleeve(plan, output, steps, *, preview=None):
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
            name = 'Sleeve Section'
            geometry, record = ring_sketch(doc, plan, name)
            sketches.append(record)
            s_actual = record['name']
            specifications.append((s_actual, geometry, 'ring_path'))
            profile = doc.invoke('FeatureByName', s_actual).invoke('GetSpecificFeature2')
            axes = [seg for seg in profile.invoke('GetSketchSegments') if seg.invoke('ConstructionGeometry')]
            require(len(axes) == 1, '无法唯一定位轴套草图的回转中心线。')
            axis_data = doc.invoke('SelectionManager').invoke('CreateSelectData')
            axis_data.put('Mark', 4)
            require(axes[0].invoke('Select4', True, axis_data.dispatch), '选中回转中心线失败。')
            active_check(app, doc)
            revolve = fm.invoke('FeatureRevolve2', True, True, False, False, False, False, 0, 0, 2 * pi, 0.,
                                False, False, 0., 0., 0, 0., 0., True, True, True)
            require(revolve is not None, 'SolidWorks 无法回转轴套截面。')
            solid.append(str(revolve.invoke('Name')))
            verify(doc, plan, [])
            threads = [cosmetic_thread(doc, fm, plan, row) for row in plan['threads']]
            if preview:
                preview('SolidWorks', app, doc, '回转成形')
            step['summary'] = ('外圆、锥孔、台阶孔、螺纹底孔、倒角和圆角已按回转面回读。'
                               + (f'已加 {len(threads)} 处装饰螺纹线。' if threads else ''))
        if plan['slots']:
            with steps.step('keyways') as step:
                for index, slot in enumerate(plan['slots']):
                    name = f"Keyway {slot['section']} Profile"
                    geometry, record = slot_sketch(doc, slot, name)
                    sketches.append(record)
                    specifications.append((record['name'], geometry, 'slot'))
                    clearance = (slot['radius'] + 2) / 1000
                    depth = clearance - slot['floor'] / 1000
                    active_check(app, doc)
                    cut = fm.invoke('FeatureCut4', True, False, False, 0, 0, depth, 0.,
                                    False, False, False, False, 0., 0., False, False, False, False,
                                    False, True, True, False, False, False, 3, clearance, False, False)
                    require(cut is not None, f'{slot["section"]} 键槽盲切除失败。')
                    solid.append(str(cut.invoke('Name')))
                    verify(doc, plan, plan['slots'][:index + 1])
                    if preview:
                        preview('SolidWorks', app, doc, f'切除键槽 {slot["section"]}')
                step['summary'] = f'{len(plan["slots"])} 个键槽已按槽宽、槽底和轴向位置回读。'
        else:
            steps.omit('keyways', '源图无键槽。')
        with steps.step('save'):
            require(doc.invoke('ForceRebuild3', False), '轴套零件强制重建失败。')
            evidence = verify(doc, plan, plan['slots'])
            save_as(doc, part)
    with steps.step('reopen'):
        with open_model(app, part) as (doc, _):
            persisted = verify(doc, plan, plan['slots'])
            tree = {f.invoke('Name'): f for f in features(doc)}
            order = [n for sketch, feature in zip(specifications, solid, strict=True) for n in (sketch[0], feature)]
            require([name for name in tree if name in order] == order, '回读到的轴套草图和特征树顺序不符。')
            persisted['sketches'] = [sketch_record(tree[name], geometry, family)
                                     for name, geometry, family in specifications]
            def normal(row):
                # SolidWorks reports line-to-centerline dimensions as radial after reopening; values must not change.
                return {**row, 'driving_dimensions': sorted(d['system_value'] for d in row['driving_dimensions'])}
            changed = [(a['name'], key) for a, b in zip(persisted['sketches'], sketches, strict=True)
                       for key in a if normal(a)[key] != normal(b)[key]]
            if changed:
                from connections import save_json
                save_json(output / '草图回读差异.json', {'created': sketches, 'reopened': persisted['sketches']})
            require(not changed, '保存重开后的轴套草图或驱动尺寸发生变化：' + '、'.join(f'{n}.{k}' for n, k in changed))
            design = check_design_dimensions(plan, persisted['sketches'][0])
            persisted['cosmetic_threads'] = read_threads(tree[solid[0]], plan)
            types = [tree[name].invoke('GetTypeName2') for name in solid]
    return {**evidence, 'reopened': persisted, 'native_feature_types': types, 'feature_names': order,
            'solidworks_version': app.invoke('RevisionNumber'), 'template': seed.name,
            'constraint_status': 'all_sketches_fully_defined', 'sketches': sketches,
            'solid_feature_count': len(types), 'ordered_operations': plan['ordered_operations'],
            'threads': plan['threads'], 'design_dimensions': design, 'cosmetic_threads': persisted['cosmetic_threads'],
            'driving_dimension_values': driving_values(sketches)}


def thread_edge(doc, plan, row):
    """The circular edge where the tapped bore meets its open end face."""
    body, = doc.invoke('GetBodies2', 0, False)
    x = (plan['length'] if row['to'] == plan['length'] else 0.) / 1000
    minor = row['minor'] / 2000
    found = []
    for face in body.invoke('GetFaces'):
        box = face.invoke('GetBox')
        if not (face.invoke('GetSurface').invoke('IsPlane') and isclose(box[0], x, abs_tol=1e-8)
                and isclose(box[3], x, abs_tol=1e-8)):
            continue
        for edge in face.invoke('GetEdges'):
            curve = edge.invoke('GetCurve')
            if curve.invoke('IsCircle') and isclose(curve.invoke('CircleParams')[6], minor, abs_tol=1e-8):
                found.append(edge)
    require(len(found) == 1, f'未能唯一定位 {row["callout"]} 螺纹底孔的端面圆边。')
    return found[0]


def cosmetic_thread(doc, fm, plan, row):
    edge = thread_edge(doc, plan, row)
    data = doc.invoke('SelectionManager').invoke('CreateSelectData')
    doc.invoke('ClearSelection2', True, returns=False)
    require(edge.invoke('Select4', False, data.dispatch), '选中螺纹底孔端面圆边失败。')
    length = (row['to'] - row['from']) / 1000
    feature = fm.invoke('InsertCosmeticThread2', 0, row['nominal'] / 1000, length, row['callout'])
    require(feature is not None and feature.invoke('GetTypeName2') == 'CosmeticThread',
            f'{row["callout"]} 装饰螺纹线未生成。')
    doc.invoke('ClearSelection2', True, returns=False)
    return str(feature.invoke('Name'))


def read_threads(revolve, plan):
    found = []
    sub = revolve.invoke('GetFirstSubFeature')
    while sub is not None:
        if sub.invoke('GetTypeName2') == 'CosmeticThread':
            definition = sub.invoke('GetDefinition')
            found.append({'name': sub.invoke('Name'), 'diameter_mm': definition.invoke('Diameter') * 1000,
                          'callout': definition.invoke('ThreadCallout')})
        sub = sub.invoke('GetNextSubFeature')
    require(len(found) == len(plan['threads']) and all(
        any(isclose(f['diameter_mm'], row['nominal'], abs_tol=1e-6) and f['callout'] == row['callout'] for f in found)
        for row in plan['threads']), '重开后装饰螺纹线的公称直径或代号与图纸不符。')
    return found


def driving_values(sketches):
    return [{'sketch': row['name'], 'values': sorted({round(d['system_value'] * (1 if d['display_type'] == 3 else 1000), 6)
                                                      for d in row['driving_dimensions']})} for row in sketches]


def check_design_dimensions(plan, record):
    """Every drawing value must drive the section sketch; angles are compared in radians."""
    from math import radians

    remaining = [d['system_value'] for d in record['driving_dimensions']]
    rows = []
    for label, kind, value in design_dimensions(plan):
        target = radians(value) if kind == '°' else value / 1000
        hit = next((i for i, v in enumerate(remaining) if isclose(v, target, abs_tol=1e-9)), None)
        require(hit is not None, f'轴套截面缺少「{label}」的驱动尺寸（{kind}{value:g}）。')
        remaining.pop(hit)
        printed = f'Ø{2 * value:g}' if kind == 'Ø' else f'{value:.4g}°' if kind == '°' else f'{kind}{value:g}'
        rows.append({'item': label, 'drawing_value': printed,
                     'sketch_value': f'{value:.4g}°' if kind == '°' else f'{value:g} mm' + ('（半径）' if kind == 'Ø' else '')})
    return rows
