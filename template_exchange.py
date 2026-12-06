"""Put verified SolidWorks sheet geometry into a local DWG frame and plot the same CAD sheet."""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager, suppress
from math import degrees, dist, isclose, pi
from shutil import copyfile

import ezdxf
from ezdxf import disassemble, xref
from ezdxf.enums import TextEntityAlignment
from ezdxf.lldxf.encoding import decode_dxf_unicode
import pythoncom
import pywintypes
from win32com.client import VARIANT

from cad_sources import autocad_exchange_format, objectdbx, running_app
from connections import WorkbenchError
from drafting_exchange import (CAD_FONT, EDGE_TYPES, OUTLINE, TABLE_BLOCK, dimension_label,
                               dxf_assembly, dwg_assembly, normalize_autocad_pdf_metadata, sheet_notes, sheet_text_sample,
                               verify_pdf, verify_section_outlines)
from drawing_format import AXIS, DIM_LAYER, FRAME, GRID, SYMBOL, TEXT_LAYER, TITLE_TEXT, short_name
from drawing_templates import inspect_frame, load_exchange, open_private, paper_size, rectangle, within
from native_sw import require, same_path

TARGET_DIM = '7标注层'
TARGET_TEXT = '6文字层'
TARGET_OUTLINE = '1轮廓实线层'
TARGET_CENTER = '3中心线层'
CUT_LINE = '剖切位置层'
CUT_DASH = '剖切细线层'
CUT_ARROW = '剖切箭头层'
LINEWORK_TYPES = EDGE_TYPES | {'HATCH','SOLID','INSERT','POINT','TEXT','MTEXT','DIMENSION','LEADER'}
LAYERS = {
    TARGET_OUTLINE: ('Continuous', 50, 7),
    '2细线层': ('Continuous', 25, 4),
    TARGET_CENTER: ('CENTER2', 25, 1),
    '4虚线层': ('DASHED2', 25, 6),
    '5剖面线层': ('Continuous', 25, 2),
    TARGET_TEXT: ('Continuous', 25, 3),
    TARGET_DIM: ('Continuous', 25, 4),
    '8符号标注层': ('Continuous', 25, 31),
    '9双点划线层': ('PHANTOM4', 25, 6),
    '轮廓虚线层': ('DASHED2', 25, 7),
    CUT_LINE: ('Continuous', 50, 7),
    CUT_DASH: ('DASHED2', 25, 7),
    CUT_ARROW: ('Continuous', 25, 7),
    '断面轮廓层': ('Continuous', 50, 7),
    '细节标注层': ('Continuous', 25, 7),
    FRAME: ('Continuous', 35, 7),
    GRID: ('Continuous', 25, 7),
    TITLE_TEXT: ('Continuous', 25, 7),
    SYMBOL: ('Continuous', 25, 7),
    AXIS: ('CENTER2', 25, 7),
}
PATTERNS = {'CENTER2': [28.575, 19.05, -3.175, 3.175, -3.175],
            'DASHED2': [9.525, 6.35, -3.175],
            'PHANTOM4': [15.875, 7.9375, -1.5875, 1.5875, -1.5875, 1.5875, -1.5875]}
ROLES = {OUTLINE: TARGET_OUTLINE, '细线层': '2细线层', '中心线层': '3中心线层', '虚线层': '4虚线层',
         '剖面线层': '5剖面线层', TEXT_LAYER: TARGET_TEXT, DIM_LAYER: TARGET_DIM, '符号标注层': '8符号标注层',
         '双点划线层': '9双点划线层', '轮廓虚线层': '轮廓虚线层'}
BUILTIN_FRAME = {FRAME, GRID, SYMBOL, AXIS, TITLE_TEXT}
DIM_STYLE = {'dimltype': 'ByLayer', 'dimltex1': 'ByLayer', 'dimltex2': 'ByLayer', 'dimlwd': -1, 'dimlwe': -1}


def apply_layers(doc, template):
    for name, pattern in PATTERNS.items():
        if name not in doc.linetypes:
            doc.linetypes.new(name, dxfattribs={'description': name, 'pattern': pattern})
        # Use literal AutoCAD metric dash sequences, even if a template redefined the names.
        doc.linetypes.get(name).setup_pattern(pattern)
    for name, (linetype, weight, fallback) in LAYERS.items():
        color = abs(template.layers.get(name).dxf.color) if name in template.layers else fallback
        layer = doc.layers.get(name) if name in doc.layers else doc.layers.new(name)
        layer.dxf.color = color
        layer.dxf.lineweight = weight
        layer.dxf.linetype = linetype
        layer.dxf.plot = 1
        layer.on()
        layer.thaw()


def by_layer(entity, name):
    entity.dxf.layer = name
    entity.dxf.linetype = 'ByLayer'
    entity.dxf.lineweight = -1
    entity.dxf.color = 256
    entity.dxf.discard('true_color')


def strip_builtin_sheet(model):
    for entity in list(model):
        if entity.dxf.layer in BUILTIN_FRAME or (
                entity.dxf.layer in (TEXT_LAYER, TARGET_TEXT) and title_label(entity) == '审阅图'):
            model.delete_entity(entity)


