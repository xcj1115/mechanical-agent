"""Evaluate horizontal and vertical sheets from measured SolidWorks view envelopes."""
from __future__ import annotations

from math import isclose

from connections import WorkbenchError
from drawing_format import A3, A4

# GB/T 14690-1993 preferred and permitted series used for single-sheet workbench jobs.
SCALES = ((20, 1), (10, 1), (5, 1), (2, 1), (1, 1), (1, 2), (2, 5), (1, 3), (1, 4), (1, 5), (1, 10), (1, 20), (1, 50), (1, 100))
RULES = {
    'paper_size_and_frame': 'GB/T 14689-2008',
    'drawing_scale': 'GB/T 14690-1993',
    'projection_method': 'GB/T 14692-2008',
    'orthographic_views': 'GB/T 17451-1998',
    'section_review': 'GB/T 17452-1998',
    'lines': 'GB/T 4457.4-2002',
    'dimension_placement': 'GB/T 4458.4-2003',
}


class SheetDoesNotFit(WorkbenchError):
    """The geometry and annotations cannot fit this sheet with the permitted scales."""


def work_area(paper, frame=None):
    # Leave space for fixed notes, associated dimensions, page frame and title block.
    left, bottom, right, top = (.035, .072, paper.width - .014, paper.height - .024)
    if frame is not None:
        a, b, c, d = (v / 1000 for v in frame.inner)
        left, bottom, right, top = max(left, a + .010), max(bottom, b + .011), min(right, c - .008), min(top, d - .015)
        if frame.reserved:
            bottom = max(bottom, frame.reserved[3] / 1000 + .018)
    if right-left < .075 or top-bottom < .085:
        raise SheetDoesNotFit(f'{paper.label} 图框内部可用空间不足。')
    return left, bottom, right, top


def sheet_candidates(envelope_mm, bom_rows):
    if bom_rows:
        return (A3,), '明细栏和序号需独立排版区，先用横向图框。'
    if envelope_mm and envelope_mm[0] > 1.5 * max(envelope_mm[1:]):
        return (A3, A4), '模型长向明显，先试横框，再比较竖框。'
    return (A4, A3), '先试紧凑竖框，再用横框检查可读性增益。'


def configured_papers(papers, templates, requested=None):
    if not templates or not templates['slots']:
        return papers
    slots = templates['slots']
    choices = tuple(paper for paper in papers if paper.label.lower() in slots)
    if not choices or (requested and requested['paper'].lower() not in slots):
        raise SheetDoesNotFit('任务所需纸幅未设置 DWG 图框。请在模型出图模板中导入该纸幅。')
    return choices


def ratio_text(ratio):
    if ratio[0] == 2 and ratio[1] == 5:
        return '1:2.5'
    return f'{ratio[0]}:{ratio[1]}'


def candidate_record(paper, custom, area, bounds, ratio, iso_ratio):
    l, b, r, t = area
    widths = [x1-x0 for x0, _, x1, _ in bounds]
    heights = [y1-y0 for _, y0, _, y1 in bounds]
    occupied = sum(w*h for w, h in zip(widths, heights)) / ((r-l) * (t-b))
    extent = max(a[2] for a in bounds)-min(a[0] for a in bounds), max(a[3] for a in bounds)-min(a[1] for a in bounds)
    return {'paper': paper.label, 'orientation': '横向' if paper.width > paper.height else '纵向',
            'template': custom[0]['name'] if custom else '内置图框', 'fits': True,
            'main_scale': ratio_text(ratio), 'scale_factor': ratio[0]/ratio[1],
            'isometric_scale': ratio_text(iso_ratio) if iso_ratio else None,
            'orthographic_main_mm': [round(widths[0]*1000, 2), round(heights[0]*1000, 2)],
            'available_area_mm': [round(p*1000, 2) for p in area],
            'view_bbox_area_percent': round(100*occupied, 1),
            'view_layout_width_percent': round(100*extent[0]/(r-l), 1),
            'view_layout_height_percent': round(100*extent[1]/(t-b), 1)}


