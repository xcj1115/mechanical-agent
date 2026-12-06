"""Paper-aware layout and model-backed measurements for SolidWorks drawing views."""
from __future__ import annotations

from collections import defaultdict
from math import dist, hypot, isclose, pi

import pythoncom
from win32com.client import VARIANT

from assembly_drafting import table_top
from drawing_format import A3, A4, DIM_LAYER, draw_lines, sheet_note, text_format
from native_sw import require, same_path
from sheet_planning import SCALES, SheetDoesNotFit, work_area

ROLES = ('主视图', '俯视图', '左视图', '等轴测图')
HOLE_EPS = 2e-7  # metres


def view_objects(drawing):
    view = drawing.invoke('GetFirstView')
    while (view := view.invoke('GetNextView')) is not None:
        yield view


def view_record(view, source, config):
    require(same_path(view.invoke('GetReferencedModelName'), source)
            and view.invoke('ReferencedConfiguration') == config, '工程视图未指向预期模型和配置。')
    parent = view.invoke('GetBaseView')
    return {'name': view.invoke('GetName2'), 'orientation': view.invoke('GetOrientationName'),
            'position_m': view.invoke('Position'), 'bounds_m': view.invoke('GetOutline'),
            'scale': view.invoke('ScaleDecimal'), 'parent': parent.invoke('GetName2') if parent else None}


def verify_layout(views, paper, ratio, iso_ratio, slim, area=None, section_name=None, flange=False, plate_top=False,
                  *, frame=None, housing_section=False, single_view=False):
    last_role = section_name or (ROLES[3] if iso_ratio else None)
    projection_roles = () if flange or single_view else (ROLES[1],) if plate_top else (ROLES[2],) if slim else ROLES[1:3]
    expected = (ROLES[0], *projection_roles, *((last_role,) if last_role else ()))
    front = views[0]
    projections = views[1:1+len(projection_roles)]
    same_scale = views if section_name or not iso_ratio else views[:-1]
    if housing_section:
        require(len(views) == 3
                and views[1]['name'] == ROLES[1] and views[2]['name'] == ROLES[2]
                and all(isclose(v['scale'], ratio[0] / ratio[1], abs_tol=1e-7) for v in views),
                '箱体全剖三视图的数量、名称或比例错误。')
    else:
        require(tuple(v['name'] for v in views) == expected
                and all(isclose(v['scale'], ratio[0] / ratio[1], abs_tol=1e-7) for v in same_scale)
                and (section_name or not iso_ratio or isclose(views[-1]['scale'], iso_ratio[0]/iso_ratio[1], abs_tol=1e-7)),
                '视图类型、数量或比例错误。')
    x, y = front['position_m']
    if not housing_section:
        require(front['parent'] is None and (not last_role or
                (views[-1]['parent'] in expected[:-1] if section_name else views[-1]['parent'] is None))
                and all(v['parent'] == front['name'] for v in projections), '原生投影视图失去父视图关联。')
    else:
        require((front['parent'] in (None, ROLES[1])) and views[1]['parent'] is None and views[2]['parent'] is None,
                '箱体剖视图与三视图关联异常。')
    for v in projections:
        px, py = v['position_m']
        if housing_section:
            fx0, fy0, fx1, fy1 = front['bounds_m']
            vx0, vy0, vx1, vy1 = v['bounds_m']
            if v['name'] == ROLES[1]:
                require(vy1 < fy0 and abs((vx0 + vx1) / 2 - (fx0 + fx1) / 2) < 0.015, '箱体俯视图与剖视图未对正。')
            else:
                require(vx0 > fx1 and abs(vy0 - fy0) < 0.015, '箱体左视图与剖视图未对正。')
        else:
            require((isclose(px, x, abs_tol=1e-4) and py < y) if v['name'] == ROLES[1] else
                    (isclose(py, y, abs_tol=1e-4) and px > x), '第一角法视图未对正。')
    bounds = [v['bounds_m'] for v in views]
    lo_x, lo_y, hi_x, hi_y = area or work_area(paper)
    # L-shaped usable area on landscape A3 3-view single-part drawings: left column (Top view) can extend below
    # title-block top as long as it stays cleanly to the left of the bottom-right title block!
    title_x0 = (frame.reserved[0] / 1000.0 - .012) if (frame and frame.reserved) else (paper.width - .195)
    use_lower_left = paper == A3 and not flange and (not iso_ratio and not section_name or plate_top and section_name)
    min_y_left = (max((frame.inner[1] / 1000.0 + .014) if frame else (paper.border[1] + .016), .024)
                  if use_lower_left else lo_y)
    gap = .024 if flange else .017
    def _in_area(box):
        x0, y0, x1, y1 = box
        y_floor = min_y_left if x1 <= title_x0 else lo_y
        return lo_x <= x0 < x1 <= hi_x and y_floor <= y0 < y1 <= hi_y
    return (all(_in_area(box) for box in bounds)
            and all(min(a[2], b[2]) - max(a[0], b[0]) < -gap
                    or min(a[3], b[3]) - max(a[1], b[1]) < -gap
                    for i, a in enumerate(bounds) for b in bounds[i+1:]))


def align_axis(views, groups, axis, low, high, min_gap, max_gap):
    spans = []
    for group in groups:
        relative = [(views[i]['bounds_m'][axis] - views[i]['position_m'][axis],
                     views[i]['bounds_m'][axis + 2] - views[i]['position_m'][axis]) for i in group]
        spans.append((min(p[0] for p in relative), max(p[1] for p in relative)))
    free = high - low - sum(b - a for a, b in spans)
    if free < min_gap:
        return None
    gap = min(max_gap, min_gap + (free - min_gap) / 3)
    edge = low + (free - gap) / 2
    return edge - spans[0][0], edge + (spans[0][1] - spans[0][0]) + gap - spans[1][0]


def add_named_view(drawing, source, orientations, x, y):
    for orientation in orientations:
        view = drawing.invoke('CreateDrawViewFromModelView3', str(source), orientation, x, y, 0.)
        if view is not None:
            return view
    require(False, f'无法创建原生视图：{orientations[-1]}')


def orthographic_views(drawing, source, front_axis, slim, *, plate_top=False, independent=False, reverse=False):
    if independent and front_axis == 2 and not slim:
        front = add_named_view(drawing, source, ('*Front', '*前视'), .110, .205)
        top = add_named_view(drawing, source, ('*Top', '*上视'), .110, .085)
        left = add_named_view(drawing, source, ('*Left', '*左视'), .270, .205)
        for v in (front, top, left):
            v.put('UseSheetScale', 1)
        return [front, top, left]
    if front_axis == 2 and not slim and not plate_top:
        require(drawing.invoke('Create1stAngleViews2', str(source)), '不能创建第一角法标准视图。')
        orth = list(view_objects(drawing))
        require(len(orth) == 3, '正投影视图数量异常。')
        front, top, left = orth
        xp, yp = front.invoke('Position')
        require(top.invoke('Position')[1] < yp and left.invoke('Position')[0] > xp, '模板生成的视图次序有误。')
        return orth
    orientations = (('*Right', '*右视'), ('*Top', '*上视'), ('*Front', '*前视'))[front_axis]
    if reverse:
        orientations = (('*Left', '*左视'), ('*Bottom', '*下视'), ('*Back', '*后视'))[front_axis]
    front = add_named_view(drawing, source, orientations, .092, .205)
    front_tf = front.invoke('ModelToViewTransform').invoke('ArrayData')
    require(abs(front_tf[front_axis*3+2]) > .999999, '主视图与规划的模型轴不一致。')

    def projected(x, y, screen_axis):
        selected_view(drawing, front)
        require(drawing.invoke('Extension').invoke('SelectByID2', front.invoke('GetName2'), 'DRAWINGVIEW',
                   0., 0., 0., False, 0, VARIANT(pythoncom.VT_DISPATCH, None), 0), '无法选择主视图。')
        view = drawing.invoke('CreateUnfoldedViewAt3', x, y, 0., False)
        require(view is not None, '不能从主视图创建第一角投影视图。')
        tf = view.invoke('ModelToViewTransform').invoke('ArrayData')
        require(abs(sum(front_tf[k*3+screen_axis] * tf[k*3+2] for k in range(3))) > .999999,
                '投影视图与规划的正交方向不一致。')
        return view

    if plate_top:
        return front, projected(.092, .105, 1)
    top = () if slim else (projected(.092, .105, 1),)
    return (front, *top, projected(.177, .205, 0))


