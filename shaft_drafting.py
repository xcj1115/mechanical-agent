"""Build and verify the CAD drawing of a model linked to a checked shaft plan."""
from __future__ import annotations

from collections import Counter
from contextlib import ExitStack, contextmanager, nullcontext
import json
from math import asin, atan2, degrees, dist, isclose, pi, sqrt

import ezdxf
from ezdxf import bbox
from ezdxf.enums import TextEntityAlignment
from ezdxf.math import Vec2, intersection_line_line_2d
from ezdxf.path import make_path
import pythoncom
from win32com.client import VARIANT

from cad_sources import fingerprint, objectdbx, running_app
from connections import save_json, WorkbenchError
from drafting_exchange import apply_dxf_font, CAD_FONT, sheet_notes, sheet_text_sample
from drawing_format import A3, A4, FRAME, TITLE_TEXT, setup_paper, setup_style, short_name, verify_paper
from drawing_layout import add_named_view, paper_point, view_objects, view_record
from drawing_templates import Frame, inspect_frame, load_exchange, paper_size, selected_template
from native_shaft import verify
from native_sw import active_check, configuration, new_document, open_model, require, same_path, save_as, template
from shaft_reconstruction import shaft_part_plan
from sheet_planning import configured_papers, select_sheet
from template_exchange import (CUT_ARROW, CUT_LINE, DIM_STYLE, TARGET_CENTER, TARGET_DIM, TARGET_OUTLINE, add_title_fields,
                               apply_layers, import_frame, plot_and_save, verify_artwork, verify_part_linework,
                               verify_title_fields)
from workflow_steps import DRAWING_PLAN, MODEL_PLAN, TRIAGE


MAIN, SECTION = TARGET_OUTLINE, '断面轮廓层'
AXES, CUT, HATCH, NOTE = TARGET_CENTER, CUT_LINE, '5剖面线层', '细节标注层'


def linked_shaft(source):
    if source.suffix.casefold() != '.sldprt' or source.parent.name != 'CAD产物':
        return None
    folder = source.parent.parent
    plan_file, report_file = folder / MODEL_PLAN, folder / '执行报告.json'
    if not plan_file.is_file() or not report_file.is_file():
        return None
    if plan_file.stat().st_size > 128_000 or report_file.stat().st_size > 5_000_000:
        return None
    plan = json.loads(plan_file.read_text(encoding='utf-8'))
    report = json.loads(report_file.read_text(encoding='utf-8'))
    if plan.get('kind') != 'stepped_shaft':
        return None
    require(report.get('module') == 'cad_to_sw' and
            report.get('source_sha256') == plan['source_sha256'] and
            any(isinstance(row, dict) and row['file'] == f'CAD产物/{source.name}'
                and row['sha256'] == fingerprint(source) for row in report.get('outputs', [])),
            '轴模型与建模执行记录不匹配，请选择原始 CAD 产物。')
    return shaft_part_plan(plan['drawing_geometry'], {
        'source_sha256': plan['source_sha256'], 'requested_unit': 'mm',
        'evidence': [{'id': plan['page_evidence_id']}],
    })


def bounds(entities):
    box = bbox.extents(entities, fast=False)
    require(box.has_data, 'CAD 图元外包为空。')
    return [box.extmin.x, box.extmin.y, box.extmax.x, box.extmax.y]


def same_values(actual, expected, tolerance=.015):
    return len(actual) == len(expected) and all(isclose(a, b, abs_tol=tolerance) for a, b in zip(actual, expected))


def chain_rows(chain):
    levels = []
    for a, b, value in sorted(chain, key=lambda row: (row[1]-row[0], row[0])):
        level = next((i for i, spans in enumerate(levels) if all(b <= lo or a >= hi for lo, hi in spans)), len(levels))
        if level == len(levels):
            levels.append([])
        levels[level].append((a, b))
        yield level, a, b, value


def second_diameter_outside(lands, scale):
    return (lands[1]['radius'] - lands[0]['radius']) * scale >= .75


def diameter_spans(plan, land):
    start, end, radius = (land[key] for key in ('start', 'end', 'radius'))
    # Use the actual cylindrical rim, excluding relief grooves, fillets and end chamfers.
    spans = []
    for edge in plan['outline']:
        a, b = edge[:2]
        if len(edge) == 2 and a[1] == b[1] == radius:
            lo, hi = max(start, a[0]), min(end, b[0])
            if lo < hi:
                spans.append((lo, hi))
    require(spans, '轴段没有可供标注的完整直径轮廓。')
    return spans


def interior_diameter_station(spans, slots):
    # The diameter line through an interior station must miss the visible keyway.
    for slot in slots:
        start, end = slot['x'], slot['x'] + slot['length']
        spans = [(a, b) for lo, hi in spans for a, b in
                 ((lo, min(hi, start)), (max(lo, end), hi)) if a < b]
    require(spans, '没有可避开键槽的轴径标注站位。')
    lo, hi = max(spans, key=lambda span: span[1] - span[0])
    return (lo + hi) / 2