def normalize_generated(doc, keep_frame=False, *, part_linework=False):
    model = doc.modelspace()
    if not keep_frame:
        strip_builtin_sheet(model)
    cut_start_points = {tuple(e.dxf.start) for e in model.query('LINE')
                        if e.dxf.layer == '0' and e.dxf.get('lineweight') == 18 and
                        e.dxf.get('linetype', '').casefold() == 'continuous'} if part_linework else set()
    for e in model:
        if e.dxftype() == 'INSERT' and e.dxf.name.startswith(TABLE_BLOCK):
            by_layer(e, TARGET_DIM)
    for block in doc.blocks:
        for e in block:
            kind = e.dxftype()
            if kind == 'MTEXT':
                e.text = decode_dxf_unicode(e.text)
            elif kind == 'TEXT':
                e.dxf.text = decode_dxf_unicode(e.dxf.text)
            if kind in ('DIMENSION', 'LEADER', 'MULTILEADER', 'MLEADER'):
                by_layer(e, TARGET_DIM)
                if kind == 'DIMENSION':
                    override = e.override()
                    override.update(DIM_STYLE)
                    override.commit()
            elif kind == 'HATCH':
                # Keep the filled arrowheads inside anonymous dimension graphics.
                by_layer(e, TARGET_DIM if e.dxf.layer == DIM_LAYER else '5剖面线层')
            elif e.dxf.layer in ROLES:
                by_layer(e, ROLES[e.dxf.layer])
            elif part_linework and e.dxf.layer == '0' and e.dxftype() in (*EDGE_TYPES, 'POINT', 'SOLID', 'TEXT', 'MTEXT'):
                style = e.dxf.get('linetype', 'ByLayer').casefold()
                weight = e.dxf.get('lineweight', -1)
                if kind in ('TEXT', 'MTEXT'):
                    layer = TARGET_TEXT
                elif style.startswith('center'):
                    layer = TARGET_CENTER
                elif style.startswith(('hidden','dashed')):
                    cut = (block.block_record_handle == model.block_record_handle and kind == 'LINE' and weight == 18 and
                           tuple(e.dxf.start) in cut_start_points)
                    layer = CUT_DASH if cut else '4虚线层'
                elif style.startswith('phantom'):
                    layer = '9双点划线层'
                elif kind == 'SOLID' and weight == 18:
                    layer = CUT_ARROW
                elif kind == 'LINE' and weight == 18:
                    layer = CUT_LINE
                else:
                    layer = TARGET_OUTLINE if weight == 50 else '2细线层'
                by_layer(e, layer)
        if block.name.startswith(TABLE_BLOCK):
            for e in block.query('LINE TEXT MTEXT'):
                by_layer(e, TARGET_DIM)
    if part_linework:
        for e in model.query('MTEXT'):
            if title_label(e) == 'A-A' and e.dxf.layer == TARGET_CENTER:
                by_layer(e, TARGET_TEXT)
    for style in doc.dimstyles:
        style.update_dxf_attribs(DIM_STYLE)


def verify_part_linework(doc, db, frame_handles):
    from ezdxf.lldxf import const

    native_layers = db.invoke('Layers')
    for name, (style, weight, _) in LAYERS.items():
        dxf_layer = doc.layers.get(name)
        dwg_layer = native_layers.invoke('Item', name)
        require(dxf_layer.dxf.linetype.casefold() == dwg_layer.invoke('Linetype').casefold() == style.casefold()
                and dxf_layer.dxf.lineweight == dwg_layer.invoke('Lineweight') == weight,
                f'图层 {name} 的 DWG/DXF 线型或线宽与预设不符。')
    for name, pattern in PATTERNS.items():
        tags = doc.linetypes.get(name).pattern_tags.tags
        actual = [tag.value for tag in tags if tag.code == 49]
        require(len(actual) == len(pattern)-1 and all(isclose(v,w,abs_tol=1e-6) for v,w in zip(actual,pattern[1:])),
                f'DXF 线型 {name} 的节距不符合预设。')
    by_layer_counts = Counter()
    imported = set(frame_handles)
    for entity in doc.modelspace():
        if entity.dxf.handle in imported or entity.dxftype() not in LINEWORK_TYPES:
            continue
        layer = entity.dxf.layer
        h = entity.dxf.handle
        require(layer in LAYERS and entity.dxf.get('lineweight', -1) == const.LINEWEIGHT_BYLAYER and
                entity.dxf.get('linetype', 'ByLayer').casefold() == 'bylayer',
                f'DXF 图元 {h} 的线型或线宽未继承预设图层。')
        native = db.invoke('HandleToObject', h)
        require(native.invoke('Layer') == layer and native.invoke('Linetype').casefold() == 'bylayer' and
                native.invoke('Lineweight') == const.LINEWEIGHT_BYLAYER,
                f'DWG 图元 {h} 的线型或线宽未继承预设图层。')
        if entity.dxftype() == 'DIMENSION':
            children = [part for part in entity.virtual_entities() if part.dxftype() != 'POINT']
        elif entity.dxftype() == 'INSERT':
            children = list(doc.blocks.get(entity.dxf.name))
        else:
            children = []
        mismatch = next((part for part in children if part.dxf.layer not in (layer,'0') or
                         part.dxf.get('linetype', 'ByLayer').casefold() != 'bylayer' or part.dxf.get('lineweight', -1) != -1), None)
        require(mismatch is None, f'DXF 图元 {h} 的尺寸或符号子图元未继承预设。' if mismatch is None else
                f'DXF 图元 {h} 的 {mismatch.dxftype()} 子图元未继承预设：{mismatch.dxf.layer}，'
                f'{mismatch.dxf.get("linetype", "ByLayer")}，{mismatch.dxf.get("lineweight", -1)}。')
        by_layer_counts[layer] += 1
    return dict(by_layer_counts)


def title_label(e):
    if e.dxftype() == 'MTEXT':
        return decode_dxf_unicode(e.plain_text()).strip()
    if e.dxftype() in ('TEXT', 'ATTRIB'):
        return decode_dxf_unicode(e.dxf.text).strip()
    return ''


def template_label_counts(entities):
    return Counter(label for e in disassemble.recursive_decompose(entities) if (label := title_label(e)))


def template_linework_bounds(entities):
    return Counter((e.dxftype(), tuple(round(v, 2) for v in bounds))
                   for e in disassemble.recursive_decompose(entities)
                   if e.dxftype() in ('LINE', 'LWPOLYLINE', 'POLYLINE') and (bounds := rectangle([e])))