def center_in(record, axis, low, high):
    a, b = record['bounds_m'][axis::2]
    if b-a > high-low:
        return None
    return (low+high-a-b)/2 + record['position_m'][axis]


def plate_positions(records, paper, area, *, hole_count=0, plate_top=False):
    l, b, r, t = area
    if len(records) == 2:
        floor = b + (.017 + .006 * (hole_count + 1) if hole_count else .008)
        if plate_top:
            left = max(l+.005 - row['bounds_m'][0] + row['position_m'][0] for row in records)
            right = min(r-.003 - row['bounds_m'][2] + row['position_m'][0] for row in records)
            vertical = align_axis(records, ((1,), (0,)), 1, floor, t-.006, .019, .029)
            if left > right or vertical is None:
                return None
            lower, upper = vertical
            x = (left+right)/2
            return ((x, upper), (x, lower))
        horizontal = align_axis(records, ((0,), (1,)), 0, l+.015, r-.012, .023, .036)
        lows = [floor - row['bounds_m'][1] + row['position_m'][1] for row in records]
        highs = [t-.019 - row['bounds_m'][3] + row['position_m'][1] for row in records]
        if horizontal is None or min(highs) < max(lows):
            return None
        y = (max(lows)+min(highs))/2
        return tuple((x, y) for x in horizontal)
    horizontal = align_axis(records, ((0,), (1,)), 0, l+.009, r-.007, .024, .047)
    main_floor = max(b+.079, .164)
    lows = [main_floor - row['bounds_m'][1] + row['position_m'][1] for row in records[:2]]
    highs = [t-.010 - row['bounds_m'][3] + row['position_m'][1] for row in records[:2]]
    iso_left = max(l+.022, .107 if paper == A4 else (l+r)/2)
    iso_x = center_in(records[-1], 0, iso_left, r-.004)
    iso_y = center_in(records[-1], 1, b+.007, main_floor-.019)
    if horizontal is None or min(highs) < max(lows) or iso_x is None or iso_y is None:
        return None
    x0, x1 = horizontal
    y = (max(lows)+min(highs))/2
    return ((x0, y), (x1, y), (iso_x, iso_y))