def technical_requirements(plan):
    spec = plan['drawing_geometry']
    chamfers, blends = spec['chamfers'], spec['blends']
    end_rounds = plan.get('end_rounds') or []
    same_ends = len(chamfers) == 2 and len({(item['size'], item['angle']) for item in chamfers}) == 1
    common_fillet = len({item['radius'] for item in blends}) == 1
    details = []
    for item in chamfers:
        side, size, angle = (item[key] for key in ('end', 'size', 'angle'))
        location = '两端' if same_ends else {'left': '左端', 'right': '右端'}[side]
        details.append({'role': f'{side} 端倒角', 'axial_mm': size, 'angle_deg': angle,
                        'note': f'{location}倒角 {size:g}×{angle:g}°。'})
    for item in blends:
        station, radius = plan['lands'][item['shoulder']]['start'], item['radius']
        note = f'未注圆角为 R{radius:g}。' if common_fillet else f'距左端 {station:g} mm 轴肩圆角 R{radius:g}。'
        details.append({'role': '轴肩圆角', 'station_mm': station, 'value_mm': radius, 'note': note})
    for item in end_rounds:
        side, radius = item['end'], item['radius']
        loc = {'left': '左端', 'right': '右端'}[side]
        details.append({'role': f'{side} 端圆角', 'value_mm': radius, 'note': f'{loc}倒圆角 R{radius:g}。'})
    notes = list(dict.fromkeys(detail['note'] for detail in details))
    return details, notes


def layout_shaft(plan, geometry, templates, requested):
    length, diameter, _ = geometry['envelope_mm']
    slots = plan['slots']
    levels = max(row[0] for row in chain_rows(plan['drawing_geometry']['chain']))
    _, notes = technical_requirements(plan)
    note_count = len(notes)
    candidates, layouts = [], {}
    for paper in configured_papers((A3, A4), templates, requested):
        custom = selected_template(templates['root'], templates['slots'], paper) if templates else None
        if custom:
            frame = inspect_frame(load_exchange(custom[1]), paper)
        else:
            border = tuple(v*1000 for v in paper.border)
            frame = Frame(border, border, (border[2]-99, border[1], border[2], 27.), (0.,0.), 0)
        l, b, r, t = frame.inner
        row = {'paper':paper.label, 'orientation':'横向' if paper == A3 else '纵向',
               'template':custom[0]['name'] if custom else '内置图框', 'fits':False,
               'reason':'主视尺寸或移出断面超出可用绘图区。'}
        candidates.append(row)
        options = [2, 1] if slots else [20, 10, 5, 2, 1]
        if requested and requested['paper'] == paper.label:
            options = [s for s in options if f'{s}:1' == requested['scale']]
        for scale in options:
            left_space = 27 if second_diameter_outside(plan['lands'], scale) else 18
            right_space = 18
            radius = diameter*scale/2
            radii = [scale*slot['radius'] for slot in slots]
            section_width = sum(2*v+34 for v in radii)
            beside_title = frame.reserved and l+10+section_width <= frame.reserved[0]-6
            section_right = frame.reserved[0]-6 if beside_title else r-6
            section_bottom = frame.reserved[3] if frame.reserved and not beside_title else b
            note_left = frame.reserved[0]+4 if (frame.reserved and frame.reserved[2]-frame.reserved[0] >= 90) else r-105
            beside_notes = note_count and l+10+section_width <= note_left-6
            if beside_notes:
                section_right = min(section_right, note_left-6)
            max_radius = max(radii, default=0)
            top_need = radius+(35 if (plan['drawing_geometry']['grooves'] and slots) else 30)
            axial_space = axial_dimension_gap(scale)+15*levels
            if not slots:
                note_space = 17+6*note_count if note_count else 6
                floor = max(b, frame.reserved[3] if frame.reserved else b)+9
                lowest = floor+radius+axial_space+note_space
                highest = t-10-radius-(22 if plan['drawing_geometry']['grooves'] else 6)
                if lowest > highest:
                    continue
                y0 = (lowest+highest)/2
                cy = section_bottom+max_radius+19
            else:
                # Optically center the main view + axial chain + removed section(s) to eliminate dead vertical voids.
                section_gap = 6 if not note_count or beside_notes else 23+6*note_count
                y0_max = t-top_need
                min_cy = section_bottom+max_radius+17
                y0_min = max(b+25+6*note_count, min_cy+max_radius+15+section_gap)+radius+axial_space
                if y0_min > y0_max:
                    continue
                y0 = y0_max - (y0_max - y0_min) * (0.30 if paper == A3 else 0.35)
                bottom_chain_tmp = y0-radius-axial_space
                max_cy = bottom_chain_tmp-section_gap-max_radius-15
                cy = (min_cy + max_cy) / 2
            bottom_chain = y0-radius-axial_space
            section_gap = 6 if not note_count or beside_notes else 23+6*note_count
            if (length*scale+left_space+right_space > r-l or section_width > section_right-l-10
                    or bottom_chain < b+25+6*note_count
                    or (slots and cy+max_radius+14 > bottom_chain-section_gap)):
                continue
            main_mm = [length*scale, diameter*scale]
            main_center = ((l+r+left_space-right_space)/2, y0)
            main_left_x = main_center[0] - length*scale/2
            centers = []
            if len(slots) == 1:
                rr = radii[0]
                target_cx = main_left_x + scale * (slots[0]['x'] + slots[0]['length'] / 2)
                cx_clamped = max(l + rr + 14, min(section_right - rr - 18, target_cx))
                centers.append((cx_clamped, cy))
            else:
                cx = l+10+min(33., (section_right-l-10-section_width)/3)
                for rr in radii:
                    centers.append((cx+rr+4, cy))
                    cx += 2*rr+34
            row.update(fits=True, main_scale=f'{scale}:1', scale_factor=scale, orthographic_main_mm=main_mm,
                       available_area_mm=list(frame.inner), reason='主视、尺寸和移出断面均有预留区域。',
                       view_bbox_area_percent=round(100*(main_mm[0]*main_mm[1]+sum(4*v*v for v in radii))
                                                    / ((r-l)*(t-b)), 1))
            layouts[paper.label] = paper, frame, custom, scale, main_center, centers
            break
    selected, reason = select_sheet(candidates, requested)
    return layouts[selected], {'selected_paper':selected, 'sheet_candidates':candidates, 'selected_reason':reason}


