"""Check sheet-space geometry and dimensions after CAD exchange."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from math import dist, hypot, isclose
import os
from pathlib import Path
import re
from shutil import copyfile
from time import sleep

from cad_sources import objectdbx, running_app
from connections import WorkbenchError
from drawing_format import AXIS, FRAME, GRID, SYMBOL, TEXT_LAYER, DIM_LAYER
from native_sw import require

OUTLINE = '轮廓实线层'
EDGE_TYPES = {'LINE', 'ARC', 'CIRCLE', 'ELLIPSE', 'SPLINE', 'LWPOLYLINE', 'POLYLINE'}
DWG_TYPES = {'AcDbLine', 'AcDbArc', 'AcDbCircle', 'AcDbEllipse', 'AcDbSpline', 'AcDbPolyline', 'AcDb2dPolyline'}
CAD_FONT = 'GB-CJK'
TABLE_BLOCK = 'SW_TABLEANNOTATION'
ITEM_BLOCK = 'SW_NOTE_'
EDITABLE_BLOCKS = (TABLE_BLOCK, ITEM_BLOCK)


class AssemblyExchangeError(WorkbenchError):
    pass


def drafting_font():
    folder = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Fonts'
    for family, filename in (('FangSong','simfang.ttf'), ('SimSun','simsun.ttc')):
        if (folder / filename).is_file():
            return family, filename
    return None


def apply_dxf_font(doc):
    font = drafting_font()
    if not font:
        return None
    _, filename = font
    doc.styles.new(CAD_FONT, dxfattribs={'font': filename})
    for block in doc.blocks:
        if block.name.casefold() == '*model_space' or block.name.startswith(EDITABLE_BLOCKS):
            for entity in block.query('TEXT MTEXT'):
                if entity.dxf.style.startswith('SLDTEXTSTYLE'):
                    entity.dxf.style = CAD_FONT
    return filename


def apply_dwg_font(db):
    font = drafting_font()
    if not font:
        return None
    family, filename = font
    style = db.invoke('TextStyles').invoke('Add', CAD_FONT)
    style.invoke('SetFont', family, False, False, 134, 0, returns=False)
    require(Path(style.invoke('FontFile')).name.casefold() == filename, 'DWG 中文字库设置失败。')
    for block in db.invoke('Blocks'):
        name = block.invoke('Name')
        if name.casefold() != '*model_space' and not name.startswith(EDITABLE_BLOCKS):
            continue
        for entity in block:
            if entity.invoke('ObjectName') in ('AcDbMText','AcDbText') and entity.invoke('StyleName').startswith('SLDTEXTSTYLE'):
                entity.put('StyleName', CAD_FONT)
                require(entity.invoke('StyleName') == CAD_FONT, 'DWG 文字样式未能应用。')
    return filename


def overlapping_text(left, right, tolerance):
    """Compare rotated text bounds along the edges of both boxes."""
    for quad in (left, right):
        for start, end in zip(quad, (*quad[1:], quad[0])):
            dx, dy = end[0]-start[0], end[1]-start[1]
            length = hypot(dx, dy)
            if length == 0:
                continue
            normal_x, normal_y = -dy / length, dx / length
            first, second = ([normal_x*x + normal_y*y for x, y in box] for box in (left, right))
            if min(max(first), max(second)) - max(min(first), min(second)) <= tolerance:
                return False
    return True


def verify_pdf_text(page, text_type, mm_per_point):
    runs = sorted((obj.get_bounds(), obj.get_quad_points())
                  for obj in page.get_objects(filter=[text_type], max_depth=1))
    # A small allowance avoids flagging adjacent strokes from separately encoded glyph runs.
    tolerance = .56 / mm_per_point
    for i, (bounds, quad) in enumerate(runs):
        for other, other_quad in runs[i+1:]:
            if other[0] >= bounds[2] - tolerance:
                break
            if min(bounds[3], other[3]) - max(bounds[1], other[1]) <= tolerance:
                continue
            if overlapping_text(quad, other_quad, tolerance):
                x = (max(bounds[0], other[0]) + min(bounds[2], other[2])) * mm_per_point / 2
                y = (max(bounds[1], other[1]) + min(bounds[3], other[3])) * mm_per_point / 2
                raise WorkbenchError(f'PDF 打印后文字重叠，位于纸面 ({x:.1f}, {y:.1f}) mm。请移动标注或说明后重绘。')
    return len(runs)


def plotted_outline_segments(page, raw, origin, mm_per_point):
    from ctypes import byref, c_float, c_int
    from ezdxf.math import Vec2

    for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_PATH], max_depth=1):
        fill, stroke, width = c_int(), c_int(), c_float()
        matrix = obj.get_matrix()
        # The plotted continuous outline layer is nominally 0.50 mm. Ignore thin
        # dimension, hatch and center lines, even when they run along a missing edge.
        if not (raw.FPDFPath_GetDrawMode(obj.raw, byref(fill), byref(stroke)) and stroke.value
                and raw.FPDFPageObj_GetDashCount(obj.raw) == 0
                and raw.FPDFPageObj_GetStrokeWidth(obj.raw, byref(width))
                and .40 <= width.value * hypot(matrix.a, matrix.b) * mm_per_point <= .62):
            continue
        current = first = None
        for index in range(raw.FPDFPath_CountSegments(obj.raw)):
            segment = raw.FPDFPath_GetPathSegment(obj.raw, index)
            x, y = c_float(), c_float()
            require(raw.FPDFPathSegment_GetPoint(segment, byref(x), byref(y)), '无法回读 PDF 直线轮廓坐标。')
            point = (Vec2(matrix.on_point(x.value, y.value)) - origin) * mm_per_point
            kind = raw.FPDFPathSegment_GetType(segment)
            if kind == raw.FPDF_SEGMENT_MOVETO:
                first = point
            elif kind == raw.FPDF_SEGMENT_LINETO and current is not None:
                yield current, point
            if raw.FPDFPathSegment_GetClose(segment) and first is not None:
                yield point, first
            current = point


def verify_pdf_section_lines(page, raw, origin, mm_per_point, expected):
    from ezdxf.math import Vec2

    # AutoCAD rounds PDF coordinates and centers the 1:1 window on the media.
    tolerance = .12
    printed = tuple(plotted_outline_segments(page, raw, Vec2(origin), mm_per_point))
    missing = []
    line_count = 0
    for handle, (kind, _, vertices) in expected.items():
        if kind != 'LINE':
            continue
        line_count += 1
        start, end = map(Vec2, vertices)
        edge = end - start
        length = edge.magnitude
        if length <= tolerance:
            # Check both endpoints below, without letting the coverage allowance
            # accept a short edge with no matching path.
            if not any(min(dist(start, a) + dist(end, b), dist(start, b) + dist(end, a)) <= tolerance
                       and dist(a, b) >= length / 2 for a, b in printed):
                missing.append((handle, start))
            continue
        direction = edge / length
        intervals = sorted(tuple(sorted((direction.dot(a-start), direction.dot(b-start))))
                           for a, b in printed if max(abs(direction.det(a-start)),
                                                      abs(direction.det(b-start))) <= tolerance)
        covered = 0.
        for low, high in intervals:
            if low > covered + tolerance:
                break
            covered = max(covered, high)
        if covered == 0 or covered < length - tolerance:
            missing.append((handle, start))
    if missing:
        locations = '、'.join(f'{handle} ({point.x:.2f}, {point.y:.2f})' for handle, point in missing[:5])
        raise WorkbenchError(f'最终 PDF 缺少 {len(missing)} 条剖视可见实线，起点纸面坐标（mm） {locations}。'
                             '请核对 AutoCAD 轮廓和打印图层。')
    return line_count


def verify_pdf(path, paper, tolerance=.1, *, builtin_frame=False, template_border=None, section_outlines=None,
               part_linework=False):
    import pypdfium2 as pdfium

    mm_per_point = 25.4 / 72
    try:
        with pdfium.PdfDocument(path) as document:
            require(len(document) == 1, '成图 PDF 页数与单页图纸不一致。')
            with closing(document[0]) as page:
                x0, y0, x1, y1 = page.get_mediabox()
                size = ((x1-x0)*mm_per_point, (y1-y0)*mm_per_point)
                expected = (paper.width*1000, paper.height*1000)
                visible = tuple(value*mm_per_point for value in page.get_size())
                require(all(isclose(a,b,abs_tol=tolerance) for measured in (size, visible)
                            for a,b in zip(measured, expected)), 'PDF 页面尺寸或可见纸幅与 CAD 纸幅不一致。')
                result = {'media_box_mm': [round(value,3) for value in size]}
                if builtin_frame or template_border:
                    expected_frame = template_border or tuple(p*1000 for p in paper.border)
                    l, b, r, t = expected_frame
                    sides = ((l,b,r,b),(l,t,r,t),(l,b,l,t),(r,b,r,t))
                    found_sides = {}
                    for obj in page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_PATH]):
                        a,b,c,d = obj.get_bounds()
                        frame = ((a-x0)*mm_per_point, (b-y0)*mm_per_point,
                                 (c-x0)*mm_per_point, (d-y0)*mm_per_point)
                        # The path bounds include the plotted stroke and corner joins.
                        if all(isclose(got, want, abs_tol=.6) for got,want in zip(frame,expected_frame)):
                            result.update(plot_scale='1:1', frame_path_bounds_mm=[round(v, 3) for v in frame])
                            break
                        if template_border:
                            for index, side in enumerate(sides):
                                if all(isclose(got, want, abs_tol=.6) for got,want in zip(frame,side)):
                                    found_sides[index] = frame
                    if 'frame_path_bounds_mm' not in result and len(found_sides) == 4:
                        edges = found_sides.values()
                        result.update(plot_scale='1:1', frame_path_bounds_mm=[
                            round(fn(edge[i] for edge in edges),3) for i,fn in enumerate((min,min,max,max))])
                    require('frame_path_bounds_mm' in result, 'PDF 图框实际位置或尺度与 CAD 纸面不符。')
                if section_outlines:
                    result['section_lines_checked'] = verify_pdf_section_lines(
                        page, pdfium.raw, (x0, y0), mm_per_point, section_outlines)
                if part_linework:
                    from ctypes import byref, c_float, c_int

                    counts = Counter()
                    raw = pdfium.raw
                    for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_PATH], max_depth=1):
                        fill, stroke, width = c_int(), c_int(), c_float()
                        if (raw.FPDFPath_GetDrawMode(obj.raw, byref(fill), byref(stroke)) and stroke.value and
                                raw.FPDFPageObj_GetStrokeWidth(obj.raw, byref(width))):
                            matrix = obj.get_matrix()
                            plotted = width.value*hypot(matrix.a,matrix.b)*mm_per_point
                            if plotted > 0:
                                counts[round(plotted,3)] += 1
                    require(all(any(isclose(v, target, abs_tol=.025) for v in counts) for target in (.25,.50)),
                            'PDF 未打印出预设的粗轮廓与细标注线宽。')
                    result['stroke_widths_mm'] = dict(sorted(counts.items()))
                result['text_objects_checked'] = verify_pdf_text(page, pdfium.raw.FPDF_PAGEOBJ_TEXT, mm_per_point)
                return result
    except (ValueError, OSError, pdfium.PdfiumError) as error:
        raise WorkbenchError('无法独立解析成图 PDF。') from error


def normalize_autocad_pdf_metadata(path):
    """Repair the unmeasured XMP stream emitted by the AutoCAD plot driver."""
    data = path.read_bytes()
    pattern = re.compile(rb'(?m)^(\d+ \d+ obj\r?\n)<</Subtype/XML/Type/Metadata>>stream\r?\n'
                         rb'(\s*<rdf:RDF\b.*?</rdf:RDF>\r?\n)endstream(\r?\n)endobj', re.S)
    match = pattern.search(data)
    if match is None:
        return False
    prefix, xml, newline = match.groups()
    # Keep file offsets intact so the xref and startxref remain valid.
    compact = re.sub(rb'(?m)^[ \t]+', b'', xml)
    header = b'<</Subtype/XML/Type/Metadata/Length %d>>%sstream%s' % (len(compact), newline, newline)
    stream = prefix + header + compact + b'endstream' + newline
    space = len(match[0])-len(stream)-len(b'endobj')
    require(space >= 0, '无法修正 AutoCAD PDF 元数据流长度。')
    repaired = stream + b' '*space + b'endobj'
    path.write_bytes(data[:match.start()] + repaired + data[match.end():])
    return True


def dimension_label(text):
    return re.sub(r'%%c', 'Ø', text, flags=re.IGNORECASE)


def sheet_text_sample(model):
    from ezdxf import disassemble
    from ezdxf.lldxf.encoding import decode_dxf_unicode

    text = []
    for entity in disassemble.recursive_decompose(model):
        if entity.dxftype() in ('TEXT', 'MTEXT', 'ATTRIB'):
            text.append(decode_dxf_unicode(entity.plain_text()).strip()[:240])
            if len(text) == 60:
                break
    return text


def sheet_notes(model):
    from ezdxf import disassemble
    from ezdxf.lldxf.encoding import decode_dxf_unicode

    rows = []
    for entity in disassemble.recursive_decompose(model.query('TEXT MTEXT ATTRIB INSERT')):
        if entity.dxftype() in ('TEXT', 'MTEXT', 'ATTRIB'):
            value = decode_dxf_unicode(entity.plain_text()).strip()
            if value:
                rows.append({'text': value[:240], 'layer': entity.dxf.layer,
                             'at_mm': [round(v, 2) for v in tuple(entity.dxf.insert)[:2]]})
    return {'count': len(rows), 'items': rows[:60]}


def segment_key(a,b):
    return tuple(sorted(tuple(round(v,3) for v in (p[0],p[1])) for p in (a,b)))


def require_frame(lines, paper):
    x0,y0,x1,y1 = [p*1000 for p in paper.border]
    corners = [(x0,y0),(x1,y0),(x1,y1),(x0,y1)]
    expected = {segment_key(a,b) for a,b in zip(corners,corners[1:]+corners[:1])}
    require(expected.issubset({segment_key(a,b) for a,b in lines}), 'CAD 回读的图框坐标与纸幅和页边距不符。')


def verify_assembly_exchange(tables, notes, leaders, assembly):
    require(len(tables) == 1, '交换文件中的明细栏数量不符。')
    text, points = tables[0]
    rows = assembly['cells']
    verify_table_order(text, rows)
    require(points and all(isclose(a,b,abs_tol=.015) for a,b in zip(
        (min(p[0] for p in points), min(p[1] for p in points),
         max(p[0] for p in points), max(p[1] for p in points)),
        assembly['bom_bounds_mm'])), '交换文件的明细栏没有按排版边界放置。')
    expected = assembly['item_references']
    require(Counter(number for number,_,_ in notes) == Counter(expected.keys())
            and len(leaders) == len(expected), '交换文件的装配序号或引出线数量不符。')
    for number, insertion, circle_center in notes:
        item = expected[number]
        require(dist(circle_center, item['position_mm']) < 4 and sum(
            dist(start,item['attachment_mm']) < .02 and dist(end,insertion) < .02 for start,end in leaders) == 1,
            f'交换文件中序号 {number} 的位置或引出线端点不符。')
    return {'status': 'PASS', 'bom_rows': len(rows)-1, 'item_references': sorted(expected, key=int)}


def verify_table_order(text, rows):
    ordered = [value for value, _ in sorted(text, key=lambda t: (-round(t[1][1], 1), t[1][0]))]
    require(ordered == [cell for row in rows for cell in row], '交换文件的表格内容或顺序与原生图纸不符。')


def verify_hole_labels(notes, expected):
    if not expected:
        return
    tags = {tag for tag, _, _ in expected}
    actual = [(tag, point) for tag, point in notes if tag in tags]
    require(Counter(tag for tag, _ in actual) == Counter(tags)
            and all(any(name == tag and dist((x*1000, y*1000), point[:2]) <= 3.
                        for name, point in actual) for tag,x,y in expected),
            '交换图的孔号缺失、重复或与目标圆边位置不符。')


def dxf_assembly(doc, model, assembly, dim_layer=DIM_LAYER, *, coordinates=(), hole_labels=()):
    from ezdxf.lldxf.encoding import decode_dxf_unicode

    tables, notes = [], []
    for ref in model.query('INSERT'):
        if not ref.dxf.name.startswith(EDITABLE_BLOCKS):
            continue
        block = doc.blocks[ref.dxf.name]
        offset = ref.dxf.insert
        text = [(decode_dxf_unicode(e.plain_text()), e.dxf.insert) for e in block.query('MTEXT TEXT')]
        if block.name.startswith(TABLE_BLOCK):
            points = [p+offset for e in block.query('LINE') for p in (e.dxf.start,e.dxf.end)]
            tables.append((text, points))
        elif ref.dxf.layer == dim_layer:
            circles = list(block.query('CIRCLE'))
            require(len(text) == len(circles) == 1, 'DXF 序号缺少可编辑的数字或圆。')
            center = circles[0].dxf.center + offset
            notes.append((text[0][0], (offset.x, offset.y), (center.x, center.y)))
    leaders = [(tuple(e.vertices[0])[:2],tuple(e.vertices[-1])[:2]) for e in model.query('LEADER')
               if e.dxf.layer == dim_layer and e.dxf.get('has_arrowhead', 1) and len(e.vertices) >= 2]
    if coordinates:
        require(len(tables) == 1, 'DXF 孔位表数量不符。')
        verify_table_order(tables[0][0], coordinates)
        verify_hole_labels([(decode_dxf_unicode(e.plain_text()).strip(), tuple(e.dxf.insert))
                            for e in model.query('MTEXT TEXT')], hole_labels)
        return None
    return verify_assembly_exchange(tables, notes, leaders, assembly)


def dwg_assembly(db, assembly, dim_layer=DIM_LAYER, *, coordinates=(), hole_labels=()):
    from ezdxf.lldxf.encoding import decode_dxf_unicode
    from ezdxf.tools.text import plain_mtext

    tables, notes, leaders, texts = [], [], [], []
    blocks = db.invoke('Blocks')
    for e in db.invoke('ModelSpace'):
        kind = e.invoke('ObjectName')
        if hole_labels and kind in ('AcDbMText','AcDbText'):
            texts.append((decode_dxf_unicode(plain_mtext(e.invoke('TextString'))).strip(), e.invoke('InsertionPoint')))
        if kind == 'AcDbLeader' and e.invoke('Layer') == dim_layer:
            points = e.invoke('Coordinates')
            require(len(points) >= 6, 'DWG 引出线缺少端点。')
            leaders.append((points[:2],points[-3:-1]))
        if kind != 'AcDbBlockReference':
            continue
        name = e.invoke('Name')
        if not name.startswith(EDITABLE_BLOCKS):
            continue
        x,y,_ = e.invoke('InsertionPoint')
        table = name.startswith(TABLE_BLOCK)
        text, points, circles = [], [], []
        for entity in blocks.invoke('Item', name):
            kind = entity.invoke('ObjectName')
            if kind in ('AcDbMText','AcDbText'):
                text.append((decode_dxf_unicode(plain_mtext(entity.invoke('TextString'))), entity.invoke('InsertionPoint')))
            elif table and kind == 'AcDbLine':
                points.extend((a+x,b+y) for a,b,_ in (entity.invoke('StartPoint'), entity.invoke('EndPoint')))
            elif not table and kind == 'AcDbCircle':
                a,b,_ = entity.invoke('Center')
                circles.append((a+x,b+y))
        if table:
            tables.append((text,points))
        elif e.invoke('Layer') == dim_layer:
            require(len(text) == len(circles) == 1, 'DWG 序号缺少可编辑的数字或圆。')
            notes.append((text[0][0], (x,y), circles[0]))
    if coordinates:
        require(len(tables) == 1, 'DWG 孔位表数量不符。')
        verify_table_order(tables[0][0], coordinates)
        verify_hole_labels(texts, hole_labels)
        return None
    return verify_assembly_exchange(tables, notes, leaders, assembly)


def projection_curve_signature(entity):
    from ezdxf.path import make_path

    path = make_path(entity)
    return (entity.dxftype(), tuple(type(command).__name__ for command in path),
            tuple(tuple(round(v, 4) for v in vertex) for vertex in path.control_vertices()))


def verify_section_outlines(model, expected, layer):
    outlines = {edge.dxf.handle: edge for edge in model if edge.dxf.layer == layer}
    for handle, signature in expected.items():
        edge = outlines.get(handle)
        require(edge is not None and edge.dxftype() in EDGE_TYPES
                and projection_curve_signature(edge) == signature,
                f'剖视可见轮廓 {handle} 在 CAD 交换后缺失或改变。')


def normalized_dxf(raw, output, views, dimensions, paper, coordinates, assembly=None, section=None, *, hole_labels=(),
                   nominal_plate=False, section_view=None):
    import ezdxf
    from ezdxf import bbox

    doc = ezdxf.readfile(raw)
    require(doc.units == 4 and OUTLINE in doc.layers, 'DXF 不是可核对的毫米制工程图。')
    model = doc.modelspace()
    layer = doc.layers.get(OUTLINE)
    require(layer.dxf.lineweight == 50 and layer.dxf.linetype.casefold() == 'continuous',
            '轮廓图层线宽或线型不正确。')
    bounds = [[p*1000 for p in v['bounds_m']] for v in views]
    counts = [0] * len(views)
    outlines = [[] for _ in views]
    section_outlines = {}
    section_name = section['name'] if section else section_view
    for edge in model:
        if not (edge.dxftype() in EDGE_TYPES and edge.dxf.layer == '0' and edge.dxf.get('lineweight') == 50
                and edge.dxf.get('linetype','').casefold() == 'continuous'):
            continue
        box = bbox.extents((edge,), fast=False)
        require(box.has_data, '无法复核一条导出的轮廓。')
        a,b = box.extmin,box.extmax
        owners = [i for i,v in enumerate(bounds) if v[0]-.1 <= a.x <= b.x <= v[2]+.1
                  and v[1]-.1 <= a.y <= b.y <= v[3]+.1]
        require(len(owners) == 1, 'DXF 轮廓超出视图范围，或导出比例与原生图纸不一致。')
        counts[owners[0]] += 1
        outlines[owners[0]].append((a.x,a.y,b.x,b.y))
        if views[owners[0]]['name'] == section_name:
            section_outlines[edge.dxf.handle] = projection_curve_signature(edge)
        edge.dxf.layer = OUTLINE
        edge.dxf.lineweight = -1
        edge.dxf.linetype = 'BYLAYER'
    require(all(counts), 'DXF 至少有一个视图未找到轮廓。')
    if section:
        from bore_drafting import verify_exchange_section
        verify_exchange_section(model, section, normalize=True)
    font = apply_dxf_font(doc)
    doc.saveas(output)
    check = ezdxf.readfile(output)
    audit = check.audit()
    require(not audit.errors and not audit.fixes, 'DXF 有结构错误或需要修复。')
    model = check.modelspace()
    if section:
        verify_exchange_section(model, section)
    if section_name:
        require(section_outlines, '原生剖视没有可核对的连续可见轮廓。')
        verify_section_outlines(model, section_outlines, OUTLINE)
    require(sum(e.dxf.layer == OUTLINE for e in model) == sum(counts), 'DXF 轮廓分层回读不符。')
    require_frame([(e.dxf.start,e.dxf.end) for e in model.query('LINE') if e.dxf.layer == FRAME], paper)
    require(sum(e.dxf.layer == SYMBOL for e in model.query('CIRCLE')) == 2
            and sum(e.dxf.layer == SYMBOL for e in model.query('LINE')) == 4
            and sum(e.dxf.layer == AXIS for e in model.query('LINE')) == 2, 'DXF 投影符号不完整。')
    if font:
        require(check.styles.get(CAD_FONT).dxf.font.lower() == font
                and all(e.dxf.style == CAD_FONT for e in model.query('MTEXT')), 'DXF 文字样式回读失败。')
    if coordinates:
        dxf_assembly(check, model, None, coordinates=coordinates, hole_labels=hole_labels)
    expected = sorted((kind, mm * next(v['scale'] for v in views if v['name'] == name), mm, quantity)
                      for name,kind,mm,quantity in dimensions)
    result = []
    for d in model.query('DIMENSION'):
        label = d.dxf.get('text','')
        require(d.dxf.layer == DIM_LAYER and '(' not in label and ')' not in label, 'DXF 尺寸的图层或括号状态不符。')
        kind = 'diameter' if d.dimtype == 3 else 'linear'
        require(d.dimtype in (0,1,3), 'DXF 标注类型超出已验证范围。')
        measure = float(d.get_measurement())
        label = dimension_label(label)
        qty = re.search(r'(\d+)\s*[×xX]',label)
        quantity = int(qty[1]) if qty else 1
        if not label or '<>' in label:
            value = measure * d.override().get('dimlfac',1.)
        else:
            digits = re.findall(r'\d+(?:\.\d+)?', label.split('深', 1)[0])
            require(bool(digits), f'DXF 尺寸显示值无法解析：{label}')
            value = float(digits[-1])
        position = tuple(float(v) for v in d.dxf.text_midpoint)
        result.append((kind,measure,value,quantity,label,position))
    result.sort()
    require(len(result) == len(expected), 'DXF 与原生图纸的尺寸数量不一致。')
    for (kind,measure,value,qty,label,position),(k,m,v,q) in zip(result,expected):
        require(kind == k and qty == q and isclose(measure,m,abs_tol=.003)
                and isclose(value,v,abs_tol=.006), f'DXF 尺寸 {label} 的类型、数量、比例或数值与模型不一致。')
    boxes = [[round(op(row[k] for row in view),6) for k,op in enumerate((min,min,max,max))]
             for view in outlines]
    if nominal_plate:
        from sheet_planning import SheetDoesNotFit
        visited = []
        for dimension in model.query('DIMENSION'):
            letters = [e for e in dimension.virtual_entities() if e.dxftype() in ('TEXT', 'MTEXT')]
            text_box = bbox.extents(letters, fast=False)
            if not text_box.has_data:
                raise SheetDoesNotFit('板件尺寸缺少可核对的标注文字。')
            a, b = text_box.extmin, text_box.extmax
            if any(min(b.x, x1) >= max(a.x, x0) and min(b.y, y1) >= max(a.y, y0) for x0,y0,x1,y1 in boxes):
                raise SheetDoesNotFit(f'板件尺寸 {dimension.dxf.get("text", "")} 的文字进入投影轮廓。')
            if any(min(b.x, x1) >= max(a.x, x0) and min(b.y, y1) >= max(a.y, y0) for x0,y0,x1,y1 in visited):
                raise SheetDoesNotFit('板件尺寸文字相互重叠。')
            visited.append((a.x, a.y, b.x, b.y))
    assembly_check = None
    if assembly:
        try:
            assembly_check = dxf_assembly(check, model, assembly)
        except WorkbenchError as error:
            raise AssemblyExchangeError(str(error)) from error
    return {'units_code': check.units, 'sheet_mm': [paper.width*1000,paper.height*1000],
            'entities': dict(Counter(e.dxftype() for e in model)), 'audit_errors': len(audit.errors),
            'outlines_by_view': counts, 'outline_bounds_mm': boxes, 'exchange_dimensions': result, 'text_font': font,
            'section_outlines': section_outlines,
            'sheet_text_sample': sheet_text_sample(model), 'sheet_notes': sheet_notes(model),
            'assembly_annotations': assembly_check,
            'layers': {name: [check.layers.get(name).dxf.lineweight,check.layers.get(name).dxf.linetype]
                       for name in (OUTLINE,DIM_LAYER,TEXT_LAYER,FRAME,GRID,SYMBOL,AXIS,'中心线层','虚线层')}}


def normalized_dwg(raw, output, expected_outlines, expected_dimensions, paper, assembly=None, coordinates=(), *, hole_labels=()):
    try:
        app = running_app('AutoCAD')
    except WorkbenchError as exc:
        raw.replace(output)
        return {'status': 'NOT_EVALUATED', 'reason': str(exc)}
    version = str(app.invoke('Version'))

    staged = raw.with_name('checked.dwg')
    db = objectdbx(app, raw)
    layer = db.invoke('Layers').invoke('Item', OUTLINE)
    require(layer.invoke('Lineweight') == 50 and layer.invoke('Linetype').casefold() == 'continuous',
            'DWG 的轮廓图层定义与 DXF 不符。')
    count = 0
    for entity in db.invoke('ModelSpace'):
        if (entity.invoke('Layer') == '0' and entity.invoke('ObjectName') in DWG_TYPES
                and entity.invoke('Lineweight') == 50 and entity.invoke('Linetype').casefold() == 'continuous'):
            entity.put('Layer', OUTLINE)
            entity.put('Lineweight', -1)
            entity.put('Linetype', 'ByLayer')
            count += 1
    require(count == expected_outlines, 'DWG 与 DXF 的轮廓实体数量不一致。')
    font = apply_dwg_font(db)
    db.invoke('SaveAs', str(staged), returns=False)
    entity = None
    del layer, db
    # Copy the exact saved bytes before ObjectDBX opens the readback copy and locks it.
    for delay in (0, .15, .4, .8, None):
        try:
            copyfile(staged, output)
            break
        except OSError as err:
            if delay is None or getattr(err, 'winerror', None) not in (32, 33):
                raise
            sleep(delay)
    check = objectdbx(app, staged)
    if font:
        saved_font = check.invoke('TextStyles').invoke('Item', CAD_FONT).invoke('FontFile')
        require(Path(saved_font).name.casefold() == font, 'DWG 中文字库保存后不一致。')
    outline, total = 0, 0
    dims, frame = [], []
    symbol = Counter()
    for entity in check.invoke('ModelSpace'):
        total += 1
        name = entity.invoke('Layer')
        kind = entity.invoke('ObjectName')
        if name == OUTLINE:
            require(entity.invoke('Lineweight') == -1 and entity.invoke('Linetype').casefold() == 'bylayer',
                    'DWG 的轮廓未继承所属图层线型和线宽。')
            outline += 1
        elif name == DIM_LAYER and 'Dimension' in kind:
            # ObjectDBX cannot evaluate Measurement on these exported dimension proxies.
            # Compare native type, annotation anchor and text override with the measured DXF.
            dims.append(('diameter' if 'Diametric' in kind else 'linear',
                         dimension_label(entity.invoke('TextOverride')), entity.invoke('TextPosition')))
        elif name == FRAME and kind == 'AcDbLine':
            frame.append((entity.invoke('StartPoint'), entity.invoke('EndPoint')))
        elif name in (SYMBOL, AXIS):
            symbol[(name,kind)] += 1
    require_frame(frame,paper)
    require(symbol == Counter({(SYMBOL,'AcDbLine'):4,(SYMBOL,'AcDbCircle'):2,(AXIS,'AcDbLine'):2}),
            'DWG 投影符号不完整。')
    require(outline == count and len(dims) == len(expected_dimensions), 'DWG 重新打开后轮廓或尺寸数量不一致。')
    for kind,_,_,_,label,position in expected_dimensions:
        match = next((j for j,(k,txt,pt) in enumerate(dims) if k == kind and txt == label
                      and all(isclose(a,b,abs_tol=.003) for a,b in zip(pt,position))), None)
        require(match is not None, 'DWG 尺寸类型、位置或文本与 DXF 不符。')
        dims.pop(match)
    assembly_check = dwg_assembly(check, assembly) if assembly else None
    if coordinates:
        dwg_assembly(check, None, coordinates=coordinates, hole_labels=hole_labels)
    return {'status': 'PASS', 'outlines': outline, 'reference_dimension_count': len(expected_dimensions), 'text_font': font,
            'model_space_entities': total, 'backend': f'AutoCAD {version} ObjectDBX',
            'assembly_annotations': assembly_check}