def arrange(drawing, sheet, source, config, paper, projection, bom_rows=0, area=None, start_scale=0, section=False,
            *, frame=None, housing_section=False):
    slim = projection['omit_top']
    flange = projection.get('stepped_flange', False)
    plate = projection.get('rectangular_through_plate')
    plate_top = bool(((plate or projection.get('polygon_head') or projection.get('base_lug')) and paper == A4)
                     or projection.get('thin_emblem'))
    area = area or work_area(paper)
    lo_x, lo_y, hi_x, hi_y = area
    rod = projection.get('plain_rod')
    bar = projection.get('round_end_bar')
    single_view = bool(projection.get('plain_ring') or rod or bar or (plate and plate.get('single_view')))
    end_section_normal = projection.get('end_section_normal')
    section_pair = flange or end_section_normal is not None
    if section_pair or single_view:
        orientations = (('*Right', '*右视'), ('*Top', '*上视'), ('*Front', '*前视'))[projection['front_axis']]
        main = add_named_view(drawing, source, orientations, .092, .205)
        if rod:
            tf = main.invoke('ModelToViewTransform').invoke('ArrayData')
            if abs(tf[rod['axis']*3+1]) > .999999:
                main.put('Angle', pi/2)
            tf = main.invoke('ModelToViewTransform').invoke('ArrayData')
            require(abs(tf[rod['axis']*3]) > .999999, '圆杆轴线未在主视图水平显示。')
        orth = (main,)
    else:
        orth = orthographic_views(drawing, source, projection['front_axis'], slim,
                                  plate_top=plate_top or bool(projection.get('cross_bore_pedestal')),
                                  independent=housing_section,
                                  reverse=bool(projection.get('polygon_head') and not projection['polygon_head']['front_positive']))
    # GB/T single-part working drawings omit redundant isometric views (only assemblies or section-placeholder flows need slot 4).
    need_iso = bool(bom_rows or flange or section)
    iso = add_named_view(drawing, source, ('*Isometric', '*等轴测'), .160, .115) if (need_iso and not plate) else None
    roles = ((ROLES[0],) if section_pair or single_view else ROLES[:2] if plate_top or projection.get('cross_bore_pedestal')
             else (ROLES[0], ROLES[2]) if slim else ROLES[:3])
    if iso is not None:
        roles += (ROLES[3],)
    objects = (*orth, iso) if iso is not None else orth
    for role, view in zip(roles, objects):
        if view.invoke('ReferencedConfiguration') != config:
            view.put('ReferencedConfiguration', config)
        require(view.invoke('SetName2', role), f'无法设置视图名：{role}')
        view.invoke('SetDisplayTangentEdges2', 0, returns=False)
    if iso is not None:
        iso.put('UseSheetScale', 0)
    settings = drawing.invoke('Extension')
    # swDetailingCenterMarkShowLines and swDetailingCenterMarkScaleByViewScale.
    mark_defaults = [(item, settings.invoke('GetUserPreferenceToggle', item, 0)) for item in (46, 613)]
    for i in range(start_scale, len(SCALES)):
        ratio = SCALES[i]
        require(sheet.invoke('SetScale', *map(float,ratio), False, False), '工程图比例设置失败。')
        for item, default in mark_defaults:
            value = bool(default) and ratio not in ((20, 1), (10, 1))
            if bool(settings.invoke('GetUserPreferenceToggle', item, 0)) != value:
                require(settings.invoke('SetUserPreferenceToggle', item, 0, value)
                        and bool(settings.invoke('GetUserPreferenceToggle', item, 0)) == value,
                        '中心标记纸面显示设置回读失败。')
        if iso is None:
            iso_choices = (None,)
        elif section_pair:
            iso_choices = (ratio,)
        elif slim:
            start = max(i, SCALES.index((1,1)))
            iso_choices = SCALES[start:start+3]
        elif bom_rows:
            iso_choices = SCALES[max(0, i-1):i+2]
        else:
            iso_choices = SCALES[i:i+2]
        for iso_ratio in iso_choices:
            if iso is not None:
                iso.put('ScaleDecimal', iso_ratio[0] / iso_ratio[1])
            require(drawing.invoke('ForceRebuild3', False), '工程图重建失败。')
            records = [view_record(v, source, config) for v in objects]
            if single_view:
                # A drilled plate needs separate lanes for overall sizes, pitch and diameters.
                drilled = bool(plate and plate['hole_count'])
                if plate and not drilled:
                    x = center_in(records[0], 0, lo_x+.016, hi_x-.003)
                    y = center_in(records[0], 1, lo_y+.017, hi_y-.014)
                else:
                    x = center_in(records[0], 0, lo_x+(.029 if drilled else .019), hi_x-(.028 if drilled else .024))
                    y = center_in(records[0], 1, lo_y+.030, hi_y-.021)
                if x is None or y is None:
                    continue
                positions = ((x, y),)
            elif end_section_normal is not None:
                tf = orth[0].invoke('ModelToViewTransform').invoke('ArrayData')
                vertical_cut = abs(tf[end_section_normal*3]) > .999999
                length = projection['envelope_mm'][projection['front_axis']] * records[0]['scale'] / 1000
                a, b, c, d = records[0]['bounds_m']
                width, height = (length+.012, d-b) if vertical_cut else (c-a, length+.012)
                sx, sy = records[1]['position_m']
                records[1]['bounds_m'] = (sx-width/2, sy-height/2, sx+width/2, sy+height/2)
                if projection.get('hollow_revolution') and not vertical_cut and paper == A3:
                    pair = align_axis(records, ((0,), (1,)), 0, lo_x+.020, hi_x-.042, .047, .070)
                    main_y = center_in(records[0], 1, lo_y+.015, hi_y-.010)
                    section_y = center_in(records[1],1,lo_y,hi_y)
                    if pair is None or main_y is None or section_y is None:
                        continue
                    positions = ((pair[0],main_y),(pair[1],section_y))
                elif vertical_cut or (projection.get('wheel_section') and paper == A3):
                    pair = align_axis(records, ((0,), (1,)), 0, lo_x+.006, hi_x-.022, .038, .052)
                    y = center_in(records[0], 1, lo_y, hi_y-.004)
                    if pair is None or y is None:
                        continue
                    positions = ((pair[0], y), (pair[1], y))
                else:
                    if projection.get('angled_boss'):
                        pair = align_axis(records, ((1,), (0,)), 1, lo_y+.010, hi_y-.009, .024, .039)
                    elif projection.get('hollow_revolution'):
                        pair = align_axis(records, ((1,), (0,)), 1, lo_y+.008, hi_y-.006, .029, .045)
                    else:
                        pair = align_axis(records, ((1,), (0,)), 1, lo_y+.018, hi_y-.018, .036, .051)
                    x = center_in(records[0], 0, lo_x+.006, hi_x-.020)
                    if pair is None or x is None:
                        continue
                    positions = ((x, pair[1]), (x, pair[0]))
            elif flange:
                outer = projection['flange_diameter_m']*ratio[0]/ratio[1]
                if paper == A4:
                    # The native section is shorter than its isometric placeholder.
                    # Validate its real bounds and dimensions immediately after replacement.
                    side = max(outer/2+.019, .039)
                    if (side + outer/2+.028 > hi_x-lo_x
                            or outer+.055+projection['flange_height_m']*ratio[0]/ratio[1] > hi_y-lo_y):
                        continue
                    x = lo_x+side
                    positions = ((x, hi_y-outer/2-.020), (x, lo_y+.033))
                else:
                    horiz = align_axis(records, ((0,), (1,)), 0, lo_x+.011, hi_x-.028, .032, .050)
                    if horiz is None:
                        continue
                    x0, x1 = horiz
                    y0 = center_in(records[0], 1, lo_y+.016, hi_y-.016)
                    y1 = center_in(records[1], 1, lo_y+.016, hi_y-.016)
                    if y0 is None or y1 is None:
                        continue
                    positions = ((x0, y0), (x1, y1))
            elif projection.get('cross_bore_pedestal'):
                sx,sy = records[2]['position_m']
                scale = records[0]['scale']
                _, model_y, model_z = projection['envelope_mm']
                w,h = (model_z*scale+12)/2000,(model_y*scale+12)/2000
                records[2]['bounds_m'] = (sx-w,sy-h,sx+w,sy+h)
                horiz = align_axis(records, ((0,1),(2,)), 0, lo_x+.019,hi_x-.021, .058,.075)
                lower = (max((frame.inner[1]/1000+.031) if frame else paper.border[1]+.031,.041)
                         if paper == A3 else lo_y+.005)
                vert = align_axis(records, ((1,),(0,2)), 1, lower,hi_y-.014, .023,.030)
                if horiz is None or vert is None:
                    continue
                upper = vert[1]+(.006 if paper == A3 else 0.)
                positions = ((horiz[0],upper),(horiz[0],vert[0]),(horiz[1],upper))
            elif slim and section:
                horiz = align_axis(records, ((0,), (1, 2)), 0, lo_x+.007, hi_x-.044, .035, .052)
                vert = align_axis(records, ((2,), (0, 1)), 1, lo_y+.016, hi_y-.009, .030, .048)
                if horiz is None or vert is None:
                    continue
                x0, x1 = horiz
                y0, y1 = vert
                positions = ((x0, y1), (x1, y1), (x1, y0))
            elif slim:
                if projection.get('polygon_head') and plate_top:
                    vertical = align_axis(records, ((1,), (0,)), 1, lo_y, hi_y, .026, .043)
                    x = center_in(records[0], 0, lo_x+.016, hi_x-.016)
                    positions = ((x,vertical[1]), (x,vertical[0])) if vertical is not None and x is not None else None
                elif projection.get('thin_emblem'):
                    vertical = align_axis(records, ((1,), (0,)), 1, lo_y+.011, hi_y-.015, .035, .050)
                    x = center_in(records[0], 0, lo_x+.017, hi_x-.017)
                    positions = ((x,vertical[1]), (x,vertical[0])) if vertical is not None and x is not None else None
                else:
                    positions = plate_positions(records, paper, area, hole_count=plate['hole_count'] if plate else 0,
                                                plate_top=plate_top)
                if positions is None:
                    continue
            elif bom_rows:
                horiz = align_axis(records, ((0,1),(2,)), 0, max(.044,lo_x+.008), min(.231,hi_x-.155), .022,.043)
                vert = align_axis(records, ((1,),(0,2)), 1, max(.073,lo_y), min(.272,hi_y), .021,.039)
                table_clearance = max(lo_y+.011, table_top(bom_rows) + .013)
                ix = center_in(records[-1], 0, max(.265,lo_x), min(.395,hi_x)-.003)
                iy = center_in(records[-1], 1, table_clearance, min(.272,hi_y))
                if horiz is None or vert is None or ix is None or iy is None:
                    continue
                x0,x1 = horiz
                y0,y1 = vert
                positions = ((x0,y1),(x0,y0),(x1,y1),(ix,iy))
            elif iso is None:
                compact = paper == A4
                col_groups = ((0, 1), (2,))
                row_groups = ((1,), (0, 2))
                x_left = max(lo_x + .018, .046 if compact else .056)
                x_right = hi_x - (.018 if compact else .028)
                horiz = align_axis(records, col_groups, 0, x_left, x_right,
                                   .022 if compact else .036, .034 if compact else .058)
                if horiz is None:
                    continue
                x0, x1 = horiz
                # On landscape A3, use the full L-shaped left-column height whenever Top view clears the title block!
                title_x0 = (frame.reserved[0] / 1000.0 - .016) if (frame and frame.reserved) else (paper.width - .195)
                top_right_m = x0 + (records[1]['bounds_m'][2] - records[1]['position_m'][0])
                if not compact and top_right_m > title_x0:
                    shift = top_right_m - title_x0
                    min_left = min(records[idx]['bounds_m'][0] - records[idx]['position_m'][0] + x0 for idx in (0, 1))
                    if min_left - shift >= x_left - .008:
                        x0 -= shift
                        x1 -= shift
                        top_right_m -= shift
                use_l_bottom = (not compact) and (top_right_m <= title_x0)
                y_bottom = (max((frame.inner[1] / 1000.0 + .022) if frame else (paper.border[1] + .022), .030)
                            if use_l_bottom else (lo_y + .010))
                vert = align_axis(records, row_groups, 1, y_bottom, hi_y - .018,
                                  .022 if compact else .026, .042 if compact else .046)
                if vert is None:
                    continue
                y0, y1 = vert
                # Keep Left view (right column, top row) cleanly above the title block.
                left_bottom_m = y1 + (records[2]['bounds_m'][1] - records[2]['position_m'][1])
                if use_l_bottom and left_bottom_m < lo_y:
                    continue
                positions = ((x0, y1), (x0, y0), (x1, y1))
            else:
                compact = paper == A4
                # The auxiliary isometric has no projection alignment requirement.
                free_iso = compact and not section
                col_groups = ((0,1),(2,)) if free_iso else ((0,1),(2,3))
                row_groups = ((1,),(0,2)) if free_iso else ((1,3),(0,2))
                horiz = align_axis(records, col_groups, 0, max(lo_x+.006,.041 if compact else .047),
                                   hi_x-.008, .020 if compact else .031, .031 if compact else .046)
                vert = align_axis(records, row_groups, 1, lo_y+.005,hi_y-.009,
                                  .018 if section else .025,.039)
                if horiz is None or vert is None:
                    continue
                x0,x1 = horiz
                y0,y1 = vert
                if not free_iso:
                    iso_position = x1, y0
                else:
                    top = min(row['bounds_m'][1] - row['position_m'][1] + y1 for row in (records[0], records[2]))
                    right = records[1]['bounds_m'][2] - records[1]['position_m'][0] + x0
                    left = min(row['bounds_m'][0] - row['position_m'][0] + x0 for row in records[:2])
                    iso_width = records[-1]['bounds_m'][2] - records[-1]['bounds_m'][0]
                    shift = max(0., right+.018+iso_width-hi_x)
                    if shift > left-lo_x-.002:
                        continue
                    x0 -= shift
                    right -= shift
                    ix = center_in(records[-1], 0, right+.0175, hi_x)
                    iy = center_in(records[-1], 1, lo_y+.008, top-.018)
                    if ix is None or iy is None:
                        continue
                    iso_position = ix, iy
                positions = ((x0,y1),(x0,y0),(x1,y1),iso_position)
            for view, xy in zip(objects, positions):
                view.put('Position', VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, xy))
            require(drawing.invoke('ForceRebuild3', False), '更新视图布局后重建失败。')
            records = [view_record(v, source, config) for v in objects]
            if (end_section_normal is not None or projection.get('cross_bore_pedestal') or (flange and paper == A4)
                    or verify_layout(records, paper, ratio, iso_ratio, slim, area,
                                                        flange=flange, plate_top=plate_top, frame=frame,
                                                        housing_section=housing_section, single_view=single_view)):
                return objects, records, ratio, iso_ratio
    raise SheetDoesNotFit(f'无法在 {paper.label} 内按允许的比例排布视图与标注。')


