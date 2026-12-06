"""Native SolidWorks builder and reopen verifier for PDF-driven lathe tailstock bodies."""
from __future__ import annotations

from contextlib import ExitStack
from math import cos, isclose, pi, radians, sin

from cad_sources import running_app
from drawing_layout import extremes
from native_sleeve import driving_values
from native_sw import (active_check, features, new_document, open_model, part_metrics,
                       require, save_as, sketch_on_datum, template)
from sketch_constraints import add_constraint, add_origin_dimensions, dimension_input, select, sketch_record
from tailstock_body_reconstruction import expected_volume

TOP_PLANE = 1
RIGHT_PLANE = 2


def _rp(z_mm, y_mm):
    """Right Plane sketch coords: sx = -Z, sy = +Y (in meters)."""
    return (-z_mm / 1000.0, y_mm / 1000.0, 0.0)


def _tp(x_mm, z_mm):
    """Top Plane sketch coords: sx = +X, sy = -Z (in meters)."""
    return (x_mm / 1000.0, -z_mm / 1000.0, 0.0)


def _extrude_boss(fm, depth_m, *, start_m=0.0, flip_dir=False, merge=True, name=''):
    # FeatureExtrusion3(Sd, Flip, Dir, T1, T2, D1, D2, Dchk1, Dchk2, Ddir1, Ddir2,
    #                   Dang1, Dang2, OffsetReverse1, OffsetReverse2, TranslateSurface1, TranslateSurface2,
    #                   Merge, FlipSideToCut, Update, T0, StartOffset, FlipStartOffset)
    # Wait: for FeatureExtrusion2/3, default Dir=False extrudes along +normal (which is +X on Right Plane, +Y on Top Plane)!
    feat = fm.invoke('FeatureExtrusion3', True, False, flip_dir, 0, 0, depth_m, 0.0,
                     False, False, False, False, 0.0, 0.0, False, False, False, False,
                     merge, True, True, 3 if start_m > 1e-9 else 0, start_m, False)
    require(feat is not None, f'特征「{name}」拉伸失败。')
    return feat


def _extrude_cut(fm, depth_m, *, start_m=0.0, flip_dir=False, through_both=False, name=''):
    # On Right Plane (+X normal) and Top Plane (+Y normal):
    # FeatureCut4 default Dir=False cuts in -normal; Dir=True cuts in +normal!
    if through_both:
        feat = fm.invoke('FeatureCut4', False, False, False, 1, 1, 0.0, 0.0,
                         False, False, False, False, 0.0, 0.0, False, False, False, False,
                         False, True, True, True, True, False, 0, 0.0, False, False)
    else:
        feat = fm.invoke('FeatureCut4', True, False, flip_dir, 0, 0, depth_m, 0.0,
                         False, False, False, False, 0.0, 0.0, False, False, False, False,
                         False, True, True, True, True, False,
                         3 if start_m > 1e-9 else 0, start_m, False, False)
    require(feat is not None, f'特征「{name}」切除失败。')
    return feat


def _base_column_sketch(doc, plan, name):
    pts = [_rp(z, y) for z, y in plan['base_col_zy']]
    expected = [(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))]

    def draw(manager):
        entities = [manager.invoke('CreateLine', *a, *b) for a, b in expected]
        require(all(entities), f'无法建立「{name}」的底座立板草图。')
        return entities

    def drive(doc, segments, origin):
        add_constraint(doc, 'sgHORIZONTALPOINTS2D', segments[0].invoke('GetStartPoint2'), origin)
        add_constraint(doc, 'sgVERTICALPOINTS2D', segments[12].invoke('GetStartPoint2'), origin)

    return expected, sketch_on_datum(doc, name, draw, expected, 'profile', plane=RIGHT_PLANE, drive=drive)


def _circle_rp_sketch(doc, circles_zyr, name):
    """Sketch 1 or more circles on Right Plane (z, y, r in mm) using bolt_holes constraint family."""
    expected = [(-z / 1000.0, y / 1000.0, 0.0, r / 1000.0) for z, y, r in circles_zyr]

    def draw(manager):
        cs = [manager.invoke('CreateCircleByRadius', sx, sy, 0.0, r) for sx, sy, _, r in expected]
        require(all(cs), f'无法建立「{name}」的圆草图。')
        return cs

    return expected, sketch_on_datum(doc, name, draw, expected, 'bolt_holes', plane=RIGHT_PLANE)


