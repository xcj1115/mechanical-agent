"""Native SolidWorks GB/T standard fastener & multi-component assembly builder with STEP export and interference check."""
from __future__ import annotations

from contextlib import ExitStack
from math import cos, pi, sin, sqrt
from pathlib import Path
from shutil import copy2

import pythoncom
from win32com.client import VARIANT

from assembly_schema import classify_interferences, compile_assembly_manifest
from cad_sources import running_app
from connections import WorkbenchError, save_json
from native_sw import (_set_sw_fast_ui, active_check, datum, new_document, open_model, part_metrics,
                       require, save_as, sketch_on_datum, template)
from sketch_constraints import add_constraint, add_origin_dimensions, dimension_input, select, xyz

FRONT_PLANE = 0
TOP_PLANE = 1
RIGHT_PLANE = 2


def _anchor_first_vertex(doc, segments, origin):
    """Anchor the first loop vertex to the sketch origin with driving H/V constraints."""
    p0 = segments[0].invoke('GetStartPoint2')
    x, y, _ = xyz(p0)
    if abs(x) < 1e-11 and abs(y) < 1e-11:
        add_constraint(doc, 'sgCOINCIDENT', p0, origin)
        return
    if abs(y) < 1e-11:
        add_constraint(doc, 'sgHORIZONTALPOINTS2D', p0, origin)
        select(doc, origin, p0)
        doc.invoke('AddHorizontalDimension2', x / 2.0, -0.008, 0.0)
    elif abs(x) < 1e-11:
        add_constraint(doc, 'sgVERTICALPOINTS2D', p0, origin)
        select(doc, origin, p0)
        doc.invoke('AddVerticalDimension2', -0.008, y / 2.0, 0.0)
    else:
        add_origin_dimensions(doc, p0, origin)


def _assembly_template(app):
    raw = str(app.invoke('GetUserPreferenceStringValue', 9) or '').strip()
    if raw and Path(raw).is_file():
        return Path(raw).resolve()
    for name in ('gb_assembly.asmdot', 'Assembly.asmdot', 'assembly.asmdot'):
        try:
            return template(app, name)
        except WorkbenchError:
            continue
    raise WorkbenchError('未找到 SolidWorks 装配体模板（.asmdot）。')


def _revolve_profile_on_front(doc, pts_mm, name='Revolve'):
    """Draw a fully-defined closed polyline (x, r) on Front Plane and revolve 360 deg."""
    m = [(x / 1000.0, y / 1000.0, 0.0) for x, y in pts_mm]
    loop = [(a, b) for a, b in zip(m, m[1:] + m[:1])]
    on_axis = any(abs(a[1]) < 1e-9 and abs(b[1]) < 1e-9 for a, b in loop)
    if on_axis:
        def draw(sm):
            ents = [sm.invoke('CreateLine', *a, *b) for a, b in loop]
            require(all(ents), f'标准件草图线段创建失败：{name}')
            return ents

        rec = sketch_on_datum(doc, name, draw, loop, 'path', plane=FRONT_PLANE, drive=_anchor_first_vertex)
        profile = doc.invoke('FeatureByName', rec['name']).invoke('GetSpecificFeature2')
        axes = [seg for seg in profile.invoke('GetSketchSegments') if seg.invoke('GetType') == 0
                and all(abs(xyz(seg.invoke(k))[1]) < 1e-10 for k in ('GetStartPoint2', 'GetEndPoint2'))]
        require(len(axes) == 1, f'无法唯一定位标准件回转轴线：{name}')
        axis_seg = axes[0]
    else:
        xs = [p[0] for p in m]
        axis_pts = ((0.0, 0.0, 0.0), (max(max(xs), 0.005), 0.0, 0.0))

        def draw(sm):
            ents = [sm.invoke('CreateLine', *a, *b) for a, b in loop]
            require(all(ents), f'标准件草图线段创建失败：{name}')
            axis = sm.invoke('CreateCenterLine', *axis_pts[0], *axis_pts[1])
            require(axis is not None, f'标准件回转轴线创建失败：{name}')
            return [*ents, axis]

        rec = sketch_on_datum(doc, name, draw, [*loop, axis_pts], 'ring_path', plane=FRONT_PLANE)
        profile = doc.invoke('FeatureByName', rec['name']).invoke('GetSpecificFeature2')
        axes = [seg for seg in profile.invoke('GetSketchSegments') if seg.invoke('ConstructionGeometry')]
        require(len(axes) == 1, f'无法唯一定位标准件回转中心线：{name}')
        axis_seg = axes[0]

    axis_data = doc.invoke('SelectionManager').invoke('CreateSelectData')
    axis_data.put('Mark', 4)
    require(axis_seg.invoke('Select4', True, axis_data.dispatch), f'选中标准件回转轴线失败：{name}')
    fm = doc.invoke('FeatureManager')
    feat = fm.invoke('FeatureRevolve2', True, True, False, False, False, False,
                     0, 0, 2.0 * pi, 0.0, False, False, 0.0, 0.0, 0, 0.0, 0.0, True, True, True)
    require(feat is not None, f'标准件回转特征失败：{name}')
    return feat