def extremes(body):
    ends = []
    for axis in range(3):
        row = []
        for sign in (-1.,1.):
            direction = [0.] * 3
            direction[axis] = sign
            xyz = [VARIANT(pythoncom.VT_BYREF | pythoncom.VT_R8, 0.) for _ in range(3)]
            require(body.invoke('GetExtremePoint', *direction, *xyz), '不能从实体获取投影极值。')
            row.append(xyz[axis].value)
        ends.append(tuple(row))
    return ends


def plain_round_rod(faces, limits, volume_mm3):
    if len(faces) != 3:
        return None
    surfaces = [(face, face.invoke('GetSurface')) for face in faces]
    skins = [(face,surf) for face,surf in surfaces if surf.invoke('IsCylinder') and not face.invoke('FaceInSurfaceSense')]
    caps = [face for face,surf in surfaces if surf.invoke('IsPlane')]
    if len(skins) != 1 or len(caps) != 2:
        return None
    _, surf = skins[0]
    *center, dx, dy, dz, radius = surf.invoke('CylinderParams')
    direction = dx,dy,dz
    axis = max(range(3), key=lambda i: abs(direction[i]))
    lo, hi = limits[axis]
    length = hi-lo
    if (abs(direction[axis]) < .999999 or length < 3*radius or not isclose(
            volume_mm3, pi*radius**2*length*1e9, rel_tol=1e-5, abs_tol=.01)):
        return None
    if not all(abs(face.invoke('Normal')[axis]) > .999999 and
               isclose(face.invoke('GetArea'), pi*radius**2, rel_tol=1e-5) for face in caps):
        return None
    return {'axis':axis, 'center_m':center, 'radius_m':radius, 'limits_m':(lo,hi)}


def round_end_bar(faces, limits, volume_mm3):
    surface_list = [(face,face.invoke('GetSurface')) for face in faces]
    if any(not (surf.invoke('IsPlane') or surf.invoke('IsCylinder')) for _,surf in surface_list):
        return None
    circles = []
    for face,surf in surface_list:
        if surf.invoke('IsCylinder'):
            *center,dx,dy,dz,radius = surf.invoke('CylinderParams')
            d = dx,dy,dz
            axis = max(range(3), key=lambda i:abs(d[i]))
            if abs(d[axis]) < .999999:
                return None
            circles.append((axis,center,radius,bool(face.invoke('FaceInSurfaceSense')),face.invoke('GetBox')))
    if len(circles) < 3 or len({c[0] for c in circles}) != 1:
        return None
    axis = circles[0][0]
    lo,hi = limits[axis]
    if any(not isclose(b[axis],lo,abs_tol=HOLE_EPS) or not isclose(b[axis+3],hi,abs_tol=HOLE_EPS)
           for _,_,_,_,b in circles):
        return None
    a,b = [i for i in range(3) if i != axis]
    length_axis = max((a,b),key=lambda i:limits[i][1]-limits[i][0])
    cross = b if length_axis == a else a
    if length_axis != (2 if axis == 0 else 0):
        return None  # Use this layout when the standard face view has a horizontal centerline.
    ends = sorted((c for c in circles if not c[3]),key=lambda c:c[1][length_axis])
    holes = sorted((c for c in circles if c[3]),key=lambda c:c[1][length_axis])
    if len(ends) != 2 or not holes or len(holes) > 8:
        return None
    _, first, radius, _, _ = ends[0]
    _, last, r2, _, _ = ends[-1]
    span = last[length_axis]-first[length_axis]
    if (span < 4*radius or not isclose(radius,r2,abs_tol=HOLE_EPS) or not isclose(first[cross],last[cross],abs_tol=HOLE_EPS)
            or not all(isclose(c[cross],first[cross],abs_tol=HOLE_EPS) and
                       first[length_axis]-HOLE_EPS <= c[length_axis] <= last[length_axis]+HOLE_EPS
                       for _,c,_,_,_ in holes)):
        return None
    nominal = ((2*radius*span+pi*radius**2)-sum(pi*r**2 for _,_,r,_,_ in holes))*(hi-lo)
    if not isclose(nominal*1e9, volume_mm3, abs_tol=.05, rel_tol=1e-5):
        return None
    return {'axis':axis,'length_axis':length_axis,'cross_axis':cross,'radius_m':radius,'thickness_mm':round((hi-lo)*1000,6),
            'end_centers_m':(first,last),
            'holes':[(center, r) for _,center,r,_,_ in holes]}