def axial_dimension_gap(scale):
    return 20 if scale == 1 else 13


def compose(raw, staged, plan, origin, layout, title='轴'):
    _, frame, custom, scale, _, centers = layout
    doc = ezdxf.readfile(raw)
    model = doc.modelspace()
    edges = list(model)
    require(edges and all(e.dxftype() in ('LINE', 'ARC', 'SPLINE') for e in edges)
            and doc.header['$INSUNITS'] == 4, '主视图交换需要毫米制的独立轮廓。')
    apply_layers(doc, doc)
    font = apply_dxf_font(doc)
    require(font, '缺少可显示图签的中文字体。')
    for e in edges:
        e.update_dxf_attribs({'layer': MAIN, 'color': 256, 'linetype': 'BYLAYER', 'lineweight': -1})
    doc.header['$DIMTIH'] = doc.header['$DIMTOH'] = 0
    doc.header['$DIMDSEP'] = ord('.')
    for style in doc.dimstyles:
        style.update_dxf_attribs(DIM_STYLE)
    x0, y0 = (1000*n for n in origin)
    lands, spec = plan['lands'], plan['drawing_geometry']
    end = lands[-1]['end']
    largest = max(land['radius'] for land in lands)

    def pt(x, y=0):
        return x0 + scale*x, y0 + scale*y

    main_bounds = bounds(edges)
    require(same_values(main_bounds, [*pt(0, -largest), *pt(end, largest)]),
            '主视图方向、中心或纸面比例不符合轴模型。')

    def line(a, b, layer):
        model.add_line(a, b, dxfattribs={'layer': layer})

    def label(value, at, layer=NOTE, height=3.5, align=TextEntityAlignment.MIDDLE_CENTER):
        model.add_text(value, dxfattribs={'layer': layer, 'height': height, 'style': CAD_FONT}).set_placement(
            at, align=align)

    def arrow(tip, tail, layer):
        length = dist(tip, tail)
        vx, vy = ((tail[i]-tip[i])/length for i in (0, 1))
        foot = tip[0]+3*vx, tip[1]+3*vy
        model.add_solid([tip, (foot[0]-vy*.55, foot[1]+vx*.55), (foot[0]+vy*.55, foot[1]-vx*.55)],
                        dxfattribs={'layer': layer})

    dimensions, details = [], []

    def dim(key, a, b, at, *, vertical=False, override='', mm=None, text_lift=0.):
        axis = int(vertical)
        value = abs(b[axis]-a[axis])/scale
        require(mm is None or isclose(value, mm, abs_tol=.003), f'{key} 图上尺寸与模型不符。')
        dimensions.append({'role': key, 'a': a, 'b': b, 'at': at, 'vertical': vertical,
                           'label': override, 'value_mm': round(value, 6), 'text_lift':text_lift})

    def chain(key, x, z, y, ya, yb, mm=None, override=''):
        dim(key, pt(x, ya), pt(z, yb), (pt((x+z)/2)[0], y), mm=mm, override=override)

    line((x0-8,y0), (pt(end)[0]+8,y0), AXES)
    for index, land in enumerate(lands):
        r = land['radius']
        spans = diameter_spans(plan, land)
        dia_override = land.get('thread_callout') or '%%c<>'
        if index == 0 or (index == 1 and second_diameter_outside(lands, scale)):
            x = spans[0][0]
            at = (x0-(11 if index == 0 else 21), y0)
            text_lift = min(7. if scale == 1 else 9., r*scale/2)
        elif index == len(lands)-1:
            x = spans[-1][1]
            at = (pt(end)[0]+11, y0)
            text_lift = min(7. if scale == 1 else 9., r*scale/2)
        else:
            x = interior_diameter_station(spans, plan['slots'])
            span_w = max(b - a for a, b in spans) * scale
            at = pt(x)
            display_label = land.get('thread_callout') or f'Ø{land["nominal"]}'
            text_half = max(5.0, len(display_label) * 1.45)
            if span_w < 10.0:
                # Narrow flange/neck: lift text cleanly above the largest radius so it never touches shoulder walls.
                text_lift = max(r * scale + text_half + 2.5, largest * scale + text_half + 1.5)
            elif land.get('has_cosmetic_thread') or land.get('thread_callout') or r * scale < text_half + 7.5:
                # Threaded or tight interior cylinder: lift text clear above its outer/thread lines.
                text_lift = r * scale + text_half + 3.0
            else:
                text_lift = min(7. if scale == 1 else 9., r*scale/2)
        dim(f'轴径 {index+1}', pt(x, -r), pt(x, r), at, vertical=True, override=dia_override, mm=2*r,
            text_lift=text_lift)
        dimensions[-1]['outside'] = at[0] < x0 or at[0] > pt(end)[0]
        dimensions[-1]['is_diameter'] = True
        dimensions[-1]['is_threaded'] = bool(land.get('has_cosmetic_thread') or land.get('thread_callout'))

    stations = [land['start'] for land in lands] + [end]
    radii = [land['radius'] for land in lands]
    chain_plan = list(chain_rows(spec['chain']))
    for row, a, b, value in chain_plan:
        anchor_a = max(radii[max(0,a-1):min(a+1,len(radii))])
        anchor_b = max(radii[max(0,b-1):min(b+1,len(radii))])
        if a == 0:
            anchor_a = next(row[1][1] for row in plan['outline'] if row[0] == (0.,0.))
        if b == len(lands):
            anchor_b = plan['outline'][-2][0][1]
        chain(f'轴向 {a}–{b}', stations[a], stations[b], y0-largest*scale-axial_dimension_gap(scale)-15*row,
              -anchor_a, -anchor_b, value, '')

    groove_y = y0 + largest * scale + (25 if plan['slots'] else 18)
    for item in spec['grooves']:
        land = lands[item['land']]
        width, depth, r = item['width'], item['depth'], land['radius']
        x = land['start'] if item['from'] == 'left' else land['end']-width
        chain('环槽宽×深', x, x+width, groove_y, r-depth, r-depth,
              width, f'<>×{depth:g}')
        details.append({'role': '环槽径向深度', 'value_mm': depth})

    requirements, requirement_notes = technical_requirements(plan)
    if requirement_notes:
        bottom = y0-largest*scale-axial_dimension_gap(scale)-15*max(row[0] for row in chain_plan)
        if frame.reserved and frame.reserved[2] - frame.reserved[0] >= 90:
            note_x = frame.reserved[0] + 6
            note_y = min(bottom - 14, frame.reserved[3] + 10 + 6 * len(requirement_notes))
        else:
            note_x, note_y = frame.inner[2] - 105, bottom - 13
        label('技术要求', (note_x,note_y), align=TextEntityAlignment.MIDDLE_LEFT)
        for index, note in enumerate(requirement_notes, 1):
            label(note, (note_x,note_y-6*index), align=TextEntityAlignment.MIDDLE_LEFT)
        details.extend(requirements)

    section_bounds, notes = [], []
    for index, slot in enumerate(plan['slots']):
        tag, x, length, width, radius, floor = (slot[k] for k in ('section', 'x','length','width','radius','floor'))
        evidence = next(row for row in spec['slots'] if row['section'] == tag)
        land = lands[evidence['land']]
        anchor = land['start'] if evidence['from'] == 'left' else land['end']
        nearest = x if anchor < x else x+length
        tips_y = y0+largest*scale+15
        chain(f'{tag} 键槽长度', x, x+length, tips_y, 0, 0, length)
        chain(f'{tag} 键槽位置', nearest, anchor, tips_y, 0, radius, evidence['offset'])
        cutx = pt(x+length/2)[0]
        markers = []
        for sign in (-1, 1):
            yy = y0+sign*(radius*scale+9)
            corner, inner, tip = (cutx, yy), (cutx, yy-sign*7), (cutx+8, yy)
            tag_at = (cutx-4, yy)
            line(corner, inner, CUT)
            line(corner, tip, CUT_ARROW)
            arrow(tip, corner, CUT_ARROW)
            label(tag, tag_at)
            markers.append({'corner':corner, 'inner':inner, 'tip':tip, 'label_at':tag_at})

        cx, cy = centers[index]
        rr, w, f = radius*scale, width/2*scale, floor*scale
        q = sqrt(rr*rr-w*w)
        alpha = degrees(asin(w/rr))
        top, bottom = (cx+q,cy+w), (cx+q,cy-w)
        corners = [bottom, (cx+f,cy-w), (cx+f,cy+w), top]
        model.add_arc((cx,cy), rr, alpha, 360-alpha, dxfattribs={'layer': SECTION})
        for a,b in zip(corners, corners[1:]):
            line(a,b,SECTION)
        hatch = model.add_hatch(dxfattribs={'layer': HATCH})
        hatch.set_pattern_fill('ANSI31', scale=1.35, color=7)
        ring = hatch.paths.add_edge_path()
        ring.add_arc((cx,cy), rr, alpha, 360-alpha)
        for a,b in zip(corners, corners[1:]):
            ring.add_line(a,b)
        line((cx-rr-4,cy), (cx+rr+4,cy), AXES)
        line((cx,cy-rr-4), (cx,cy+rr+4), AXES)
        label(f'{tag}–{tag}', (cx,cy+rr+9))
        dim(f'{tag} 槽宽', bottom, top, (cx+rr+10,cy), vertical=True, mm=width)
        dim(f'{tag} 对边至槽底', (cx-rr,cy), corners[1], (cx,cy-rr-11), mm=floor+radius)
        section_bounds.append([cx-rr,cy-rr,cx+q,cy+rr])
        notes.append({'name': f'{tag}–{tag} 移出断面', 'station_mm': x+length/2, 'opening': 'right',
                      'bounds_mm': section_bounds[-1], 'cut_markers':markers})

    x1,y1,x2,y2 = frame.inner
    imported = {}
    fields = None
    if custom:
        template_doc = load_exchange(custom[1])
        doc.dxfversion = max(doc.dxfversion, template_doc.dxfversion)
        entities = import_frame(doc, template_doc, frame)
        imported = {e.dxf.handle:e.dxftype() for e in entities}
        fields = add_title_fields(model, entities, f'{scale:g}:1', layer=TITLE_TEXT, part_name=title)
    else:
        model.add_lwpolyline([(x1,y1),(x2,y1),(x2,y2),(x1,y2)], close=True, dxfattribs={'layer': FRAME})
        for a,b in [((x2-99,y1),(x2-99,27)), ((x2-99,27),(x2,27)), ((x2-41,y1),(x2-41,27))]:
            line(a,b,FRAME)
        label(title, (x2-70,16), TITLE_TEXT, 5.)
        label(f'{scale:g}:1', (x2-20,16), TITLE_TEXT, 3.5)
    require(not doc.audit().errors, '轴图 DXF 结构检查失败。')
    doc.saveas(staged)
    return dimensions, details, [main_bounds, *section_bounds], notes, imported, fields