def scale_cell(entities):
    parts = list(disassemble.recursive_decompose(entities))
    labels = [e for e in parts if title_label(e) == '比例']
    if len(labels) != 1:
        return None
    label = rectangle(labels)
    if label is None:
        return None
    y = (label[1] + label[3]) / 2
    edges = [rectangle([e]) for e in parts if e.dxftype() == 'LINE']
    cols = sorted({round((x0+x1)/2, 2) for x0,y0,x1,y1 in edges
                   if x1-x0 < .8 and y0 < y < y1 and label[2]-.5 < x0 < label[2]+45})
    # Repeated grid strokes must not be mistaken for the two sides of a cell.
    cols = [x for i, x in enumerate(cols) if i == 0 or x-cols[i-1] > 2]
    if len(cols) < 2 or not 8 <= cols[1]-cols[0] <= 34:
        return None
    x = (cols[0]+cols[1]) / 2
    rows = sorted({round((y0+y1)/2, 2) for x0,y0,x1,y1 in edges if y1-y0 < .8 and x0 <= x <= x1})
    bottom, top = max((v for v in rows if v < y), default=-999), min((v for v in rows if v > y), default=999)
    if not 4.5 <= top-bottom <= 14:
        return None
    values = []
    for part in parts:
        if value := title_label(part):
            b = rectangle([part])
            if b and cols[0] < (b[0]+b[2])/2 < cols[1] and bottom < (b[1]+b[3])/2 < top:
                values.append(value)
    return (x, (bottom+top)/2), values


def part_name_cell(entities):
    # This template layout has a name cell to the left of the stacked class and student fields.
    parts = list(disassemble.recursive_decompose(entities))
    labels = {label: [e for e in parts if title_label(e) == label] for label in ('班级', '学号')}
    if any(len(matches) != 1 for matches in labels.values()):
        return None
    upper, lower = (rectangle(matches) for matches in labels.values())
    if not upper or not lower or abs(upper[0]-lower[0]) > 2 or not 5 < upper[1]-lower[1] < 13:
        return None
    lines = [b for e in parts if e.dxftype() == 'LINE' and (b := rectangle([e]))]
    vertical = [b for b in lines if b[2]-b[0] < .4 and b[1] < lower[1] and b[3] > upper[3]]
    right = max((b[0] for b in vertical if upper[0]-5 < b[0] < upper[0]), default=None)
    if right is None:
        return None
    left = max((b[0] for b in vertical if 28 <= right-b[0] <= 100), default=None)
    if left is None or any(left+.5 < b[0] < right-.5 for b in vertical):
        return None
    rows = [sum(b[1::2])/2 for b in lines if b[3]-b[1] < .4 and b[0] <= left+.5 and b[2] >= right-.5]
    bottom = max((y for y in rows if y < lower[1]), default=-999)
    top = min((y for y in rows if y > upper[3]), default=999)
    if not 12 <= top-bottom <= 25:
        return None
    box = (left, bottom, right, top)
    if any(b[0] < right-.5 and b[2] > left+.5 and b[1] < top-.5 and b[3] > bottom+.5
           for e in parts if title_label(e) and (b := rectangle([e]))):
        return None
    if any(b[0] < right-.5 and b[2] > left+.5 and b[1] < top-.5 and b[3] > bottom+.5 for b in lines):
        return None
    return box


def add_title_fields(model, imported, scale, *, layer=TARGET_TEXT, part_name=None):
    imported = list(imported)
    cell = scale_cell(imported)
    fields = {'scale_cell_filled': False, 'scale_cell_verified': False, 'known_scale': scale,
              '_template_labels': template_label_counts(imported),
              '_template_linework': template_linework_bounds(imported)}
    style = CAD_FONT if CAD_FONT in model.doc.styles else 'Standard'
    if part_name and (box := part_name_cell(imported)):
        left, bottom, right, top = box
        text = short_name(part_name, int((right-left-6)/4))
        entity = model.add_text(text, dxfattribs={'layer': layer, 'style': style, 'height': 4.0}).set_placement(
            ((left+right)/2, (bottom+top)/2), align=TextEntityAlignment.MIDDLE_CENTER)
        fields.update(part_name=text, part_name_handle=entity.dxf.handle, part_name_cell=box)
    if cell is None:
        return fields
    at, values = cell
    if values:
        require(values == [scale], '图框比例栏已有与实际图纸比例不一致的内容。请清空比例栏或使用匹配比例。')
        return {**fields, 'scale_cell_verified': True}
    entity = model.add_text(scale, dxfattribs={'layer': layer, 'style': style, 'height': 3.0}).set_placement(
        at, align=TextEntityAlignment.MIDDLE_CENTER)
    return {**fields, 'scale_cell_filled': True, 'scale_cell_verified': True, 'scale_handle': entity.dxf.handle}


def verify_title_fields(model, frame_handles, fields):
    handles = set(frame_handles)
    original = [e for e in model if e.dxf.handle in handles]
    require(len(original) == len(handles) and template_label_counts(original) == fields['_template_labels'],
            '成图回读的预设图签文字缺失、重复或改变。')
    require(template_linework_bounds(original) == fields['_template_linework'],
            '成图回读的预设边框或图签格线发生变化。')
    if handle := fields.get('part_name_handle'):
        text = model.doc.entitydb.get(handle)
        require(text is not None and title_label(text) == fields['part_name'] and
                within(rectangle([text]), fields['part_name_cell'], 0.), '图签零件名称或位置回读不符。')
    if not fields['scale_cell_verified']:
        return
    if handle := fields.get('scale_handle'):
        original.extend(e for e in model if e.dxf.handle == handle)
    cell = scale_cell(original)
    require(cell is not None and cell[1] == [fields['known_scale']], '图签比例与成图实际比例不一致。')


def verify_artwork(model, frame):
    for e in disassemble.recursive_decompose(model):
        b = rectangle([e])
        if not b:
            continue
        if not within(b, frame.inner, 1.0):
            raise WorkbenchError(f'图元 {e.dxftype()} 超出模板内框。请换用留白更多的同纸幅模板。')
        if frame.reserved and all(b[i] < frame.reserved[i+2]-.5 and b[i+2] > frame.reserved[i]+.5 for i in (0,1)):
            raise WorkbenchError('出图内容与模板标题栏重叠。请换用标题栏更紧凑的同纸幅模板。')