def plan_projection(model, info):
    # Single-part drawings do not display redundant isometric views in GB/T working drawings.
    reasons = {'主视图': '采用模型正面作为投影起点。',
               '俯视图': '补足主视图未表达的深度及顶面关系。',
               '左视图': '用第三个正投影复核侧面、厚度或安装关系。'}
    result = {'front_axis': 2, 'omit_top': False, 'view_reasons': reasons, 'review': []}
    model_type = model.invoke('GetType')
    if model_type == 2:
        box = model.invoke('GetBox', 0)
        result['envelope_mm'] = [(box[i+3]-box[i])*1000 for i in range(3)] if box else None
        reasons['主视图'] = '沿装配已保存的正面出图，保留组件相对方向。'
        reasons['等轴测图'] = '辅助识别装配体空间关系并布置零件序号。'
        result['review'].append('装配内部配合、剖切位置及标准件简化画法需按设计要求复核。')
        return result, None, None
    result['envelope_mm'] = info.get('envelope_mm')
    if info.get('body_count') != 1:
        from thin_emblem_drafting import thin_emblem

        if info.get('body_count') == 2 and (emblem := thin_emblem(model.invoke('GetBodies2',0,False))):
            result.update(front_axis=emblem['axis'], omit_top=True, thin_emblem=emblem,
                          view_reasons={'主视图':'表达环圈和三片面轮廓。','俯视图':'表达薄件厚度及环圈斜面。'})
            return result, emblem['limits_m'], None
        result['review'].append('多实体零件保留三面投影；内部结构所需剖视或局部视图待确认。')
        return result, None, None
    body, = model.invoke('GetBodies2', 0, False)
    limits = extremes(body)
    spans = [(b-a)*1000 for a,b in limits]
    result['envelope_mm'] = spans
    faces = list(body.invoke('GetFaces') or ())
    if rod := plain_round_rod(faces, limits, info['volume_mm3']):
        result.update(front_axis=next(i for i in (2,1,0) if i != rod['axis']), omit_top=True, plain_rod=rod,
                      view_reasons={'主视图': '单一纵向视图表达实心等径圆杆，标总长和直径。'})
        return result, limits, None
    if bar := round_end_bar(faces, limits, info['volume_mm3']):
        result.update(front_axis=bar['axis'], omit_top=True, round_end_bar=bar,
                      view_reasons={'主视图': '宽面表达圆头轮廓、孔距及孔径，厚度以 t 标示。'})
        return result, limits, None
    from polygon_head_drafting import polygon_head

    if head := polygon_head(faces, limits):
        result.update(front_axis=head['axis'], omit_top=True, polygon_head=head,
                      view_reasons={'主视图': '端面表达多边形对边与圆柱台阶。',
                                    '左视图': '纵向投影表达各段长度及倒角。'})
        return result, limits, None
    from lug_drafting import base_lug

    if lug := base_lug(faces, limits):
        result.update(front_axis=lug['axis'], omit_top=True, base_lug=lug,
                      view_reasons={'主视图':'显示支耳轮廓、圆孔及底座厚度。',
                                    '厚度投影':'显示支耳与底座的宽度和相对位置。'})
        return result, limits, None
    axis = min(range(3), key=spans.__getitem__)
    w, h = [span for i, span in enumerate(spans) if i != axis]
    broad_area = [0., 0.]
    axial_bores = 0
    transverse_bore = False
    non_prismatic = False
    rectangular = True
    cylinders = 0
    if len(faces) > 300:
        result['review'].append('曲面数量较多，保留三面投影；剖视和局部放大待复核。')
        return result, limits, None
    for face in faces:
        surface = face.invoke('GetSurface')
        box = face.invoke('GetBox')
        through = all(abs(val-limit) <= HOLE_EPS for val, limit in zip((box[axis],box[axis+3]), limits[axis]))
        if surface.invoke('IsPlane'):
            normal = face.invoke('Normal')
            normal_axis = max(range(3), key=lambda i: abs(normal[i])) if normal else axis
            rectangular &= bool(normal and abs(normal[normal_axis]) > .999999 and
                                any(max(abs(box[normal_axis]-end), abs(box[normal_axis+3]-end)) <= HOLE_EPS
                                    for end in limits[normal_axis]))
            if normal and abs(normal[axis]) > .999999:
                for i, endpoint in enumerate(limits[axis]):
                    if max(abs(box[axis]-endpoint), abs(box[axis+3]-endpoint)) <= HOLE_EPS:
                        broad_area[i] += face.invoke('GetArea')*1e6
                non_prismatic |= not any(abs(box[axis] - endpoint) <= HOLE_EPS for endpoint in limits[axis])
            else:
                non_prismatic |= not (normal and abs(normal[axis]) < 1e-6 and through)
        elif surface.invoke('IsCylinder'):
            cylinders += 1
            parallel = abs(surface.invoke('CylinderParams')[axis+3]) > .999999
            interior = bool(face.invoke('FaceInSurfaceSense'))
            rectangular &= interior and parallel and through
            axial_bores += int(interior and parallel and not through)
            transverse_bore |= interior and not parallel
            non_prismatic |= not (parallel and through)
        else:
            rectangular = False
            non_prismatic = True
    broad = min(broad_area) >= w*h*.25
    if broad and spans[axis] <= min(w,h)*.28:
        result['front_axis'] = axis
        reasons['主视图'] = '对准有实体宽面佐证的厚度轴，优先显示板外形和孔槽位置。'
        if not non_prismatic:
            result['omit_top'] = True
            reasons.pop('俯视图')
            reasons['省略俯视图'] = '宽面和侧面已表达等厚、沿厚度一致的结构。'
            if rectangular and cylinders <= 8:
                holes = through_holes(model, limits, axis)
                area = w*h - sum(pi*(r*1000)**2 for _,_,_,r in holes)
                if (len(holes) == cylinders and len({round(r, 9) for _,_,_,r in holes}) <= 3
                        and isclose(info['volume_mm3'], area*spans[axis], abs_tol=.01)):
                    direct = not holes or centered_plate_pattern(holes, limits, axis)
                    result['rectangular_through_plate'] = {
                        'hole_count': cylinders, 'single_view': direct,
                        'thickness_mm': round(spans[axis], 6),
                    }
                    if direct:
                        result['view_reasons'] = {'主视图': ('板面直接标注孔径和孔距，厚度以 t 标示。'
                                                          if holes else '板面标长、宽，厚度以 t 标示。')}
                        return result, limits, axis
                    reasons['主视图'] = ('宽面表达矩形外廓、孔径和以左下角为原点的孔位。'
                                       if holes else '宽面表达矩形外廓和两边尺寸。')
                    reasons['左视图'] = '只补主视图无法表达的厚度。'
                    reasons['省略等轴测图'] = ('两幅正投影和孔位表已表达板形与全部通孔。'
                                             if holes else '两幅正投影已表达无孔等厚板的形状。')
    if axial_bores or transverse_bore:
        result['review'].append('发现非全厚或横向内圆柱，建议经过孔轴的剖视，孔深和端部不能仅据轮廓放行。')
        result['section_candidates'] = {'reason': '非全厚或横向内孔', 'non_through_axial_bores': axial_bores,
                                        'has_transverse_bore': transverse_bore, 'status': 'needs_review'}
    elif non_prismatic:
        result['review'].append('识别到台阶或非棱柱面，保留三面投影；有遮挡处需复核剖视或局部放大。')
    return result, limits, axis if result['omit_top'] else None


def selected_view(drawing, view):
    drawing.invoke('ClearSelection2', True, returns=False)
    require(drawing.invoke('ActivateView', view.invoke('GetName2')), '不能激活所需标注视图。')
    sel = drawing.invoke('SelectionManager').invoke('CreateSelectData')
    sel.put('View', view.dispatch)
    return sel


def finish_dimension(dim, value_mm, attached, quantity=1, *, nominal=True, suffix=''):
    require(dim is not None, 'SolidWorks 未创建关联尺寸。')
    ann = dim.invoke('GetAnnotation')
    actual = dim.invoke('GetDimension2', 0).invoke('SystemValue') * 1000
    actual_attached = len(ann.invoke('GetAttachedEntities3') or ())
    require(isclose(actual, value_mm, abs_tol=.001) and actual_attached == attached,
            f'原生尺寸回读为 {actual:g} mm、{actual_attached} 个关联，预期 {value_mm:g} mm、{attached} 个关联。')
    dim.put('ShowParenthesis', not nominal)
    if quantity > 1:
        dim.invoke('SetText', 1, f'{quantity}×' + dim.invoke('GetText',1), returns=False)
    if suffix:
        dim.invoke('SetText', 2, suffix, returns=False)
        require(dim.invoke('GetText', 2) == suffix, '原生尺寸后缀回读不符。')
    if attached == 1:
        dim.invoke('SetBrokenLeader2', False, True, returns=False)
    ann.put('Layer', DIM_LAYER)
    text_format(ann, .0035)


def dimension_records(objects, *, nominal=True):
    records = []
    for view in objects:
        dim = view.invoke('GetFirstDisplayDimension5')
        while dim is not None:
            dia = dim.invoke('Type2') == 6
            dimension = dim.invoke('GetDimension2', 0)
            ann = dim.invoke('GetAnnotation')
            require(dimension is not None and bool(dim.invoke('ShowParenthesis')) == (not nominal)
                    and ann.invoke('Layer') == DIM_LAYER
                    and len(ann.invoke('GetAttachedEntities3') or ()) == (1 if dia else 2),
                    '尺寸的括号状态、图层或模型关联不符。')
            prefix = dim.invoke('GetText',1)
            quantity = int(prefix.split('×',1)[0]) if '×' in prefix else 1
            records.append((view.invoke('GetName2'), 'diameter' if dia else 'linear',
                            round(dimension.invoke('SystemValue') * 1000, 6), quantity))
            dim = dim.invoke('GetNext5')
    return sorted(records)


