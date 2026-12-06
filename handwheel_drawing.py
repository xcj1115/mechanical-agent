"""Read a spoked handwheel drawing (section view + front wheel view, e.g. Exam 3 Part 11) from a vector PDF page."""
from __future__ import annotations

from io import BytesIO
from math import hypot
import re

from connections import WorkbenchError
from flange_cover_drawing import _cluster_polylines, _fit_circle
from handwheel_reconstruction import handwheel_part_plan
from sleeve_drawing import numeric, outline_width, within
from sleeve_reconstruction import require


def prepare(path, page, size_px):
    """Vector-only pass: detect a large right circular view with 3+ concentric wheel circles (OD, ID, hub, bore) + left section."""
    from pdf_vectors import page_strokes

    width_px, height_px = size_px
    edges, _ = page_strokes(path, page, size_px)
    threshold = outline_width(edges)
    thick = [e for e in edges if e[4] >= threshold]

    # Right view circles (x > 0.30 * width_px)
    right_short = [e for e in thick if min(e[0], e[2]) > 0.30 * width_px and hypot(e[2] - e[0], e[3] - e[1]) <= 90.0]
    circles = []
    for comp in _cluster_polylines(right_short, tol=3.0):
        if len(comp) < 8:
            continue
        pts = [(e[0], e[1]) for e in comp]
        res = _fit_circle(pts)
        if res is None:
            continue
        cx, cy, r, err = res
        if err <= max(2.2, 0.03 * r) and r >= 15.0:
            circles.append((cx, cy, r))
    require(len(circles) >= 2, '未在右侧视图中检测到手轮同心圆轮廓。')
    outer = max(circles, key=lambda c: c[2])
    ecx, ecy, er = outer
    require(er >= 180.0, '右侧外圆尺寸过小，不符合大型手轮特征。')

    # Handwheel has large outer circle + hub circle + inner rim arcs + small handle hole on rim (NO symmetric 4x bolt circle)
    concentric = sorted([c for c in circles if hypot(c[0] - ecx, c[1] - ecy) <= 10.0], key=lambda c: c[2])
    off_center = [c for c in circles if 15.0 < hypot(c[0] - ecx, c[1] - ecy) < er - 5.0 and c[2] < 0.25 * er]
    # Specifically distinguish from flanged covers (which have >= 2 equal-PCD bolt holes)
    require(len(off_center) <= 2, '检测到多孔分度圆阵列，按端盖/法兰路线处理。')
    # Check left section view has inclined spoke strokes (len > 80) spanning between hub and rim!
    left_thick = [e for e in thick if max(e[0], e[2]) < ecx - er + 10.0 and min(e[0], e[2]) > 80.0]
    inclined = [e for e in left_thick if hypot(e[2] - e[0], e[3] - e[1]) >= 90.0
                and abs(e[2] - e[0]) >= 25.0 and abs(e[3] - e[1]) >= 80.0]
    require(len(inclined) >= 2, '左侧剖视图中未检测到倾斜轮辐轮廓。')

    return {
        'frame': {'end_center_px': [ecx, ecy], 'rim_outer_r_px': er, 'outline_threshold_pt': threshold},
        'observed': {
            'rim_od_px': 2.0 * er,
            'concentric_radii_px': [round(c[2], 1) for c in concentric],
            'inclined_spoke_lines': len(inclined),
        },
    }