def import_frame(doc, template, frame):
    model = doc.modelspace()
    verify_artwork(model, frame)
    labels = template_label_counts(template.modelspace())
    dx, dy = frame.placement
    # These two-character labels are a single line in their title cells; avoid AutoCAD font substitution reflow.
    short_labels = {'制图', '校核', '审核', '班级', '学号', '比例', '图号'}
    for block in template.blocks:
        for e in block.query('MTEXT'):
            if title_label(e) in short_labels:
                e.dxf.width = 0
    for e in template.modelspace():
        try:
            e.translate(dx, dy, 0.)
        except (AttributeError, TypeError, NotImplementedError) as err:
            raise WorkbenchError(f'模板图元 {e.dxftype()} 无法平移到纸幅。') from err
    old = {e.dxf.handle for e in model}
    transfer = xref.Loader(template, doc, conflict_policy=xref.ConflictPolicy.NUM_PREFIX)
    transfer.load_modelspace()
    transfer.execute()
    imported = [e for e in model if e.dxf.handle not in old]
    require(len(imported) == frame.entities, '模板图元未完整复制到成图。')
    require(template_label_counts(imported) == labels, '预设图签文字未完整复制到成图。')
    require(template_linework_bounds(imported) == template_linework_bounds(template.modelspace()),
            '预设边框或图签格线在导入时发生变化。')
    return imported


def compose(normalized, exchange, path, paper, scale, *, part_name=None, part_linework=False):
    doc, template = load_exchange(normalized), load_exchange(exchange)
    frame = inspect_frame(template, paper)
    normalize_generated(doc, part_linework=part_linework)
    model = doc.modelspace()
    imported = import_frame(doc, template, frame)
    apply_layers(doc, template)
    fields = add_title_fields(model, imported, scale, part_name=part_name)
    require(not doc.audit().errors, '自定义模板图纸未通过 DXF 结构检查。')
    doc.saveas(path)
    return frame, fields, Counter(e.dxftype() for e in model), [e.dxf.handle for e in imported]


def section_label(row):
    # GB/T 4458.4 nominal dimension label (no reference parentheses unless explicitly marked reference=True).
    if row.get('override'):
        return str(row['override'])
    label = '%%c<>' if row['kind'] == 'diameter_between' else '<>'
    return '(' + label + ')' if row.get('reference') else label


def check_native_dimension(ent, row):
    kind, layer = ent.invoke('ObjectName'), ent.invoke('Layer')
    angle = row['kind'] == 'angle'
    measured = ent.invoke('Measurement')
    factor = None if angle else ent.invoke('LinearScaleFactor')
    label = dimension_label(ent.invoke('TextOverride'))
    # AutoCAD ActiveX Measurement includes DIMLFAC; DXF definition points stay in paper units.
    expected_kind = {'diameter': 'AcDbDiametricDimension', 'radius': 'AcDbRadialDimension',
                     'horizontal': 'AcDbRotatedDimension', 'vertical': 'AcDbRotatedDimension',
                     'angle': 'AcDb3PointAngularDimension'}.get(
                         row['kind'], 'AcDbAlignedDimension')
    if angle:
        measured = degrees(measured)
    expected = row['degrees'] if angle else row['mm']
    units = '°' if angle else ' mm'
    require(kind == expected_kind and layer == TARGET_DIM and isclose(measured, expected, abs_tol=.003)
            and (angle or isclose(factor, 1./row['scale'], abs_tol=1e-7))
            and label == dimension_label(section_label(row)),
            f'AutoCAD 剖视标注回读不符：{kind}，{layer}，测量 {measured:g}，比例系数 {factor}，'
            f'文字 {label!r}；源模型尺寸 {expected:g}{units}。')
    return measured