def reference_dimensions(drawing, objects, views, limits, *, rectangular_plate=None, housing=False):
    """Associate dimensions to visible model geometry at exact body extrema."""
    used = set()
    axial_dimension = None
    if limits is None:
        return used
    planar = rectangular_plate and rectangular_plate['single_view']
    directions = ((ROLES[0],0), (ROLES[0],1))
    if not planar:
        complement = (ROLES[1], 1) if rectangular_plate and views[1]['name'] == ROLES[1] else (ROLES[2], 0)
        directions += (complement,)
    for role, axis in directions:
        i = next((i for i, v in enumerate(views) if v['name'] == role), 0 if role == ROLES[0] else None)
        if i is None:
            continue
        v, record = objects[i], views[i]
        transform = v.invoke('ModelToViewTransform').invoke('ArrayData')
        direction = [transform[k*3+axis] for k in range(3)]
        source_axis = max(range(3), key=lambda k: abs(direction[k]))
        if abs(direction[source_axis]) < .999999 or source_axis in used:
            continue
        components = v.invoke('GetVisibleComponents') or ()
        if len(components) != 1:
            continue
        vertices = v.invoke('GetVisibleEntities2', components[0].dispatch, 2) or ()
        if len(vertices) > 1000:
            continue
        pts = [(vt.invoke('GetPoint'), vt) for vt in vertices]
        sign = 1 if direction[source_axis] > 0 else -1
        if (rectangular_plate or housing and role == ROLES[2]) and pts:
            # Visible drawing vertices may carry a view-dependent offset. Compare span,
            # then let SolidWorks verify the selected endpoints and dimension value.
            other = 1-axis
            secondary = [transform[k*3+other] for k in range(3)]
            positions = [(sum(a*b for a,b in zip(p, secondary)), p, vertex) for p,vertex in pts]
            side = (max if axis == 0 and not housing else min)(position for position,_,_ in positions)
            corners = [(p,vertex) for position,p,vertex in positions if isclose(position, side, abs_tol=HOLE_EPS)]
            pair = span_entities(corners, source_axis, sign, (
                min(p[source_axis] for p,_ in pts), max(p[source_axis] for p,_ in pts)))
        else:
            pair = span_entities(pts, source_axis, sign, limits[source_axis])
        if not rectangular_plate and pair is None and role == ROLES[0] and axis == 0:
            # Turned parts can have circular end edges and no visible end vertices.
            circles = full_view_circles(v, components[0], source_axis)
            pair = span_entities([(params[:3], edge) for params, edge in circles],
                                 source_axis, sign, limits[source_axis])
            if pair and all(abs(pair[0][0][i] - pair[1][0][i]) < HOLE_EPS
                            for i in range(3) if i != source_axis):
                axial_dimension = source_axis
            else:
                pair = None
        if pair is None:
            continue
        (p0, a), (p1, b) = pair
        mm = abs(p1[source_axis] - p0[source_axis]) * 1000
        if mm < .05 or not isclose(mm, (limits[source_axis][1]-limits[source_axis][0])*1000, abs_tol=.001):
            continue
        x0,y0,x1,y1 = record['bounds_m']
        margin = .023 if planar and rectangular_plate['hole_count'] and axis == 1 else .008
        y_lane = y0-.026 if housing and role == ROLES[2] else y1+.009
        method, x, y = ('AddHorizontalDimension2', (x0+x1)/2, y_lane) if axis == 0 else (
            'AddVerticalDimension2', x0-margin, (y0+y1)/2)
        sel = selected_view(drawing, v)
        require(a.invoke('Select4', False, sel.dispatch) and b.invoke('Select4', True, sel.dispatch), '参考尺寸顶点选择失败。')
        finish_dimension(drawing.invoke(method, x,y,0.), mm, 2, nominal=True)
        used.add(source_axis)
    if rectangular_plate:
        require(len(used) == (2 if planar else 3), '原生投影视图缺少矩形板的关联尺寸。')
    elif axial_dimension is not None:
        view, = (view for view, record in zip(objects, views) if record['name'] == ROLES[2])
        add_outer_diameter(drawing, view, limits, axial_dimension)
    return used


def span_entities(points, axis, sign, limits):
    if len(points) < 2:
        return None
    a = min(points, key=lambda item: sign * item[0][axis])
    b = max(points, key=lambda item: sign * item[0][axis])
    if all(isclose(value, expected, abs_tol=1e-6)
           for value, expected in zip(sorted((a[0][axis], b[0][axis])), limits)):
        return a, b
    return None


def full_view_circles(view, component, axis):
    for edge in view.invoke('GetVisibleEntities2', component.dispatch, 1) or ():
        curve = edge.invoke('GetCurve')
        if curve is not None and curve.invoke('IsCircle') and edge.invoke('GetStartVertex') is None:
            params = curve.invoke('CircleParams')
            if abs(params[3+axis]) > .999999:
                yield params, edge


def ring_dimensions(drawing, view, ring):
    axis = ring['axis']
    components = view.invoke('GetVisibleComponents') or ()
    require(len(components) == 1, '圆环视图未能关联到源零件。')
    radii = (ring['outside'][0]['radius_m'], ring['segments'][0]['radius_m'])
    x0, y0, x1, y1 = view.invoke('GetOutline')
    circles = list(full_view_circles(view, components[0], axis))
    for radius, at in zip(radii, ((x1+.011, y1+.004), (x0-.010, y1+.004))):
        edge = next((edge for params, edge in circles if isclose(params[-1], radius, abs_tol=HOLE_EPS)
                     and all(isclose(params[i], ring['center_m'][i], abs_tol=HOLE_EPS)
                             for i in range(3) if i != axis)), None)
        selection = selected_view(drawing, view)
        require(edge is not None and edge.invoke('Select4', False, selection.dispatch),
                '圆环直径未能关联到可见圆边。')
        finish_dimension(drawing.invoke('AddDiameterDimension2', *at, 0.), radius*2000, 1)
    drawing.invoke('ClearSelection2', True, returns=False)
    require(drawing.invoke('ActivateView', ''), '无法返回图纸空间。')
    sheet_note(drawing, f"t={ring['thickness_mm']:g}", (x0+x1)/2, y0-.017, center=True)


def add_outer_diameter(drawing, view, limits, axis):
    tf = view.invoke('ModelToViewTransform').invoke('ArrayData')
    components = view.invoke('GetVisibleComponents') or ()
    if abs(tf[axis*3+2]) < .999999 or len(components) != 1:
        return
    for params, edge in full_view_circles(view, components[0], axis):
        radius = params[-1]
        if any(not all(isclose(value, expected, abs_tol=1e-6)
                       for value, expected in zip((params[i]-radius, params[i]+radius), limits[i]))
               for i in range(3) if i != axis):
            continue
        x, y = paper_point(tf, params[:3])
        offset = radius * tf[12] + .010
        sel = selected_view(drawing, view)
        require(edge.invoke('Select4', False, sel.dispatch), '最大外径圆边选择失败。')
        finish_dimension(drawing.invoke('AddDiameterDimension2', x + offset, y + offset, 0.), radius*2000, 1)
        break


def through_holes(model, limits, axis):
    """Find internal straight cylinders with two full openings at both broad plate faces."""
    body, = model.invoke('GetBodies2', 0, False)
    holes = []
    in_plane = tuple(i for i in range(3) if i != axis)
    for face in body.invoke('GetFaces') or ():
        surface = face.invoke('GetSurface')
        if not surface.invoke('IsCylinder') or not face.invoke('FaceInSurfaceSense'):
            continue
        x,y,z,dx,dy,dz,r = surface.invoke('CylinderParams')
        center = (x,y,z)
        if abs((dx,dy,dz)[axis]) < .999999:
            continue
        edges = face.invoke('GetEdges') or ()
        if len(edges) != 2:
            continue
        openings = []
        for edge in edges:
            curve = edge.invoke('GetCurve')
            if not curve.invoke('IsCircle') or edge.invoke('GetStartVertex') is not None:
                break
            a,b,c,_,_,_,s = curve.invoke('CircleParams')
            cap = (a,b,c)
            if max(abs(s-r), *(abs(cap[i]-center[i]) for i in in_plane)) > HOLE_EPS:
                break
            openings.append(cap[axis])
        if len(openings) == 2 and all(abs(a-b) <= HOLE_EPS for a,b in zip(sorted(openings), limits[axis])):
            holes.append((x,y,z,r))
    return holes


def paper_point(transformation, xyz):
    a = transformation
    return tuple(sum(a[k*3+i]*xyz[k] for k in range(3))*a[12] + a[9+i] for i in range(2))


def centered_plate_pattern(holes, limits, axis):
    """Recognize four equal corners and, optionally, one distinct center hole."""
    if len(holes) not in (4, 5):
        return False
    u, v = (i for i in range(3) if i != axis)
    cu, cv = (sum(limits[i])/2 for i in (u, v))
    center = [h for h in holes if hypot(h[u]-cu, h[v]-cv) <= HOLE_EPS]
    corners = [h for h in holes if h not in center]
    if len(corners) != 4 or (center and isclose(center[0][3], corners[0][3], abs_tol=HOLE_EPS)):
        return False
    du, dv, radius = abs(corners[0][u]-cu), abs(corners[0][v]-cv), corners[0][3]
    return (min(du, dv) > HOLE_EPS and len({(h[u] > cu, h[v] > cv) for h in corners}) == 4 and
            all(max(abs(abs(h[u]-cu)-du), abs(abs(h[v]-cv)-dv), abs(h[3]-radius)) <= HOLE_EPS
                for h in corners))