def add_dimensions(document, rows, scale):
    point = lambda xy: VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, (*xy, 0.))
    model = document.invoke('ModelSpace')
    handles = {}
    for row in rows:
        dim = model.invoke('AddDimRotated', *(point(row[k]) for k in ('a','b','at')),
                           pi/2 if row['vertical'] else 0.)
        for key, value in {'Layer': TARGET_DIM, 'Linetype': 'ByLayer', 'Lineweight': -1, 'Color': 256,
                           'TextHeight': 3.5, 'ArrowheadSize': 2.5, 'TextGap': .8,
                           'ScaleFactor': 1., 'LinearScaleFactor': 1./scale, 'PrimaryUnitsPrecision': 3,
                           'DecimalSeparator': '.',
                           'SuppressTrailingZeros': True, 'ExtensionLineOffset': 1.,
                           'ExtensionLineExtend': 1.5, 'TextOverride': row['label']}.items():
            dim.put(key, value)
        dim.invoke('Update', returns=False)
        if row['text_lift']:
            # Lift the text clear of the shaft axis without moving the dimension line.
            dim.put('TextMovement', 2)  # acMoveTextNoLeader
            x, y, _ = dim.invoke('TextPosition')
            dim.put('TextPosition', point((x, y+row['text_lift'])))
            dim.invoke('Update', returns=False)
        handles[dim.invoke('Handle')] = row
    return handles