def add_cad_dimensions(document, section, supplemental=(), extras=None):
    layer = document.invoke('Layers').invoke('Item', TARGET_DIM)
    require(layer.invoke('Linetype').casefold() == 'continuous' and layer.invoke('Lineweight') == 25
            and document.invoke('GetVariable', 'INSUNITS') == 4, '标注前检查毫米和细实线层失败。')
    from bore_drafting import dimension_intents
    model = document.invoke('ModelSpace')
    point = lambda xy: VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, (*xy, 0.))
    handles = {}
    extras = extras or {}
    document.invoke('StartUndoMark', returns=False)
    try:
        if pitch := (section or {}).get('pitch_circle'):
            circle = model.invoke('AddCircle', point(pitch['center']), pitch['mm']*pitch['scale']/2)
            circle.put('Layer', '3中心线层')
            circle.put('Linetype', 'ByLayer')
            circle.put('Lineweight', -1)
            circle.put('Color', 256)
            require(isclose(circle.invoke('Radius'), pitch['mm']*pitch['scale']/2, abs_tol=.003)
                    and dist(tuple(circle.invoke('Center'))[:2], pitch['center']) < .003
                    and circle.invoke('Layer') == '3中心线层', '安装孔分度圆回读不符。')
            if cb := pitch.get('counterbore'):
                pitch_note = f"{pitch['quantity']}×沉孔 Ø{cb['mm']:g} 深 {cb['depth_mm']:g} 均布"
                note = model.invoke('AddText', pitch_note, point(pitch['label_at']), 3.5)
                note.put('Layer', TARGET_TEXT)
                note.put('StyleName', CAD_FONT)
                require(note.invoke('TextString') == pitch_note, '安装孔沉孔标注回读不符。')
        for start, end in (extras.get('centerlines') or ()):
            cl = model.invoke('AddLine', point(start), point(end))
            cl.put('Layer', TARGET_CENTER)
            cl.put('Linetype', 'ByLayer')
            cl.put('Lineweight', -1)
            cl.put('Color', 256)
            cl.put('LinetypeScale', 0.5)
        for pc in (extras.get('pitch_circles') or ()):
            c_ent = model.invoke('AddCircle', point(pc['center']), pc['radius'])
            c_ent.put('Layer', TARGET_CENTER)
            c_ent.put('Linetype', 'ByLayer')
            c_ent.put('Lineweight', -1)
            c_ent.put('Color', 256)
            c_ent.put('LinetypeScale', 0.5)
        for callout in (extras.get('callouts') or ()):
            c_txt = model.invoke('AddText', callout['text'], point(callout['at']), float(callout.get('height', 3.2)))
            c_txt.put('Layer', TARGET_TEXT)
            c_txt.put('StyleName', CAD_FONT)
        tech_notes = list((section or {}).get('tech_notes') or ()) or list(extras.get('tech_notes') or ())
        if tech_notes:
            # Place concise GB/T 技术要求 neatly above the title block or bottom-left.
            anchor = (section or {}).get('tech_note_anchor_mm') or extras.get('tech_note_anchor_mm')
            tx, ty = anchor if anchor else (32.0, 48.0 + 5.5 * len(tech_notes))
            hdr = model.invoke('AddText', '技术要求', point((tx, ty)), 3.5)
            hdr.put('Layer', TARGET_TEXT)
            hdr.put('StyleName', CAD_FONT)
            for idx, line_txt in enumerate(tech_notes, 1):
                t_ent = model.invoke('AddText', f'{idx}. {line_txt}', point((tx, ty - 5.5 * idx)), 3.0)
                t_ent.put('Layer', TARGET_TEXT)
                t_ent.put('StyleName', CAD_FONT)
        for row in (*(dimension_intents(section) if section else ()), *supplemental):
            if row['kind'] == 'diameter':
                dim = model.invoke('AddDimDiametric', point(row['a']), point(row['b']), float(row.get('leader_len', 6.)))
            elif row['kind'] == 'radius':
                dim = model.invoke('AddDimRadial', point(row['a']), point(row['b']), 8.)
            elif row['kind'] == 'angle':
                dim = model.invoke('AddDim3PointAngular', *(point(row[k]) for k in ('vertex', 'a', 'b', 'at')))
            elif row['kind'] in ('horizontal', 'vertical'):
                angle = pi/2 if row['kind'] == 'vertical' else 0.
                dim = model.invoke('AddDimRotated', *(point(row[k]) for k in ('a', 'b', 'at')), angle)
            else:
                dim = model.invoke('AddDimAligned', *(point(row[k]) for k in ('a', 'b', 'at')))
            role = str(row.get('role') or '')
            precision = 1 if role.startswith(('overall_', 'assembly_')) else 3
            for k, v in {'Layer': TARGET_DIM, 'Linetype': 'ByLayer', 'Lineweight': -1, 'Color': 256,
                         'TextHeight': 3.5, 'ArrowheadSize': 2.5, 'TextGap': .8, 'ScaleFactor': 1.,
                         'LinearScaleFactor': 1./row['scale'], 'PrimaryUnitsPrecision': precision,
                         'DecimalSeparator': '.',
                         'SuppressTrailingZeros': True, 'TextOverride': section_label(row)}.items():
                if row['kind'] == 'angle' and k in ('LinearScaleFactor', 'PrimaryUnitsPrecision'):
                    continue
                try:
                    dim.put(k, v)
                except pywintypes.com_error as err:
                    raise WorkbenchError(f'无法设置 {row["kind"]} 尺寸的 {k}。') from err
            if row['kind'] in ('diameter', 'radius'):
                dim.put('TextPosition', point(row['at']))
                if row.get('horizontal_text'):
                    # A long hole callout reads across the margin while its leader points to the rim.
                    dim.put('TextInsideAlign', False)
                    dim.put('TextOutsideAlign', False)
                    dim.put('TextRotation', 0.)
            elif row['kind'] != 'angle':
                dim.put('ExtensionLineOffset', 1.)
                dim.put('ExtensionLineExtend', 1.5)
                if row.get('external_text'):
                    x,y = row['at']
                    dim.put('TextPosition', point((x-2.5,y) if row['kind'] == 'vertical' else (x,y+2.5)))
            dim.invoke('Update', returns=False)
            check_native_dimension(dim, row)
            handles[dim.invoke('Handle')] = row
    finally:
        document.invoke('EndUndoMark', returns=False)
    return handles


@contextmanager
def plot_preview(app, document, staged, preview):
    restore_hidden = False
    try:
        if preview:
            with suppress(pywintypes.com_error):
                if not app.invoke('Visible'):
                    app.put('Visible', True)
                    restore_hidden = True
                if same_path(app.invoke('ActiveDocument').invoke('FullName'), staged):
                    app.invoke('ZoomExtents', returns=False)
                    preview('AutoCAD', app, document, '载入排版图')
        yield
    finally:
        if preview:
            preview(None, None)
        if restore_hidden:
            with suppress(pywintypes.com_error):
                app.put('Visible', False)


def select_pdf_device(layout, media, paper_label):
    devices = {str(name).casefold(): name for name in (layout.invoke('GetPlotDeviceNames') or ())}
    for name in ('AutoCAD PDF (General Documentation).pc3', 'DWG To PDF.pc3'):
        if device := devices.get(name.casefold()):
            try:
                layout.put('ConfigName', device)
                layout.invoke('RefreshPlotDeviceInfo', returns=False)
                if media in (layout.invoke('GetCanonicalMediaNames') or ()):
                    return device
            except pywintypes.com_error:
                continue
    raise WorkbenchError(f'AutoCAD PDF 打印设备缺少 {paper_label} 对应纸幅。请检查 PC3 配置。')