def single_plate_annotations(drawing, front, holes, limits, axis, thickness):
    x0, y0, x1, y1 = front.invoke('GetOutline')
    diameters = []
    if holes:
        tf = front.invoke('ModelToViewTransform').invoke('ArrayData')
        found = visible_hole_edges(front, holes, axis)
        require(len(found) == len(holes), '矩形孔组的圆边关联不完整。')
        points = [(paper_point(tf, h[:3]), found[i]) for i, h in enumerate(holes)]
        def order(point, axis):
            return round(point[axis], 8), round(point[1-axis], 8)

        component, = front.invoke('GetVisibleComponents')
        vertices = [(paper_point(tf, v.invoke('GetPoint')), v)
                    for v in front.invoke('GetVisibleEntities2', component.dispatch, 2)]
        _, vertex = min(vertices, key=lambda row: order(row[0], 0))
        # Drawing vertices can carry a view offset. Use the body's corners for the nominal pitch.
        corners = (paper_point(tf, p) for p in zip(*limits))
        origin = tuple(map(min, zip(*corners)))
        for i, method in enumerate(('AddHorizontalDimension2', 'AddVerticalDimension2')):
            a, first = min(points, key=lambda row: order(row[0], i))
            b, last = min(points, key=lambda row: (-order(row[0], i)[0], order(row[0], i)[1]))
            for p, q, edge1, edge2 in ((origin, a, vertex, first), (a, b, first, last)):
                pos = [(u+v)/2 for u,v in zip(p,q)]
                pos[1-i] = (y0 if i == 0 else x0) - .008
                select = selected_view(drawing, front)
                require(edge1.invoke('Select4', False, select.dispatch) and edge2.invoke('Select4', True, select.dispatch),
                        '矩形孔组的尺寸基准选择失败。')
                finish_dimension(drawing.invoke(method, *pos, 0.), abs(p[i]-q[i])*1000/tf[12], 2)
        diameters = projected_hole_dimensions(drawing, front, holes, axis, found=found, exterior=True)
        # Extend the centered hole's marks across the board to show its two symmetry datums.
        if len(holes) == 5:
            cx, cy = points[next(i for i,h in enumerate(holes) if
                                 sum(isclose(h[3], other[3], abs_tol=HOLE_EPS) for other in holes) == 1)][0]
            require(drawing.invoke('ActivateView', ''), '无法返回图纸空间。')
            manager = drawing.invoke('SketchManager')
            manager.put('AddToDB', True)
            try:
                # Sheet sketch geometry is scaled again when SolidWorks exports it to DXF.
                lines = [(x0,cy,x1,cy), (cx,y0,cx,y1)]
                draw_lines(manager, drawing.invoke('GetLayerManager'), '中心线层',
                           [tuple(v/tf[12] for v in line) for line in lines])
            finally:
                manager.put('AddToDB', False)
    require(drawing.invoke('ActivateView', ''), '无法返回图纸空间。')
    sheet_note(drawing, f't={thickness:g}', (x0+x1)/2, y0-(.021 if holes else .013), center=True)
    return diameters


def hole_dimensions(drawing, model, front, limits, axis, *, tabulated=False):
    holes = through_holes(model, limits, axis)
    if tabulated:
        if len(visible_hole_edges(front, holes, axis)) != len(holes):
            return [], []
        groups = defaultdict(int)
        for *_, radius in holes:
            groups[round(2000 * radius, 6)] += 1
        return [{'diameter_mm': mm, 'quantity': count, 'basis': 'verified through hole in coordinate table'}
                for mm, count in sorted(groups.items())], holes
    evidence = projected_hole_dimensions(drawing, front, holes, axis)
    return evidence, holes if evidence else []


def visible_hole_edges(front, holes, axis):
    if not 1 <= len(holes) <= 16:
        return {}
    components = front.invoke('GetVisibleComponents') or ()
    if len(components) != 1:
        return {}
    tf = front.invoke('ModelToViewTransform').invoke('ArrayData')
    if abs(tf[axis*3+2]) < .999999:
        return {}
    in_plane = tuple(i for i in range(3) if i != axis)
    # Match a front-view circular edge to every proven hole; no guesses about partial patterns.
    found = {}
    for edge in front.invoke('GetVisibleEntities2', components[0].dispatch, 1) or ():
        curve = edge.invoke('GetCurve')
        if not curve.invoke('IsCircle') or edge.invoke('GetStartVertex') is not None:
            continue
        x,y,z,dx,dy,dz,r = curve.invoke('CircleParams')
        for i,(a,b,c,s) in enumerate(holes):
            if abs((dx,dy,dz)[axis]) > .999999 and max(abs(s-r), *(abs((a,b,c)[k]-(x,y,z)[k])
                    for k in in_plane)) <= HOLE_EPS:
                found[i] = edge
    return found


METRIC_TAP_DRILL_MM = (
    (2.50, 'M3'), (3.30, 'M4'), (4.20, 'M5'), (5.00, 'M6'),
    (6.647, 'M8'), (6.80, 'M8'), (8.376, 'M10'), (8.50, 'M10'),
    (10.20, 'M12'), (12.00, 'M14'), (14.00, 'M16'), (17.50, 'M20'),
)


def metric_thread_for_tap_drill(mm: float) -> str | None:
    for drill, callout in METRIC_TAP_DRILL_MM:
        if abs(mm - drill) <= 0.08:
            return callout
    return None


def projected_hole_dimensions(drawing, front, holes, axis, plate=True, *, found=None, pitch=None, depths=None,
                              exterior=False):
    if found is None:
        found = visible_hole_edges(front, holes, axis)
    if not found:
        return []
    tf = front.invoke('ModelToViewTransform').invoke('ArrayData')
    if plate and len(found) != len(holes):
        return []
    groups = defaultdict(list)
    for i, edge in sorted(found.items()):
        x, y, z, radius = holes[i]
        mm = round(2000 * radius, 6)
        # Do not clutter non-plate views with raw tap-drill decimals like Ø6.65 (handled as M8/M10).
        if not plate and metric_thread_for_tap_drill(mm) is not None:
            continue
        groups[mm].append((paper_point(tf, (x, y, z)), edge))
    if not groups or len(groups) > 3:
        return []
    vx0, vy0, vx1, vy1 = front.invoke('GetOutline')
    evidence = []
    # Spread exterior leader landing points outside the view outline to eliminate collisions with bores or top dims.
    ext_slots = [
        (vx1 + .013, vy1 - .004),
        (vx1 + .013, vy0 + .008),
        (vx0 - .015, vy0 + .008),
    ]
    for j,(mm, group) in enumerate(sorted(groups.items(), reverse=True)):
        pt, edge = max(group, key=lambda row: row[0][0]+(.45 if j == 0 else -.10)*row[0][1])
        sel = selected_view(drawing, front)
        require(edge.invoke('Select4',False,sel.dispatch), '通孔圆边选择失败。')
        if plate and not exterior:
            tx = min(.154, pt[0] + .022)
            ty = pt[1] + (.016 if j == 0 else -.013*(j % 2 or -1))
        else:
            tx, ty = ext_slots[j % len(ext_slots)]
        suffix = ' 通' if exterior else ''
        if pitch and len(group) == pitch['quantity'] and isclose(mm, pitch['holes'][0]['mm'], abs_tol=.001):
            suffix = ' 均布'
        if depths and len(group) == 1 and (depth := depths.get(mm)):
            suffix = f' 深 {depth:g}'
        finish_dimension(drawing.invoke('AddDiameterDimension2', tx,ty,0.), mm, 1, len(group), suffix=suffix)
        evidence.append({'diameter_mm': mm, 'quantity': len(group), 'basis': (
            'internal cylinder, two verified through openings' if plate else 'visible circle on measured internal cylinder')})
    return evidence


def hole_table(drawing, front, limits, holes):
    if not 3 <= len(holes) <= 8 or front.invoke('ScaleDecimal') < 1. or any(b-a < .036 for a,b in limits[:2]):
        return []
    transform = front.invoke('ModelToViewTransform').invoke('ArrayData')
    ordered = sorted(holes, key=lambda h: (-round((h[1]-limits[1][0])*1000), h[0]))
    labels = []
    for index, (x,y,z,r) in enumerate(ordered):
        tag = chr(ord('A') + index)
        px,py = paper_point(transform, (x,y,z))
        labels.append((tag,px-.005,py+r*transform[12]+.0055))
    # Avoid adding labels when the plate is too dense for a simple table.
    for i,(_,x,y) in enumerate(labels):
        if not all(hypot(x-a,y-.002-b) > s*transform[12]+.003
                   for j,(u,v,w,s) in enumerate(ordered) if j != i
                   for a,b in [paper_point(transform, (u,v,w))]):
            return []
        if any(hypot(x-a,y-b) < .007 for _,a,b in labels[:i]):
            return []
    rows = [('孔位','X','Y')]
    rows += [(tag, f'{(x-limits[0][0])*1000:.2f}', f'{(y-limits[1][0])*1000:.2f}')
             for (tag,_,_),(x,y,_,_) in zip(labels,ordered)]
    return insert_hole_table(drawing, rows, labels, .035, .145)