def _circle_tp_sketch(doc, circles_xzr, name):
    """Sketch 1 or more circles on Top Plane (x, z, r in mm) using bolt_holes constraint family."""
    expected = [(x / 1000.0, -z / 1000.0, 0.0, r / 1000.0) for x, z, r in circles_xzr]

    def draw(manager):
        cs = [manager.invoke('CreateCircleByRadius', sx, sy, 0.0, r) for sx, sy, _, r in expected]
        require(all(cs), f'无法建立「{name}」的孔圆草图。')
        return cs

    return expected, sketch_on_datum(doc, name, draw, expected, 'bolt_holes', plane=TOP_PLANE)


def _clamp_boss_sketch(doc, plan, name):
    """Rounded clamp boss on Top Plane (sx = +X, sy = -Z): semicircle around (cb_x, -cb_z) extending to sy = 0."""
    cb = plan['clamp_boss']
    x, z, r = cb['x'], cb['z'], cb['outer_radius']  # z = -40 -> sy = +40!
    p_l_in = _tp(x - r, 0.0)
    p_r_in = _tp(x + r, 0.0)
    p_r_c = _tp(x + r, z)
    p_l_c = _tp(x - r, z)
    c_pt = _tp(x, z)
    # In Top Plane (sx = x, sy = -z = +40): p_r_c = (x+r, 40), p_l_c = (x-r, 40), arc goes CCW (+1) over sy = 40+r!
    expected = [
        (p_l_in, p_r_in),
        (p_r_in, p_r_c),
        (p_r_c, p_l_c, c_pt, 1),
        (p_l_c, p_l_in),
    ]

    def draw(manager):
        entities = [
            manager.invoke('CreateLine', *row[0], *row[1]) if len(row) == 2 else
            manager.invoke('CreateArc', *row[2], *row[0], *row[1], row[3])
            for row in expected
        ]
        require(all(entities), f'无法建立「{name}」的夹紧凸台草图。')
        return entities

    def drive(doc, segments, origin):
        add_constraint(doc, 'sgHORIZONTAL2D', segments[0])
        add_constraint(doc, 'sgVERTICAL2D', segments[1])
        add_constraint(doc, 'sgVERTICAL2D', segments[3])
        add_constraint(doc, 'sgTANGENT', segments[1], segments[2])
        add_constraint(doc, 'sgTANGENT', segments[2], segments[3])
        add_constraint(doc, 'sgHORIZONTALPOINTS2D', segments[0].invoke('GetStartPoint2'), origin)
        add_origin_dimensions(doc, segments[2].invoke('GetCenterPoint2'), origin)
        select(doc, segments[2])
        require(doc.invoke('AddDimension2', (x + r + 10) / 1000.0, (-z + r + 10) / 1000.0, 0.0) is not None,
                '夹紧凸台外圆半径未建立。')

    return expected, sketch_on_datum(doc, name, draw, expected, 'path', plane=TOP_PLANE, drive=drive)