def plot_and_save(app, staged, output, paper, section=None, *, builtin_frame=False, preview=None, annotate=None,
                  template_border=None, supplemental=(), section_outlines=None, extras=None, part_linework=False):
    w, h = paper_size(paper)
    exchange_version, dwg_enum, dxf_enum = autocad_exchange_format(app)
    if exchange_version != 'AC1032':
        source = ezdxf.readfile(staged)
        if source.dxfversion > exchange_version:
            source.dxfversion = exchange_version
            source.saveas(staged)
    media = f'ISO_full_bleed_{paper.label}_({w}.00_x_{h}.00_MM)'
    dxf, dwg, pdf = (output.with_suffix(ext) for ext in ('.dxf', '.dwg', '.pdf'))
    pair = lambda x,y: VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, (float(x), float(y)))
    with open_private(app, staged, False) as document, plot_preview(app, document, staged, preview):
        added = (annotate(document) if annotate else add_cad_dimensions(document, section, supplemental, extras=extras)
                 if (section or supplemental or extras) else {})
        if preview and added:
            preview('AutoCAD', app, document, '补齐剖视和尺寸')
        bg = document.invoke('GetVariable', 'BACKGROUNDPLOT')
        try:
            document.invoke('SetVariable', 'BACKGROUNDPLOT', 0, returns=False)
            layout = document.invoke('ActiveLayout')
            require(layout.invoke('ModelType'), 'AutoCAD 未打开用于打印的模型空间。')
            device = select_pdf_device(layout, media, paper.label)
            layout.put('CanonicalMediaName', media)
            layout.put('PaperUnits', 1)  # Millimetres
            layout.put('PlotRotation', 0)
            layout.invoke('SetWindowToPlot', pair(0,0), pair(w,h), returns=False)
            layout.put('PlotType', 4)  # Window
            layout.put('CenterPlot', True)
            layout.put('UseStandardScale', False)
            layout.invoke('SetCustomScale', 1., 1., returns=False)
            layout.put('StyleSheet', 'monochrome.ctb')
            layout.put('PlotWithPlotStyles', True)
            layout.put('PlotWithLineweights', True)
            layout.put('ScaleLineweights', False)
            require(layout.invoke('CanonicalMediaName') == media and layout.invoke('StyleSheet').lower() == 'monochrome.ctb',
                    'AutoCAD 打印纸幅或打印样式回读失败。')
            require(document.invoke('Plot').invoke('PlotToFile', str(pdf)) and pdf.is_file(), 'AutoCAD 未能打印模板 PDF。')
            repaired = normalize_autocad_pdf_metadata(pdf)
            if preview:
                preview('AutoCAD', app, document, '核对最终图纸', plotted_pdf=pdf)
            for path, version in ((dwg, dwg_enum), (dxf, dxf_enum)):
                document.invoke('SaveAs', str(path), version, returns=False)
                require(path.is_file() and same_path(document.invoke('FullName'), path), f'AutoCAD 未保存 {path.name}。')
        finally:
            document.invoke('SetVariable', 'BACKGROUNDPLOT', bg, returns=False)
    return {'device': device, 'media': media, 'style': 'monochrome.ctb', 'plot_scale': '1:1',
            'exchange_version': exchange_version,
            'metadata_stream_repaired': repaired,
            **verify_pdf(pdf, paper, tolerance=.2, builtin_frame=builtin_frame, template_border=template_border,
                         section_outlines=section_outlines, part_linework=part_linework)}, added


def shadow_dimensions(model, expected, added):
    actual = [(e.dimtype, float(e.get_measurement()), dimension_label(e.dxf.get('text', ''))) for e in model.query('DIMENSION')
              if e.dxf.handle not in added]
    wanted = [(3 if kind == 'diameter' else None, mm, label) for kind,mm,_,_,label,_ in expected]
    require(len(actual) == len(wanted), '成图的可编辑尺寸数量与原生出图不一致。')
    for kind, measurement, label in wanted:
        index = next((i for i,(k,m,v) in enumerate(actual) if (k == kind if kind else k in (0,1))
                      and isclose(measurement,m,abs_tol=.003) and v == label), None)
        require(index is not None, '成图尺寸的类型、测量值或显示文字与原生出图不一致。')
        actual.pop(index)


def add_intersection_axes(model, dimensions):
    axes = {}
    for row in dimensions:
        if row.get('role') != 'intersection_diameter':
            continue
        left, y = row['a']
        right, _ = row['b']
        radius = (right - left) / 2
        x, reach = left + radius, radius + 3.
        for start, end in [((x-reach, y), (x+reach, y)), ((x, y-reach), (x, y+reach))]:
            ent = model.add_line(start, end, dxfattribs={'layer': TARGET_CENTER, 'ltscale': .5})
            axes[ent.dxf.handle] = (start, end)
    return axes


