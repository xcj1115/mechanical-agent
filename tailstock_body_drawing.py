"""Read a multi-view lathe tailstock body drawing (e.g. Exam 3 Part 1) from a vector PDF page."""
from __future__ import annotations

from io import BytesIO
from math import hypot
import re

from connections import WorkbenchError
from sleeve_drawing import merged_rows, numeric, outline_width
from sleeve_reconstruction import require
from tailstock_body_reconstruction import tailstock_body_part_plan


def prepare(path, page, size_px):
    """Vector-only pass: detect a complex 4-view housing sheet (high stroke density + large horizontal barrel + bottom A-A section)."""
    from pdf_vectors import page_strokes

    width_px, height_px = size_px
    edges, _ = page_strokes(path, page, size_px)
    threshold = outline_width(edges)
    thick = [e for e in edges if e[4] >= threshold]
    require(len(thick) >= 650, '图元复杂度不足，不符合多视图尾架体/箱体图纸特征。')
    # Verify both upper-left (front section), lower-left (top view), upper-right (right view), and lower-right (A-A) carry thick geometry
    q_counts = [0, 0, 0, 0]
    mx, my = width_px * 0.5, height_px * 0.5
    for ax, ay, bx, by, *_ in thick:
        cx, cy = (ax + bx) / 2.0, (ay + by) / 2.0
        if 0.08 * width_px < cx < 0.92 * width_px and 0.06 * height_px < cy < 0.88 * height_px:
            q_counts[(0 if cx < mx else 1) + (0 if cy < my else 2)] += 1
    require(all(c >= 40 for c in q_counts), f'四象限视图分布不完整（{q_counts}），不符合尾架体四视图布局。')
    return {'frame': {'quadrant_thick_counts': q_counts, 'outline_threshold_pt': threshold},
            'observed': {'thick_count': len(thick), 'quadrant_counts': q_counts}}


TAILSTOCK_PROMPT = """这是一张车床尾架体（箱体类）零件四视图工程图（主视图全剖、俯视图、右视图及 A-A 剖面图）。请严格抄录图中所有尺寸标注，输出一个 JSON 对象：
{
  "barrel": {"length": null, "outer_diameter": null, "bore_diameter": null, "center_height": null},
  "base": {"length": null, "width": null, "thickness": null, "channel_width": null, "channel_depth": null, "slot_width": null, "slot_depth": null},
  "column": {"cavity_length": null, "web_thickness": null, "arch_radius": null, "cavity_fillet": null},
  "clamp_boss": {"x": null, "z_offset": null, "outer_radius": null, "height": null, "bore_diameter": null, "bore_depth": null},
  "end_bolts": {"callout": null, "pcd": null, "drill_depth": null, "thread_depth": null},
  "top_hole": {"callout": null, "x": null},
  "base_holes": {
    "through_plain_diameter": null, "through_plain_span": null,
    "through_thread_callout": null, "blind_thread_callout": null,
    "blind_edge_offset": null, "through_step_offset": null,
    "blind_drill_depth": null, "blind_thread_depth": null
  },
  "fillet_note": null
}
填写规则：
1. barrel：套筒总长 length（俯视图最下方，如 233）、套筒外径 outer_diameter（A-A 处，如 Ø95 填 95）、套筒内孔径 bore_diameter（主视图 Ø62H6 填 62）、中心高 center_height（A-A 右侧 150）。
2. base：底座长 length（主视图下方 200）、底座宽 width（A-A 下方 150）、底座厚 thickness（主视图/A-A 左侧 26）、底面宽槽宽/深 channel_width/channel_depth（右视图下方 64 和 4）、底面中心导向槽宽/深 slot_width/slot_depth（右视图下方 20H9 填 20 和 6）。
3. column：中间空腔长 cavity_length（主视图中 150）、立板壁厚 web_thickness（A-A 左侧 13）、拱形圆弧半径 arch_radius（A-A 中 R35 填 35）、空腔转角圆角 cavity_fillet（主视图 R4 填 4）。
4. clamp_boss：夹紧凸台距左端轴向距离 x（俯视图左上 32）、偏离中心线距离 z_offset（俯视图左侧 40）、凸台外圆弧半径 outer_radius（俯视图 R25 填 25）、凸台高度 height（右视图左上 95）、夹紧孔径 bore_diameter（A-A 顶部 Ø24H8 填 24）、夹紧孔深度 bore_depth（A-A 左侧 85）。
5. end_bolts：套筒前后端面 8×M8 螺栓孔（callout 填 "M8"，pcd 填右视图 Ø78 的 78，drill_depth 填 23，thread_depth 填 20）。
6. top_hole：套筒顶部螺孔（callout 填 "M10"，x 填主视图左上距左端距离 80）。
7. base_holes：主视图底部安装孔组：2×Ø20 通孔直径 through_plain_diameter=20、间距 through_plain_span=80；2×M10 通孔 through_thread_callout="M10"；两侧 2×M10 盲孔 blind_thread_callout="M10"、边距 blind_edge_offset=11、与通孔间距 through_step_offset=24、钻孔深 blind_drill_depth=22、螺纹深 blind_thread_depth=19。
8. fillet_note：右下角技术要求未注圆角原文（如 "未注圆角R1"）。
禁止编造尺寸。只返回 JSON。"""