def _cavity_sketch(doc, plan, name):
    """Arched cavity cutout on Right Plane (sx = -Z, sy = +Y), clearing z in [web_inner_z, +hw+6] x y in [base_t, y_cav_top]."""
    bs = plan['base']
    col = plan['column']
    z_in = col['web_inner_z']  # -35 -> sx = +35
    z_out_r = bs['width'] / 2.0 + 6.0  # +81 -> sx = -81
    y_bot = bs['thickness']  # 26
    y_top = col['y_cav_top']  # 102.5
    y_ac = col['y_arch_c']    # 67.5
    # On Right Plane (sx = -Z, sy = Y):
    # Top-left of cavity in (z,y) is z=-35 (sx=+35), y=67.5 curving to z=0 (sx=0), y=102.5 around center (sx=0, sy=67.5)!
    # Arc from (sx=35, sy=67.5) to (sx=0, sy=102.5) around (0, 67.5) goes CCW (dir = +1)!
    p_br = _rp(z_out_r, y_bot)    # (-81, 26)
    p_bl = _rp(z_in, y_bot)       # (+35, 26)
    p_al = _rp(z_in, y_ac)        # (+35, 67.5)
    p_at = _rp(0.0, y_top)        # (0, 102.5)
    p_tr = _rp(z_out_r, y_top)    # (-81, 102.5)
    c_arch = _rp(0.0, y_ac)       # (0, 67.5)
    expected = [
        (p_br, p_bl),
        (p_bl, p_al),
        (p_al, p_at, c_arch, 1),
        (p_at, p_tr),
        (p_tr, p_br),
    ]

    def draw(manager):
        entities = [
            manager.invoke('CreateLine', *row[0], *row[1]) if len(row) == 2 else
            manager.invoke('CreateArc', *row[2], *row[0], *row[1], row[3])
            for row in expected
        ]
        require(all(entities), f'无法建立「{name}」的拱形空腔草图。')
        return entities

    def drive(doc, segments, origin):
        add_constraint(doc, 'sgHORIZONTAL2D', segments[0])
        add_constraint(doc, 'sgVERTICAL2D', segments[1])
        add_constraint(doc, 'sgHORIZONTAL2D', segments[3])
        add_constraint(doc, 'sgVERTICAL2D', segments[4])
        add_constraint(doc, 'sgTANGENT', segments[1], segments[2])
        add_constraint(doc, 'sgTANGENT', segments[2], segments[3])
        c0 = segments[2].invoke('GetCenterPoint2')
        add_constraint(doc, 'sgVERTICALPOINTS2D', c0, origin)
        add_origin_dimensions(doc, segments[0].invoke('GetStartPoint2'), origin)
        select(doc, origin, segments[3].invoke('GetEndPoint2'))
        require(doc.invoke('AddVerticalDimension2', -0.095, y_top / 2000.0, 0.0) is not None, '空腔顶高尺寸未建立。')
        select(doc, segments[2])
        require(doc.invoke('AddDimension2', 0.025, 0.095, 0.0) is not None, '拱形空腔圆弧半径未建立。')

    return expected, sketch_on_datum(doc, name, draw, expected, 'path', plane=RIGHT_PLANE, drive=drive)


def verify(doc, plan):
    info = part_metrics(doc)
    body, = doc.invoke('GetBodies2', 0, False)
    bounds = [[1000.0 * p for p in span] for span in extremes(body)]
    expected = expected_volume(plan)
    require(isclose(info['volume_mm3'], expected, rel_tol=0.002, abs_tol=200.0),
            f'回读尾架体实体体积 {info["volume_mm3"]:.1f} mm³ 与理论值 {expected:.1f} mm³ 偏差过大。')
    close = lambda a, b, tol=.05: isclose(a, b, abs_tol=tol)
    env = plan['envelope_mm']
    got_env = [round(b - a, 4) for a, b in bounds]
    require(all(close(g, w) for g, w in zip(got_env, env, strict=True)),
            f'回读尾架体包络 {got_env} 与理论包络 {env} 不符。')

    b = plan['barrel']
    cb = plan['clamp_boss']
    x_cyls, y_cyls = [], []
    for face in body.invoke('GetFaces'):
        surf = face.invoke('GetSurface')
        if surf.invoke('IsCylinder'):
            x, y, z, dx, dy, dz, r = surf.invoke('CylinderParams')
            if abs(dx) > .999999:
                x_cyls.append((y * 1000.0, z * 1000.0, r * 1000.0))
            elif abs(dy) > .999999:
                y_cyls.append((x * 1000.0, z * 1000.0, r * 1000.0))

    require(any(close(y, b['center_height']) and close(z, 0.0) and close(r, b['bore_diameter'] / 2.0) for y, z, r in x_cyls),
            f'回读尾架体主孔 Ø{b["bore_diameter"]:g} 不符。')
    require(any(close(y, b['center_height']) and close(z, 0.0) and close(r, b['outer_diameter'] / 2.0) for y, z, r in x_cyls),
            f'回读尾架体套筒外圆 Ø{b["outer_diameter"]:g} 不符。')
    require(any(close(x, cb['x']) and close(z, cb['z']) and close(r, cb['bore_diameter'] / 2.0) for x, z, r in y_cyls),
            f'回读夹紧衬套孔 Ø{cb["bore_diameter"]:g} 不符。')
    return {**info, 'expected_volume_mm3': expected, 'envelope_mm': got_env}