def verify_nominal_coverage(plan, dimensions, details):
    spec = plan['drawing_geometry']
    expected = [(f'轴径 {index}', 2*land['radius']) for index, land in enumerate(plan['lands'], 1)]
    expected += [(f'轴向 {a}–{b}', value) for a, b, value in spec['chain']]
    expected += [('环槽宽×深', row['width']) for row in spec['grooves']]
    for row in spec['slots']:
        tag = row['section']
        expected += [(f'{tag} 键槽长度', row['length']), (f'{tag} 键槽位置', row['offset'])]
    for row in spec['sections']:
        tag = row['section']
        expected += [(f'{tag} 槽宽', row['width']), (f'{tag} 对边至槽底', row['opposite_to_floor'])]
    require(Counter((row['role'], row['value_mm']) for row in dimensions) ==
            Counter((role, round(value, 6)) for role, value in expected), '轴件名义尺寸覆盖不完整。')
    expected_details = [f"{row['end']} 端倒角" for row in spec['chamfers']]
    expected_details += [f"{row['end']} 端圆角" for row in (plan.get('end_rounds') or [])]
    expected_details += ['环槽径向深度']*len(spec['grooves']) + ['轴肩圆角']*len(spec['blends'])
    require(Counter(row['role'] for row in details) == Counter(expected_details), '环槽、倒角或圆角标注缺失。')


def outline_segments(artwork):
    segments = []
    for edge in artwork:
        if edge.dxf.layer in (MAIN, SECTION):
            points = [Vec2(point) for point in make_path(edge).flattening(.01)]
            segments.extend((a, b) for a, b in zip(points, points[1:]) if a != b)
    return segments


def verify_dimension_artwork(dim, row, outlines):
    display = list(dim.virtual_entities())
    lettering = [item for item in display if item.dxftype() in ('TEXT','MTEXT')]
    require(lettering, f'{row["role"]} 没有可回读的尺寸文字。')
    l, b, r, t = bounds(lettering)
    text_edges = [(Vec2(a), Vec2(z)) for a,z in (((l,b),(r,b)), ((r,b),(r,t)), ((r,t),(l,t)), ((l,t),(l,b)))]
    require(not any(any(l < point.x < r and b < point.y < t for point in edge) or any(
                intersection_line_line_2d(edge, side, virtual=False) is not None for side in text_edges)
                for edge in outlines), f'{row["role"]} 文字压到实际轮廓。')
    if row.get('is_diameter') or row['label'] == '%%c<>':
        # A diameter may meet its own witnesses (and for threaded lands, cross its own horizontal minor-diameter lines).
        witnesses = (row['a'], row['b'])
        y_lo, y_hi = sorted((row['a'][1], row['b'][1]))
        is_threaded = bool(row.get('is_threaded'))
        for item in display:
            if item.dxftype() != 'LINE':
                continue
            stroke = Vec2(item.dxf.start), Vec2(item.dxf.end)
            for edge in outlines:
                hit = intersection_line_line_2d(stroke, edge, virtual=False)
                if hit is None or not all(dist(hit, point) > .3 for point in witnesses):
                    continue
                if (is_threaded and isclose(edge[0].y, edge[1].y, abs_tol=.05)
                        and y_lo + .3 < edge[0].y < y_hi - .3):
                    continue
                require(False, f'{row["role"]} 尺寸线或尺寸界线穿过不相干的实际轮廓。')


