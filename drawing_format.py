"""Sheet format and title block shared by native, DWG, DXF and PDF drawings."""
from __future__ import annotations

from dataclasses import dataclass
from math import isclose

from native_sw import require

TEXT_LAYER = '文字层'
DIM_LAYER = '标注层'
FRAME = '图框层'
GRID = '图签细线层'
TITLE_TEXT = '图签文字层'
SYMBOL = '投影符号层'
AXIS = '投影轴线层'


@dataclass(frozen=True)
class Paper:
    label: str
    enum: int
    width: float
    height: float

    @property
    def border(self):
        return (.025, .005, self.width - .005, self.height - .005)


A4 = Paper('A4', 7, .210, .297)
A3 = Paper('A3', 8, .420, .297)
TITLE_HEIGHT = .049


def setup_paper(drawing, paper):
    sheet = drawing.invoke('GetCurrentSheet')
    require(drawing.invoke('SetupSheet6', sheet.invoke('GetName'), paper.enum, 13,
                           1., 1., True, '', paper.width, paper.height, '', True,
                           0., 0., 0., 0., 0, 0), '无法创建无旧图框的第一角法图纸。')
    sheet = drawing.invoke('GetCurrentSheet')
    verify_paper(sheet, paper)
    notes = drawing.invoke('GetFirstView').invoke('GetNotes') or ()
    require(not notes, '新图纸仍包含旧模板文字。')
    return sheet


def verify_paper(sheet, paper):
    props = sheet.invoke('GetProperties2')
    require(props[0] == paper.enum and props[4] == 1
            and isclose(props[5], paper.width, abs_tol=1e-6)
            and isclose(props[6], paper.height, abs_tol=1e-6), '纸幅或第一角法设置未通过回读。')


def setup_style(drawing):
    lm = drawing.invoke('GetLayerManager')
    for name in (DIM_LAYER, TEXT_LAYER, '轮廓实线层', '中心线层', '虚线层'):
        layer = lm.invoke('GetLayer', name)
        require(layer is not None, f'GB 模板缺少图层：{name}')
        layer.put('Color', 0)
        require(layer.invoke('Color') == 0, f'图层颜色回读失败：{name}')
    for name, style, weight in ((FRAME, 0, 2), (GRID, 0, 1), (TITLE_TEXT, 0, 1), (SYMBOL, 0, 1), (AXIS, 4, 1)):
        require(lm.invoke('AddLayer', name, name, 0, style, weight) > 0, f'无法创建图层：{name}')
        layer = lm.invoke('GetLayer', name)
        require(layer.invoke('Style') == style and layer.invoke('Width') == weight, f'图层样式回读失败：{name}')
    ext = drawing.invoke('Extension')
    # Visible outlines 0.50 mm, dimensions and hidden lines 0.25 mm.
    for item, value in ((53, 3), (54, 0), (55, 1), (56, 1), (63, 1), (64, 0), (67, 1)):
        require(ext.invoke('SetUserPreferenceInteger', item, 0, value)
                and ext.invoke('GetUserPreferenceInteger', item, 0) == value, '线型或标注设置回读失败。')
    require(lm.invoke('SetCurrentLayer', '中心线层') > 0, '无法设置中心标记图层。')


def text_format(ann, height):
    fmt = ann.invoke('GetTextFormat', 0)
    fmt.put('TypeFaceName', 'FangSong')
    fmt.put('CharHeight', height)
    require(ann.invoke('SetTextFormat', 0, False, fmt.dispatch), '文字格式未能应用。')


def sheet_note(drawing, value, x, y, height=.0035, center=False, layer=TEXT_LAYER):
    drawing.invoke('ClearSelection2', True, returns=False)
    note = drawing.invoke('InsertNote', value)
    require(note is not None, f'无法创建图纸文字：{value}')
    if center:
        note.invoke('SetTextJustification', 2, returns=False)
    ann = note.invoke('GetAnnotation')
    ann.put('Layer', layer)
    text_format(ann, height)
    require(ann.invoke('SetPosition2', x, y, 0.) and note.invoke('GetText') == value
            and ann.invoke('Layer') == layer and ann.invoke('GetLeaderCount') == 0,
            '图纸文字内容、位置或引线回读失败。')
    return note


def draw_lines(manager, lm, layer, lines):
    require(lm.invoke('SetCurrentLayer', layer) > 0, f'无法切换至 {layer}。')
    for x0, y0, x1, y1 in lines:
        entity = manager.invoke('CreateLine', x0, y0, 0., x1, y1, 0.)
        require(entity is not None and entity.invoke('Layer') == layer
                and isclose(entity.invoke('GetLength'), ((x1-x0)**2 + (y1-y0)**2)**.5, abs_tol=1e-8),
                '图框或投影符号线段未按方案创建。')