def plate_hole_table(drawing, front, limits, holes, area):
    if not holes:
        return [], []
    tf = front.invoke('ModelToViewTransform').invoke('ArrayData')
    axes = main_axes(front)
    require(axes, '孔位表缺少与板面一致的投影坐标轴。')
    origin = [0., 0., 0.]
    for i, axis in enumerate(axes[:2]):
        origin[axis] = limits[axis][int(tf[axis*3+i] < 0)]
    x0, y0 = paper_point(tf, origin)
    points = [(*paper_point(tf, hole[:3]), hole[3]*tf[12]) for hole in holes]
    rows, labels = [('孔位', 'X', 'Y', '孔径')], []
    mid_x = sum(p[0] for p in points)/len(points)
    for tag, (x,y,r) in zip('ABCDEFGH', sorted(points, key=lambda p: (-round(p[1], 8), p[0]))):
        values = ((x-x0)*1000/tf[12], (y-y0)*1000/tf[12], r*2000/tf[12])
        rows.append((tag, *(f'{value:.3f}'.rstrip('0').rstrip('.') for value in values)))
        labels.append((tag, x + (r+.004)*(1 if x < mid_x else -1), y+.006))
    if any(dist(a[1:], b[1:]) < .007 for i,a in enumerate(labels) for b in labels[i+1:]) or any(
            dist((x,y-.0015),(a,b)) < r+.002 for _,x,y in labels
            for a,b,r in points):
        raise SheetDoesNotFit('板面孔号缺少留白。')
    return insert_hole_table(drawing, rows, labels, area[0], area[1]+.008+len(rows)*.006, nominal=True), labels


def insert_hole_table(drawing, rows, labels, x, y, *, nominal=False):
    drawing.invoke('ClearSelection2', True, returns=False)
    require(drawing.invoke('ActivateView', ''), '无法创建图纸空间孔位表。')
    for tag,px,py in labels:
        sheet_note(drawing, tag, px, py, .0035, center=True)
    sheet_note(drawing, '孔位表' if nominal else '孔位表（参考）', x, y+.007, .0035)
    table = drawing.invoke('InsertTableAnnotation2', False,x,y,1,'',len(rows),len(rows[0]))
    require(table is not None, '无法创建原生孔位表。')
    table.invoke('GetAnnotation').put('Layer', DIM_LAYER)
    fmt = table.invoke('GetTextFormat')
    fmt.put('TypeFaceName', 'FangSong')
    fmt.put('CharHeight', .0035)
    table.invoke('SetTextFormat', False, fmt.dispatch, returns=False)
    table.put('BorderLineWeight', 1)
    table.put('GridLineWeight', 1)
    for c,w in enumerate((.016, .023, .023, .018)[:len(rows[0])]):
        require(isclose(table.invoke('SetColumnWidth',c,w,0),w,abs_tol=.0001), '孔位表列宽回读失败。')
    for r,row in enumerate(rows):
        height = .006
        require(isclose(table.invoke('SetRowHeight',r,height,0),height,abs_tol=.0001), '孔位表行高回读失败。')
        for c,value in enumerate(row):
            table.put('Text', value,r,c)
            require(table.invoke('Text',r,c) == value, '孔位表数据回读失败。')
    return rows


def hole_position_groups(objects, views, limits, bores, dimensions):
    """Only offer hole patterns linked to actual projected circles and a diameter callout."""
    if not limits:
        return []
    candidates = defaultdict(list)
    for group in bores:
        if len(group['segments']) == 1:
            segment, = group['segments']
            key = (group['axis'], round(segment['radius_m']*2000, 6), tuple(segment['limits_m']))
            candidates[key].append((segment['face'], (*group['center_m'], segment['radius_m'])))
    result = []
    for (axis, diameter, _), group in candidates.items():
        if len(group) != 4:
            continue
        faces, holes = zip(*sorted(group))
        for view, record in zip(objects, views):
            name = record['name']
            if ((name, 'diameter', diameter, len(holes)) not in dimensions
                    or len(visible_hole_edges(view, holes, axis)) != len(holes)):
                continue
            tf = view.invoke('ModelToViewTransform').invoke('ArrayData')
            axes = main_axes(view)
            if not axes:
                continue
            origin = [0., 0., 0.]
            for i, model_axis in enumerate(axes[:2]):
                origin[model_axis] = limits[model_axis][int(tf[model_axis*3+i] < 0)]
            x0, y0 = paper_point(tf, origin)
            points = [(face, *paper_point(tf, hole[:3])) for face,hole in zip(faces, holes)]
            xs = {round((x-x0)*1000/tf[12], 4) for _,x,_ in points}
            ys = {round((y-y0)*1000/tf[12], 4) for _,_,y in points}
            if len(xs) != 2 or len(ys) != 2 or len({(round(x, 6),round(y, 6)) for _,x,y in points}) != 4:
                continue
            ordered = sorted(points, key=lambda p: (-round(p[2], 6), p[1]))
            rows = [('孔位','X','Y')]
            labels = []
            mid_x = sum(p[1] for p in points)/len(points)
            offset = diameter*tf[12]/2000+.004
            for tag, (_,x,y) in zip('ABCD', ordered):
                rows.append((tag, f'{(x-x0)*1000/tf[12]:.3f}'.rstrip('0').rstrip('.'),
                              f'{(y-y0)*1000/tf[12]:.3f}'.rstrip('0').rstrip('.')))
                # Place each label inward towards the row center, with the leader area left free.
                direction = 1 if x < mid_x else -1
                labels.append((tag, x+direction*offset, y+.0015))
            if any(dist(a[1:], b[1:]) < .007 for i,a in enumerate(labels) for b in labels[i+1:]):
                continue
            result.append({'id': f'hole-group-{faces[0]}', 'view': name, 'face_ids': [f'face-{face}' for face in faces],
                           'diameter_mm': diameter, 'rows': rows, 'labels': labels})
    return result


def add_hole_position_repair(drawing, paper, views, group):
    if not hole_position_repair_fits(paper, views):
        raise SheetDoesNotFit('A3 左下方缺少独立的孔位表标注区。')
    return insert_hole_table(drawing, group['rows'], group['labels'], .036, .125)


def hole_position_repair_fits(paper, views):
    if paper != A3:
        return False
    table = (.036, .090, .100, .134)
    return not any(all(min(table[i+2], view['bounds_m'][i+2])-max(table[i], view['bounds_m'][i]) > 0 for i in (0,1))
                   for view in views)


def table_records(drawing):
    tables = drawing.invoke('GetFirstView').invoke('GetTableAnnotations') or ()
    if not tables:
        return []
    require(len(tables) == 1, '工程图包含意外的表格。')
    table, = tables
    return [tuple(table.invoke('Text',r,c) for c in range(table.invoke('ColumnCount')))
            for r in range(table.invoke('RowCount'))]


def main_axes(view):
    tf = view.invoke('ModelToViewTransform').invoke('ArrayData')
    axes = tuple(max(range(3), key=lambda k: abs(tf[k*3+i])) for i in range(3))
    return axes if all(abs(tf[k*3+i]) > .999999 for i,k in enumerate(axes)) else None


def hole_center_spans(front, holes):
    if not 2 <= len(holes) <= 5:
        return []
    tf = front.invoke('ModelToViewTransform').invoke('ArrayData')
    points = sorted(paper_point(tf, h[:3]) for h in holes)
    if max(p[1] for p in points)-min(p[1] for p in points) > HOLE_EPS*tf[12]:
        return []
    return [(b[0]-a[0])*1000/tf[12] for a,b in zip(points,points[1:])]


def annotate(drawing, paper, views, ratio, iso_ratio, assembly, holes, coordinates, section=False, repair_view=None,
             *, nominal=True):
    drawing.invoke('ClearSelection2', True, returns=False)
    require(drawing.invoke('ActivateView', ''), '无法返回图纸空间。')
    if assembly and not section and iso_ratio is not None and ratio != iso_ratio:
        x0,y0,x1,_ = views[-1]['bounds_m']
        sheet_note(drawing, f'等轴测  {iso_ratio[0]}:{iso_ratio[1]}', (x0+x1)/2, y0-.0025, .0035, center=True)
    if not assembly and coordinates:
        origin = 'X、Y 从主视图左下角起算。' if nominal else f'X、Y 取自{repair_view or "主视图"}左、下包络线。'
        sheet_note(drawing, origin, .035, .074 if nominal else .079, .0035)
    if not assembly and holes:
        sheet_note(drawing, '各孔均贯通。', .035, .065 if nominal else .069, .0035)