def check_cad(app, output, scratch, initial, frame, counts, handles, assembly, section, added, paper,
              coordinates=(), hole_labels=(), axes=None, *, part_linework=False):
    saved = ezdxf.readfile(output.with_suffix('.dxf'))
    audit = saved.audit()
    model = saved.modelspace()
    require(saved.units == 4 and not audit.errors and Counter(e.dxftype() for e in model) == counts,
            'AutoCAD 保存后 DXF 图元数量或单位改变。')
    require(all(h in saved.entitydb and saved.entitydb[h].is_alive for h in handles), 'DXF 中有模板图元未能重开。')
    require(all(e.dxf.layer == TARGET_DIM for e in model.query('DIMENSION LEADER')), 'DXF 尺寸或引线未放到 7标注层。')
    require(sum(e.dxf.layer == TARGET_OUTLINE and e.dxftype() in EDGE_TYPES for e in model) >= sum(initial['outlines_by_view']),
            'DXF 出图轮廓图元丢失。')
    shadow_dimensions(model, initial['exchange_dimensions'], added)
    if section:
        from bore_drafting import verify_exchange_section
        verify_exchange_section(model, section, hatch_layer='5剖面线层')
    if initial['section_outlines']:
        verify_section_outlines(model, initial['section_outlines'], TARGET_OUTLINE)
    if section:
        if pitch := section.get('pitch_circle'):
            matching = [c for c in model.query('CIRCLE') if c.dxf.layer == '3中心线层'
                        and dist(tuple(c.dxf.center)[:2], pitch['center']) < .003
                        and isclose(c.dxf.radius, pitch['mm']*pitch['scale']/2, abs_tol=.003)]
            if cb := pitch.get('counterbore'):
                expected_note = f"{pitch['quantity']}×沉孔 Ø{cb['mm']:g} 深 {cb['depth_mm']:g} 均布"
                require(any(entity.plain_text() == expected_note for entity in model.query('TEXT')),
                        '交换图缺少安装孔沉孔标注。')
            labels = [title_label(e) for d in model.query('DIMENSION') for e in d.virtual_entities()
                      if (d.dxf.handle in added) == bool(section.get('end_section_pair'))]
            require(len(matching) == 1 and sum('均布' in label for label in labels) == 1,
                    '交换图的安装孔分度圆或均布尺寸回读不符。')
    dimension_boxes = {}
    allowed = frame.inner if frame else tuple(v*1000 for v in paper.border)
    for handle, row in added.items():
        dim = saved.entitydb.get(handle)
        circle = row['kind'] == 'diameter'
        radius = row['kind'] == 'radius'
        angle = row['kind'] == 'angle'
        dimtype = 3 if circle else 4 if radius else 5 if angle else 0 if row['kind'] in ('horizontal', 'vertical') else 1
        require(dim is not None and dim.dxftype() == 'DIMENSION' and dim.dimtype == dimtype,
                '交换后缺少可编辑的尺寸实体。')
        if circle:
            a, b = dim.dxf.defpoint, dim.dxf.defpoint4
            require(dist(tuple((a+b)/2)[:2], row['center']) < .003, '安装孔径标注未指向已核对的圆心。')
        else:
            witnesses = (('defpoint', 'a'), ('defpoint4', 'b')) if radius else (('defpoint2', 'a'), ('defpoint3', 'b'))
            if angle:
                witnesses = (*witnesses, ('defpoint4', 'vertex'))
            require(all(dist(tuple(dim.dxf.get(attr))[:2], row[k]) < .003
                        for attr, k in witnesses), '剖视尺寸的定义点已改变。')
        measure = float(dim.get_measurement())
        expected = row['degrees'] if angle else row['mm']
        if not angle:
            measure *= dim.override().get('dimlfac', 1.)
        require(isclose(measure, expected, abs_tol=.003) and
                dimension_label(dim.dxf.text) == dimension_label(section_label(row)),
                '剖视标注的 DXF 端点、比例或动态尺寸文字回读失败。')
        bounds = rectangle(dim.virtual_entities())
        require(bounds and within(bounds, allowed, .5) and
                (not frame or not frame.reserved or
                 any(min(bounds[i+2], frame.reserved[i+2])-max(bounds[i], frame.reserved[i]) <= .5
                     for i in (0, 1))), 'AutoCAD 排版后的尺寸超出内框或与标题栏冲突。')
        dimension_boxes[handle] = [round(v, 3) for v in bounds]
    for e in model.query('DIMENSION LEADER'):
        require(e.dxf.linetype.casefold() == 'bylayer' and e.dxf.lineweight == -1,
                'DXF 标注未继承细实线图层。')
    dxf_note = dxf_assembly(saved, model, assembly, TARGET_DIM) if assembly else None
    if coordinates:
        dxf_assembly(saved, model, None, TARGET_DIM, coordinates=coordinates, hole_labels=hole_labels)
    readback = scratch / 'check-template.dwg'
    copyfile(output.with_suffix('.dwg'), readback)
    db = objectdbx(app, readback)
    if not part_linework:
        layers = db.invoke('Layers')
        for name, (kind, weight, _) in LAYERS.items():
            dxf_layer = saved.layers.get(name)
            dwg_layer = layers.invoke('Item', name)
            require(dxf_layer.dxf.linetype.casefold() == dwg_layer.invoke('Linetype').casefold() == kind.casefold()
                    and dxf_layer.dxf.lineweight == dwg_layer.invoke('Lineweight') == weight,
                    f'图层 {name} 的 DWG/DXF 线型或线宽不符合出图规则。')
    marks, count = [], 0
    entities = db.invoke('ModelSpace')
    require(entities.invoke('Count') == len(model) and all(db.invoke('HandleToObject', h) for h in handles),
            'DWG 模型空间图元不完整。')
    preset_counts = verify_part_linework(saved, db, handles) if part_linework else None
    for handle in initial.get('section_outlines', {}):
        require(db.invoke('HandleToObject', handle).invoke('Layer') == TARGET_OUTLINE,
                f'DWG 中原生剖视轮廓 {handle} 缺失或图层改变。')
    for handle, (start, end) in (axes or {}).items():
        dxf_axis = saved.entitydb.get(handle)
        dwg_axis = db.invoke('HandleToObject', handle)
        require(dxf_axis and dxf_axis.dxftype() == 'LINE' and dxf_axis.dxf.layer == TARGET_CENTER
                and dwg_axis.invoke('ObjectName') == 'AcDbLine' and dwg_axis.invoke('Layer') == TARGET_CENTER
                and dxf_axis.dxf.linetype.casefold() == dwg_axis.invoke('Linetype').casefold() == 'bylayer'
                and dxf_axis.dxf.lineweight == dwg_axis.invoke('Lineweight') == -1
                and isclose(dxf_axis.dxf.ltscale, dwg_axis.invoke('LinetypeScale'))
                and all(dist(tuple(point)[:2], target) < .003 for point, target in (
                    (dxf_axis.dxf.start, start), (dxf_axis.dxf.end, end),
                    (dwg_axis.invoke('StartPoint'), start), (dwg_axis.invoke('EndPoint'), end))),
                '相贯体圆视图的中心线坐标、图层或线型回读不符。')
    verified = [{'handle': handle, ('value_degrees' if row['kind'] == 'angle' else 'value_mm'):
                 round(check_native_dimension(db.invoke('HandleToObject', handle), row), 6),
                 'face': row.get('face'), 'kind': row['kind'], 'bounds_mm': dimension_boxes[handle],
                 **({'role': row['role']} if 'role' in row else {})}
                for handle, row in added.items()]
    for e in entities:
        kind = e.invoke('ObjectName')
        if 'Dimension' in kind or kind == 'AcDbLeader':
            require(e.invoke('Layer') == TARGET_DIM and e.invoke('Linetype').casefold() == 'bylayer'
                    and e.invoke('Lineweight') == -1, 'DWG 标注未直接继承 7标注层的细实线。')
            count += 1
            if 'Dimension' in kind and e.invoke('Handle') not in added:
                marks.append(('diameter' if 'Diametric' in kind else 'linear', dimension_label(e.invoke('TextOverride'))))
    require(Counter(marks) == Counter((kind,label) for kind,_,_,_,label,_ in initial['exchange_dimensions']),
            '重开 DWG 时尺寸数量、类型或显示文字改变。')
    dwg_note = dwg_assembly(db, assembly, TARGET_DIM) if assembly else None
    if coordinates:
        dwg_assembly(db, None, TARGET_DIM, coordinates=coordinates, hole_labels=hole_labels)
    checks = {name: [weight, kind] for name, (kind, weight, _) in LAYERS.items()}
    dxf = {**initial, 'entities': dict(counts), 'layers': checks, 'assembly_annotations': dxf_note,
           'sheet_text_sample': sheet_text_sample(model), 'sheet_notes': sheet_notes(model)}
    dwg = {'status': 'PASS', 'layers': checks, 'model_space_entities': len(model), 'annotation_entities': count,
           'reference_dimension_count': len(marks)+len(added), 'template_entities': frame.entities if frame else 0,
           'verified_cad_dimensions': verified,
           'assembly_annotations': dwg_note, 'backend': f'AutoCAD {app.invoke("Version")} ObjectDBX'}
    if axes:
        dxf['intersection_centerlines'] = dwg['intersection_centerlines'] = len(axes)
    if preset_counts is not None:
        dxf['preset_entities_by_layer'] = dwg['preset_entities_by_layer'] = preset_counts
    return dxf, dwg