def short_name(value, limit=18):
    # Give full-width glyphs twice as much room as ASCII letters.
    cleaned = value.replace('<', '(').replace('>', ')').replace('\n', ' ')
    used = 0
    for index, char in enumerate(cleaned):
        used += 1 if char.isascii() else 2
        if used > 2 * limit - 2 and index + 1 < len(cleaned):
            return cleaned[:index] + '…'
    return cleaned


def title_block(drawing, sheet, paper, name, config, ratio, assembly):
    x0, y, x1, y1 = paper.border
    x = x1 - .180
    original = drawing.invoke('GetLayerManager')
    manager = drawing.invoke('SketchManager')
    drawing.invoke('ClearSelection2', True, returns=False)
    drawing.invoke('EditTemplate', returns=False)
    try:
        manager.put('AddToDB', True)
        frame = [(x0,y,x1,y), (x1,y,x1,y1), (x1,y1,x0,y1), (x0,y1,x0,y),
                 (x,y+.049,x1,y+.049)]
        if paper != A4:
            frame.append((x,y,x,y+.049))
        draw_lines(manager, original, FRAME, frame)
        grid = [(x+.062,y+.012,x1,y+.012), (x,y+.024,x1,y+.024),
                (x+.062,y+.035,x1,y+.035), (x+.062,y,x+.062,y+.049),
                (x+.086,y,x+.086,y+.012), (x+.109,y,x+.109,y+.012),
                (x+.135,y,x+.135,y+.024), (x+.021,y+.024,x+.021,y+.049),
                (x+.042,y+.024,x+.042,y+.049), (x,y+.036,x+.062,y+.036)]
        draw_lines(manager, original, GRID, grid)
        # First angle: small end of frustum is at left; its end view is therefore on the right.
        sx, sy = x + .015, y + .009
        draw_lines(manager, original, SYMBOL, [
            (sx,sy-.003,sx,sy+.003), (sx,sy+.003,sx+.016,sy+.005),
            (sx+.016,sy+.005,sx+.016,sy-.005), (sx+.016,sy-.005,sx,sy-.003)])
        cx = sx + .025
        for radius in (.003, .005):
            circle = manager.invoke('CreateCircleByRadius', cx, sy, 0., radius)
            require(circle is not None and circle.invoke('Layer') == SYMBOL
                    and isclose(circle.invoke('GetRadius'), radius, abs_tol=1e-8), '投影符号圆回读失败。')
        draw_lines(manager, original, AXIS,
                   [(sx-.003,sy,cx+.007,sy), (cx,sy-.007,cx,sy+.007)])
        manager.put('AddToDB', False)
        scale_label = '1:2.5' if tuple(ratio) == (2, 5) else f'{ratio[0]}:{ratio[1]}'
        top = [(short_name(name),x+.067,y+.046,.005,False),
               ('图号  —' if assembly else '图号',x+.067,y+.032,.0035,False),
               ('第一角法',x+.031,y+.022,.0035,True),
               ('装配图' if assembly else '零件图',x+.1575,y+.020,.0035,True),
               ('比例',x+.074,y+.011,.0025,True),
               (scale_label,x+.074,y+.0064,.0035,True),
               ('mm',x+.0975,y+.0085,.0035,True),
               ('第 1 张 / 共 1 张',x+.1575,y+.0085,.0035,True),
               (paper.label,x+.122,y+.0085,.0035,True)]
        if assembly or config.strip().casefold() not in ('', '默认', 'default'):
            top.append((f'配置  {short_name(config, 13)}',x+.067,y+.020,.0035,False))
        for label, offset in (('设计',.0105), ('校核',.0315), ('审核',.052)):
            top.append((label,x+offset,y+.046,.0035,True))
            if assembly:
                top.append(('—',x+offset,y+.032,.0035,True))
        for value, pos_x, pos_y, height, center in top:
            sheet_note(drawing, value, pos_x, pos_y, height, center, TITLE_TEXT)
        sketch = sheet.invoke('GetTemplateSketch')
        count = len(sketch.invoke('GetSketchSegments') or ())
        require(count == len(frame) + len(grid) + 8, '图框草图曲线数量与图面方案不符。')
    finally:
        manager.put('AddToDB', False)
        drawing.invoke('EditSheet', returns=False)
        # Imported view center marks can inherit the current layer during DWG export.
        require(original.invoke('SetCurrentLayer', '中心线层') > 0, '无法切换至中心线层。')
    return {'name': name, 'configuration': config, 'scale': scale_label,
            'paper': paper.label, 'projection': 'first_angle', 'geometry_count': count,
            'border_mm': [round(p*1000, 6) for p in paper.border]}
