"""Read a notched-bushing drawing (revolved bushing + eccentric cylindrical side cut) from a vector PDF page."""
from __future__ import annotations

from io import BytesIO
from math import hypot
import re

from connections import WorkbenchError
from flange_cover_drawing import _fit_circle
from notched_bushing_reconstruction import notched_bushing_part_plan
from sleeve_drawing import (SNAP, STANDARD_SUFFIXES, half_pieces, merged_rows, numeric,
                            orientation, outline_width, overlap, within)
from sleeve_reconstruction import require, thread_callout


def prepare(path, page, size_px):
    """Vector-only pass: detect a single-diameter full-section bushing with an eccentric top-side circular notch."""
    from pdf_vectors import page_strokes

    width_px, height_px = size_px
    edges, px_per_pt = page_strokes(path, page, size_px)
    threshold = outline_width(edges)
    thick = [e for e in edges if e[4] >= threshold]
    horizontal = [r for r in merged_rows(thick, 'h') if r[2] - r[1] < 0.8 * width_px]
    vertical = [r for r in merged_rows(thick, 'v') if r[2] - r[1] < 0.8 * height_px]

    # Must have a clean 4-row horizontal layout (top outer, top bore, bottom bore, bottom outer)
    axes = set()
    for i, (ya, a0, a1) in enumerate(horizontal):
        for yb, b0, b1 in horizontal[i + 1:]:
            if yb - ya >= 20 and overlap(a0, a1, b0, b1) >= 40:
                axes.add(round((ya + yb) / 2 * 2) / 2)
    scored = []
    for axis in axes:
        support = 0.0
        for y, a0, a1 in horizontal:
            if y < axis:
                support += sum(overlap(a0, a1, b0, b1) for m, b0, b1 in horizontal if abs(m - (2 * axis - y)) <= 1.5)
        if support >= 80:
            scored.append((support, axis))
    require(scored, '未在 PDF 页上找到轴线水平的衬套全剖视图。')
    _, axis = max(scored)

    # Pair upper and lower horizontal lines symmetric across y = axis within 1.5 px
    top_rows = [row for row in horizontal if row[0] < axis - 4.0]
    bot_rows = [row for row in horizontal if row[0] > axis + 4.0]
    pairs = []
    for yt, t0, t1 in top_rows:
        matches = [b for b in bot_rows if abs(b[0] - (2 * axis - yt)) <= 1.5 and overlap(t0, t1, b[1], b[2]) >= 30]
        if matches:
            yb, b0, b1 = max(matches, key=lambda b: overlap(t0, t1, b[1], b[2]))
            r_avg = (yb - yt) / 2.0
            if not any(abs(r_avg - p[0]) <= 2.0 for p in pairs):
                pairs.append((r_avg, {'top': (yt, t0, t1), 'bot': (yb, b0, b1)}))
    pairs.sort(key=lambda p: p[0])
    require(len(pairs) == 2, '衬套专线仅支持单一外径与单一贯通内孔（不含多台阶轴套或端盖）。')
    (bore_r_px, bore_pair), (outer_r_px, outer_pair) = pairs
    require(outer_r_px > bore_r_px + 15, '衬套内外径间距过小。')

    # Bore must run full length between two vertical end faces
    x_left = min(bore_pair['top'][1], bore_pair['bot'][1])
    x_right = max(bore_pair['top'][2], bore_pair['bot'][2])
    length_px = x_right - x_left
    require(length_px >= 60, '衬套长度过短。')

    # Verify NO interior step vertical lines (only the two end faces at x_left and x_right)
    inner_v = [x for x, y0, y1 in vertical
               if x_left + 15 < x < x_right - 15 and y0 >= axis - outer_r_px - 5 and y1 <= axis + outer_r_px + 5]
    require(not inner_v, '主视图内部存在台阶竖线，不属于单径缺口衬套。')

    # Key signature: top outer line is noticeably SHORTER than bottom outer line on the right (or left) due to eccentric notch!
    top_l, top_r = outer_pair['top'][1], outer_pair['top'][2]
    bot_l, bot_r = outer_pair['bot'][1], outer_pair['bot'][2]
    right_gap = bot_r - top_r
    left_gap = top_l - bot_l
    require(right_gap >= 25.0 and abs(left_gap) <= 4.0, '未在右上侧检测到偏心圆柱缺口特征。')

    # Collect thick oblique strokes forming the notch arc in [top_r - 4, x_right + 4] x [axis - outer_r - 4, axis - bore_r]
    arc_strokes = [e for e in thick if e[5] is None and orientation(e) == 'o'
                   and min(e[0], e[2]) >= top_r - 4.0 and max(e[0], e[2]) <= x_right + 4.0
                   and min(e[1], e[3]) >= axis - outer_r_px - 4.0 and max(e[1], e[3]) <= axis - bore_r_px + 4.0]
    arc_pts = []
    for ax, ay, bx, by, *_ in arc_strokes:
        arc_pts.append((ax - x_left, axis - ay))
        arc_pts.append((bx - x_left, axis - by))
    # Deduplicate arc points
    uniq = []
    for p in arc_pts:
        if not any(hypot(p[0] - q[0], p[1] - q[1]) <= 1.0 for q in uniq):
            uniq.append(p)
    require(len(uniq) >= 3, '未能提取偏心缺口的圆弧轮廓点。')
    # Check outer chamfers on bottom outer line (left and right ends)
    chamfers = {}
    if bot_l - x_left >= 3.0:
        chamfers['outer_left'] = bot_l - x_left
    if x_right - bot_r >= 3.0:
        chamfers['outer_right'] = x_right - bot_r

    # Measure arc endpoint drop at x = length_px (min y of arc points near right end)
    right_arc_y = min(p[1] for p in uniq if p[0] >= length_px - 8.0)
    frame = {
        'axis_px': axis, 'x_left_px': x_left, 'x_right_px': x_right,
        'radius_px': float(outer_r_px), 'outline_threshold_pt': threshold,
        'view_box_px': [x_left, axis - outer_r_px, x_right, axis + outer_r_px],
    }
    observed = {
        'length_px': length_px,
        'outer_r_px': float(outer_r_px),
        'bore_r_px': float(bore_r_px),
        'notch_start_px': top_r - x_left,
        'notch_right_y_px': right_arc_y,
        'notch_pts_px': uniq,
        'chamfers': chamfers,
    }
    return {'frame': frame, 'observed': observed}