def export_with_template(normalized, output, scratch, paper, selected, scale, initial, assembly, section=None, *,
                         coordinates=(), hole_labels=(), preview=None, supplemental=(), extras=None, part_name=None,
                         part_linework=False):
    staged = scratch / 'templated-sheet.dxf'
    if selected:
        info, exchange = selected
        frame, fields, counts, handles = compose(normalized, exchange, staged, paper, scale, part_name=part_name,
                                                 part_linework=part_linework)
    else:
        info = fields = frame = None
        handles = []
        doc = load_exchange(normalized)
        apply_layers(doc, doc)
        normalize_generated(doc, keep_frame=True, part_linework=part_linework)
        counts = Counter(e.dxftype() for e in doc.modelspace())
        doc.saveas(staged)
    axes = {}
    if supplemental:
        from intersection_drafting import verify_witnesses
        doc = load_exchange(staged)
        model = doc.modelspace()
        verify_witnesses(model, supplemental)
        axes = add_intersection_axes(model, supplemental)
        if frame:
            verify_artwork([doc.entitydb[handle] for handle in axes], frame)
        counts['LINE'] += len(axes)
        doc.saveas(staged)
    extras = dict(extras) if extras else {}
    if frame:
        if section and section.get('tech_notes'):
            tx = (frame.inner[0] + 6.0 if paper.width < paper.height
                  else (frame.reserved[0] + 4.0 if frame.reserved else frame.inner[2] - 100.0))
            ty_base = (frame.reserved[3] if frame.reserved else frame.inner[1]) + 5.0
            section['tech_note_anchor_mm'] = [tx, ty_base + 5.5 * len(section['tech_notes'])]
        elif extras.get('tech_notes'):
            tx = (frame.inner[0] + 6.0 if paper.width < paper.height
                  else (frame.reserved[0] + 4.0 if frame.reserved else frame.inner[2] - 100.0))
            ty_base = (frame.reserved[3] if frame.reserved else frame.inner[1]) + 7.0
            extras['tech_note_anchor_mm'] = [tx, ty_base + 5.5 * len(extras['tech_notes'])]
    app = running_app('AutoCAD')
    try:
        plot, added = plot_and_save(app, staged, output, paper, section, builtin_frame=frame is None, preview=preview,
                                   supplemental=supplemental, template_border=frame.outer if frame else None,
                                   section_outlines=initial.get('section_outlines'),
                                   extras=extras, part_linework=part_linework)
        if added:
            counts['DIMENSION'] += len(added)
        if pitch := (section or {}).get('pitch_circle'):
            counts['CIRCLE'] += 1
            if pitch.get('counterbore'):
                counts['TEXT'] += 1
        if extras.get('centerlines'):
            counts.update({'LINE': len(extras['centerlines'])})
        if extras.get('pitch_circles'):
            counts.update({'CIRCLE': len(extras['pitch_circles'])})
        if extras.get('callouts'):
            counts.update({'TEXT': len(extras['callouts'])})
        tech_notes_count = len((section or {}).get('tech_notes') or extras.get('tech_notes') or ())
        if tech_notes_count:
            counts.update({'TEXT': 1 + tech_notes_count})
        dxf, dwg = check_cad(app, output, scratch, initial, frame, counts, handles, assembly, section, added, paper,
                             coordinates, hole_labels, axes, part_linework=part_linework)
        if frame:
            doc = load_exchange(output.with_suffix('.dxf'))
            verify_title_fields(doc.modelspace(), handles, fields)
            added_fields = {'scale_handle': scale, 'part_name_handle': fields.get('part_name')}
            furniture = {*handles, *(fields.get(key) for key in added_fields)}
            verify_artwork((e for e in doc.modelspace() if e.dxf.handle not in furniture), frame)
            if any(fields.get(key) for key in added_fields):
                db = objectdbx(app, output.with_suffix('.dwg'))
                for key, value in added_fields.items():
                    if handle := fields.get(key):
                        require(db.invoke('HandleToObject', handle).invoke('TextString') == value, 'DWG 图签文字回读不符。')
        if supplemental:
            verify_witnesses(load_exchange(output.with_suffix('.dxf')).modelspace(), supplemental)
    except pywintypes.com_error as err:
        raise WorkbenchError(f'AutoCAD 未能保存或回读自定义模板图纸（HRESULT 0x{err.hresult & 0xffffffff:08X}）。') from err
    if frame:
        fields.pop('_template_labels')
        fields.pop('_template_linework')
    return dxf, dwg, plot, None if not frame else {**info, **fields, 'frame_labels_verified': True,
                             'frame_linework_verified': True,
                             'frame_mm': frame.outer, 'inner_frame_mm': frame.inner,
                             'title_bounds_mm': frame.reserved,
                             'placement_mm': frame.placement, 'applied_to': ['DWG', 'DXF', 'PDF']}
