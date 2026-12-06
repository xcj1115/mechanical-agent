"""Read a spherical-hub angled lever handle (e.g. Exam 3 Part 6) from a vector PDF page."""
from __future__ import annotations

from io import BytesIO
from math import atan2, degrees, hypot, sqrt
import re

from connections import WorkbenchError
from lever_handle_reconstruction import lever_handle_part_plan
from sleeve_drawing import merged_rows, numeric, orientation, outline_width, overlap, within
from sleeve_reconstruction import require


def prepare(path, page, size_px):
    """Vector-only pass: detect a flattened spherical hub + long inclined tapered arm + center pin circle."""
    from pdf_vectors import page_strokes

    width_px, height_px = size_px
    edges, _ = page_strokes(path, page, size_px)
    threshold = outline_width(edges)
    thick = [e for e in edges if e[4] >= threshold]
    thin = [e for e in edges if e[4] < threshold]

    # 1. Two long nearly-parallel inclined thick lines (the tapered lever arm)
    long_o = [e for e in thick if e[5] is None and orientation(e) == 'o' and hypot(e[2] - e[0], e[3] - e[1]) >= 200.0]
    require(len(long_o) >= 2, '未检测到倾斜手柄杆外轮廓线。')
    arm_pair = None
    for i, e0 in enumerate(long_o):
        a0 = degrees(atan2(-(e0[3] - e0[1]), e0[2] - e0[0])) % 180.0
        for e1 in long_o[i + 1:]:
            a1 = degrees(atan2(-(e1[3] - e1[1]), e1[2] - e1[0])) % 180.0
            diff = abs(a0 - a1)
            diff = min(diff, 180.0 - diff)
            if 0.5 <= diff <= 12.0 and 5.0 <= min(a0, a1) <= 65.0:
                arm_pair = (e0, e1, (a0 + a1) / 2.0, diff)
                break
        if arm_pair:
            break
    require(arm_pair is not None, '未检测到成对的倾斜圆锥手柄杆轮廓。')
    _, _, arm_angle_deg, arm_taper_deg = arm_pair

    # 2. Two symmetric horizontal hub flats (top & bottom of truncated sphere)
    horizontal = [r for r in merged_rows(thick, 'h') if 40 <= r[2] - r[1] <= 0.35 * width_px]
    hub_pair = None
    for i, (ya, a0, a1) in enumerate(horizontal):
        for yb, b0, b1 in horizontal[i + 1:]:
            if 40 <= yb - ya <= 300 and abs(a0 - b0) <= 5.0 and abs(a1 - b1) <= 5.0:
                hub_pair = ((ya + yb) / 2.0, (a0 + a1) / 2.0, yb - ya, a1 - a0)
                break
        if hub_pair:
            break
    require(hub_pair is not None, '未检测到手柄球头上下削平端面。')
    cy_px, cx_px, height_px_hub, flat_w_px = hub_pair
    hub_r_px = hypot(height_px_hub / 2.0, flat_w_px / 2.0)

    # 3. Check vertical hidden bore lines inside the hub (two symmetric thin vertical columns around cx_px)
    thin_v = [r for r in merged_rows(thin, 'v')
              if cx_px - flat_w_px / 2.0 + 4 < r[0] < cx_px + flat_w_px / 2.0 - 4
              and r[2] > cy_px - height_px_hub / 2.0 and r[1] < cy_px + height_px_hub / 2.0]
    bore_xs = sorted({round(r[0]) for r in thin_v if abs(r[0] - cx_px) > 15.0})
    drawn_bore_px = None
    for i, xa in enumerate(bore_xs):
        for xb in bore_xs[i + 1:]:
            if abs((xa + xb) / 2.0 - cx_px) <= 4.0 and xb - xa >= 30.0:
                drawn_bore_px = float(xb - xa)
                break
        if drawn_bore_px:
            break

    return {
        'frame': {'hub_center_px': [cx_px, cy_px], 'hub_radius_px': hub_r_px, 'outline_threshold_pt': threshold},
        'observed': {
            'hub_height_px': height_px_hub,
            'hub_flat_px': flat_w_px,
            'hub_diameter_px': 2.0 * hub_r_px,
            'drawn_bore_px': drawn_bore_px,
            'arm_angle_deg': round(arm_angle_deg, 2),
            'arm_taper_deg': round(arm_taper_deg, 2),
        },
    }


LEVER_PROMPT = """这是一张球头倾斜手柄零件图。请严格抄录图中所有尺寸标注，输出一个 JSON 对象：
{
  "hub_diameter": null,
  "hub_height": null,
  "bore_diameter": null,
  "pin_diameter": null,
  "arm_length": null,
  "arm_angle_deg": null,
  "arm_taper_deg": null,
  "tip_radius": null,
  "fillet_note": null
}
填写规则：
1. hub_diameter：球头直径（如 SØ26 填 26）。
2. hub_height：球头上下削平端面间距（如 17）。
3. bore_diameter：竖直中心孔直径标注（如 Ø20 填 20，Ø12 填 12；原样抄图上数字，不要自行修改）。
4. pin_diameter：中心横向通孔直径（如 Ø4 通孔 填 4）。
5. arm_length：球心至杆端球心的倾斜长度（如 95）。
6. arm_angle_deg：手柄杆中心线相对水平线的倾角（如 20° 填 20）。
7. arm_taper_deg：手柄杆两侧素线的夹角（如 3° 填 3）。
8. tip_radius：手柄杆端球半径（如 SR7 填 7）。
9. fillet_note：技术要求中的未注圆角原文（如 "未注圆角R1"），没有写 null。
禁止编造尺寸。只返回 JSON。"""