def annotated_footprint(path, paper, frame, section=None, *, supplemental=()):
    from drawing_templates import load_exchange, rectangle, within
    from template_exchange import BUILTIN_FRAME, normalize_generated, verify_artwork

    doc = load_exchange(path)
    model = doc.modelspace()
    outer = frame.inner if frame else tuple(v*1000 for v in paper.border)
    # Layout both frame paths using the same decoded CAD text as the final artwork.
    normalize_generated(doc, keep_frame=frame is None)
    if frame:
        try:
            verify_artwork(model, frame)
        except WorkbenchError as err:
            raise SheetDoesNotFit(str(err)) from err
    extent = rectangle(e for e in model if e.dxf.layer not in BUILTIN_FRAME)
    if not extent:
        raise SheetDoesNotFit('未能读取图形和标注范围。')
    if not within(extent, outer, 1.0):
        got = [round(value, 2) for value in extent]
        allowed = [round(value, 2) for value in outer]
        raise SheetDoesNotFit(f'标注后范围 {got} mm 超出内框 {allowed} mm。')
    if section or supplemental:
        # Budget for the dimension line, arrowheads, and adjacent 3.5 mm lettering.
        from bore_drafting import dimension_intents
        for row in (*(dimension_intents(section) if section else ()), *supplemental):
            x, y = row['at']
            a, b = (sorted((row['a'][0], row['b'][0]))
                    if row['kind'] == 'diameter_between' or row.get('nominal') else (x-3., x+5.))
            if row['kind'] == 'diameter':
                a, b = x-6., x+6.
            if row['kind'] in ('horizontal', 'vertical'):
                ax, ay = row['a']
                bx, by = row['b']
                bounds = [min(ax-.5, bx-.5, x-7.), min(ay-.5, by-.5, y-5.),
                          max(ax+.5, bx+.5, x+7.), max(ay+.5, by+.5, y+6.)]
            else:
                bounds = [min(a-3., x-7.), y-5., max(b+3., x+7.), y+6.]
            if not within(bounds, outer, 1.0) or (frame and frame.reserved and
                    all(min(bounds[i+2], frame.reserved[i+2])-max(bounds[i], frame.reserved[i]) > .5 for i in (0,1))):
                raise SheetDoesNotFit(f"尺寸 {row.get('role', row['kind'])} 的位置需要更多内框留白。")
            extent = [min(extent[i], bounds[i]) if i<2 else max(extent[i], bounds[i]) for i in range(4)]
    x0,y0,x1,y1 = extent
    a,b,c,d = outer
    width, height = (x1-x0)/(c-a), (y1-y0)/(d-b)
    l, bottom, r, top = (value*1000 for value in work_area(paper, frame))
    margins = dict(left=x0-l, bottom=y0-bottom, right=r-x1, top=top-y1)
    return {'annotated_bounds_mm': [round(v, 2) for v in extent],
            'annotated_box_percent': round(width*height*100, 1),
            'annotated_width_percent': round(width*100, 1), 'annotated_height_percent': round(height*100, 1),
            'blank_margins_mm': {side: round(max(0., v), 1) for side, v in margins.items()}}


def select_sheet(candidates, requested=None, *, compact_part=False):
    """Keep a compact readable sheet; choose landscape if it avoids useful shrinkage."""
    accepted = {row['paper']: row for row in candidates if row['fits']}
    if not accepted:
        raise SheetDoesNotFit('尝试的纸幅均无法容纳必要视图与标注，请检查图框或改用多页。')
    if requested:
        match = accepted.get(requested['paper'])
        if match is None or match['main_scale'] != requested['scale']:
            raise SheetDoesNotFit('返修指定的纸幅和主比例未通过重新试排。')
        return match['paper'], '采用返修指定的纸幅和主比例，重新通过本地试排。'
    if len(accepted) == 1:
        row, = accepted.values()
        return row['paper'], '此纸幅是具备足够留白的可用方案。'
    portrait, landscape = accepted['A4'], accepted['A3']
    p, l = portrait['scale_factor'], landscape['scale_factor']
    if p > l or isclose(p, l):
        return 'A4', '竖框能保留同等或更大的主比例，优先使用紧凑纸幅。'
    if compact_part and p >= 2 and min(portrait['main_outline_mm']) >= 26:
        return 'A4', '小零件已放大且对边尺寸有独立位置，采用紧凑竖框。'
    # A distant note can inflate annotated bounds without making views more readable.
    if p >= 1.0 and min(portrait['orthographic_main_mm']) >= 16 and portrait['view_bbox_area_percent'] >= 25:
        return 'A4', '竖框主视图已达到实际尺寸且有足够可读空间，保留紧凑纸幅。'
    return 'A3', '横框可使用更大的主比例，改善视图和标注的可读性。'