def verify_cut_markers(artwork, sections):
    strokes = [e for e in artwork if e.dxftype() == 'LINE' and e.dxf.layer in (CUT,CUT_ARROW)]
    arrows = [e for e in artwork if e.dxftype() == 'SOLID' and e.dxf.layer == CUT_ARROW]
    tags = [(e.plain_text(), tuple(e.get_placement()[1])[:2])
            for e in artwork if e.dxftype() == 'TEXT' and e.dxf.layer == NOTE]
    for section in sections:
        tag = section['name'][0]
        for marker in section['cut_markers']:
            corner, tip = marker['corner'], marker['tip']
            for end, layer in ((marker['inner'], CUT), (tip, CUT_ARROW)):
                require(sum(dist(tuple(e.dxf.start)[:2], corner) < .003 and
                            dist(tuple(e.dxf.end)[:2], end) < .003 and e.dxf.layer == layer and e.dxf.lineweight == -1
                            for e in strokes) == 1,
                        f'{tag} 剖切箭头未从标记外端起画或剖切位置改变。')
            require(sum(dist(tuple(e.dxf.vtx0)[:2], tip) < .003 and
                        corner[0] < e.dxf.vtx1.x < tip[0] and corner[0] < e.dxf.vtx2.x < tip[0] and
                        min(e.dxf.vtx1.y, e.dxf.vtx2.y) < tip[1] < max(e.dxf.vtx1.y, e.dxf.vtx2.y)
                        for e in arrows) == 1 and
                    sum(label == tag and dist(at, marker['label_at']) < .003 for label,at in tags) == 1,
                    f'{tag} 剖切箭头或字母位置回读不符。')