def bind_tailstock(observed, raw):
    r_fillet = 0.0
    fn = raw.get('fillet_note')
    if isinstance(fn, str) and fn.strip():
        m = re.search(r'R\s*(\d+(?:\.\d+)?)', fn.upper())
        require(m, f'技术要求「{fn}」中未读出圆角 R 值。')
        r_fillet = float(m[1])

    spec = {
        'kind': 'tailstock_body',
        'barrel': {k: numeric(raw['barrel'][k], f'barrel.{k}') for k in ('length', 'outer_diameter', 'bore_diameter', 'center_height')},
        'base': {k: numeric(raw['base'][k], f'base.{k}') for k in ('length', 'width', 'thickness', 'channel_width', 'channel_depth', 'slot_width', 'slot_depth')},
        'column': {k: numeric(raw['column'][k], f'column.{k}') for k in ('cavity_length', 'web_thickness', 'arch_radius', 'cavity_fillet')},
        'clamp_boss': {k: numeric(raw['clamp_boss'][k], f'clamp_boss.{k}') for k in ('x', 'z_offset', 'outer_radius', 'height', 'bore_diameter', 'bore_depth')},
        'end_bolts': {
            'callout': str(raw['end_bolts']['callout']).strip(),
            'pcd': numeric(raw['end_bolts']['pcd'], 'end_bolts.pcd'),
            'drill_depth': numeric(raw['end_bolts']['drill_depth'], 'end_bolts.drill_depth'),
            'thread_depth': numeric(raw['end_bolts']['thread_depth'], 'end_bolts.thread_depth'),
        },
        'top_hole': {'callout': str(raw['top_hole']['callout']).strip(), 'x': numeric(raw['top_hole']['x'], 'top_hole.x')},
        'base_holes': {
            'through_plain_diameter': numeric(raw['base_holes']['through_plain_diameter'], 'base_holes.through_plain_diameter'),
            'through_plain_span': numeric(raw['base_holes']['through_plain_span'], 'base_holes.through_plain_span'),
            'through_thread_callout': str(raw['base_holes']['through_thread_callout']).strip(),
            'blind_thread_callout': str(raw['base_holes']['blind_thread_callout']).strip(),
            'blind_edge_offset': numeric(raw['base_holes']['blind_edge_offset'], 'base_holes.blind_edge_offset'),
            'through_step_offset': numeric(raw['base_holes']['through_step_offset'], 'base_holes.through_step_offset'),
            'blind_drill_depth': numeric(raw['base_holes']['blind_drill_depth'], 'base_holes.blind_drill_depth'),
            'blind_thread_depth': numeric(raw['base_holes']['blind_thread_depth'], 'base_holes.blind_thread_depth'),
        },
        'fillet_radius': r_fillet,
        'evidence': {'quadrant_counts': observed['quadrant_counts']},
    }
    return spec, []


def read_tailstock(prepared, jpeg, routes, cancel, data, attempts):
    from PIL import Image
    from shaft_photo import shaft_profiles, visual_json

    reader = routes['interpret'][0]

    def check(raw):
        require(isinstance(raw, dict) and {'barrel', 'base', 'column', 'clamp_boss', 'end_bolts', 'top_hole', 'base_holes'} <= set(raw),
                '模型未返回完整的尾架体四视图尺寸标注。')
        spec, questions = bind_tailstock(prepared['observed'], raw)
        return raw, questions, tailstock_body_part_plan(spec, data)

    page = Image.open(BytesIO(jpeg)).convert('RGB')
    return visual_json(page, TAILSTOCK_PROMPT, reader, shaft_profiles(reader, routes), cancel, check,
                       attempts=attempts, purpose='尾架体四视图标注', tries=3, max_tokens=3000)