def _extrude_polygon_on_right(doc, pts_zy_mm, depth_mm, *, start_mm=0.0, cut=False, flip_dir=False, name='Extrude'):
    """Draw a fully-defined closed polygon (z, y) on Right Plane (sx=-Z, sy=+Y) and extrude boss or cut along X."""
    m = [(-z / 1000.0, y / 1000.0, 0.0) for z, y in pts_zy_mm]
    loop = [(a, b) for a, b in zip(m, m[1:] + m[:1])]

    def draw(sm):
        ents = [sm.invoke('CreateLine', *a, *b) for a, b in loop]
        require(all(ents), f'标准件多边形草图失败：{name}')
        return ents

    sketch_on_datum(doc, name, draw, loop, 'profile', plane=RIGHT_PLANE, drive=_anchor_first_vertex)
    fm = doc.invoke('FeatureManager')
    if cut:
        feat = fm.invoke('FeatureCut4', True, False, flip_dir, 0, 0, depth_mm / 1000.0, 0.0,
                         False, False, False, False, 0.0, 0.0, False, False, False, False,
                         False, True, True, True, True, False,
                         3 if abs(start_mm) > 1e-6 else 0, abs(start_mm) / 1000.0, start_mm < -1e-6, False)
    else:
        feat = fm.invoke('FeatureExtrusion3', True, False, flip_dir, 0, 0, depth_mm / 1000.0, 0.0,
                         False, False, False, False, 0.0, 0.0, False, False, False, False,
                         True, True, True,
                         3 if abs(start_mm) > 1e-6 else 0, abs(start_mm) / 1000.0, start_mm < -1e-6)
    require(feat is not None, f'标准件拉伸特征失败：{name}')
    return feat


def _extrude_circle_on_right(doc, radius_mm, depth_mm, *, start_mm=0.0, cut=True, flip_dir=False, name='Hole'):
    r_m = radius_mm / 1000.0
    expected = [(0.0, 0.0, 0.0, r_m)]

    def draw(sm):
        circle = sm.invoke('CreateCircleByRadius', 0.0, 0.0, 0.0, r_m)
        require(circle is not None, f'标准件圆草图失败：{name}')
        return [circle]

    sketch_on_datum(doc, name, draw, expected, 'concentric_circles', plane=RIGHT_PLANE)
    fm = doc.invoke('FeatureManager')
    if cut:
        feat = fm.invoke('FeatureCut4', False, False, False, 1, 1, 0.0, 0.0,
                         False, False, False, False, 0.0, 0.0, False, False, False, False,
                         False, True, True, True, True, False, 0, 0.0, False, False)
    else:
        feat = fm.invoke('FeatureExtrusion3', True, False, flip_dir, 0, 0, depth_mm / 1000.0, 0.0,
                         False, False, False, False, 0.0, 0.0, False, False, False, False,
                         True, True, True,
                         3 if abs(start_mm) > 1e-6 else 0, abs(start_mm) / 1000.0, start_mm < -1e-6)
    require(feat is not None, f'标准件圆拉伸失败：{name}')
    return feat