BUSHING_PROMPT = """这是一张带偏心圆弧缺口的衬套零件全剖图。请严格抄录图中所有尺寸标注，输出一个 JSON 对象：
{
  "overall_length": null,
  "outer_diameter": null,
  "outer_callout": null,
  "bore": {"form": "cylinder 或 thread", "callout": "原样文本"},
  "notch": {"radius": null, "center_beyond_right_end": null, "center_from_axis": null},
  "chamfer_note": null
}
填写规则：
1. overall_length：下方标注的总长（如 44 或 31）。
2. outer_diameter：外圆直径数字（如 24），outer_callout 原样抄写外径文本（如 "Ø24h7"）。
3. bore：中心通孔若标为普通孔径（如 Ø12），form 写 "cylinder"、callout 写 "Ø12"；若标为内螺纹（如 M10），form 写 "thread"、callout 写 "M10"。
4. notch：右上方偏心圆弧缺口的半径 radius（如 31，来自 R31）、圆心向右超出右端面的水平距离 center_beyond_right_end（如 4，若在右端面左侧则填负数）、圆心距中心轴线的竖直距离 center_from_axis（如 40）。
5. chamfer_note：技术要求中的未注倒角原文（如 "未注倒角C1"），没有写 null。
禁止编造尺寸。只返回 JSON。"""


