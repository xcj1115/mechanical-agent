"""Native SolidWorks commands and postconditions for local execution."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from math import dist, isclose, pi
import os
from pathlib import Path

from cad_sources import fingerprint, running_app
from connections import WorkbenchError, save_json
from drawing_intake import source_review
from workflow_steps import ASSEMBLY, DRAWING_PLAN, TRIAGE


def configuration(doc):
    return str(doc.invoke('ConfigurationManager').invoke('ActiveConfiguration').invoke('Name'))


def template(app, name):
    locations = str(app.invoke('GetUserPreferenceStringValue', 6)).split(';')
    if name == 'gb_part.prtdot':
        preferred = Path(str(app.invoke('GetUserPreferenceStringValue', 8)))
        locations.insert(0, str(preferred.parent))
    for location in locations:
        target = Path(location) / name
        if location and target.is_file():
            return target.resolve()
    raise WorkbenchError(f'未找到 SolidWorks 模板 {name}，请检查文档模板路径。')


def require(condition, message):
    if not condition:
        raise WorkbenchError(message)


def _set_sw_fast_ui(app, doc, enabled: bool, *, prev_command_in_progress=None):
    """Toggle SolidWorks viewport/FeatureManager redraw suppression during batch part builds.

    Returns the previous CommandInProgress flag when enabling so nested callers restore accurately.
    """
    prev = bool(app.optional('CommandInProgress', False)) if prev_command_in_progress is None else bool(prev_command_in_progress)
    try:
        app.put('CommandInProgress', True if enabled else prev)
    except Exception:
        pass
    if doc is None:
        return prev
    flag = not enabled
    try:
        fm = doc.invoke('FeatureManager')
        if fm is not None:
            fm.put('EnableFeatureTree', flag)
            fm.put('EnableFeatureTreeWindow', flag)
    except Exception:
        pass
    try:
        view = doc.invoke('ActiveView')
        if view is not None:
            view.put('EnableGraphicsUpdate', flag)
    except Exception:
        pass
    return prev


def restore_doc_ui(doc):
    """Ensure FeatureManager and viewport graphics updates are enabled (e.g. before SaveAs3 or SaveBMP)."""
    if doc is None:
        return
    try:
        fm = doc.invoke('FeatureManager')
        if fm is not None:
            fm.put('EnableFeatureTree', True)
            fm.put('EnableFeatureTreeWindow', True)
    except Exception:
        pass
    try:
        view = doc.invoke('ActiveView')
        if view is not None:
            view.put('EnableGraphicsUpdate', True)
    except Exception:
        pass


def save_as(doc, path):
    require(not path.exists(), f'输出已存在：{path.name}')
    restore_doc_ui(doc)
    errors = doc.invoke('SaveAs3', str(path), 0, 1)
    require(errors == 0 and path.is_file() and path.stat().st_size > 0,
            f'SolidWorks 未成功保存 {path.name}（错误码 {errors}）。')


def same_path(v, p):
    return os.path.normcase(os.path.abspath(str(v))) == os.path.normcase(str(p))


@contextmanager
def open_model(app, path, allow_readonly_load_update=False, allow_pending_rebuild=False):
    current = app.invoke('GetOpenDocumentByName', str(path))
    owned = current is None
    warnings = 0
    prev_cmd = None
    if owned:
        if not allow_readonly_load_update:
            prev_cmd = bool(app.optional('CommandInProgress', False))
            try:
                app.put('CommandInProgress', True)
            except Exception:
                pass
        spec = app.invoke('GetOpenDocSpec', str(path))
        spec.put('ReadOnly', True)
        spec.put('Silent', True)
        current = app.invoke('OpenDoc7', spec.dispatch)
        if current is None:
            if prev_cmd is not None:
                try:
                    app.put('CommandInProgress', prev_cmd)
                except Exception:
                    pass
            error, warning = spec.invoke('Error'), spec.invoke('Warning')
            if error & 0x2000:  # swFutureVersion
                raise WorkbenchError('源模型由较新版本的 SolidWorks 保存；请切换至能够原生读取该文件的版本。')
            raise WorkbenchError(f'SolidWorks 打开文件失败（{error} / {warning}）。')
        warnings = spec.invoke('Warning')
    try:
        require(same_path(current.invoke('GetPathName'), path), '打开的模型路径与源文件不一致（可能已有同名文件）。')
        changed_on_open = bool(current.invoke('GetSaveFlag'))
        require(not changed_on_open or (allow_readonly_load_update and owned and not warnings
                and current.invoke('IsOpenedReadOnly')), '源模型有未保存的改动，请保存后再执行。')
        extension = current.invoke('Extension')
        require(not extension.optional('IsFutureVersion', False),
                '源模型由较新版本的 SolidWorks 保存；请切换至能够原生读取该文件的版本。')
        needs_rebuild = extension.invoke('NeedsRebuild2')
        require(allow_pending_rebuild or needs_rebuild == 0, '源模型需要重建并保存后才能出图。')
        yield current, {'opened_by_workbench': owned, 'load_warning': warnings,
                        'readonly_session_update': changed_on_open, 'needs_rebuild': needs_rebuild}
    finally:
        if owned and same_path(current.invoke('GetPathName'), path):
            app.invoke('CloseDoc', current.invoke('GetTitle'), returns=False)
        if owned and prev_cmd is not None:
            try:
                app.put('CommandInProgress', prev_cmd)
            except Exception:
                pass
        try:
            import tempfile
            app.invoke('SetCurrentWorkingDirectory', tempfile.gettempdir(), returns=False)
        except Exception:
            pass


def active_check(app, target):
    active = app.invoke('ActiveDoc')
    require(active is not None and active.dispatch == target.dispatch, '活动文档与新建目标不一致，停止写入。')


@contextmanager
def new_document(app, path, paper=0, *, preview=None):
    doc = app.invoke('NewDocument', str(path), paper, 0., 0.)
    require(doc is not None, 'SolidWorks 无法用选定模板创建文档。')
    fast_part = False
    prev_cmd = False
    try:
        active_check(app, doc)
        require(not doc.invoke('GetPathName'), '目标并非未保存的新文档。')
        if preview:
            preview('SolidWorks', app)
        if doc.invoke('GetType') == 1:
            fast_part = True
            prev_cmd = _set_sw_fast_ui(app, doc, True)
        yield doc
    finally:
        if fast_part:
            _set_sw_fast_ui(app, doc, False, prev_command_in_progress=prev_cmd)
        app.invoke('CloseDoc', doc.invoke('GetTitle'), returns=False)
        try:
            import tempfile
            app.invoke('SetCurrentWorkingDirectory', tempfile.gettempdir(), returns=False)
        except Exception:
            pass


def part_metrics(doc, expect_one=True):
    bodies = doc.invoke('GetBodies2', 0, False) or ()
    require(bool(bodies) and (not expect_one or len(bodies) == 1),
            f'零件实体数量不符合要求（实际 {len(bodies)} 个）。')
    mass = doc.invoke('Extension').invoke('CreateMassProperty')
    volume = mass.invoke('Volume')
    require(volume > 0, 'SolidWorks 读回的实体体积无效。')
    boxes = [b.invoke('GetBodyBox') for b in bodies]
    return {'body_count': len(bodies), 'volume_mm3': volume * 1e9,
            'envelope_mm': [(max(box[i + 3] for box in boxes) - min(box[i] for box in boxes)) * 1000
                            for i in range(3)]}


def datum(doc, index=0):
    found = 0
    feature = doc.invoke('FirstFeature')
    while feature is not None:
        if feature.invoke('GetTypeName2') == 'RefPlane':
            if found == index:
                return feature
            found += 1
        feature = feature.invoke('GetNextFeature')
    raise WorkbenchError('零件模板未提供所需的基准面。')


def features(doc):
    feature = doc.invoke('FirstFeature')
    while feature is not None:
        yield feature
        feature = feature.invoke('GetNextFeature')


def sketch_on_datum(doc, name, draw, expected, family, plane=0, drive=None):
    from sketch_constraints import sketch_record, solve

    prev_tail = doc.optional('FeatureByPositionReverse', None, 0)
    prev_tail_name = prev_tail.invoke('Name') if prev_tail is not None else None
    doc.invoke('ClearSelection2', True, returns=False)
    require(datum(doc, plane).invoke('Select2', False, 0), '不能选中模板的基准面。')
    manager = doc.invoke('SketchManager')
    manager.invoke('InsertSketch', True, returns=False)
    sketch = doc.invoke('GetActiveSketch2')
    require(sketch is not None, '进入草图失败。')
    manager.put('AddToDB', True)
    try:
        manager.put('DisplayWhenAdded', False)
    except Exception:
        pass
    try:
        segments = draw(manager)
    finally:
        try:
            manager.put('DisplayWhenAdded', True)
        except Exception:
            pass
        manager.put('AddToDB', False)
    solve(doc, manager, sketch, segments, family, name, plane, drive)
    manager.invoke('InsertSketch', True, returns=False)
    feature = doc.optional('FeatureByPositionReverse', None, 0)
    if (feature is None or feature.invoke('GetTypeName2') != 'ProfileFeature'
            or feature.invoke('Name') == prev_tail_name):
        profiles = [f for f in features(doc) if f.invoke('GetTypeName2') == 'ProfileFeature']
        require(bool(profiles), '不能唯一定位刚生成的草图特征。')
        feature = profiles[-1]
    doc.invoke('ClearSelection2', True, returns=False)
    require(feature.invoke('Select2', False, 0), '不能选中刚生成的草图。')
    return sketch_record(feature, expected, family)


def verify_part(doc, plan, include_holes=True):
    data = part_metrics(doc)
    expected = plan['area_mm2'] * plan['depth_mm']
    if include_holes:
        expected -= sum(pi * h[2] ** 2 * plan['depth_mm'] for h in plan['holes_mm'])
    require(isclose(data['volume_mm3'], expected, rel_tol=2e-5), '实测体积与轮廓和深度计算值不符。')
    require(all(isclose(a, b, abs_tol=0.003) for a, b in
                zip(data['envelope_mm'], plan['envelope_mm'])), '重建包围尺寸与方案不符。')
    data['expected_volume_mm3'] = expected
    if include_holes and plan['holes_mm']:
        body, = doc.invoke('GetBodies2', 0, False)
        holes, exterior = set(), set()
        outer_circle = plan.get('outer_circle_mm')
        for face in body.invoke('GetFaces'):
            surf = face.invoke('GetSurface')
            if surf.invoke('IsCylinder'):
                p = surf.invoke('CylinderParams')
                require(abs(p[5]) > .999999, '回读孔圆柱轴线未与拉伸轴对正。')
                cylinder = tuple(round(v * 1000, 6) for v in (p[0], p[1], p[6]))
                if outer_circle:
                    bounds = face.invoke('GetBox')
                    require(isclose(bounds[2]*1000, 0., abs_tol=.003)
                            and isclose(bounds[5]*1000, plan['depth_mm'], abs_tol=.003),
                            '圆环的内外圆柱须连接两端面。')
                    target = holes if face.invoke('FaceInSurfaceSense') else exterior
                    target.add(cylinder)
                else:
                    holes.add(cylinder)
        if outer_circle:
            require(len(exterior) == 1 and dist(next(iter(exterior)), outer_circle) < .002, '圆环外径或中心回读不符。')
            data['verified_outer_cylinder_mm'] = next(iter(exterior))
        require(len(holes) == len(plan['holes_mm']) and all(any(dist(w, got) < .002 for got in holes)
                for w in plan['holes_mm']), '回读孔轴位置或半径与选定圆图元不一致。')
        data['verified_cylinders_mm'] = sorted(holes)
    return data


def make_part(plan, output, steps, *, preview=None):
    from sketch_constraints import dimension_input, sketch_record

    with steps.step('setup') as step:
        app = running_app('SolidWorks')
        part_template = template(app, 'gb_part.prtdot')
        step['summary'] = part_template.name
        part = output / '可编辑零件.SLDPRT'
        feature_types = []
        outer_circle = plan.get('outer_circle_mm')
        outer = tuple((x / 1000, y / 1000, 0.) for x, y in plan.get('outer_mm', ()))
        outline = list(zip(outer, outer[1:] + outer[:1]))
        holes = [(x/1000, y/1000, 0., r/1000) for x,y,r in plan['holes_mm']]
        combined = bool(holes and plan.get('combine_through_holes'))
        if outer_circle:
            x, y, radius = outer_circle
            ring = [(x/1000, y/1000, 0., radius/1000), *holes]
            spec = [('Source Profile', ring, 'concentric_circles')]
        else:
            spec = [('Source Profile', outline + holes, 'perforated_profile')] if combined else [
                ('Source Profile', outline, 'profile')]
        if holes and not combined:
            spec.append(('Through Hole Profile', holes, 'holes'))
    with ExitStack() as session:
        with steps.step('base') as step:
            doc = session.enter_context(new_document(app, part_template, preview=preview))
            session.enter_context(dimension_input(app))
            require(doc.invoke('GetType') == 1, '模板生成的不是零件文档。')
            fm = doc.invoke('FeatureManager')
            depth = plan['depth_mm'] / 1000

            def circles(sm):
                entities = [sm.invoke('CreateCircleByRadius', *circle) for circle in holes]
                require(all(entities), '孔草图圆创建失败。')
                return entities

            def profile(sm):
                if outer_circle:
                    entities = [sm.invoke('CreateCircleByRadius', *circle) for circle in ring]
                    require(all(entities), '圆环草图圆创建失败。')
                    return entities
                entities = [sm.invoke('CreateLine', *a, *b) for a, b in outline]
                require(all(entities), '轮廓线创建失败。')
                if combined:
                    entities.extend(circles(sm))
                return entities

            name, expected, family = spec[0]
            first_sketch = sketch_on_datum(doc, name, profile, expected, family)
            sketches = [first_sketch]
            actual_spec = [(first_sketch['name'], expected, family)]
            active_check(app, doc)
            f = fm.invoke('FeatureExtrusion3', True, False, False, 0, 0, depth, 0.,
                          False, False, False, False, 0., 0., False, False, False, False,
                          True, True, True, 0, 0., False)
            require(f is not None, '轮廓拉伸失败，检查闭合或重合线。')
            ext_name = str(f.invoke('Name'))
            feature_types.append(f.invoke('GetTypeName2'))
            verify_part(doc, plan, combined)
            if preview:
                preview('SolidWorks', app, doc, '拉伸基体')
            step['summary'] = (f'外轮廓和 {len(holes)} 个通孔内环完全定义，一次拉伸成形。' if combined
                               else '主轮廓完全定义并完成拉伸。')
        cut_name = None
        if holes and not combined:
            with steps.step('holes') as step:
                hole_sketch = sketch_on_datum(doc, 'Through Hole Profile', circles, holes, 'holes')
                sketches.append(hole_sketch)
                actual_spec.append((hole_sketch['name'], holes, 'holes'))
                active_check(app, doc)
                cut = fm.invoke('FeatureCut4', False, False, False, 1, 1, depth, depth,
                                False, False, False, False, 0., 0., False, False, False, False,
                                False, True, True, False, False, False, 0, 0., False, False)
                require(cut is not None, '通孔切除失败。')
                cut_name = str(cut.invoke('Name'))
                feature_types.append(cut.invoke('GetTypeName2'))
                if preview:
                    preview('SolidWorks', app, doc, '切除通孔')
                step['summary'] = f'{len(holes)} 个通孔合并为一次切除。'
        else:
            steps.omit('holes', '通孔已在基体拉伸中成形。' if combined else '方案没有通孔。')
        with steps.step('save'):
            require(doc.invoke('ForceRebuild3', False), '建模后强制重建失败。')
            evidence = verify_part(doc, plan)
            plane_name = datum(doc).invoke('Name')
            active_check(app, doc)
            save_as(doc, part)
    with steps.step('reopen') as step:
        with open_model(app, part) as (reopened, _):
            persisted = verify_part(reopened, plan)
            tree = {f.invoke('Name'): f for f in features(reopened)}
            names = list(tree)
            order = [actual_spec[0][0], ext_name]
            if holes and not combined:
                order += [actual_spec[1][0], cut_name]
            require(set(order) <= tree.keys() and [n for n in names if n in order] == order,
                    '重新打开后的草图和实体特征顺序与方案不一致。')
            persisted['sketches'] = [sketch_record(tree[name], expected, family) for name, expected, family in actual_spec]
            require(persisted['sketches'] == sketches, '保存重开前后草图定义状态或驱动尺寸不一致。')
        step['summary'] = f'{len(sketches)} 张草图和 {len(feature_types)} 个实体特征回读通过。'
    return {**evidence, 'reopened': persisted, 'native_feature_types': feature_types, 'feature_names': names,
            'solidworks_version': app.invoke('RevisionNumber'), 'template': part_template.name,
            'constraint_status': 'all_sketches_fully_defined', 'sketches': sketches,
            'reference_plane': plane_name, 'solid_feature_count': len(feature_types),
            'datum': plan['datum'], 'ordered_operations': plan['ordered_operations']}


def make_cylinder_intersection(plan, output, steps, *, preview=None):
    from drawing_layout import extremes
    from sketch_constraints import add_constraint, dimension_input, select, sketch_record, template_origin

    diameter = plan['diameter_mm']
    depth = diameter / 1000
    radius = depth / 2
    circle_geometry = [(0., 0., 0., radius)]
    names = []
    part = output / '可编辑零件.SLDPRT'

    def read_intersection(doc):
        data = part_metrics(doc)
        body, = doc.invoke('GetBodies2', 0, False)
        bounds = extremes(body)
        require(all(abs(lo+radius) <= 3e-6 and abs(hi-radius) <= 3e-6 for lo,hi in bounds),
                '相交圆柱的实体极值与图纸跨度不符。')
        expected_volume = 16*(diameter/2)**3/3
        require(isclose(data['volume_mm3'], expected_volume, rel_tol=.0003), '相交圆柱实体体积与理论值不符。')
        faces = body.invoke('GetFaces') or ()
        directions = set()
        for face in faces:
            surface = face.invoke('GetSurface')
            require(surface.invoke('IsCylinder'), '交集出现计划外的端盖或曲面。')
            x,y,z,dx,dy,dz,r = surface.invoke('CylinderParams')
            axis = max(range(3), key=lambda i: abs((dx,dy,dz)[i]))
            require(abs((dx,dy,dz)[axis]) >= .999999 and isclose(r, radius, abs_tol=2e-8)
                    and all(abs(p) < 2e-8 for i,p in enumerate((x,y,z)) if i != axis),
                    '读回圆柱面轴线或半径与计划不符。')
            directions.add(axis)
        require(directions == {1, 2}, '交集未保留两条正交轴对应的圆柱面。')
        return {**data, 'envelope_mm': [(hi-lo)*1000 for lo,hi in bounds],
                'expected_volume_mm3': expected_volume, 'verified_cylinder_axes': ['Y', 'Z'],
                'verified_cylinder_diameters_mm': [diameter, diameter]}

    with steps.step('setup') as step:
        app = running_app('SolidWorks')
        part_template = template(app, 'gb_part.prtdot')
        step['summary'] = part_template.name
    with ExitStack() as session:
        with steps.step('base'):
            doc = session.enter_context(new_document(app, part_template, preview=preview))
            session.enter_context(dimension_input(app))
            require(doc.invoke('GetType') == 1, '模板生成的不是零件文档。')
            planes = [f for f in features(doc) if f.invoke('GetTypeName2') == 'RefPlane']
            require(len(planes) >= 2, '零件模板缺少正交基准面。')
            manager = doc.invoke('SketchManager')
            fm = doc.invoke('FeatureManager')
            sketches = []
            for plane, axis in zip(planes[:2], (2, 1), strict=True):
                old_names = {f.invoke('Name') for f in features(doc)}
                doc.invoke('ClearSelection2', True, returns=False)
                require(plane.invoke('Select2', False, 0), '无法选择圆柱草图的基准面。')
                manager.invoke('InsertSketch', True, returns=False)
                sketch = doc.invoke('GetActiveSketch2')
                require(sketch is not None, '未进入圆柱草图。')
                transform = sketch.invoke('ModelToSketchTransform').invoke('ArrayData')
                require(abs(transform[3*axis+2]) > .999999 and all(abs(v) < 1e-10 for v in transform[9:12]),
                        '圆柱草图基准方向或原点与方案不符。')
                manager.put('AddToDB', True)
                try:
                    circle = manager.invoke('CreateCircleByRadius', 0., 0., 0., radius)
                finally:
                    manager.put('AddToDB', False)
                require(circle is not None, '无法生成圆柱圆形草图。')
                origin = template_origin(doc)
                add_constraint(doc, 'sgCOINCIDENT', circle.invoke('GetCenterPoint2'), origin)
                select(doc, circle)
                display = doc.invoke('AddDimension2', radius*1.6, radius*1.3, 0.)
                require(display is not None, '无法为圆柱创建驱动直径。')
                manager.invoke('InsertSketch', True, returns=False)
                found = [f for f in features(doc) if f.invoke('GetTypeName2') == 'ProfileFeature'
                         and f.invoke('Name') not in old_names]
                require(len(found) == 1, '未能定位正交圆柱草图特征。')
                feature, = found
                names.append(str(feature.invoke('Name')))
                sketches.append(sketch_record(feature, circle_geometry, 'holes'))
                require(len(sketches[-1]['driving_dimensions']) == 1
                        and isclose(sketches[-1]['driving_dimensions'][0]['system_value'], depth, abs_tol=2e-8),
                        '圆柱草图驱动直径与图纸不一致。')
                doc.invoke('ClearSelection2', True, returns=False)
                require(feature.invoke('Select2', False, 0), '无法选中圆柱草图特征。')
                active_check(app, doc)
                boss = fm.invoke('FeatureExtrusion3', True, False, False, 6, 0, depth, 0.,
                                False, False, False, False, 0., 0., False, False, False, False,
                                False, True, True, 0, 0., False)
                require(boss is not None, '对称拉伸圆柱失败。')
                names.append(str(boss.invoke('Name')))
                require(len(doc.invoke('GetBodies2', 0, False) or []) == len(sketches), '圆柱拉伸未形成预期的独立实体。')
                if preview:
                    preview('SolidWorks', app, doc, f'拉伸圆柱 {len(sketches)}')
        with steps.step('combine'):
            import pythoncom
            from win32com.client import VARIANT

            bodies = doc.invoke('GetBodies2', 0, False)
            active_check(app, doc)
            # swBodyOperationType_e.SWBODYINTERSECT
            combined = fm.invoke('InsertCombineFeature', 15901, VARIANT(pythoncom.VT_DISPATCH, None),
                                 VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, [body.dispatch for body in bodies]))
            require(combined is not None, '无法生成两圆柱的固体交集。')
            names.append(str(combined.invoke('Name')))
            read_intersection(doc)
            if preview:
                preview('SolidWorks', app, doc, '生成圆柱交集')
        with steps.step('save'):
            require(doc.invoke('ForceRebuild3', False), '相交圆柱重建失败。')
            evidence = read_intersection(doc)
            active_check(app, doc)
            save_as(doc, part)
    with steps.step('reopen'):
        with open_model(app, part) as (doc, _):
            persisted = read_intersection(doc)
            tree = {f.invoke('Name'): f for f in features(doc)}
            require(all(name in tree for name in names) and [name for name in tree if name in names] == names,
                    '相交圆柱的原生特征树与计划不符。')
            types = [tree[name].invoke('GetTypeName2') for name in (names[1], names[3], names[4])]
            require(types[0] in ('Extrusion', 'ICE') and types[1] in ('Extrusion', 'ICE')
                    and types[2] == 'CombineBodies', '相交圆柱缺少原生拉伸或布尔特征。')
            persisted['sketches'] = [sketch_record(tree[name], circle_geometry, 'holes') for name in names[:4:2]]
            require(persisted['sketches'] == sketches, '保存重开后圆柱草图或驱动尺寸发生改变。')
    return {**evidence, 'reopened': persisted, 'native_feature_types': types, 'feature_names': names,
            'constraint_status': 'all_sketches_fully_defined', 'sketches': sketches, 'solid_feature_count': len(types),
            'ordered_operations': plan['ordered_operations'], 'source_page': plan['page'],
            'solidworks_version': app.invoke('RevisionNumber'), 'template': part_template.name}


def supplemental_gb_dimensions(model, limits, objects, views, outline_bounds_mm, dimensions, *,
                               intersection=None, section=None, rectangular_plate=None, bom=None):
    """Build verified CAD-space GB/T overall & key housing dimensions without reference parentheses."""
    from drawing_layout import paper_point
    from intersection_drafting import projected_dimensions

    if intersection:
        return projected_dimensions(intersection, objects, views, outline_bounds_mm)
    if section or rectangular_plate:
        return ()
    if not outline_bounds_mm or len(outline_bounds_mm) < 3:
        return ()
    rows = []
    model_type = model.invoke('GetType')
    fx0, fy0, fx1, fy1 = outline_bounds_mm[0]
    f_scale = views[0]['scale']
    lx0, ly0, lx1, ly1 = outline_bounds_mm[2]
    l_scale = views[2]['scale']

    def _has_linear(view_name, mm_val):
        return any(v == view_name and kind == 'linear' and isclose(val, mm_val, abs_tol=.15)
                   for v, kind, val, _ in dimensions)

    def _has_dia(view_name, mm_val):
        return any(v == view_name and kind == 'diameter' and isclose(val, mm_val, abs_tol=.15)
                   for v, kind, val, _ in dimensions)

    if model_type == 2 or bom:
        # GB/T Assembly drawing: 3-axis overall envelope dimensions (总长, 总高, 总宽).
        len_mm = round((fx1 - fx0) / f_scale, 4)
        hgt_mm = round((fy1 - fy0) / f_scale, 4)
        wid_mm = round((lx1 - lx0) / l_scale, 4)
        if len_mm > 1.0:
            rows.append({'role': 'assembly_length', 'kind': 'linear', 'scale': f_scale, 'mm': len_mm, 'nominal': True,
                         'a': [fx0, fy1], 'b': [fx1, fy1], 'at': [(fx0 + fx1) / 2.0, fy1 + 8.5]})
        if hgt_mm > 1.0:
            rows.append({'role': 'assembly_height', 'kind': 'vertical', 'scale': f_scale, 'mm': hgt_mm, 'nominal': True,
                         'a': [fx0, fy0], 'b': [fx0, fy1], 'at': [fx0 - 9.0, (fy0 + fy1) / 2.0]})
        if wid_mm > 1.0:
            rows.append({'role': 'assembly_width', 'kind': 'linear', 'scale': l_scale, 'mm': wid_mm, 'nominal': True,
                         'a': [lx0, ly1], 'b': [lx1, ly1], 'at': [(lx0 + lx1) / 2.0, ly1 + 8.5]})
        return tuple(rows)

    if model_type != 1 or not limits:
        return ()

    # General prismatic/housing part: fill any missing overall envelope dimensions + key B-Rep housing features.
    len_mm = round((fx1 - fx0) / f_scale, 4)
    hgt_mm = round((fy1 - fy0) / f_scale, 4)
    wid_mm = round((lx1 - lx0) / l_scale, 4)
    if len_mm > 1.0 and not _has_linear(views[0]['name'], len_mm):
        rows.append({'role': 'overall_length', 'kind': 'linear', 'scale': f_scale, 'mm': len_mm, 'nominal': True,
                     'a': [fx0, fy1], 'b': [fx1, fy1], 'at': [(fx0 + fx1) / 2.0, fy1 + 8.5]})
    if hgt_mm > 1.0 and not _has_linear(views[0]['name'], hgt_mm):
        rows.append({'role': 'overall_height', 'kind': 'vertical', 'scale': f_scale, 'mm': hgt_mm, 'nominal': True,
                     'a': [fx0, fy0], 'b': [fx0, fy1], 'at': [fx0 - 9.5, (fy0 + fy1) / 2.0]})
    if wid_mm > 1.0 and not _has_linear(views[2]['name'], wid_mm):
        rows.append({'role': 'overall_width', 'kind': 'linear', 'scale': l_scale, 'mm': wid_mm, 'nominal': True,
                     'a': [lx0, ly1], 'b': [lx1, ly1], 'at': [(lx0 + lx1) / 2.0, ly1 + 8.5]})

    # Inspect B-Rep faces for key housing exterior cylinder OD, main bore center height, and base step thickness.
    try:
        bodies = model.invoke('GetBodies2', 0, False) or ()
        if len(bodies) == 1:
            body = bodies[0]
            l_tf = objects[2].invoke('ModelToViewTransform').invoke('ArrayData')
            f_tf = objects[0].invoke('ModelToViewTransform').invoke('ArrayData')
            l_normal_axis = max(range(3), key=lambda k: abs(l_tf[k * 3 + 2]))
            f_vert_axis = max(range(3), key=lambda k: abs(f_tf[k * 3 + 1]))
            ext_cyls = []
            step_planes = []
            for face in body.invoke('GetFaces') or ():
                surf = face.invoke('GetSurface')
                if surf.invoke('IsCylinder') and not face.invoke('FaceInSurfaceSense'):
                    cx, cy, cz, dx, dy, dz, rad = surf.invoke('CylinderParams')
                    if abs((dx, dy, dz)[l_normal_axis]) > .999999 and rad * 2000.0 >= 20.0:
                        ext_cyls.append((rad * 2000.0, (cx, cy, cz), rad))
                elif surf.invoke('IsPlane'):
                    nrm = face.invoke('Normal')
                    if nrm and abs(nrm[f_vert_axis]) > .999999:
                        box = face.invoke('GetBox')
                        lvl = box[f_vert_axis]
                        lo_v, hi_v = limits[f_vert_axis]
                        if 0.008 < (lvl - lo_v) < (hi_v - lo_v) * 0.35:
                            area = face.invoke('GetArea') * 1e6
                            if area >= 2500.0:
                                step_planes.append((area, lvl, lo_v))
            if ext_cyls:
                od_mm, ctr, rad = max(ext_cyls, key=lambda item: item[0])
                if not _has_dia(views[2]['name'], od_mm):
                    px, py = (v * 1000.0 for v in paper_point(l_tf, ctr))
                    r_paper = rad * l_scale * 1000.0
                    # Outer barrel diameter below Left view (clear of top overall width & right bore leaders)
                    rows.append({'role': 'housing_barrel_od', 'kind': 'diameter_between', 'scale': l_scale,
                                 'mm': round(od_mm, 4), 'nominal': True,
                                 'a': [px - r_paper, py], 'b': [px + r_paper, py],
                                 'at': [px, ly0 - 9.0]})
                # Main cylinder center height from housing bottom on Left view left side
                ctr_h_mm = round((ctr[f_vert_axis] - limits[f_vert_axis][0]) * 1000.0, 4)
                if 10.0 < ctr_h_mm < hgt_mm - 5.0:
                    px, py = (v * 1000.0 for v in paper_point(l_tf, ctr))
                    rows.append({'role': 'housing_center_height', 'kind': 'vertical', 'scale': l_scale,
                                 'mm': ctr_h_mm, 'nominal': True,
                                 'a': [lx0, ly0], 'b': [lx0, py],
                                 'at': [lx0 - 9.5, (ly0 + py) / 2.0]})
            if step_planes:
                _, lvl, lo_v = max(step_planes, key=lambda item: item[0])
                thick_mm = round((lvl - lo_v) * 1000.0, 4)
                if 5.0 <= thick_mm < hgt_mm * 0.4:
                    pt_top = [0.0, 0.0, 0.0]
                    pt_top[f_vert_axis] = lvl
                    _, py_step = (v * 1000.0 for v in paper_point(f_tf, pt_top))
                    rows.append({'role': 'housing_base_thickness', 'kind': 'vertical', 'scale': f_scale,
                                 'mm': thick_mm, 'nominal': True,
                                 'a': [fx1, fy0], 'b': [fx1, py_step],
                                 'at': [fx1 + 8.5, (fy0 + py_step) / 2.0]})
    except Exception:
        pass
    return tuple(rows)


def rod_annotations(main, rod):
    from drawing_layout import paper_point

    tf = main.invoke('ModelToViewTransform').invoke('ArrayData')
    scale = tf[12]
    axis = rod['axis']
    transverse = max(range(3), key=lambda i: abs(tf[3*i+1]))
    c = list(rod['center_m'])
    ends = []
    for station in rod['limits_m']:
        point = list(c)
        point[axis] = station
        point[transverse] += rod['radius_m'] if tf[3*transverse+1] > 0 else -rod['radius_m']
        ends.append([v*1000 for v in paper_point(tf,point)])
    left, right = sorted(ends)
    span = rod['radius_m']*scale*2000
    dims = (
        {'role':'rod_length', 'kind':'horizontal', 'a':left, 'b':right,
         'at':[(left[0]+right[0])/2,max(left[1],right[1])+9],
         'mm':round((rod['limits_m'][1]-rod['limits_m'][0])*1000,6),'scale':scale,'nominal':True},
        {'role':'rod_diameter', 'kind':'vertical', 'a':[left[0],left[1]-span], 'b':left,
         'at':[left[0]-10,left[1]-span/2], 'mm':round(2*rod['radius_m']*1000,6),
         'scale':scale,'nominal':True,'override':'%%c<>'},
    )
    center_y = left[1]-span/2
    return dims, {'centerlines':[([left[0]-4,center_y],[right[0]+4,center_y])]}


def round_end_bar_annotations(objects, bar, outline_bounds):
    from drawing_layout import paper_point

    main = objects[0].invoke('ModelToViewTransform').invoke('ArrayData')
    scale = main[12]
    x0,y0,x1,_ = outline_bounds[0]
    require(abs(main[bar['length_axis']*3]) > .999999 and abs(main[bar['axis']*3+2]) > .999999,
            '圆头板原生视图未正对板面。')
    pt = lambda p: [v*1000 for v in paper_point(main, p)]
    first,last = sorted(pt(p) for p in bar['end_centers_m'])
    cy = first[1]
    radius = bar['radius_m']*scale*1000
    off = radius/2**.5
    rows = [
        {'role':'bar_corner_radius','kind':'radius','a':last,'b':[last[0]+off,last[1]+off],
         'at':[last[0]+off+10,last[1]+off+10],'mm':bar['radius_m']*1000},
        {'role':'bar_end_spacing','kind':'horizontal','a':first,'b':last,
         'at':[(first[0]+last[0])/2,y0-10],'mm':(last[0]-first[0])/scale},
    ]
    holes = sorted((pt(c),r) for c,r in bar['holes'])
    for center,r in holes:
        if min(abs(center[0]-p[0]) for p in (first,last)) < .005:
            continue
        rows.append({'role':'bar_hole_position','kind':'horizontal','a':first,'b':center,
                     'at':[(first[0]+center[0])/2,y0-8-7*len(rows[2:])],
                     'mm':(center[0]-first[0])/scale})
    rows[1]['at'][1] -= 8*len(rows[2:])
    for index,r in enumerate(sorted({round(r,9) for _,r in holes})):
        group = [c for c,d in holes if isclose(r,d,abs_tol=1e-8)]
        x,y = group[len(group)//2]
        off = r*scale*1000/2**.5
        rows.append({'role':'bar_hole_diameter','kind':'diameter','center':[x,y],
                     'a':[x+off,y+off],'b':[x-off,y-off],'at':[x+17,y+20+8*index],
                     'mm':r*2000,'override':f'{len(group)}×<> 通' if len(group) > 1 else '<> 通'})
    rows[0]['override'] = '2×<>'
    return tuple({**row,'scale':scale,'nominal':True,'mm':round(row['mm'],6)} for row in rows), {
        'centerlines':[([x0-4,cy],[x1+4,cy])],
    }


def annotate_sheet(drawing, model, paper, objects, views, ratio, iso_ratio, config, limits, plate_axis, bom, frame,
                   section=None, bores=(), hole_group_id=None, *, intersection=None, rectangular_plate=None,
                   source_dir=None, plain_ring=None, housing=None, plain_rod=None, round_end_bar=None, polygon_head=None,
                   base_lug=None, thin_emblem=None):
    from assembly_drafting import AssemblyAnnotationError, insert_bom, insert_item_references, label_assembly, read_assembly_annotations
    from drawing_layout import (add_hole_position_repair, annotate, dimension_records, hole_center_spans, hole_dimensions,
                                hole_position_groups, hole_position_repair_fits, hole_table, main_axes, plate_hole_table,
                                projected_hole_dimensions, reference_dimensions, ring_dimensions, single_plate_annotations,
                                through_holes, visible_hole_edges)
    from sheet_planning import work_area

    has_trailing = bool(iso_ratio is not None or section)
    orth_objects = objects[:-1] if has_trailing else objects
    orth_views = views[:-1] if has_trailing else views
    single_plate = rectangular_plate and rectangular_plate['single_view']
    if plain_ring:
        ring_dimensions(drawing, objects[0], plain_ring)
    elif not any((plain_rod, round_end_bar, polygon_head, base_lug, thin_emblem, intersection)) and (not section or not any(
            section.get(key) for key in ('stepped_flange', 'end_section_pair', 'spoked_wheel', 'keyed_disc', 'angled_boss',
                                        'cross_bore_pedestal', 'cross_bore_tee'))):
        reference_dimensions(drawing, objects, views, limits, rectangular_plate=rectangular_plate, housing=bool(housing))
    if single_plate:
        positions = through_holes(model, limits, plate_axis)
        holes = single_plate_annotations(drawing, objects[0], positions, limits, plate_axis, rectangular_plate['thickness_mm'])
    else:
        holes, positions = (hole_dimensions(drawing, model, objects[0], limits, plate_axis,
                                            tabulated=bool(rectangular_plate))
                            if plate_axis is not None else ([], []))
    if round_end_bar:
        from drawing_format import sheet_note

        x0, y0, x1, _ = objects[0].invoke('GetOutline')
        require(drawing.invoke('ActivateView', ''), '无法返回图纸空间。')
        sheet_note(drawing, f"t={round_end_bar['thickness_mm']:g}", (x0+x1)/2, y0-.031, center=True)
    if not base_lug and (not section or section.get('stepped_flange') and not (section.get('plain_ring') or section.get('hollow_revolution'))
            or section.get('keyed_disc')) and plate_axis is None and bores:
        # Compare full circular edges with measured internal cylindrical faces in a normal projection.
        flange_mode = bool(section and section.get('stepped_flange'))
        sec_dias = [row['mm'] for row in (section.get('dimensions') or ())
                    if row.get('kind') == 'diameter_between'] if flange_mode else []
        for axis in range(3):
            candidates = []
            for group in bores:
                if group['axis'] != axis or (section and section.get('keyed_disc') and
                                             group not in section['pitch_bores']):
                    continue
                if len(group['segments']) == 1:
                    r_m = group['segments'][0]['radius_m']
                    if flange_mode and any(isclose(v, r_m * 2000.0, abs_tol=0.05) for v in sec_dias):
                        continue
                    candidates.append((*group['center_m'], r_m))
                elif flange_mode and len(group['segments']) == 2:
                    # Include the through-hole circle of counterbored bolt patterns; skip central bore already on A-A.
                    smallest = min(group['segments'], key=lambda s: s['radius_m'])
                    if any(isclose(v, smallest['radius_m'] * 2000.0, abs_tol=0.05) for v in sec_dias):
                        continue
                    candidates.append((*group['center_m'], smallest['radius_m']))
            if not candidates:
                continue
            view, found = max(((view, visible_hole_edges(view, candidates, axis)) for view in orth_objects),
                              key=lambda row: len(row[1]))
            clamp = next((row for row in housing['transverse'] if row.get('boss')), None) if housing else None
            depths = ({round(clamp['dia_mm'], 6): clamp['depth_mm']}
                      if clamp and axis == housing['vert_axis'] and not clamp['is_thread'] else None)
            projected_hole_dimensions(drawing, view, candidates, axis, plate=False, found=found,
                                      pitch=(section or {}).get('pitch_circle'), depths=depths)
    labels = []
    if rectangular_plate:
        require(len(positions) == rectangular_plate['hole_count'], '未能关联矩形板的全部贯穿圆孔。')
        coordinates = []
        if not single_plate:
            coordinates, labels = plate_hole_table(drawing, objects[0], limits, positions, work_area(paper, frame))
    else:
        coordinates = hole_table(drawing, objects[0], limits, positions) if positions and plate_axis == 2 else []
    dimensions = dimension_records(objects, nominal=True)
    groups = (hole_position_groups(orth_objects, orth_views, limits, bores, dimensions)
              if not single_plate and not coordinates and not section and hole_position_repair_fits(paper, views) else [])
    repair = None
    if hole_group_id:
        repair = next((group for group in groups if group['id'] == hole_group_id), None)
        require(repair is not None, '当前原生视图没有与孔位返修请求对应的孔组。')
        coordinates = add_hole_position_repair(drawing, paper, views, repair)
        labels = repair['labels']
    axes = main_axes(objects[0])
    spans = hole_center_spans(objects[0], positions) if positions and not coordinates else []
    assembly = None
    if bom:
        try:
            table = insert_bom(drawing, objects[-1], config, bom, frame.inner[2]/1000 if frame else None,
                               source_dir=source_dir)
            insert_item_references(drawing, objects[-1], views[-1]['bounds_m'], table, config, bom)
            assembly = read_assembly_annotations(drawing, objects, config, bom)
        except WorkbenchError as error:
            raise AssemblyAnnotationError(str(error)) from error
    annotate(drawing, paper, views, ratio, iso_ratio, model.invoke('GetType') == 2, [] if single_plate else holes, coordinates,
             section=bool(section), repair_view=repair['view'] if repair else None, nominal=True)
    if assembly:
        label_assembly(drawing, assembly)
    return dimensions, holes, coordinates, axes, spans, assembly, groups, repair, labels


def drawing_plan(app, gb, model, source, config, projection, limits, plate_axis, bom, templates, scratch, steps,
                 target=None, bores=(), requested_sheet=None, hole_group_id=None, *, preview=None, housing=None):
    from bore_drafting import dimension_intents, view_bundle
    from lug_drafting import lug_dimensions
    from thin_emblem_drafting import emblem_dimensions
    from polygon_head_drafting import polygon_head_dimensions
    from copy import deepcopy
    from housing_drafting import apply_housing_section, housing_dimensions
    from intersection_drafting import projected_dimensions
    from drafting_exchange import normalized_dxf
    from drawing_format import setup_paper, setup_style, title_block
    from drawing_layout import arrange
    from drawing_templates import inspect_frame, load_exchange, selected_template
    from sheet_planning import (RULES, SCALES, SheetDoesNotFit, annotated_footprint, candidate_record,
                                configured_papers, ratio_text, select_sheet, sheet_candidates, work_area)

    bom_rows = bom['max_rows'] if bom else 0
    first_scale = SCALES.index((5, 1)) if model.invoke('GetType') == 2 else 0
    papers, first_choice = sheet_candidates(projection['envelope_mm'], bom_rows)
    if hole_group_id:
        papers, first_choice = tuple(p for p in papers if p.label == 'A3'), '孔位返修为坐标表保留横向图幅。'
    papers = configured_papers(papers, templates, requested_sheet)
    candidates, by_label = [], {}
    intersection = projection.get('cylinder_intersection')
    rectangular_plate = projection.get('rectangular_through_plate')
    for paper in papers:
        steps.check_cancel()
        custom = selected_template(templates['root'], templates['slots'], paper) if templates else None
        frame = inspect_frame(load_exchange(custom[1]), paper) if custom else None
        rejected = []
        start_scale = first_scale
        row = {'paper': paper.label, 'orientation': '横向' if paper.width > paper.height else '纵向',
               'template': custom[0]['name'] if custom else '内置图框', 'fits': False}
        for attempt in range(4):
            ratio = None
            try:
                area = work_area(paper, frame)
                with new_document(app, gb, paper.enum, preview=preview) as trial:
                    sheet = setup_paper(trial, paper)
                    setup_style(trial)
                    objects, views, ratio, iso_ratio = arrange(
                        trial, sheet, source, config, paper, projection, bom_rows, area, start_scale,
                        section=bool(target), frame=frame, housing_section=bool(housing),
                    )
                    if housing:
                        objects, views, _ = apply_housing_section(trial, objects, views, source, config, housing)
                        section = None
                    else:
                        objects, views, section = view_bundle(trial, objects, views, source, config, paper,
                                                             ratio, iso_ratio, area, target, bores, frame=frame)
                    dimensions, _, coordinates, _, _, assembly, _, _, hole_labels = annotate_sheet(
                        trial, model, paper, objects, views, ratio, iso_ratio, config, limits, plate_axis, deepcopy(bom),
                        frame, section, bores, hole_group_id, intersection=intersection, rectangular_plate=rectangular_plate,
                        source_dir=source.parent, plain_ring=projection.get('plain_ring'), housing=housing,
                        plain_rod=projection.get('plain_rod'), round_end_bar=projection.get('round_end_bar'),
                        polygon_head=projection.get('polygon_head'), base_lug=projection.get('base_lug'),
                        thin_emblem=projection.get('thin_emblem'))
                    title_block(trial, sheet, paper, source.stem, config, ratio, model.invoke('GetType') == 2)
                    if preview:
                        preview('SolidWorks', app, trial, f'{paper.label} 图纸试排')
                    mode = 'bom' if bom else 'geometry'
                    raw = scratch / f'layout-{mode}-{paper.label}-{attempt}.dxf'
                    normalized = raw.with_name(raw.stem+'-checked.dxf')
                    active_check(app, trial)
                    save_as(trial, raw)
                    exchange = normalized_dxf(raw, normalized, views, dimensions, paper, coordinates, assembly, section,
                                              hole_labels=hole_labels, nominal_plate=bool(rectangular_plate))
                    if rod := projection.get('plain_rod'):
                        supplement, _ = rod_annotations(objects[0], rod)
                    elif bar := projection.get('round_end_bar'):
                        supplement, _ = round_end_bar_annotations(objects, bar, exchange['outline_bounds_mm'])
                    elif head := projection.get('polygon_head'):
                        supplement = polygon_head_dimensions(objects, head, exchange['outline_bounds_mm'])
                    elif lug := projection.get('base_lug'):
                        supplement, _ = lug_dimensions(objects, views, lug)
                    elif emblem := projection.get('thin_emblem'):
                        supplement = emblem_dimensions(objects, views, emblem)
                    elif housing:
                        h_bundle = housing_dimensions(housing, objects, views, exchange['outline_bounds_mm'], dimensions)
                        supplement = h_bundle['dimensions']
                    else:
                        supplement = supplemental_gb_dimensions(
                            model, limits, objects, views, exchange['outline_bounds_mm'], dimensions,
                            intersection=intersection, section=section, rectangular_plate=rectangular_plate, bom=bom,
                        )
                    try:
                        footprint = annotated_footprint(normalized, paper, frame, section, supplemental=supplement)
                    except SheetDoesNotFit as err:
                        rejected.append({'scale': ratio_text(ratio), 'reason': str(err)})
                        start_scale = SCALES.index(ratio)+1
                        continue
                    row.update(candidate_record(paper, custom, area, [v['bounds_m'] for v in views], ratio, iso_ratio))
                    x0, y0, x1, y1 = exchange['outline_bounds_mm'][0]
                    row['main_outline_mm'] = [round(x1-x0, 2), round(y1-y0, 2)]
                    row.update(footprint, section_scale=ratio_text(ratio) if section else None)
                    if section:
                        row['isometric_scale'] = None
                        row['cad_dimension_count'] = len(dimension_intents(section))
                    elif supplement:
                        row['cad_dimension_count'] = len(supplement)
                    by_label[paper.label] = (paper, custom, frame, area, row, start_scale)
                    break
            except SheetDoesNotFit as err:
                if (target is not None or rectangular_plate or housing is not None) and ratio is not None and SCALES.index(ratio)+1 < len(SCALES):
                    rejected.append({'scale': ratio_text(ratio), 'reason': str(err)})
                    start_scale = SCALES.index(ratio)+1
                    continue
                row['reason'] = str(err)
                break
        if rejected:
            row['rejected_after_annotation'] = rejected
        if not row['fits'] and 'reason' not in row:
            row['reason'] = '试排比例的标注或明细栏与图框留白冲突。'
        candidates.append(row)
    try:
        selected, why = select_sheet(candidates, requested_sheet,
                                     compact_part=bool(projection.get('polygon_head') or projection.get('cross_bore_tee')))
    except SheetDoesNotFit as error:
        save_json(scratch.parent / DRAWING_PLAN, {'state': 'layout_blocked', 'projection': projection,
                                                'sheet_candidates': candidates})
        failed = ' '.join(f"{row['paper']}：{row.get('reason', '')}" for row in candidates)
        latest = [row['rejected_after_annotation'][-1]['reason'] for row in candidates
                  if row.get('rejected_after_annotation')]
        raise SheetDoesNotFit(' '.join([str(error), failed, *latest]).strip()) from error
    choices = {'rules': RULES, 'first_sheet_candidate': papers[0].label, 'initial_reason': first_choice,
               'selected_paper': selected, 'selection_reason': why, 'sheet_candidates': candidates,
               'projection': projection,
               'occupancy_metric': '标注外包从 DXF 回读，不计图框和图签。视图占比按视图外包与有效绘图区计算。'}
    if rectangular_plate and not rectangular_plate['single_view'] and selected == 'A4':
        reasons = projection['view_reasons']
        reasons['俯视图'] = reasons.pop('左视图')
        reasons.pop('省略俯视图')
    return by_label[selected], choices


def make_drawing(source, output, scratch, template_settings, steps, requested_sheet=None, hole_group_id=None, *, preview=None):
    from shaft_drafting import layout_shaft, linked_shaft, make_shaft_drawing

    if shaft := linked_shaft(source):
        return make_shaft_drawing(source, output, scratch, steps, shaft, template_settings, requested_sheet, preview)

    from assembly_drafting import AssemblyAnnotationError, bom_plan, read_assembly_annotations
    from assembly_topology import assembly_inventory, model_assembly_info
    from angled_boss_drafting import angled_boss, angled_boss_dimensions
    from bore_drafting import (bore_evidence, choose_section, coaxial_cut_grooves, coaxial_tapers, dimension_intents,
                              cut_groove_projection, flange_pattern, measured_pitch_patterns, radial_ear_geometry,
                              same_dimension_layout,
                              section_dimensions, section_cut_options, section_record, sleeve_slot, spoked_wheel, stepped_flange,
                              view_bundle, wheel_dimensions)
    from drawing_format import setup_paper, setup_style, title_block, verify_paper
    from drawing_layout import arrange, dimension_records, plan_projection, table_records, verify_layout, view_objects, view_record
    from sheet_planning import SheetDoesNotFit, annotated_footprint
    from drafting_exchange import AssemblyExchangeError, normalized_dwg, normalized_dxf, verify_pdf
    from cross_bore_drafting import cross_bore_pedestal, cross_bore_tee, pedestal_dimensions
    from intersection_drafting import intersection_model, projected_dimensions
    from keyed_disc_drafting import keyed_disc, keyed_disc_dimensions
    from lug_drafting import lug_dimensions
    from thin_emblem_drafting import emblem_dimensions
    from native_shaft_evidence import verified_shaft
    from polygon_head_drafting import polygon_head_dimensions
    from part_evidence import part_signals
    from part_rules import classify_part, nominal_dimension_audit

    with ExitStack() as session:
        with steps.step('inspect') as step:
            app = running_app('SolidWorks')
            model, load = session.enter_context(open_model(app, source, allow_readonly_load_update=True,
                                                           allow_pending_rebuild=True))
            config = configuration(model)
            model_type = model.invoke('GetType')
            require(model_type in (1, 2), '源文件不是 SolidWorks 零件或装配。')
            plan, assembly_reason, structure = None, '', None
            assembly = target = None
            bores, families, signals = [], [], {}
            shaft = shaft_layout = None
            digest = fingerprint(source)
            if model_type == 2:
                structure = assembly_inventory(model)
                top = output.parent / ASSEMBLY
                save_json(top, structure)
                step['artifacts'] = [top.name]
                geometry = {}
            else:
                geometry = part_metrics(model, expect_one=False) if not load['needs_rebuild'] else {}
                if geometry:
                    signals = part_signals(model)
                    families = classify_part(geometry, signals)
                    family_ids = {family['id'] for family in families}
                    if 'revolved' in family_ids and 'multibody' not in family_ids:
                        shaft = verified_shaft(model, geometry, digest)
                        if shaft:
                            try:
                                shaft_layout = layout_shaft(*shaft, template_settings, requested_sheet)
                            except SheetDoesNotFit:
                                shaft = None
            triage = source_review('sw_to_cad', {'configuration': config, 'assembly': structure,
                                                'model_geometry': geometry, 'source_sha256': digest,
                                                'needs_rebuild': load['needs_rebuild'], 'part_families': families})
            if shaft:
                step['summary'] = '从源实体核对轴向轮廓、端面和键槽。'
                triage.update(route='stepped_shaft', verified_shaft_plan=shaft[0], model_geometry=shaft[1])
            save_json(output.parent / TRIAGE, triage)
            step.setdefault('artifacts', []).append(TRIAGE)
            require(load['needs_rebuild'] == 0, '源模型需要重建并保存后才能出图。')
            source_info = model_assembly_info(structure) if structure else geometry
            if structure:
                plan, assembly_reason = bom_plan(app, structure)
        if shaft:
            return make_shaft_drawing(source, output, scratch, steps, shaft[0], template_settings, requested_sheet,
                                      preview, inspected=(app, model, config, load, shaft[1]),
                                      prepared_layout=shaft_layout, part_families=families)
        with steps.step('projection') as step:
            projection, limits, plate_axis = plan_projection(model, source_info)
            projection['part_families'] = families
            intersection = intersection_model(geometry, limits, signals)
            if intersection:
                projection['cylinder_intersection'] = intersection
                projection['front_axis'] = next(i for i in range(3) if i not in intersection['axes'])
                projection['view_reasons'].update({
                    '主视图': '核对第三向外廓尺寸和相贯线。',
                    '俯视图': '沿第一条母体轴观察外圆并标直径。',
                    '左视图': '沿第二条母体轴观察外圆并标直径。',
                    '等轴测图': '辅助辨别交集形体和两条母体轴的空间关系。'})
            if model_type == 1 and geometry['body_count'] == 1:
                body, = model.invoke('GetBodies2', 0, False)
                measured_bores = bore_evidence(body, max_faces=300)
            else:
                measured_bores = []
            projection['pitch_patterns'] = measured_pitch_patterns(measured_bores, signals.get('cylinders', ()))
            if any(pattern['offset_from_outer_axis'] for pattern in projection['pitch_patterns']):
                projection['review'].append('实测等分孔组与最大外圆偏心，复核孔位坐标或分度圆中心的偏置标注。')
            disc = any(family['id'] == 'disc' for family in families)
            if measured_bores and (not projection['omit_top'] or disc):
                bores = measured_bores
                # Prioritize GB/T 2-view axisymmetric flange/cover/ring drafting before generic 4-view bore section.
                target = stepped_flange(body, limits, bores, allow_plain_ring=disc)
                if (target is None and len(bores) == 1 and len(bores[0]['segments']) > 1 and
                        (hollow := stepped_flange(body, limits, bores, allow_single_envelope=True)) and
                        len(hollow['outside']) == 1 and (tapers := coaxial_tapers(body, hollow))):
                    threads = signals.get('hole_wizard_thread_features', ())
                    thread = threads[0] if len(threads) == 1 and isclose(
                        threads[0]['thread_depth_mm'],
                        (hollow['axial_limits_m'][1]-hollow['segments'][-1]['limits_m'][0])*1000, abs_tol=.01) else None
                    target = {**hollow, 'hollow_revolution': True, 'coaxial_tapers': tapers, 'thread': thread,
                              'cut_normal_model_axis': next(i for i in range(3) if i != hollow['axis']),
                              'tech_notes': []}
                target = target or choose_section(bores)
                if target and target.get('simple_annulus'):
                    outer = target['outside'][0]
                    lo, hi = outer['limits_m']
                    # A thin washer is fully described by its face, two diameters and uniform thickness.
                    if hi-lo <= outer['radius_m'] / 2:
                        projection.update(front_axis=target['axis'], omit_top=True,
                                          plain_ring={**target, 'thickness_mm': round((hi-lo)*1000, 6)},
                                          view_reasons={'主视图': '端面表达同轴内外圆，厚度以 t 标示。'}, review=[])
                        bores, plate_axis, target = [], None, None
                if target:
                    cuts = section_cut_options(target, bores)
                    projection['section_cut_options'] = cuts
                    if 'outside' not in target:
                        if cuts[0]['distinct_bore_profiles'] > cuts[1]['distinct_bore_profiles']:
                            target = {**target, 'cut_normal_model_axis': cuts[0]['normal_model_axis']}
                        elif target['axis'] != projection['front_axis'] and projection.get('envelope_mm'):
                            spans = projection['envelope_mm']
                            if spans[target['axis']] >= max(spans) - 1e-3:
                                target = {**target, 'cut_normal_model_axis': projection['front_axis']}
                    projection['omit_top'] = False
                    plate_axis = None
                    projection['view_reasons'].pop('等轴测图', None)
                    projection['view_reasons'].pop('省略俯视图', None)
                    projection['view_reasons']['A–A 剖视'] = ('沿主孔轴剖切，表达孔径、外径和轴向尺寸。' if 'outside' in target
                                                             else '沿已测得的同轴异径孔剖切，表达各段直径与深度。')
                    axis = target['axis']
                    if disc and 'outside' not in target and axis == min(range(3), key=projection['envelope_mm'].__getitem__):
                        cut = cuts[0]
                        profiles = {tuple((round(s['radius_m'], 7), *s['limits_m']) for s in b['segments']) for b in bores}
                        target_faces = {s['face'] for s in target['segments']}
                        pattern = next((p for p in projection['pitch_patterns'] if p['axis'] == axis
                                        and p['outer_axis_offset_mm'] is not None and not p['offset_from_outer_axis']
                                        and len(p['hole_faces'][0]) > 1
                                        and any(target_faces.intersection(hole) for hole in p['hole_faces'])), None)
                        if all(b['axis'] == axis for b in bores) and cut['distinct_bore_profiles'] == len(profiles) and pattern:
                            target = {**target, 'end_section_pair': True, 'cut_normal_model_axis': cut['normal_model_axis'],
                                      'axial_limits_m': limits[axis], 'section_pattern': pattern,
                                      'outer_diameter_mm': max(projection['envelope_mm'])}
                            target['cut_grooves'] = coaxial_cut_grooves(body, target)
                            if target['cut_grooves']:
                                target['radial_ears'] = radial_ear_geometry(body, target)
                            projection.update(front_axis=axis, end_section_normal=cut['normal_model_axis'],
                                              view_reasons={'主视图': '端面表达外廓、周向构造和孔组位置。',
                                                            'A–A 剖视': '轴向剖切经过中心孔和阶梯孔，表达轴向外形及孔深。'})
                    if target.get('hollow_revolution'):
                        projection.update(front_axis=axis, end_section_normal=target['cut_normal_model_axis'], hollow_revolution=True,
                                          view_reasons={'主视图':'端面显示外圆与孔口。',
                                                        'A–A 剖视':'纵剖表达各段孔、锥孔及总长。'})
                    elif 'outside' in target:
                        projection['front_axis'] = target['axis']
                        projection['stepped_flange'] = True
                        projection['flange_diameter_m'] = max(seg['radius_m'] for seg in target['outside'])*2
                        lo, hi = target['segments'][0]['limits_m']
                        projection['flange_height_m'] = hi-lo
                        for view_name in ('俯视图', '左视图'):
                            projection['view_reasons'].pop(view_name, None)
                        projection['view_reasons']['主视图'] = ('显示同轴外圆与通孔，尺寸由 A–A 剖视表达。'
                                                               if len(target['outside']) == 1 else
                                                               '沿轴向显示同轴外圆和安装孔定位，轴向台阶由 A–A 剖视表达。')
                    elif (axis == 0 and 'revolved' in family_ids and
                          (slot := sleeve_slot(body, limits, target, signals)) and slot['axis'] == 1):
                        target = {**target, 'slot_view': True, 'external_slot': slot, 'cut_normal_model_axis': 2,
                                  'coaxial_tapers': coaxial_tapers(body, target)}
                        projection.update(front_axis=slot['axis'], omit_top=True,
                                          view_reasons={'主视图': '沿槽口方向表达轴向槽轮廓。',
                                                        '左视图': '端部表达同轴轮廓及剖切位置。',
                                                        'A–A 剖视': '穿过轴心和槽中心，表达内孔台阶和开槽深度。'})
            if model_type == 1 and geometry['body_count'] == 1 and limits and target is None and (keyed := keyed_disc(
                    body, limits, measured_bores, projection['pitch_patterns'])):
                target, bores, plate_axis = {**keyed,'keyed_disc':True}, measured_bores, None
                projection.update(front_axis=keyed['axis'], end_section_normal=keyed['cut_normal_model_axis'],
                                  wheel_section=True, view_reasons={'主视图': '端面表达键槽和周向孔位。',
                                                'A–A 剖视': '过轴剖视表达轮缘、轮毂和轴向轮廓。'})
            if model_type == 1 and geometry['body_count'] == 1 and limits and target is None and (wheel := spoked_wheel(body, limits, signals)):
                target, plate_axis = wheel, None
                projection.update(front_axis=wheel['axis'], end_section_normal=wheel['cut_normal_model_axis'],
                                  wheel_section=True, view_reasons={'主视图': '端面表达轮辐、键槽和手柄孔定位。',
                                                'A–A 剖视': '轴向剖切显示轮缘截面和轮毂内外形。'})
            if model_type == 1 and geometry['body_count'] == 1 and limits and target is None and (boss := angled_boss(body)):
                target, bores, plate_axis = boss, measured_bores, None
                projection.update(front_axis=boss['axis'], end_section_normal=boss['cut_normal_model_axis'], angled_boss=True,
                                  view_reasons={'主视图': '显示底盘外圆及斜凸台方位。',
                                                'A–A 剖视': '经过斜孔与底盘轴线，表达孔底、凹座及轴向尺寸。'})
            if model_type == 1 and geometry['body_count'] == 1 and limits and target is None and (
                    pedestal := cross_bore_pedestal(body, limits, measured_bores)):
                target, bores, plate_axis = pedestal, measured_bores, None
                projection.pop('section_candidates', None)
                projection.update(front_axis=2, omit_top=False, cross_bore_pedestal=True, review=[],
                                  view_reasons={'主视图':'显示立座高度、支肋与开槽。',
                                                '俯视图':'显示底座轮廓和安装孔位置。',
                                                'A–A 剖视':'通过纵孔和横孔的轴线，显示两孔交汇。'})
            if model_type == 1 and geometry['body_count'] == 1 and limits and target is None and (
                    tee := cross_bore_tee(body.invoke('GetFaces') or (), limits)):
                target, bores, plate_axis = tee, measured_bores, None
                projection.pop('section_candidates', None)
                projection.update(front_axis=tee['axis'], omit_top=True, cross_bore_tee=True,
                                  end_section_normal=tee['cut_normal_model_axis'], review=[],
                                  view_reasons={'主视图':'显示横管端面及支管。',
                                                'A–A 剖视':'通过两孔轴线，表达相交通道、内外径与长度。'})
            housing = None
            if (target is None and not projection.get('rectangular_through_plate') and not plan and not intersection
                    and measured_bores and not projection['omit_top'] and model_type == 1):
                from housing_drafting import detect_housing
                housing = detect_housing(model, limits, measured_bores, front_axis=projection['front_axis'],
                                         wizard_threads=signals.get('hole_wizard_thread_features', ()))
                if housing:
                    projection['housing_full_section'] = True
                    projection.pop('section_candidates', None)
                    projection['review'] = []
                    projection['view_reasons']['主视图'] = '沿主孔纵向对称面作 A–A 全剖视图，清晰表达内部通孔、型腔及底板结构。'
            step['summary'] = '、'.join(projection['view_reasons'].keys())
            save_json(output.parent / DRAWING_PLAN, {'projection': projection, 'state': 'projection_complete'})
            step['artifacts'] = [DRAWING_PLAN]
        with steps.step('layout') as step:
            gb = template(app, 'gb_a3.drwdot')
            try:
                selected, choices = drawing_plan(app, gb, model, source, config, projection, limits, plate_axis,
                                                 plan, template_settings, scratch, steps, target, bores, requested_sheet,
                                                 hole_group_id, preview=preview, housing=housing)
            except (AssemblyAnnotationError, AssemblyExchangeError, SheetDoesNotFit) as error:
                if plan is None:
                    raise
                assembly_reason = f'明细或序号未通过试排核对，生成几何审阅图：{error}'
                step['assembly_bom_attempt'] = str(error)
                plan = None
                selected, choices = drawing_plan(app, gb, model, source, config, projection, limits, plate_axis,
                                                 None, template_settings, scratch, steps, preview=preview)
            choices.update(assembly_scope=plan['scope'] if plan else None, assembly_scope_reason=assembly_reason)
            save_json(output.parent / DRAWING_PLAN, choices)
            step.update(artifacts=[DRAWING_PLAN], summary=choices['selected_paper'])
        bom_rows = plan['max_rows'] if plan else 0
        paper, custom, frame, area, candidate, start_scale = selected
        projection = choices['projection']
        slim = projection['omit_top']
        rectangular_plate = projection.get('rectangular_through_plate')
        custom_evidence = None
        base = output / f'{paper.label}{"装配审阅图" if model_type == 2 else "零件审阅图"}'
        with ExitStack() as drawing_session:
            with steps.step('drawing'):
                drawing = drawing_session.enter_context(new_document(app, gb, paper.enum, preview=preview))
                require(drawing.invoke('GetType') == 3, '模板生成的不是工程图。')
                sheet = setup_paper(drawing, paper)
                setup_style(drawing)
                objects, views, ratio, iso_ratio = arrange(
                    drawing, sheet, source, config, paper, projection, bom_rows, area, start_scale,
                    section=bool(target), frame=frame, housing_section=bool(housing),
                )
                housing_section_info = None
                if housing:
                    from housing_drafting import apply_housing_section
                    objects, views, housing_section_info = apply_housing_section(
                        drawing, objects, views, source, config, housing,
                    )
                    section = None
                else:
                    objects, views, section = view_bundle(drawing, objects, views, source, config, paper,
                                                          ratio, iso_ratio, area, target, bores, frame=frame)
                if preview:
                    preview('SolidWorks', app, drawing, '布置视图与剖视')
                from sheet_planning import ratio_text
                require(candidate['main_scale'] == ratio_text(ratio) and (candidate['section_scale'] == ratio_text(ratio) if section else
                        candidate['isometric_scale'] == (ratio_text(iso_ratio) if iso_ratio else None)),
                        '出图方案的比例与最终排版不一致。')
                dimensions, holes, coordinates, axes, spans, assembly, hole_groups, hole_repair, hole_labels = annotate_sheet(
                    drawing, model, paper, objects, views, ratio, iso_ratio, config, limits, plate_axis, plan, frame,
                    section, bores, hole_group_id, intersection=intersection, rectangular_plate=rectangular_plate,
                    source_dir=source.parent, plain_ring=projection.get('plain_ring'), housing=housing,
                    plain_rod=projection.get('plain_rod'), round_end_bar=projection.get('round_end_bar'),
                    polygon_head=projection.get('polygon_head'), base_lug=projection.get('base_lug'),
                    thin_emblem=projection.get('thin_emblem'))
                title = title_block(drawing, sheet, paper, source.stem, config, ratio, model_type == 2)
                if preview:
                    preview('SolidWorks', app, drawing, '核对视图与尺寸' if custom else '补齐尺寸与图签')
                require(configuration(model) == config and bool(model.invoke('GetSaveFlag')) == load['readonly_session_update'],
                        '出图期间源模型状态发生变化。')
                active_check(app, drawing)
                save_as(drawing, base.with_suffix('.SLDDRW'))
            with steps.step('exchange') as step:
                raw = scratch / 'sheet'
                active_check(app, drawing)
                save_as(drawing, raw.with_suffix('.dxf'))
                normalized = (
                    scratch / 'normalized.dxf'
                    if (custom or section or intersection or model_type == 2 or (model_type == 1 and not rectangular_plate))
                    else base.with_suffix('.dxf')
                )
                dxf = normalized_dxf(raw.with_suffix('.dxf'), normalized, views, dimensions, paper, coordinates, assembly,
                                     section, hole_labels=hole_labels, nominal_plate=bool(rectangular_plate),
                                     section_view=housing_section_info['name'] if housing_section_info else None)
                extras = {'centerlines': section['centerlines']} if section and section.get('centerlines') else None
                if rod := projection.get('plain_rod'):
                    supplement, extras = rod_annotations(objects[0], rod)
                elif bar := projection.get('round_end_bar'):
                    supplement, extras = round_end_bar_annotations(objects, bar, dxf['outline_bounds_mm'])
                elif head := projection.get('polygon_head'):
                    supplement = polygon_head_dimensions(objects, head, dxf['outline_bounds_mm'])
                elif lug := projection.get('base_lug'):
                    supplement, extras = lug_dimensions(objects, views, lug)
                elif emblem := projection.get('thin_emblem'):
                    supplement = emblem_dimensions(objects, views, emblem)
                elif housing:
                    from housing_drafting import housing_dimensions
                    h_bundle = housing_dimensions(housing, objects, views, dxf['outline_bounds_mm'], dimensions)
                    supplement = h_bundle['dimensions']
                    extras = {k: h_bundle[k] for k in ('centerlines', 'pitch_circles', 'callouts', 'tech_notes')}
                else:
                    supplement = supplemental_gb_dimensions(
                        model, limits, objects, views, dxf['outline_bounds_mm'], dimensions,
                        intersection=intersection, section=section, rectangular_plate=rectangular_plate, bom=plan,
                    )
                require(not supplement or candidate['cad_dimension_count'] == len(supplement),
                        '补充标注的最终尺寸数量与试排不一致。')
                require(not section or candidate['cad_dimension_count'] == len(dimension_intents(section)),
                        '最终输出与试排的标注数量不一致。')
                if section and section.get('stepped_flange') and not (section.get('plain_ring') or target.get('hollow_revolution')):
                    main_mm = target['segments'][0]['radius_m'] * 2000
                    sec_dias = [row['mm'] for row in section.get('dimensions', ()) if row.get('kind') == 'diameter_between']
                    has_main = (any(kind == 'diameter' and quantity == 1 and isclose(mm, main_mm, abs_tol=.001)
                                    for _, kind, mm, quantity in dimensions)
                                or any(isclose(v, main_mm, abs_tol=.005) for v in sec_dias))
                    has_pitch = True
                    if pitch := section.get('pitch_circle'):
                        hole_mm, hole_qty = pitch['holes'][0]['mm'], pitch['quantity']
                        has_pitch = any(kind == 'diameter' and quantity == hole_qty and isclose(mm, hole_mm, abs_tol=.001)
                                        for _, kind, mm, quantity in dimensions)
                    require(has_main and has_pitch, '台阶法兰缺少主孔或分度圆孔组的关联直径标注。')
                choices['final_annotated_footprint'] = annotated_footprint(normalized, paper, frame, section,
                                                                          supplemental=supplement)
                if model_type == 1 or custom or section or supplement or extras:
                    from template_exchange import export_with_template
                    dxf, dwg, pdf, custom_evidence = export_with_template(
                        normalized, base, scratch, paper, custom, title['scale'], dxf, assembly, section,
                        coordinates=coordinates, hole_labels=hole_labels, preview=preview, supplemental=supplement,
                        extras=extras, part_name=source.stem if model_type == 1 else None, part_linework=model_type == 1)
                else:
                    if normalized != base.with_suffix('.dxf'):
                        base.with_suffix('.dxf').write_bytes(normalized.read_bytes())
                    active_check(app, drawing)
                    save_as(drawing, base.with_suffix('.pdf'))
                    pdf = verify_pdf(base.with_suffix('.pdf'), paper, builtin_frame=True)
                    active_check(app, drawing)
                    save_as(drawing, raw.with_suffix('.dwg'))
                    dwg = normalized_dwg(raw.with_suffix('.dwg'), base.with_suffix('.dwg'),
                                         sum(dxf['outlines_by_view']), dxf['exchange_dimensions'], paper, assembly, coordinates,
                                         hole_labels=hole_labels)
                require(dwg.get('status') == 'PASS', '未完成 AutoCAD DWG 回读。请打开 AutoCAD 后重试。')
                if not custom and (section or supplement):
                    choices['final_annotated_footprint'] = annotated_footprint(base.with_suffix('.dxf'), paper, None)
                save_json(output.parent / DRAWING_PLAN, choices)
                step['summary'] = 'DWG、DXF、PDF 均通过各自的输出检查。'
        with steps.step('reopen'):
            native = base.with_suffix('.SLDDRW')
            # Reopen the serialized native drawing while the intended source is still open.
            spec = app.invoke('GetOpenDocSpec', str(native))
            spec.put('ReadOnly', True)
            spec.put('Silent', True)
            persisted = app.invoke('OpenDoc7', spec.dispatch)
            require(persisted is not None and same_path(persisted.invoke('GetPathName'), native),
                    '无法重新打开刚保存的原生图纸。')
            try:
                persisted_objects = list(view_objects(persisted))
                if housing:
                    sec_v = [v for v in persisted_objects if v.invoke('Type') == 2]
                    top_v = [v for v in persisted_objects if v.invoke('GetName2') == '俯视图']
                    left_v = [v for v in persisted_objects if v.invoke('GetName2') == '左视图']
                    if len(sec_v) == 1 and len(top_v) == 1 and len(left_v) == 1:
                        persisted_objects = [sec_v[0], top_v[0], left_v[0]]
                persisted_views = [view_record(view, source, config) for view in persisted_objects]
                persisted_sheet = persisted.invoke('GetCurrentSheet')
                verify_paper(persisted_sheet, paper)
                if ratio in ((20, 1), (10, 1)):
                    settings = persisted.invoke('Extension')
                    require(not any(settings.invoke('GetUserPreferenceToggle', item, 0) for item in (46, 613)),
                            '重开后放大视图的中心标记又使用了自动延长或视图比例。')
                require(verify_layout(persisted_views, paper, ratio, iso_ratio, slim, area, section['name'] if section else None,
                                      flange=bool(section and any(section.get(key) for key in
                                                                  ('stepped_flange', 'end_section_pair', 'spoked_wheel', 'keyed_disc', 'angled_boss',
                                                                   'cross_bore_tee'))),
                                      plate_top=bool((rectangular_plate or projection.get('polygon_head') or
                                                      projection.get('base_lug')) and paper.label == 'A4') or
                                               bool(projection.get('thin_emblem') or projection.get('cross_bore_pedestal')),
                                      frame=frame, housing_section=bool(housing),
                                      single_view=bool(projection.get('plain_ring') or projection.get('plain_rod') or
                                                       projection.get('round_end_bar') or
                                                       rectangular_plate and rectangular_plate['single_view'])),
                        '原生图纸重新打开后未通过视图与版面核对。')
                require(dimension_records(persisted_objects, nominal=True) == dimensions,
                        '工程图重开后关联尺寸发生变化。')
                if housing:
                    expected = housing_section_info
                    actual = section_record(persisted_objects[0])
                    require(all(actual[k] == expected[k] for k in ('name', 'parent', 'hatches')),
                            '重开箱体图纸后剖切关联或剖面线发生变化。')
                if head := projection.get('polygon_head'):
                    reopened_dimensions = polygon_head_dimensions(persisted_objects, head, dxf['outline_bounds_mm'])
                    require(same_dimension_layout(supplement, reopened_dimensions), '多边形尺寸位置在重开后发生改变。')
                if lug := projection.get('base_lug'):
                    actual, _ = lug_dimensions(persisted_objects, persisted_views, lug)
                    require(same_dimension_layout(supplement, actual),
                            '支耳尺寸位置在重开后发生改变。')
                if emblem := projection.get('thin_emblem'):
                    require(same_dimension_layout(supplement, emblem_dimensions(persisted_objects, persisted_views, emblem)),
                            '薄件尺寸位置在重开后发生改变。')
                thickness_note = projection.get('plain_ring') or projection.get('round_end_bar') or (
                    rectangular_plate if rectangular_plate and rectangular_plate['single_view'] else None)
                if thickness_note:
                    notes = persisted.invoke('GetFirstView').invoke('GetNotes') or ()
                    require(sum(note.invoke('GetText') == f"t={thickness_note['thickness_mm']:g}" for note in notes) == 1,
                            '原生图的厚度标记回读不符。')
                if section:
                    actual = section_record(persisted_objects[-1])
                    require(all(section[k] == v for k, v in actual.items()) and
                            (section.get('spoked_wheel') or section.get('keyed_disc') or section.get('angled_boss') or
                             section.get('cross_bore_pedestal') or
                             (same_dimension_layout(section['dimensions'], section_dimensions(persisted_objects[-1], target))
                              if section.get('cross_bore_tee') else
                              section_dimensions(persisted_objects[-1], target) == section['dimensions'])),
                            '重开工程图后剖切关联、剖面线或尺寸端点发生变化。')
                    if section.get('spoked_wheel'):
                        require(wheel_dimensions(persisted_objects, persisted_views, target) == section['wheel_dimensions'],
                                '重开工程图后手轮投影或尺寸端点发生变化。')
                    if section.get('keyed_disc'):
                        require(same_dimension_layout(section['keyed_disc_dimensions'],
                                                      keyed_disc_dimensions(persisted_objects, persisted_views, target)),
                                '重开工程图后带键槽盘件投影或尺寸位置改变。')
                    if section.get('angled_boss'):
                        rows, _ = angled_boss_dimensions(persisted_objects, target)
                        require(same_dimension_layout(section['angled_boss_dimensions'], rows),
                                '重开工程图后斜孔剖视或尺寸位置改变。')
                    if section.get('cross_bore_pedestal'):
                        actual_rows = pedestal_dimensions(persisted_objects, persisted_views, target)
                        require(same_dimension_layout(section['pedestal_dimensions'], actual_rows),
                                '相交孔剖视尺寸位置在重开后发生改变。')
                    if groove := section.get('cut_groove_projection'):
                        reopened = cut_groove_projection(persisted_objects[-1], target)
                        require(all(dist(p, q) <= .005 for before, after in zip(groove['centers'], reopened['centers'])
                                    for p, q in zip(before, after)), '重开工程图后切槽截面的位置发生变化。')
                    if (pitch := section.get('pitch_circle')) and not section.get('end_section_pair'):
                        if section.get('keyed_disc'):
                            rim = {'face':None, 'radius_m':target['outer_radius_m']}
                            reopened_pitch = flange_pattern(persisted_objects[0], {**target,'outside':[rim]}, target['pitch_bores'])
                        else:
                            reopened_pitch = flange_pattern(persisted_objects[0], target, bores)
                        require(reopened_pitch and reopened_pitch['hole_angles_deg'] == pitch['hole_angles_deg'],
                                '重开工程图后分度圆孔相对视图的角向位置发生变化。')
                if plan:
                    require(read_assembly_annotations(persisted, persisted_objects, config, plan) == assembly,
                            '工程图重开后明细和序号关联发生变化。')
                else:
                    require(table_records(persisted) == coordinates, '重开后孔位表数据不一致。')
                    if hole_labels:
                        labels = []
                        for note in persisted.invoke('GetFirstView').invoke('GetNotes') or ():
                            tag = note.invoke('GetText')
                            if tag in {label[0] for label in hole_labels}:
                                labels.append((tag, *note.invoke('GetAnnotation').invoke('GetPosition')[:2]))
                        require(len(labels) == len(hole_labels) and all(
                            a[0] == b[0] and dist(a[1:], b[1:]) <= 1e-6
                            for a,b in zip(sorted(labels), sorted(hole_labels))),
                            '重开后孔号与目标圆边的位置对应关系发生变化。')
                sketch = persisted_sheet.invoke('GetTemplateSketch')
                require(len(sketch.invoke('GetSketchSegments') or ()) == title['geometry_count'], '重开后图框或符号丢失。')
            finally:
                app.invoke('CloseDoc', persisted.invoke('GetTitle'), returns=False)
            require(all(fingerprint(Path(path)) == sha for path, sha in source_info.get('dependencies', {}).items()),
                    '出图期间装配依赖文件发生变化。')
    return {'configuration': config, 'source_geometry': source_info, 'source_load': load, 'drawing_template': gb.name,
            'solidworks_version': app.invoke('RevisionNumber'), 'paper_mm': [paper.width*1000, paper.height*1000],
            'projection': 'first_angle', 'drawing_plan': choices,
            'scale': ratio_text(ratio), 'isometric_scale': None if section or not iso_ratio else ratio_text(iso_ratio), 'views': views,
            'section': section, 'cylindrical_bore_evidence': bores, 'part_families': families,
            'source_surface_types': signals.get('surfaces', {}),
            'intersection_dimensions': supplement,
            'nominal_dimension_audit': nominal_dimension_audit(measured_bores, signals.get('cylinders', ()),
                dimensions, dwg.get('verified_cad_dimensions', []),
                tabulated_diameters=[float(row[3]) for row in coordinates[1:]] if rectangular_plate else ()),
            'reopen_native': 'PASS', 'title_block': title, 'cad_template': custom_evidence,
            'reference_dimensions_mm': dimensions,
            'verified_through_hole_groups': holes, 'projection_limits_m': limits,
            'main_view_model_axes': axes, 'plate_thickness_axis': plate_axis,
            'hole_center_spans_mm': [round(v,6) for v in spans],
            'hole_coordinates_from_projection_envelope_mm': coordinates,
            'hole_position_repair': hole_repair['id'] if hole_repair else None,
            'hole_position_repair_options': [{k: group[k] for k in ('id', 'view', 'face_ids', 'diameter_mm', 'rows')}
                                             for group in hole_groups] if not hole_repair and paper.label == 'A3' else [],
            'dxf': dxf, 'dwg': dwg, 'pdf': pdf, 'maturity': 'review_only',
            'assembly_annotations': assembly, 'assembly_scope_reason': assembly_reason,
            'rule_checks': {'paper_size': 'PASS', 'layout_with_scale_and_clearance': 'PASS', 'orthographic_alignment': 'PASS', 'model_reference': 'PASS',
                            'intersection_nominal_dimensions': 'PASS' if supplement else 'NOT_APPLICABLE',
                            'reference_dimensioning': 'PASS' if dimensions else 'NOT_EVALUATED',
                            'rectangular_plate_dimensions': 'PASS' if rectangular_plate else 'NOT_APPLICABLE',
                            'main_bore_section_and_dimensions': 'PASS' if section else 'NOT_EVALUATED',
                            'manufacturing_dimensioning': 'NOT_EVALUATED', 'tolerances_and_surface': 'NOT_EVALUATED',
                            'dxf_frame_and_view_geometry': 'PASS', 'contractual_titleblock': 'NOT_EVALUATED',
                            'full_gbt_compliance': 'NOT_EVALUATED',
                            'assembly_bom': 'PASS' if assembly else 'NOT_EVALUATED' if model_type == 2 else 'NOT_APPLICABLE',
                            'assembly_item_references': ('PARTIAL' if assembly['unlabeled_items'] else 'PASS') if assembly
                            else 'NOT_EVALUATED' if model_type == 2 else 'NOT_APPLICABLE'}}