def build_standard_fastener(app, seed, spec, path: Path):
    """Build a native SolidWorks .SLDPRT with fully-defined sketches for a GB/T standard fastener."""
    kind = spec['kind']
    if path.exists():
        path.unlink()
    with ExitStack() as stack:
        doc = stack.enter_context(new_document(app, seed))
        stack.enter_context(dimension_input(app))
        active_check(app, doc)
        if kind == 'socket_cap_screw':
            # GB/T 70.1: head in [-k, 0], shank in [0, L] along +X
            d, L, dk, k, s = (float(spec[key]) for key in ('d', 'L', 'dk', 'k', 's'))
            t_hex = float(spec.get('t_hex', round(k * 0.55, 2)))
            c = min(0.8, d * 0.1)
            pts = [
                (-k, 0.0), (-k, dk / 2.0 - 0.5), (-k + 0.5, dk / 2.0),
                (0.0, dk / 2.0), (0.0, d / 2.0),
                (L - c, d / 2.0), (L, d / 2.0 - c), (L, 0.0),
            ]
            _revolve_profile_on_front(doc, pts, 'Screw Body')
            r_hex = s / sqrt(3.0)
            hex_pts = [(r_hex * cos(pi / 3.0 * i), r_hex * sin(pi / 3.0 * i)) for i in range(6)]
            _extrude_polygon_on_right(doc, hex_pts, t_hex, start_mm=-k, cut=True, flip_dir=True, name='Hex Socket')
        elif kind == 'slotted_set_screw':
            # GB/T 75: slotted head at x=0, body [0, L-dog_l], dog point [L-dog_l, L] along +X
            d, L, dog_d, dog_l = (float(spec[key]) for key in ('d', 'L', 'dog_d', 'dog_l'))
            c = 0.5
            pts = [
                (0.0, 0.0), (0.0, d / 2.0 - c), (c, d / 2.0),
                (L - dog_l, d / 2.0), (L - dog_l, dog_d / 2.0),
                (L - c, dog_d / 2.0), (L, dog_d / 2.0 - c), (L, 0.0),
            ]
            _revolve_profile_on_front(doc, pts, 'Set Screw Body')
            sw = float(spec.get('slot_width', 1.6))
            sd = float(spec.get('slot_depth', 2.0))
            slot_pts = [(-d, -sw / 2.0), (d, -sw / 2.0), (d, sw / 2.0), (-d, sw / 2.0)]
            _extrude_polygon_on_right(doc, slot_pts, sd, start_mm=0.0, cut=True, flip_dir=True, name='Drive Slot')
        elif kind == 'dowel_pin':
            # GB/T 119: centered [-L/2, +L/2] along X
            d, L = float(spec['d']), float(spec['L'])
            c = float(spec.get('chamfer', 0.5))
            hl = L / 2.0
            pts = [(-hl, 0.0), (-hl, d / 2.0 - c), (-hl + c, d / 2.0),
                   (hl - c, d / 2.0), (hl, d / 2.0 - c), (hl, 0.0)]
            _revolve_profile_on_front(doc, pts, 'Dowel Pin')
        elif kind == 'hex_nut':
            # GB/T 6170: in [0, m] along +X, across-flats S, minor bore d_in
            S, m, d_in = float(spec['S']), float(spec['m']), float(spec['bore_d'])
            r_hex = S / sqrt(3.0)
            hex_pts = [(r_hex * cos(pi / 3.0 * i), r_hex * sin(pi / 3.0 * i)) for i in range(6)]
            _extrude_polygon_on_right(doc, hex_pts, m, start_mm=0.0, cut=False, flip_dir=False, name='Hex Body')
            _extrude_circle_on_right(doc, d_in / 2.0, m, cut=True, name='Thread Bore')
        elif kind == 'flat_key':
            # GB/T 1096 Type A round-end key: x in [0, L], y in [0, h], z in [-b/2, +b/2]
            b, h, L = float(spec['b']), float(spec['h']), float(spec['L'])
            r = b / 2.0
            a_m, b_m, r_m = r / 1000.0, (L - r) / 1000.0, r / 1000.0
            lo, hi, upper_hi, upper_lo = (a_m, -r_m, 0.0), (b_m, -r_m, 0.0), (b_m, r_m, 0.0), (a_m, r_m, 0.0)
            expected = [
                (lo, hi),
                (hi, upper_hi, (b_m, 0.0, 0.0), 1),
                (upper_hi, upper_lo),
                (upper_lo, lo, (a_m, 0.0, 0.0), 1),
            ]

            def draw_key(sm):
                ents = [
                    sm.invoke('CreateLine', *row[0], *row[1]) if len(row) == 2 else
                    sm.invoke('CreateArc', *row[2], *row[0], *row[1], row[3])
                    for row in expected
                ]
                require(all(ents), '平键草图图元创建失败。')
                return ents

            sketch_on_datum(doc, 'Flat Key', draw_key, expected, 'slot', plane=TOP_PLANE)
            fm = doc.invoke('FeatureManager')
            feat = fm.invoke('FeatureExtrusion3', True, False, False, 0, 0, h / 1000.0, 0.0,
                             False, False, False, False, 0.0, 0.0, False, False, False, False,
                             True, True, True, 0, 0.0, False)
            require(feat is not None, '平键拉伸失败。')
        elif kind == 'plain_washer':
            # GB/T 97.1: in [0, t] along +X
            od, id_, t = float(spec['od']), float(spec['id']), float(spec['t'])
            pts = [(0.0, id_ / 2.0), (t, id_ / 2.0), (t, od / 2.0), (0.0, od / 2.0)]
            _revolve_profile_on_front(doc, pts, 'Plain Washer')
        else:
            raise WorkbenchError(f'不支持的标准件类型：{kind}')

        require(doc.invoke('ForceRebuild3', False), f'标准件重建失败：{path.name}')
        metrics = part_metrics(doc)
        metrics['constraint_status'] = 'all_sketches_fully_defined'
        save_as(doc, path)
    return metrics