def make_tailstock_body(plan, output, steps, *, preview=None):
    part = output / '可编辑零件.SLDPRT'
    with steps.step('setup'):
        app = running_app('SolidWorks')
        seed = template(app, 'gb_part.prtdot')
    sketches, specifications, solid = [], [], []
    b = plan['barrel']
    bs = plan['base']
    col = plan['column']
    cb = plan['clamp_boss']
    eb = plan['end_bolts']
    th = plan['top_hole']
    bh = plan['base_holes']

    with ExitStack() as opened:
        with steps.step('body') as step:
            doc = opened.enter_context(new_document(app, seed, preview=preview))
            opened.enter_context(dimension_input(app))
            fm = doc.invoke('FeatureManager')

            # 1. Base & Column Boss (x = base_x0 .. base_x1)
            g, r = _base_column_sketch(doc, plan, 'Base Column Profile')
            sketches.append(r)
            specifications.append((r['name'], g, 'profile'))
            active_check(app, doc)
            feat = _extrude_boss(fm, bs['length'] / 1000.0, start_m=bs['x0'] / 1000.0, flip_dir=False, merge=True, name='Base Column Boss')
            solid.append(str(feat.invoke('Name')))

            # 2. Barrel Outer Cylinder (x = 0 .. barrel.length)
            g, r = _circle_rp_sketch(doc, [(0.0, b['center_height'], b['outer_diameter'] / 2.0)], 'Barrel Outer Profile')
            sketches.append(r)
            specifications.append((r['name'], g, 'bolt_holes'))
            active_check(app, doc)
            feat = _extrude_boss(fm, b['length'] / 1000.0, start_m=0.0, flip_dir=False, merge=True, name='Barrel Outer Boss')
            solid.append(str(feat.invoke('Name')))

            # 3. Clamp Boss (Top Plane, extruded from y = y_top - height up by height)
            g, r = _clamp_boss_sketch(doc, plan, 'Clamp Boss Profile')
            sketches.append(r)
            specifications.append((r['name'], g, 'path'))
            active_check(app, doc)
            y_cb_bot = b['center_height'] + b['outer_diameter'] / 2.0 - cb['height']
            feat = _extrude_boss(fm, cb['height'] / 1000.0, start_m=y_cb_bot / 1000.0, flip_dir=False, merge=True, name='Clamp Boss')
            solid.append(str(feat.invoke('Name')))
            step['summary'] = '底座、立板、水平套筒与竖直夹紧凸台主体合并成形。'

        with steps.step('cavity') as step:
            # 4. Arched Cavity Cut (x = cav_x0 .. cav_x1, Right Plane Dir=True cuts along +X!)
            g, r = _cavity_sketch(doc, plan, 'Arched Cavity Profile')
            sketches.append(r)
            specifications.append((r['name'], g, 'path'))
            active_check(app, doc)
            feat = _extrude_cut(fm, col['cavity_length'] / 1000.0, start_m=col['cav_x0'] / 1000.0, flip_dir=True, name='Arched Cavity Cut')
            solid.append(str(feat.invoke('Name')))

            # 5. Main Quill Bore Ø62H6 (Through All Both)
            g, r = _circle_rp_sketch(doc, [(0.0, b['center_height'], b['bore_diameter'] / 2.0)], 'Quill Bore Profile')
            sketches.append(r)
            specifications.append((r['name'], g, 'bolt_holes'))
            active_check(app, doc)
            feat = _extrude_cut(fm, 0.0, through_both=True, name='Quill Bore Cut')
            solid.append(str(feat.invoke('Name')))

            # 6. Clamp Bore Ø24H8 (Top Plane, StartOffset = y_top, Dir=False cuts downward -Y by bore_depth)
            g, r = _circle_tp_sketch(doc, [(cb['x'], cb['z'], cb['bore_diameter'] / 2.0)], 'Clamp Bore Profile')
            sketches.append(r)
            specifications.append((r['name'], g, 'bolt_holes'))
            active_check(app, doc)
            y_top = b['center_height'] + b['outer_diameter'] / 2.0
            feat = _extrude_cut(fm, cb['bore_depth'] / 1000.0, start_m=y_top / 1000.0, flip_dir=False, name='Clamp Bore Cut')
            solid.append(str(feat.invoke('Name')))
            step['summary'] = f'拱形空腔、Ø{b["bore_diameter"]:g} 主孔与 Ø{cb["bore_diameter"]:g} 夹紧孔切除完成。'

        with steps.step('holes') as step:
            # 7a & 7b. End Flange Bolt Holes (4x M8 on each end face, PCD Ø78)
            r_pcd = eb['pcd'] / 2.0
            r_eb = eb['minor'] / 2.0
            bolt_pts = [(round(r_pcd * sin(radians(90 * k)), 6), round(b['center_height'] + r_pcd * cos(radians(90 * k)), 6), r_eb)
                        for k in range(4)]
            g, r = _circle_rp_sketch(doc, bolt_pts, 'Left End Bolts Profile')
            sketches.append(r)
            specifications.append((r['name'], g, 'bolt_holes'))
            active_check(app, doc)
            feat = _extrude_cut(fm, eb['drill_depth'] / 1000.0, start_m=0.0, flip_dir=True, name='Left End Bolts Cut')
            solid.append(str(feat.invoke('Name')))

            g, r = _circle_rp_sketch(doc, bolt_pts, 'Right End Bolts Profile')
            sketches.append(r)
            specifications.append((r['name'], g, 'bolt_holes'))
            active_check(app, doc)
            feat = _extrude_cut(fm, eb['drill_depth'] / 1000.0, start_m=b['length'] / 1000.0, flip_dir=False, name='Right End Bolts Cut')
            solid.append(str(feat.invoke('Name')))

            # 8. Top Set-Screw Hole M10 (x=80, z=0, from y_top downward by 25 mm into Ø62 bore)
            g, r = _circle_tp_sketch(doc, [(th['x'], 0.0, th['minor'] / 2.0)], 'Top Screw Hole Profile')
            sketches.append(r)
            specifications.append((r['name'], g, 'bolt_holes'))
            active_check(app, doc)
            y_top = b['center_height'] + b['outer_diameter'] / 2.0
            feat = _extrude_cut(fm, (b['outer_diameter'] - b['bore_diameter']) / 2000.0 + 0.004,
                                start_m=y_top / 1000.0, flip_dir=False, name='Top Screw Hole Cut')
            solid.append(str(feat.invoke('Name')))

            # 9a. Base Through Plain Holes (2x Ø20)
            g, r = _circle_tp_sketch(doc, [(x, 0.0, bh['through_plain_d'] / 2.0) for x in bh['through_plain_xs']], 'Base Plain Holes Profile')
            sketches.append(r)
            specifications.append((r['name'], g, 'bolt_holes'))
            active_check(app, doc)
            feat = _extrude_cut(fm, bs['thickness'] / 1000.0, start_m=bs['thickness'] / 1000.0, flip_dir=False, name='Base Plain Holes Cut')
            solid.append(str(feat.invoke('Name')))

            # 9b. Base Through Threaded Holes (2x M10)
            g, r = _circle_tp_sketch(doc, [(x, 0.0, bh['through_thread_minor'] / 2.0) for x in bh['through_thread_xs']], 'Base Through Bolts Profile')
            sketches.append(r)
            specifications.append((r['name'], g, 'bolt_holes'))
            active_check(app, doc)
            feat = _extrude_cut(fm, bs['thickness'] / 1000.0, start_m=bs['thickness'] / 1000.0, flip_dir=False, name='Base Through Bolts Cut')
            solid.append(str(feat.invoke('Name')))

            # 9c. Base Blind Threaded Holes (2x M10 from bottom slot floor y = slot_depth upward by blind_drill_depth)
            g, r = _circle_tp_sketch(doc, [(x, 0.0, bh['blind_thread_minor'] / 2.0) for x in bh['blind_thread_xs']], 'Base Blind Bolts Profile')
            sketches.append(r)
            specifications.append((r['name'], g, 'bolt_holes'))
            active_check(app, doc)
            feat = _extrude_cut(fm, bh['blind_drill_depth'] / 1000.0, start_m=bs['slot_depth'] / 1000.0, flip_dir=True, name='Base Blind Bolts Cut')
            solid.append(str(feat.invoke('Name')))
            if preview:
                preview('SolidWorks', app, doc, '尾架体全部孔组完成')
            step['summary'] = '端面 8×M8、顶部 M10 及底座 6 处安装孔组切除完成。'

        with steps.step('save'):
            require(doc.invoke('ForceRebuild3', False), '尾架体零件强制重建失败。')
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