def bind_lever(observed, raw, *, user_notes=''):
    d_hub = numeric(raw.get('hub_diameter'), '球头直径')
    h_hub = numeric(raw.get('hub_height'), '球头高度')
    scale = observed['hub_height_px'] / h_hub
    mm = lambda px: px / scale
    require(within(mm(observed['hub_diameter_px']), d_hub, .08, 1.5),
            f'球头直径 SØ{d_hub:g} 与图形（约 SØ{mm(observed["hub_diameter_px"]):.1f}）不符。')

    d_bore_printed = numeric(raw.get('bore_diameter'), '中心孔直径')
    d_pin = numeric(raw.get('pin_diameter'), '销孔直径')
    arm_len = numeric(raw.get('arm_length'), '手柄杆长度')
    arm_angle = numeric(raw.get('arm_angle_deg'), '手柄杆倾角')
    arm_taper = numeric(raw.get('arm_taper_deg'), '手柄杆锥角')
    r_tip = numeric(raw.get('tip_radius'), '杆端球半径')

    require(abs(arm_angle - observed['arm_angle_deg']) <= 3.0,
            f'手柄杆倾角 {arm_angle:g}° 与图形（约 {observed["arm_angle_deg"]:.1f}°）不符。')
    require(abs(arm_taper - observed['arm_taper_deg']) <= 2.5,
            f'手柄杆锥角 {arm_taper:g}° 与图形（约 {observed["arm_taper_deg"]:.1f}°）不符。')

    # Geometric feasibility check on bore_diameter vs SØ sphere flat width!
    R_s, h = d_hub / 2.0, h_hub / 2.0
    flat_d = 2.0 * sqrt(max(0.0, R_s * R_s - h * h))
    questions = []
    d_bore = d_bore_printed
    if d_bore >= flat_d - 1.0:
        # Check whether user_notes explicitly specifies the mating bore diameter (e.g., Ø12 from mating shaft).
        # Prefer explicit diameter symbol (Ø/Φ) so item numbers like "#19 压紧螺杆" are never misread as bore diameter!
        notes_text = user_notes or ''
        m_override = (
            re.search(r'(?:中心孔|安装孔|接口|配合)[^ØøΦφ\r\n]{0,32}[ØøΦφ]\s*(\d+(?:\.\d+)?)', notes_text)
            or re.search(r'(?:中心孔|安装孔|接口)[^\d#\r\n]{0,12}(\d+(?:\.\d+)?)', notes_text)
        )
        drawn_bore_mm = mm(observed['drawn_bore_px']) if observed.get('drawn_bore_px') else None
        if m_override:
            d_bore = float(m_override[1])
            questions.append(
                f'图纸标注中心孔 Ø{d_bore_printed:g} 超出 SØ{d_hub:g}×{h_hub:g} 削平端面直径 Ø{flat_d:.2f}，'
                f'已按用户指定的装配接口尺寸 Ø{d_bore:g} 建模（与图面虚线约 Ø{drawn_bore_mm:.1f} 一致）。'
                if drawn_bore_mm else
                f'图纸标注中心孔 Ø{d_bore_printed:g} 超出削平端面直径 Ø{flat_d:.2f}，已按指定接口 Ø{d_bore:g} 建模。'
            )
        else:
            hint = f'（图面虚线实测约 Ø{drawn_bore_mm:.1f}）' if drawn_bore_mm else ''
            raise WorkbenchError(
                f'图纸标注中心孔 Ø{d_bore_printed:g} 超出 SØ{d_hub:g} 球头削平端面直径 Ø{flat_d:.2f}{hint}，'
                '物理上会切断端面，请核对配合件接口直径并在任务说明中确认（如“中心孔按配合接口 Ø12”）。'
            )

    r_fillet = 0.0
    f_note = raw.get('fillet_note')
    if isinstance(f_note, str) and f_note.strip():
        m = re.search(r'R\s*(\d+(?:\.\d+)?)', f_note.upper())
        require(m, f'技术要求「{f_note}」中未读出圆角 R 值。')
        r_fillet = float(m[1])

    spec = {
        'kind': 'lever_handle',
        'hub_diameter': d_hub, 'hub_height': h_hub, 'bore_diameter': d_bore, 'pin_diameter': d_pin,
        'arm_length': arm_len, 'arm_angle_deg': arm_angle, 'arm_taper_deg': arm_taper,
        'tip_radius': r_tip, 'fillet_radius': r_fillet,
        'evidence': {'scale_px_per_mm': scale, 'printed_bore_diameter': d_bore_printed},
    }
    return spec, questions


def read_lever(prepared, jpeg, routes, cancel, data, attempts, *, user_notes=''):
    from PIL import Image
    from shaft_photo import shaft_profiles, visual_json

    reader = routes['interpret'][0]

    def check(raw):
        require(isinstance(raw, dict) and {'hub_diameter', 'hub_height', 'bore_diameter', 'pin_diameter',
                                           'arm_length', 'arm_angle_deg', 'arm_taper_deg', 'tip_radius'} <= set(raw),
                '模型未返回完整的球头手柄几何标注。')
        spec, questions = bind_lever(prepared['observed'], raw, user_notes=user_notes)
        return raw, questions, lever_handle_part_plan(spec, data)

    page = Image.open(BytesIO(jpeg)).convert('RGB')
    return visual_json(page, LEVER_PROMPT, reader, shaft_profiles(reader, routes), cancel, check,
                       attempts=attempts, purpose='球头手柄标注', tries=3, max_tokens=2000)