def _make_transform(app, x_axis, y_axis, z_axis, origin_mm):
    """Build SolidWorks MathTransform from local-axis images and translation in mm."""
    mu = app.invoke('GetMathUtility')
    arr = [
        float(x_axis[0]), float(x_axis[1]), float(x_axis[2]),
        float(y_axis[0]), float(y_axis[1]), float(y_axis[2]),
        float(z_axis[0]), float(z_axis[1]), float(z_axis[2]),
        float(origin_mm[0]) / 1000.0, float(origin_mm[1]) / 1000.0, float(origin_mm[2]) / 1000.0,
        1.0, 0.0, 0.0, 0.0,
    ]
    xf = mu.invoke('CreateTransform', VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, arr))
    require(xf is not None, 'SolidWorks 坐标变换矩阵创建失败。')
    return xf


def _check_interferences(doc):
    """Run SolidWorks native interference detection and return list of {comp1, comp2, volume_mm3}."""
    mgr = doc.invoke('InterferenceDetectionManager')
    mgr.put('TreatCoincidenceAsInterference', False)
    mgr.put('TreatSubAssembliesAsComponents', False)
    mgr.put('IncludeMultibodyPartInterferences', False)
    mgr.put('MakeInterferingPartsTransparent', False)
    mgr.put('IgnoreHiddenBodies', True)
    raw = mgr.invoke('GetInterferences') or ()
    rows = []
    for item in raw:
        vol_mm3 = round(float(item.invoke('Volume')) * 1e9, 4)
        comps = [str(c.invoke('Name2')) for c in (item.invoke('Components') or ())]
        rows.append({'components': comps, 'volume_mm3': vol_mm3})
    mgr.invoke('Done', returns=False)
    return rows


def _assembly_box_mm(doc):
    comps = doc.invoke('GetComponents', True) or ()
    mins, maxs = [1e9, 1e9, 1e9], [-1e9, -1e9, -1e9]
    for c in comps:
        box = c.invoke('GetBox', False, False)
        if not box or len(box) < 6:
            continue
        for i in range(3):
            mins[i] = min(mins[i], float(box[i]) * 1000.0)
            maxs[i] = max(maxs[i], float(box[i + 3]) * 1000.0)
    return {
        'min_mm': [round(v, 3) for v in mins],
        'max_mm': [round(v, 3) for v in maxs],
        'envelope_mm': [round(maxs[i] - mins[i], 3) for i in range(3)],
    }