def verify_exchange(app, base, handles, scale, outline_bounds, sections, details, frame, imported, title, fields):
    dwg = objectdbx(app, base.with_suffix('.dwg'))
    doc = ezdxf.readfile(base.with_suffix('.dxf'))
    model = doc.modelspace()
    native = {e.invoke('Handle'):e for e in dwg.invoke('ModelSpace') if e.invoke('ObjectName') == 'AcDbRotatedDimension'
              and e.invoke('Handle') not in imported}
    exchange = {e.dxf.handle:e for e in model.query('DIMENSION') if e.dxf.handle not in imported}
    require(native.keys() == handles.keys() == exchange.keys(), 'DWG/DXF 存在漏标或多余尺寸。')
    for handle, row in handles.items():
        ac, dx = native[handle], exchange[handle]
        require(same_values([ac.invoke('Measurement'), ac.invoke('LinearScaleFactor')],
                            [row['value_mm'],1./scale], .003)
                and same_values([dx.get_measurement()/scale,dx.override().get('dimlfac') or 1],
                                [row['value_mm'],1./scale], .003)
                and ac.invoke('Layer') == dx.dxf.layer == TARGET_DIM
                and all(dist(tuple(dx.dxf.get(attr))[:2], row[key]) < .003
                        for attr, key in (('defpoint2','a'), ('defpoint3','b')))
                and ac.invoke('TextOverride') == ('' if dx.dxf.text == '<>' else dx.dxf.text) == row['label'],
                f'{row["role"]} 的 DWG 与 DXF 尺寸或比例回读不符。')
    cad_layers = Counter(e.invoke('Layer') for e in dwg.invoke('ModelSpace'))
    generated = [e for e in model if e.dxf.handle not in imported]
    counts = Counter(e.dxf.layer for e in generated)
    require(all((e := doc.entitydb.get(handle)) and e.is_alive and e.dxftype() == kind and
                dwg.invoke('HandleToObject', handle) for handle, kind in imported.items()),
            'DWG 或 DXF 重开后模板图元丢失。')
    require(cad_layers == Counter(e.dxf.layer for e in model), 'DWG 与 DXF 回读图层数量不一致。')
    require(counts[SECTION] == 4*len(sections) and counts[HATCH] == len(sections)
            and counts[CUT] == 2*len(sections) and counts[CUT_ARROW] == 4*len(sections) and
            same_values(bounds(e for e in generated if e.dxf.layer == MAIN), outline_bounds[0]),
            '交换文件的主视、移出断面、剖切符号或剖面线不完整。')
    verify_cut_markers(generated, sections)
    outlines = outline_segments(generated)
    exterior_diameters = {}
    for handle, row in handles.items():
        verify_dimension_artwork(exchange[handle], row, outlines)
        if row.get('is_diameter') or row['label'] == '%%c<>':
            require(isclose(exchange[handle].dxf.defpoint.x, row['at'][0], abs_tol=.003),
                    f'{row["role"]} 的文字移动改变了尺寸线位置。')
        if row.get('outside'):
            dim_x = exchange[handle].dxf.defpoint.x
            left, _, right, _ = outline_bounds[0]
            require(dim_x < left-5 if row['at'][0] < left else dim_x > right+5,
                    f'{row["role"]} 未标到指定的视图外侧。')
            exterior_diameters[row['role']] = dim_x
    if '轴径 2' in exterior_diameters and exterior_diameters['轴径 2'] < outline_bounds[0][0]:
        require(exterior_diameters['轴径 2'] < exterior_diameters['轴径 1']-6,
                '相邻外置轴径顺序或间距不符，较大直径应在外侧。')
    sheet_text = sheet_text_sample(generated)
    expected = [title, f'{scale:g}:1'] if fields is None else []
    if fields is not None:
        verify_title_fields(model, imported, fields)
        for key, label in (('scale_handle', fields['known_scale']), ('part_name_handle', fields.get('part_name'))):
            if handle := fields.get(key):
                expected.append(label)
                require(dwg.invoke('HandleToObject', handle).invoke('TextString') == label,
                        'DWG 图签文字回读不符。')
    for section in sections:
        tag = section['name'][0]
        expected += [tag, tag, f'{tag}–{tag}']
    notes = list(dict.fromkeys(row['note'] for row in details if 'note' in row))
    if notes:
        expected.extend(['技术要求', *notes])
        for entry in ('技术要求', *notes):
            matches = [e for e in generated if e.dxftype() == 'TEXT' and e.plain_text() == entry]
            require(len(matches) == 1 and
                    dwg.invoke('HandleToObject', matches[0].dxf.handle).invoke('TextString') == entry,
                    f'DWG/DXF 技术要求文字缺失或重复：{entry}')
    expected.extend((row['label'] or '<>').replace('%%c', 'Ø').replace('<>', f"{row['value_mm']:g}")
                    for row in handles.values())
    require(Counter(sheet_text) == Counter(expected), f'图面文字不符，实际 {sheet_text!r}，预期 {expected!r}。')
    artwork = [e for e in generated if e.dxf.layer not in (FRAME,TITLE_TEXT)]
    verify_artwork(artwork, frame)
    extent = bounds(artwork)
    border = frame.inner
    l,b,r,t = border
    span_x, span_y = border[2]-border[0], border[3]-border[1]
    footprint = {'annotated_bounds_mm': extent, 'blank_margins_mm':
                 {side:round(max(0.,value),1) for side,value in
                  zip(('left','bottom','right','top'), (extent[0]-l,extent[1]-b,r-extent[2],t-extent[3]))},
                 'annotated_box_percent':
                 round(100*(extent[2]-extent[0])*(extent[3]-extent[1])/span_x/span_y,1)}
    dxf = {'outline_bounds_mm':outline_bounds, 'exchange_dimensions':[], 'sheet_text_sample':sheet_text_sample(model),
           'sheet_notes':sheet_notes(model), 'layer_counts':dict(counts), 'status':'PASS'}
    cad = {'status':'PASS', 'verified_cad_dimensions':[
        {'kind':'diameter_between' if (row.get('is_diameter') or row['label'] == '%%c<>') else 'linear',
         'role':row['role'], 'value_mm':row['value_mm'], 'label':row['label'],
         'paper_dimension_point_mm':list(exchange[handle].dxf.defpoint)[:2]}
        for handle,row in handles.items()]}
    dxf['preset_entities_by_layer'] = cad['preset_entities_by_layer'] = verify_part_linework(doc, dwg, imported)
    return dxf, cad, footprint


def main_shaft_view(drawing, source, frame, center, scale, length):
    cx, cy = center
    axes, signs, origin = (frame[k] for k in ('axes', 'signs', 'origin_m'))
    direction = axes[2], signs[2]
    orientations = {(0,1): ('*Right','*右视'), (0,-1): ('*Left','*左视'),
                    (1,1): ('*Top','*上视'), (1,-1): ('*Bottom','*下视'),
                    (2,1): ('*Front','*前视'), (2,-1): ('*Back','*后视')}
    front = add_named_view(drawing, source, orientations[direction], cx/1000, cy/1000)
    raw = front.invoke('ModelToViewTransform').invoke('ArrayData')
    start = 3*axes[0]
    angle = -atan2(raw[start+1], raw[start])
    if abs(angle) > 1e-7:
        front.put('Angle', angle)
    front.invoke('SetName2', '主视图')
    front.put('UseSheetScale', 0)
    front.put('ScaleDecimal', float(scale))
    front.put('Position', VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8,(cx/1000,cy/1000)))
    require(drawing.invoke('ForceRebuild3', False), '主视图重建未完成。')
    view = front.invoke('ModelToViewTransform').invoke('ArrayData')
    expected = [signs[j] if i == axes[j] else 0. for i in range(3) for j in range(3)]
    position = paper_point(view, origin)
    require(same_values(view[:9], expected, 1e-7) and
            same_values([position[0]*1000, position[1]*1000, view[12]], [cx-length*scale/2,cy,scale]),
            '主视图方向或比例不合方案。')
    return front, position