HANDWHEEL_PROMPT = """这是一张带倾斜轮辐的手轮零件图（左侧为全剖视图，右侧为主视图）。请严格抄录图中所有尺寸标注，输出一个 JSON 对象：
{
  "overall_width": null,
  "rim_od": null,
  "rim_id": null,
  "hub_diameter": null,
  "hub_length": null,
  "bore_diameter": null,
  "keyway": {"width": null, "opposite_to_floor": null},
  "spokes": {"count": null, "diameter": null, "back_offset": null},
  "handle_thread": {"callout": null, "radius": null},
  "fillet_note": null
}
填写规则：
1. overall_width：左剖视图最上方从最左轮缘到最右轮毂端面的总宽（如 42）。
2. rim_od / rim_id：主视图中轮缘外径（如 Ø130 填 130）和轮缘内径（如 Ø90 填 90）。
3. hub_diameter / hub_length：左剖视图中轮毂外径（如 Ø38 填 38）和轮毂轴向长度（如 20）。
4. bore_diameter：主视图中中心孔直径（如 Ø16 填 16）。
5. keyway：中心孔键槽宽度 width（如 5）与孔最远侧至槽底尺寸 opposite_to_floor（如 19，注意不要与槽宽混淆）；无键槽写 null。
6. spokes：主视图中均匀分布的轮辐数量 count（如 3）、轮辐移出断面圆形直径 diameter（如 Ø12 填 12）、左剖视图下方轮辐后端面距轮毂后端面的距离 back_offset（如 3）。
7. handle_thread：主视图轮缘顶部的手柄安装螺纹代号 callout（如 "M10"）及左剖视图中该孔中心距轴线的距离 radius（如 55）；无螺纹孔写 null。
8. fillet_note：技术要求中的未注圆角原文（如 "未注圆角R2"）；没有写 null。
禁止编造尺寸。只返回 JSON。"""


def bind_handwheel(observed, raw):
    rim_od = numeric(raw.get('rim_od'), '轮缘外径')
    scale = observed['rim_od_px'] / rim_od
    overall = numeric(raw.get('overall_width'), '手轮总宽')
    rim_id = numeric(raw.get('rim_id'), '轮缘内径')
    hub_d = numeric(raw.get('hub_diameter'), '轮毂外径')
    hub_l = numeric(raw.get('hub_length'), '轮毂长度')
    bore_d = numeric(raw.get('bore_diameter'), '中心孔直径')

    kw_in = raw.get('keyway')
    kw_spec = None
    if isinstance(kw_in, dict) and kw_in.get('width') is not None:
        kw_spec = {'width': numeric(kw_in['width'], '键槽宽度'),
                   'opposite_to_floor': numeric(kw_in['opposite_to_floor'], '孔底至槽底尺寸')}

    sp_in = raw.get('spokes')
    require(isinstance(sp_in, dict), '轮辐标注缺失。')
    sp_spec = {'count': int(numeric(sp_in.get('count'), '轮辐数量')),
               'diameter': numeric(sp_in.get('diameter'), '轮辐直径'),
               'back_offset': float(sp_in.get('back_offset') or 0.0)}

    th_in = raw.get('handle_thread')
    th_spec = None
    if isinstance(th_in, dict) and th_in.get('callout'):
        th_spec = {'callout': str(th_in['callout']).strip(), 'radius': numeric(th_in.get('radius'), '手柄孔中心距')}

    r_fillet = 0.0
    f_note = raw.get('fillet_note')
    if isinstance(f_note, str) and f_note.strip():
        m = re.search(r'R\s*(\d+(?:\.\d+)?)', f_note.upper())
        require(m, f'技术要求「{f_note}」中未读出圆角 R 值。')
        r_fillet = float(m[1])

    spec = {
        'kind': 'handwheel',
        'overall_width': overall, 'rim_od': rim_od, 'rim_id': rim_id,
        'hub_diameter': hub_d, 'hub_length': hub_l, 'bore_diameter': bore_d,
        'keyway': kw_spec, 'spokes': sp_spec, 'handle_thread': th_spec,
        'fillet_radius': r_fillet, 'evidence': {'scale_px_per_mm': scale},
    }
    return spec, []


def read_handwheel(prepared, jpeg, routes, cancel, data, attempts):
    from PIL import Image
    from shaft_photo import shaft_profiles, visual_json

    reader = routes['interpret'][0]

    def check(raw):
        require(isinstance(raw, dict) and {'overall_width', 'rim_od', 'rim_id', 'hub_diameter',
                                           'hub_length', 'bore_diameter', 'spokes'} <= set(raw),
                '模型未返回完整的手轮尺寸标注。')
        spec, questions = bind_handwheel(prepared['observed'], raw)
        return raw, questions, handwheel_part_plan(spec, data)

    page = Image.open(BytesIO(jpeg)).convert('RGB')
    return visual_json(page, HANDWHEEL_PROMPT, reader, shaft_profiles(reader, routes), cancel, check,
                       attempts=attempts, purpose='手轮尺寸标注', tries=3, max_tokens=2400)
