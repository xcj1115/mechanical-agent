"""Read a simple flat-ring / custom washer full-section drawing from a vector PDF page."""
from __future__ import annotations

from io import BytesIO
from math import pi

from connections import WorkbenchError
from pdf_input import pdf_part_plan
from sleeve_drawing import merged_rows, numeric, outline_width, overlap
from sleeve_reconstruction import require


RING_PROMPT = (
    '这是单件圆环/平垫圈的轴向全剖工程图。请只读取图中标注的三个名义毫米数值，'
    '返回一个 JSON 对象，根对象只允许包含 outer_diameter、inner_diameter、thickness 三个字段。'
    '外径如 Ø40 填 40，内孔径如 Ø24 填 24，厚度如 8 填 8；不要编造图中没有的尺寸。'
)


def prepare(path, page, size_px):
    """Vector-only pass: detect a single-view symmetric flat ring / washer cross-section."""
    from pdf_vectors import page_strokes

    width_px, height_px = size_px
    edges, px_per_pt = page_strokes(path, page, size_px)
    threshold = outline_width(edges)
    thick = [
        e for e in edges
        if e[4] >= threshold
        and max(e[1], e[3]) < 0.85 * height_px
        and min(e[0], e[2]) > 0.03 * width_px
        and max(e[0], e[2]) < 0.97 * width_px
        and min(e[1], e[3]) > 0.03 * height_px
    ]
    horizontal = [r for r in merged_rows(thick, 'h') if 10.0 <= (r[2] - r[1]) < 0.75 * width_px]
    vertical = [r for r in merged_rows(thick, 'v') if 20.0 <= (r[2] - r[1]) < 0.75 * height_px]

    require(len(horizontal) == 4, '未在 PDF 页上找到简单圆环/垫圈的 4 条对称轮廓线。')
    ys = sorted(horizontal, key=lambda r: r[0])
    x0 = min(r[1] for r in ys)
    x1 = max(r[2] for r in ys)
    t_px = x1 - x0
    require(t_px >= 12.0 and all(abs(r[1] - x0) <= 4.0 and abs(r[2] - x1) <= 4.0 for r in ys),
            '圆环截面左右端面不对齐。')

    axis = (ys[0][0] + ys[3][0]) / 2.0
    require(abs(((ys[1][0] + ys[2][0]) / 2.0) - axis) <= 3.0, '圆环内孔与外圆不共轴。')
    od_px = ys[3][0] - ys[0][0]
    id_px = ys[2][0] - ys[1][0]
    require(od_px > id_px + 12.0 and id_px >= 12.0 and 1.2 <= od_px / t_px <= 20.0,
            '圆环外径/内径/厚度比例超出范围。')

    left_v = [v for v in vertical if abs(v[0] - x0) <= 4.0 and overlap(v[1], v[2], ys[0][0], ys[3][0]) >= 0.8 * od_px]
    right_v = [v for v in vertical if abs(v[0] - x1) <= 4.0 and overlap(v[1], v[2], ys[0][0], ys[3][0]) >= 0.8 * od_px]
    require(bool(left_v and right_v), '圆环截面缺少左右端面轮廓线。')

    outside = [e for e in thick if max(e[0], e[2]) < x0 - 15.0 or min(e[0], e[2]) > x1 + 15.0]
    require(len(outside) <= 4, '图面存在附加轮廓视图，不按单视图圆环处理。')

    return {
        'frame': {'size_px': list(size_px), 'px_per_pt': round(px_per_pt, 4)},
        'size_px': size_px,
        'px_per_pt': px_per_pt,
        'observed': {
            'od_px': round(od_px, 2),
            'id_px': round(id_px, 2),
            't_px': round(t_px, 2),
            'od_over_t': round(od_px / t_px, 4),
            'id_over_od': round(id_px / od_px, 4),
            'box_norm': [
                round(x0 / width_px, 4), round(ys[0][0] / height_px, 4),
                round(x1 / width_px, 4), round(ys[3][0] / height_px, 4),
            ],
        },
    }


def bind_ring(observed, raw):
    """Validate vision-read (outer_diameter, inner_diameter, thickness) against PDF vector proportions."""
    require(isinstance(raw, dict), '圆环识图结果不是 JSON 对象。')
    od = numeric(raw.get('outer_diameter'), '外径')
    id_ = numeric(raw.get('inner_diameter'), '内径')
    t = numeric(raw.get('thickness'), '厚度')
    require(od > id_ + 1.0 and id_ > 0.5 and t > 0.3,
            f'圆环尺寸关系不合法：外径 Ø{od:g}、内径 Ø{id_:g}、厚度 {t:g}。')

    obs_ratio_t = observed['od_over_t']
    obs_ratio_id = observed['id_over_od']
    got_ratio_t = od / t
    got_ratio_id = id_ / od
    require(abs(got_ratio_t - obs_ratio_t) / max(obs_ratio_t, 1e-3) <= 0.14,
            f'外径/厚度比 {got_ratio_t:.2f} 与矢量图面比例 {obs_ratio_t:.2f} 不符。')
    require(abs(got_ratio_id - obs_ratio_id) <= 0.08,
            f'内径/外径比 {got_ratio_id:.2f} 与矢量图面比例 {obs_ratio_id:.2f} 不符。')

    x0, y0, x1, y1 = observed['box_norm']
    od_box = [max(0.02, round(x0 - 0.24, 4)), y0, max(0.06, round(x0 - 0.14, 4)), y1]
    id_box = [max(0.04, round(x0 - 0.14, 4)), round(y0 + (y1 - y0) * 0.2, 4), max(0.08, round(x0 - 0.04, 4)), round(y1 - (y1 - y0) * 0.2, 4)]
    t_box = [x0, min(0.92, round(y1 + 0.02, 4)), x1, min(0.96, round(y1 + 0.10, 4))]
    sec_box = [x0, y0, x1, y1]
    return {
        'kind': 'plain_ring',
        'dimensions': [
            {'role': 'outer_diameter', 'mm': od, 'view': '主视图', 'box': od_box},
            {'role': 'inner_diameter', 'mm': id_, 'view': '主视图', 'box': id_box},
            {'role': 'thickness', 'mm': t, 'view': '主视图', 'box': t_box},
        ],
        'concentric_through': {'view': '主视图', 'box': sec_box},
    }


def read_ring(prepared, jpeg, routes, cancel, data, attempts):
    """Read and vector-verify a flat ring / washer drawing using 1 vision call."""
    from PIL import Image
    from shaft_photo import shaft_profiles, visual_json

    reader = routes['interpret'][0]

    def check(raw):
        spec = bind_ring(prepared['observed'], raw)
        plan = pdf_part_plan(spec, data)
        od = next(d['mm'] for d in spec['dimensions'] if d['role'] == 'outer_diameter')
        id_ = next(d['mm'] for d in spec['dimensions'] if d['role'] == 'inner_diameter')
        t = next(d['mm'] for d in spec['dimensions'] if d['role'] == 'thickness')
        plan['expected_volume_mm3'] = round(pi / 4.0 * (od * od - id_ * id_) * t, 4)
        return raw, [], plan

    page = Image.open(BytesIO(jpeg)).convert('RGB')
    return visual_json(
        page, RING_PROMPT, reader, shaft_profiles(reader, routes), cancel, check,
        attempts=attempts, purpose='圆环/垫圈标注', tries=3, max_tokens=1000,
    )