def make_shaft_drawing(source, output, scratch, steps, plan, templates, requested_sheet, preview, *, inspected=None,
                       prepared_layout=None, part_families=None):
    context = nullcontext(inspected) if inspected else open_source(source, steps, plan)
    with context as (app, model, config, load, geometry):
        frame_axes = plan.get('frame', {'axes': (0,1,2), 'signs': (1,1,1), 'origin_m': (0.,0.,0.)})
        with steps.step('projection') as step:
            projection = {'view_reasons':{'主视图':'表达轴向台阶、环槽、倒角及键槽长和位置。',
                                          **{f'{s["section"]}–{s["section"]} 移出断面':'表达键槽宽度和槽底位置。'
                                             for s in plan['slots']}},
                          'model_basis': frame_axes, 'part_families': part_families or [],
                          'review':[], 'section_candidates':[]}
            step['summary'] = '、'.join(projection['view_reasons'])
        with steps.step('layout') as step:
            layout, choices = prepared_layout or layout_shaft(plan, geometry, templates, requested_sheet)
            paper, frame, custom, scale, (cx, y0), _ = layout
            gb = template(app, 'gb_a3.drwdot')
            choices['projection'] = projection
            step['summary'] = f'{paper.label} · {scale}:1 · {custom[0]["name"] if custom else "内置图框"}'
        native = output / '轴_主视图投影底稿.SLDDRW'
        final = output / '轴_零件图'
        raw, staged = scratch / 'main.dxf', scratch / 'shaft.dxf'
        with steps.step('drawing'), new_document(app, gb, paper.enum, preview=preview) as drawing:
            setup_paper(drawing, paper)
            setup_style(drawing)
            front, origin = main_shaft_view(drawing, source, frame_axes, (cx,y0), scale, geometry['envelope_mm'][0])
            main = view_record(front, source, config)
            main_transform = front.invoke('ModelToViewTransform').invoke('ArrayData')
            if preview:
                preview('SolidWorks', app, drawing, '生成轴的主视轮廓')
            active_check(app, drawing)
            save_as(drawing, native)
            save_as(drawing, raw)
        with steps.step('exchange') as step:
            title = short_name(source.stem, 8) if inspected else '轴'
            rows, details, outlines, sections, imported, fields = compose(raw, staged, plan, origin, layout, title)
            verify_nominal_coverage(plan, rows, details)
            acad = running_app('AutoCAD')
            pdf, handles = plot_and_save(acad, staged, final, paper, builtin_frame=not custom, preview=preview,
                                         template_border=frame.outer if custom else None,
                                         annotate=lambda doc: add_dimensions(doc, rows, scale), part_linework=True)
            dxf, dwg, footprint = verify_exchange(acad, final, handles, scale, outlines, sections, details, frame, imported,
                                                  title, fields)
            choices['final_annotated_footprint'] = footprint
            save_json(output.parent / DRAWING_PLAN, choices)
            step.update(summary=f'AutoCAD 回读 {len(rows)} 个尺寸实体，核对轮廓避让、断面标记和技术要求。',
                        artifacts=[DRAWING_PLAN])
        with steps.step('reopen'):
            with open_model(app, native, allow_readonly_load_update=True) as (drawing, _):
                require(same_path(drawing.invoke('GetPathName'),native), 'SolidWorks 主视投影底稿重开路径不符。')
                verify_paper(drawing.invoke('GetCurrentSheet'),paper)
                objects = list(view_objects(drawing))
                require([view_record(obj,source,config) for obj in objects] == [main]
                        and same_values(objects[0].invoke('ModelToViewTransform').invoke('ArrayData'), main_transform, 1e-7),
                        '重开后主视图数量、模型关联或比例发生变化。')
        require(configuration(model) == config and bool(model.invoke('GetSaveFlag')) == load['readonly_session_update'],
                '出图期间源模型状态发生变化。')
    rule_checks = {'model_reference':'PASS', 'shaft_main_and_removed_sections':'PASS', 'shaft_nominal_dimensions':'PASS',
                   'shaft_dimension_clearance':'PASS', 'shaft_section_markers':'PASS'}
    if custom:
        fields.pop('_template_labels')
        fields.pop('_template_linework')
    cad_template = {**custom[0], **fields, 'frame_labels_verified':True,
                    'frame_linework_verified':True,
                    'frame_mm':frame.outer, 'inner_frame_mm':frame.inner, 'title_bounds_mm':frame.reserved,
                    'placement_mm':frame.placement,
                    'applied_to':['DWG','DXF','PDF']} if custom else None
    return {'configuration':config, 'source_geometry':geometry, 'source_load':load, 'paper_mm':paper_size(paper),
            'cad_template':cad_template,
            'drawing_plan':choices, 'projection':'first_angle', 'scale':f'{scale}:1', 'isometric_scale':None,
            'views':[main,*sections], 'section':{'removed':sections}, 'reopen_native':'PASS', 'dxf':dxf, 'dwg':dwg, 'pdf':pdf,
            'reference_dimensions_mm':[], 'shaft_nominal_dimensions':details, 'maturity':'review_only',
            'rule_checks':rule_checks, 'part_families':part_families or []}


@contextmanager
def open_source(source, steps, plan):
    with ExitStack() as session:
        with steps.step('inspect') as step:
            app = running_app('SolidWorks')
            model, load = session.enter_context(open_model(app, source, allow_readonly_load_update=True))
            config = configuration(model)
            geometry = verify(model, plan, plan['slots'])
            save_json(steps.path.parent / TRIAGE, {'route':'stepped_shaft','findings':[], 'model_geometry':geometry,
                                             'reference_sha256':plan['source_sha256']})
            step['artifacts'] = [TRIAGE]
        yield app, model, config, load, geometry