def bind_bushing(observed, raw):
    overall = numeric(raw.get('overall_length'), '衬套总长')
    scale = observed['length_px'] / overall
    mm = lambda px: px / scale

    outer_d = numeric(raw.get('outer_diameter'), '衬套外径')
    require(within(2 * mm(observed['outer_r_px']), outer_d, .06, 1.0),
            f'衬套外径 Ø{outer_d:g} 与图形（约 Ø{2*mm(observed["outer_r_px"]):.1f}）不符。')

    bore_in = raw.get('bore')
    require(isinstance(bore_in, dict) and bore_in.get('form') in ('cylinder', 'thread')
            and isinstance(bore_in.get('callout'), str) and bore_in['callout'].strip(),
            '衬套内孔标注缺失。')
    questions = []
    if bore_in['form'] == 'cylinder':
        bore_d = numeric(bore_in['callout'], '内孔直径')
        require(within(2 * mm(observed['bore_r_px']), bore_d, .08, 1.0),
                f'衬套内孔 Ø{bore_d:g} 与图形（约 Ø{2*mm(observed["bore_r_px"]):.1f}）不符。')
        bore_spec = {'form': 'cylinder', 'callout': bore_in['callout'].strip(), 'diameter': bore_d}
    else:
        th = thread_callout(bore_in['callout'])
        require(within(2 * mm(observed['bore_r_px']), th['minor'], .12, 1.2)
                or within(2 * mm(observed['bore_r_px']), th['nominal'], .08, 1.0),
                f'衬套内螺纹 {th["callout"]} 与图形（约 Ø{2*mm(observed["bore_r_px"]):.1f}）不符。')
        if th['suffix'] not in STANDARD_SUFFIXES:
            questions.append(f'内螺纹代号「{th["callout"]}」后缀请确认。')
        bore_spec = {'form': 'thread', 'callout': th['callout']}

    notch_in = raw.get('notch')
    require(isinstance(notch_in, dict), '偏心圆弧缺口尺寸缺失。')
    rc = numeric(notch_in.get('radius'), '缺口圆弧半径')
    beyond = float(notch_in.get('center_beyond_right_end'))
    cy = numeric(notch_in.get('center_from_axis'), '缺口圆心偏距')
    cx = round(overall + beyond, 6)
    # Cross-check every observed arc point against circle (cx, cy, rc) in mm!
    max_err = max(abs(hypot(mm(u) - cx, mm(v) - cy) - rc) for u, v in observed['notch_pts_px'])
    require(max_err <= 1.2, f'偏心缺口 R{rc:g}（圆心 x={cx:g}、y={cy:g}）与主视图圆弧轮廓偏差过大（{max_err:.2f} mm）。')

    chamfers = []
    ch_text = raw.get('chamfer_note')
    if observed['chamfers']:
        require(isinstance(ch_text, str) and ch_text.strip(), '衬套两端画有倒角，但未读出未注倒角要求。')
        m = re.search(r'C\s*(\d+(?:\.\d+)?)', ch_text.upper())
        require(m, f'技术要求「{ch_text}」中未读出倒角 C 值。')
        c_val = float(m[1])
        for edge, size_px in sorted(observed['chamfers'].items()):
            require(0.35 * c_val - 0.3 <= mm(size_px) <= 2.0 * c_val + 0.6,
                    f'{edge} 倒角图形与「{ch_text.strip()}」不符。')
            chamfers.append({'edge': edge, 'size': c_val, 'source': ch_text.strip()})

    spec = {
        'kind': 'notched_bushing',
        'overall_length': overall,
        'outer_diameter': outer_d,
        'outer_callout': str(raw.get('outer_callout') or f'Ø{outer_d:g}').strip(),
        'bore': bore_spec,
        'chamfers': chamfers,
        'notch': {'cx': cx, 'cy': cy, 'radius': rc},
        'evidence': {'scale_px_per_mm': scale, 'notch_fit_error_mm': round(max_err, 4)},
    }
    return spec, questions


def read_bushing(prepared, jpeg, routes, cancel, data, attempts):
    from PIL import Image
    from shaft_photo import shaft_profiles, visual_json

    reader = routes['interpret'][0]

    def check(raw):
        require(isinstance(raw, dict) and {'overall_length', 'outer_diameter', 'bore', 'notch'} <= set(raw),
                '模型未返回完整的衬套外径、总长、内孔和偏心缺口参数。')
        spec, questions = bind_bushing(prepared['observed'], raw)
        return raw, questions, notched_bushing_part_plan(spec, data)

    page = Image.open(BytesIO(jpeg)).convert('RGB')
    return visual_json(page, BUSHING_PROMPT, reader, shaft_profiles(reader, routes), cancel, check,
                       attempts=attempts, purpose='缺口衬套标注', tries=3, max_tokens=2000)