def make_assembly(plan: dict, output_dir: Path, *, event=lambda *_: None, base_dir: Path | None = None):
    """Validate manifest, build GB/T fasteners, assemble all components, verify & classify interference, export STEP, and reopen."""
    plan, manifest_summary = compile_assembly_manifest(plan, base_dir=base_dir, check_files=True)
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    app = running_app('SolidWorks')
    part_seed = template(app, 'gb_part.prtdot')
    asm_seed = _assembly_template(app)

    # 1. Stage all 19 BOM parts (copy verified SLDPRT or build standard fasteners)
    part_paths = {}
    fastener_metrics = {}
    for item in plan['parts']:
        item_id = str(item['item'])
        dest = output_dir / item['filename']
        if item.get('source'):
            src = Path(item['source'])
            require(src.is_file(), f'零件 #{item_id} 源文件不存在：{src}')
            copy2(src, dest)
        elif item.get('fastener'):
            event('生成标准件', f'#{item_id} {item["name"]} ({item["filename"]})')
            fastener_metrics[item_id] = build_standard_fastener(app, part_seed, item['fastener'], dest)
        else:
            raise WorkbenchError(f'零件 #{item_id} 既未提供源文件也未提供标准件定义。')
        part_paths[item_id] = dest

    asm_name = plan.get('assembly_name', 'CCWJ')
    asm_path = output_dir / f'{asm_name}.SLDASM'
    stp_path = output_dir / f'{asm_name}.stp'
    for p in (asm_path, stp_path):
        if p.exists():
            p.unlink()

    placed = []
    with ExitStack() as stack:
        doc = stack.enter_context(new_document(app, asm_seed))
        active_check(app, doc)

        with ExitStack() as part_stack:
            for item_id, prt in part_paths.items():
                part_stack.enter_context(open_model(app, prt, allow_readonly_load_update=True, allow_pending_rebuild=True))
            err = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
            app.invoke('ActivateDoc3', doc.invoke('GetTitle'), False, 0, err)
            active_check(app, doc)

            prev_cmd = _set_sw_fast_ui(app, doc, True)
            try:
                for idx, inst in enumerate(plan['instances']):
                    item_id = str(inst['item'])
                    prt = part_paths[item_id]
                    comp = doc.invoke('AddComponent5', str(prt), 0, '', False, '', 0.0, 0.0, 0.0)
                    require(comp is not None, f'装配插入失败：#{item_id} ({prt.name})')
                    comp_name = str(comp.invoke('Name2'))

                    doc.invoke('ClearSelection2', True, returns=False)
                    comp.invoke('Select4', False, VARIANT(pythoncom.VT_DISPATCH, None), False)
                    doc.invoke('UnfixComponent', returns=False)

                    xf = _make_transform(app, inst['x_axis'], inst['y_axis'], inst['z_axis'], inst['origin_mm'])
                    comp.put('Transform2', xf.dispatch)

                    doc.invoke('ClearSelection2', True, returns=False)
                    comp.invoke('Select4', False, VARIANT(pythoncom.VT_DISPATCH, None), False)
                    doc.invoke('FixComponent', returns=False)
                    placed.append({'item': item_id, 'instance': comp_name, 'origin_mm': inst['origin_mm']})
                    event('装配零件', f'[{idx + 1}/{len(plan["instances"])}] #{item_id} -> {comp_name}')
            finally:
                _set_sw_fast_ui(app, doc, False, prev_command_in_progress=prev_cmd)

        doc.invoke('EditRebuild3', returns=False)
        require(doc.invoke('ForceRebuild3', False), '装配体重建失败。')
        doc.invoke('ViewZoomtofit2', returns=False)
        interferences = _check_interferences(doc)
        box = _assembly_box_mm(doc)
        doc.invoke('EditRebuild3', returns=False)
        require(doc.invoke('ForceRebuild3', False), '干涉检查后装配体重建失败。')

        save_as(doc, asm_path)
        event('保存装配体', str(asm_path))

        # Export STEP (.stp)
        errors = doc.invoke('SaveAs3', str(stp_path), 0, 2)
        require(errors == 0 and stp_path.is_file() and stp_path.stat().st_size > 0,
                f'STEP 导出失败（错误码 {errors}）。')
        event('导出 STEP', f'{stp_path.name} ({stp_path.stat().st_size} bytes)')

    # Clean read-write rebuild+save pass so SolidWorks clears assembly NeedsRebuild2 flag & captures Front + Isometric BMPs
    preview_bmp = output_dir / f'{asm_name}_iso.bmp'
    preview_front_bmp = output_dir / f'{asm_name}_front.bmp'
    spec_rw = app.invoke('GetOpenDocSpec', str(asm_path))
    spec_rw.put('ReadOnly', False)
    spec_rw.put('Silent', True)
    doc_rw = app.invoke('OpenDoc7', spec_rw.dispatch)
    require(doc_rw is not None, '重开装配体进行最终保存失败。')
    try:
        doc_rw.invoke('ForceRebuild3', False)
        doc_rw.invoke('EditRebuild3', returns=False)
        doc_rw.invoke('ShowNamedView2', '*Front', 1, returns=False)
        doc_rw.invoke('ViewZoomtofit2', returns=False)
        doc_rw.invoke('SaveBMP', str(preview_front_bmp), 1400, 950)
        doc_rw.invoke('ShowNamedView2', '*Isometric', 7, returns=False)
        doc_rw.invoke('ViewZoomtofit2', returns=False)
        doc_rw.invoke('SaveBMP', str(preview_bmp), 1400, 950)
        err_i = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
        warn_i = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
        # 1 (Silent) | 4 (SaveReferenced) updates renamed copied part headers so assembly reopens with NeedsRebuild2 == 0
        doc_rw.invoke('Save3', 5, err_i, warn_i)
    finally:
        app.invoke('CloseDoc', doc_rw.invoke('GetTitle'), returns=False)

    # Reopen assembly read-only to verify persistence and NeedsRebuild2 == 0
    with open_model(app, asm_path, allow_pending_rebuild=True) as (reopened, meta):
        reopened_comps = [str(c.invoke('Name2')) for c in (reopened.invoke('GetComponents', True) or ())]
        require(len(reopened_comps) == len(plan['instances']),
                f'重开装配体实例数不符（期望 {len(plan["instances"])}，实际 {len(reopened_comps)}）。')
        reopened_box = _assembly_box_mm(reopened)
        needs_rebuild = meta.get('needs_rebuild', 0)

    # Also copy final assembled model files (.SLDASM & .stp) into the flat `模型/` folder (no subfolders).
    models_dir = (output_dir.parent / '模型') if output_dir.name == '装配交付' else (output_dir / '模型')
    models_dir.mkdir(parents=True, exist_ok=True)
    exported_flat = []
    for artifact in (asm_path, stp_path):
        if artifact.is_file():
            dest = models_dir / artifact.name
            try:
                copy2(artifact, dest)
                exported_flat.append(str(dest))
            except OSError:
                pass

    interference_summary = classify_interferences(interferences, plan, placed)
    report = {
        'ok': True,
        'assembly_name': asm_name,
        'sldasm': str(asm_path),
        'stp': str(stp_path),
        'stp_bytes': stp_path.stat().st_size,
        'models_dir': str(models_dir),
        'exported_models': exported_flat,
        'preview_bmp': str(preview_bmp) if preview_bmp.is_file() else None,
        'preview_front_bmp': str(preview_front_bmp) if preview_front_bmp.is_file() else None,
        'bom_item_count': len(plan['parts']),
        'instance_count': len(reopened_comps),
        'manifest_warnings': manifest_summary['warnings'],
        'instances': placed,
        'fastener_metrics': fastener_metrics,
        'bounding_box': box,
        'reopened_bounding_box': reopened_box,
        'reopened_needs_rebuild': needs_rebuild,
        'interference_count': len(interferences),
        'interference_summary': interference_summary,
        'interferences': interferences,
    }
    save_json(output_dir / '装配执行报告.json', report)
    return report
