"""Selected PDF page evidence and the native geometry supported for that input."""
from __future__ import annotations

import base64
from contextlib import closing
from io import BytesIO
from math import isfinite, isclose, pi

from cad_sources import MAX_FILE_BYTES, fingerprint
from connections import WorkbenchError
from reconstruction import TOL, validate_plan

PHOTO_FORMATS = {'.png': 'PNG', '.jpg': 'JPEG', '.jpeg': 'JPEG', '.webp': 'WEBP',
                 '.bmp': 'BMP', '.tif': 'TIFF', '.tiff': 'TIFF'}

PHOTO_GEOMETRY = (
    '写入 drawing_geometry。等径正交圆柱交集的对象只含 kind（值为 orthogonal_cylinder_intersection）和 dimensions。'
    '等厚矩形板的对象只含 kind（值为 rectangular_plate）、dimensions 和 holes，无孔时 holes 必须写成 []，有孔时至多 8 项。'
    '简单圆环只含 kind（值为 plain_ring）、dimensions 和 concentric_through，示例：'
    '{"kind":"plain_ring","dimensions":[{"role":"outer_diameter","mm":40,"view":"主视图","box":[0.1,0.1,0.2,0.2]},'
    '{"role":"inner_diameter","mm":24,"view":"主视图","box":[0.2,0.2,0.3,0.3]},'
    '{"role":"thickness","mm":8,"view":"主视图","box":[0.4,0.6,0.5,0.7]}],'
    '"concentric_through":{"view":"主视图","box":[0.4,0.1,0.5,0.6]}}。'
    'concentric_through 是表示同轴贯穿的视图证据，含 view 和 box，定位到显示两侧孔壁连通两端的轴剖区域。'
    'dimensions 必须是恰有三个对象的数组。圆柱交集三项的 role 分别是 diameter_a、diameter_b、span，'
    '矩形板三项的 role 分别是 width、height、thickness。圆环三项分别是 outer_diameter、inner_diameter、thickness，'
    '厚度来自轴剖，直径可来自同一轴剖或端视图，两条尺寸与其各自实际标注对应。台阶孔、开口、键槽及附加孔不属于简单圆环。'
    '圆柱交集必须辨别外圆和孔口，核对两张圆形正投影、第三向外廓、轴线和相贯轮廓。'
    '每个孔为 {"diameter":尺寸项,"x":尺寸项,"y":尺寸项,"through":{"view":"视图名","box":[左,上,右,下]}}。'
    'x、y 分别是该孔中心至同一主视图左边与下边的明确标注距离，尺寸项只含 mm、view、box。'
    'dimensions 的尺寸项另含 role。box 用原图左上原点的 0 至 1 坐标定位实际尺寸文字或贯穿证明。'
    '必须从投影或标注证明所有孔均贯穿。图中若有其他特征或缺少任何驱动尺寸、孔位、所需视图或贯穿证据，写 null。'
)
PDF_GEOMETRY = PHOTO_GEOMETRY.replace('drawing_geometry', 'pdf_geometry', 1) + ' 证据全部来自所选 PDF 物理页。'


def read_drawing_photo(path):
    from PIL import Image, ImageOps

    expected = PHOTO_FORMATS.get(path.suffix.lower())
    if not expected or not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
        raise WorkbenchError('请选择 128 MB 以内的 JPG、PNG、WebP、BMP 或 TIFF 图纸图片。')
    digest = fingerprint(path)
    try:
        with Image.open(path) as source:
            if source.format != expected or source.width * source.height > 50_000_000 or getattr(source, 'n_frames', 1) != 1:
                raise WorkbenchError('图纸图片格式不符、多页或超过 5000 万像素。请选择单张图片。')
            image = ImageOps.exif_transpose(source).convert('RGBA')
            image.thumbnail((2200, 2200), Image.Resampling.LANCZOS)
            paper = Image.new('RGB', image.size, 'white')
            paper.paste(image, mask=image.getchannel('A'))
            for quality in (92, 82, 72):
                with BytesIO() as stream:
                    paper.save(stream, 'JPEG', quality=quality, optimize=True)
                    jpeg = stream.getvalue()
                if len(jpeg) <= 730_000:
                    break
            else:
                raise WorkbenchError('照片预览过大，请裁去图纸以外的背景后重试。')
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise WorkbenchError('无法读取图纸图片，请检查文件是否损坏。') from error
    if fingerprint(path) != digest:
        raise WorkbenchError('读取期间图纸图片发生变化，请重试。')
    return {'format': 'PHOTO', 'backend': 'Pillow', 'source_sha256': digest, 'image_size_px': list(paper.size),
            'requested_unit': 'mm', 'evidence': [{'id': 'drawing-photo', 'type': 'drawing_photo'}]}, jpeg


def read_pdf_page(path, page):
    import pypdfium2 as pdfium
    from pdf_vectors import PDFIUM_LOCK

    if (type(page) is not int or page < 1 or not path.is_file()
            or path.stat().st_size > MAX_FILE_BYTES):
        raise WorkbenchError('请选择 128 MB 以内的 PDF 和有效的物理页码。')
    digest = fingerprint(path)
    try:
        with PDFIUM_LOCK, pdfium.PdfDocument(path) as document:
            count = len(document)
            if page > count:
                raise WorkbenchError(f'PDF 共 {count} 页，所选第 {page} 页超出范围。')
            with closing(document[page-1]) as sheet:
                w, h = sheet.get_size()
                if not all(isfinite(n) and n > 0 for n in (w, h)):
                    raise WorkbenchError('PDF 页尺寸无效。')
                with closing(sheet.get_textpage()) as words:
                    text = words.get_text_bounded()[:3600]
                with closing(sheet.render(scale=min(4., 1700/max(w, h)), fill_color=(255,255,255,255))) as bitmap:
                    image = bitmap.to_pil().convert('RGB')
                    with BytesIO() as stream:
                        image.save(stream, 'JPEG', quality=92, optimize=True)
                        jpeg = stream.getvalue()
    except (ValueError, OverflowError, OSError, pdfium.PdfiumError) as exc:
        raise WorkbenchError('PDF 无法打开或渲染，请检查文件完整性和加密设置。') from exc
    if len(jpeg) > 730_000:
        raise WorkbenchError('所选 PDF 页的预览过大，请裁切或压缩图页后重试。')
    if fingerprint(path) != digest:
        raise WorkbenchError('PDF 读取期间发生变化，请重试。')
    ident = f'pdf-page-{page}'
    return {'format': 'PDF', 'backend': 'PDFium', 'source_sha256': digest,
            'page': page, 'page_count': count, 'requested_unit': 'mm',
            'page_size_pt': [w,h], 'evidence': [{'id': ident, 'type': 'pdf_selected_page', 'text': text}]}, jpeg


def pdf_image(jpeg):
    return 'data:image/jpeg;base64,' + base64.b64encode(jpeg).decode('ascii')


def locate(item, *, dimension):
    fields = {'view', 'box', 'mm'} if dimension else {'view', 'box'}
    if not isinstance(item, dict) or set(item) != fields:
        raise WorkbenchError('图纸证据须包含实际标注所在视图及图中区域。')
    view, box = item['view'], item['box']
    if (not isinstance(view, str) or not 1 <= len(view.strip()) <= 80 or not isinstance(box, list) or len(box) != 4
            or any(type(n) not in (int, float) or not 0 <= n <= 1 for n in box)
            or not (box[0] < box[2] and box[1] < box[3])):
        raise WorkbenchError('图纸上的尺寸或贯穿证据位置无效。')
    if dimension and (type(item['mm']) not in (int, float) or not .01 <= item['mm'] <= 10_000):
        raise WorkbenchError('图纸标注的毫米尺寸超出支持范围。')
    return {**item, 'view': view.strip()}


def ring_part_plan(spec, data):
    roles = ('outer_diameter', 'inner_diameter', 'thickness')
    if (set(spec) != {'kind', 'dimensions', 'concentric_through'}
            or not isinstance(spec['dimensions'], list) or len(spec['dimensions']) != 3):
        raise WorkbenchError('圆环建模需有内径、外径、厚度及同轴贯穿的轴剖证据。')
    dims = {}
    for item in spec['dimensions']:
        if not isinstance(item, dict) or item.get('role') not in roles or item['role'] in dims:
            raise WorkbenchError('圆环的内径、外径和厚度各须对应一处明确标注。')
        dims[item['role']] = locate({k: v for k, v in item.items() if k != 'role'}, dimension=True)
    through = locate(spec['concentric_through'], dimension=False)
    if (through['view'] != dims['thickness']['view']
            or len({tuple(item['box']) for item in (*dims.values(), through)}) != 4):
        raise WorkbenchError('圆环须从同一轴剖证明厚度和贯穿，并分别定位剖面及三处尺寸标注。')
    outer, inner, depth = (dims[key]['mm'] for key in roles)
    if outer - inner <= 2*TOL:
        raise WorkbenchError('圆环内外径冲突或壁厚低于几何核验精度。')
    ident = data['evidence'][0]['id']
    source_kind = 'pdf' if data.get('page') else 'photo'
    return {
        'kind': spec['kind'], 'coverage': f'complete_for_{source_kind}_plain_ring',
        'source_sha256': data['source_sha256'], 'unit': data['requested_unit'], 'page_evidence_id': ident,
        'drawing_geometry': {'kind': spec['kind'], 'dimensions': [{'role': key, **dims[key]} for key in roles],
                             'concentric_through': through},
        'depth_mm': depth, 'outer_circle_mm': (0., 0., outer/2), 'holes_mm': [(0., 0., inner/2)],
        'envelope_mm': [outer, outer, depth], 'area_mm2': pi*(outer/2)**2, 'combine_through_holes': True,
        'datum': {'references': [ident], 'source': '两同轴圆的中心与拉伸起始面。'},
        'ordered_operations': [{'feature': '同轴双圆一次拉伸', 'depth_mm': depth}],
    }


def photo_part_plan(spec, data):
    if spec is None:
        return None
    if isinstance(spec, dict) and spec.get('kind') == 'orthogonal_cylinder_intersection':
        plan = pdf_part_plan(spec, {**data, 'page': None})
        return {**plan, 'coverage': 'complete_for_photo_cylinder_intersection'}
    if isinstance(spec, dict) and spec.get('kind') == 'stepped_shaft':
        from shaft_reconstruction import shaft_part_plan

        return shaft_part_plan(spec, data)
    if isinstance(spec, dict) and spec.get('kind') == 'plain_ring':
        return ring_part_plan(spec, data)
    if (not isinstance(spec, dict) or set(spec) != {'kind', 'dimensions', 'holes'}
            or spec['kind'] != 'rectangular_plate' or not isinstance(spec['dimensions'], list)
            or len(spec['dimensions']) != 3 or not isinstance(spec['holes'], list) or len(spec['holes']) > 8):
        raise WorkbenchError('照片中的单零件形状超出当前支持范围，或未返回完整的尺寸来源。')

    dims = {}
    for item in spec['dimensions']:
        if not isinstance(item, dict) or item.get('role') not in ('width', 'height', 'thickness') or item['role'] in dims:
            raise WorkbenchError('矩形板的宽、高、厚需分别对应一处明确标注。')
        dims[item['role']] = locate({k: v for k, v in item.items() if k != 'role'}, dimension=True)
    front = dims['width']['view']
    if (len({tuple(item['box']) for item in dims.values()}) != 3 or dims['height']['view'] != front
            or dims['thickness']['view'] == front):
        raise WorkbenchError('矩形板需从主视图核对宽、高，从另一视图核对厚度，三处标注须分别定位。')
    holes = []
    for hole in spec['holes']:
        if not isinstance(hole, dict) or set(hole) != {'diameter', 'x', 'y', 'through'}:
            raise WorkbenchError('每个孔都须有孔径、两向定位和贯穿证据。')
        checked = {key: locate(item, dimension=key != 'through') for key, item in hole.items()}
        if (len({tuple(checked[key]['box']) for key in ('diameter', 'x', 'y')}) != 3
                or any(checked[key]['view'] != front for key in ('x', 'y'))):
            raise WorkbenchError('孔径及两个坐标须各自指向明确的标注区域，孔位以主视图为准。')
        holes.append(checked)
    holes.sort(key=lambda item: (item['x']['mm'], item['y']['mm']))
    w, h, depth = (dims[key]['mm'] for key in ('width', 'height', 'thickness'))
    marks = [(hole['x']['mm'], hole['y']['mm'], hole['diameter']['mm']/2) for hole in holes]
    evidence = {'main_outline': [data['evidence'][0]['id']], 'dimensions': dims, 'holes': holes}
    plan = validate_plan([(0,0), (w,0), (w,h), (0,h)], depth, marks, evidence, 'complete_for_photo_rectangular_plate',
                         combine_through_holes=True)
    return {**plan, 'kind': spec['kind'], 'source_sha256': data['source_sha256'], 'unit': data['requested_unit'],
            'page_evidence_id': data['evidence'][0]['id'],
            'drawing_geometry': {'kind': spec['kind'], 'dimensions': [{'role': key, **item} for key, item in dims.items()],
                                 'holes': holes}}


def pdf_part_plan(spec, data):
    if spec is None:
        return None
    if isinstance(spec, dict) and spec.get('kind') == 'turned_sleeve':
        from sleeve_reconstruction import sleeve_part_plan

        return {**sleeve_part_plan(spec, data), 'page': data['page']}
    if isinstance(spec, dict) and spec.get('kind') == 'turned_shaft_pdf':
        from turned_shaft_reconstruction import turned_shaft_part_plan

        return {**turned_shaft_part_plan(spec, data), 'page': data['page']}
    if isinstance(spec, dict) and spec.get('kind') == 'flanged_cover':
        from flange_cover_reconstruction import flange_cover_part_plan

        return {**flange_cover_part_plan(spec, data), 'page': data['page']}
    if isinstance(spec, dict) and spec.get('kind') == 'notched_bushing':
        from notched_bushing_reconstruction import notched_bushing_part_plan

        return {**notched_bushing_part_plan(spec, data), 'page': data['page']}
    if isinstance(spec, dict) and spec.get('kind') == 'lever_handle':
        from lever_handle_reconstruction import lever_handle_part_plan

        return {**lever_handle_part_plan(spec, data), 'page': data['page']}
    if isinstance(spec, dict) and spec.get('kind') == 'handwheel':
        from handwheel_reconstruction import handwheel_part_plan

        return {**handwheel_part_plan(spec, data), 'page': data['page']}
    if isinstance(spec, dict) and spec.get('kind') == 'tailstock_body':
        from tailstock_body_reconstruction import tailstock_body_part_plan

        return {**tailstock_body_part_plan(spec, data), 'page': data['page']}
    if isinstance(spec, dict) and spec.get('kind') == 'rectangular_plate':
        plan = photo_part_plan(spec, data)
        return {**plan, 'coverage': 'complete_for_pdf_rectangular_plate', 'page': data['page']}
    if isinstance(spec, dict) and spec.get('kind') == 'plain_ring':
        return {**ring_part_plan(spec, data), 'page': data['page']}
    valid = (isinstance(spec, dict) and set(spec) == {'kind', 'dimensions'}
             and spec['kind'] == 'orthogonal_cylinder_intersection' and isinstance(spec['dimensions'], list)
             and len(spec['dimensions']) == 3)
    if not valid:
        raise WorkbenchError('PDF 建模方案超出已支持的特征或尺寸格式。')
    roles = ('diameter_a', 'diameter_b', 'span')
    values, views, boxes = {}, set(), set()
    for item in spec['dimensions']:
        if not isinstance(item, dict) or set(item) != {'role', 'mm', 'view', 'box'}:
            raise WorkbenchError('PDF 尺寸须关联具体视图与原图标注区域。')
        role, value, view, box = (item[key] for key in ('role','mm','view','box'))
        if (role not in roles or role in values or type(value) not in (int,float) or not .1 <= value <= 10_000
                or not isinstance(view, str) or not 1 <= len(view.strip()) <= 80 or view.strip() in views
                or not isinstance(box, list) or len(box) != 4
                or any(type(n) not in (int,float) or not 0 <= n <= 1 for n in box)
                or not (box[0] < box[2] and box[1] < box[3]) or tuple(box) in boxes):
            raise WorkbenchError('PDF 标注尺寸、视图归属或定位区域不一致。')
        values[role] = value
        views.add(view.strip())
        boxes.add(tuple(box))
    diameter = values['diameter_a']
    if not all(isclose(value, diameter, rel_tol=0, abs_tol=1e-6) for value in values.values()):
        raise WorkbenchError('两视图直径与第三视图跨度不一致，需复核图纸。')
    return {'kind': spec['kind'], 'coverage': 'complete_for_pdf_cylinder_intersection',
            'source_sha256': data['source_sha256'], 'page': data['page'], 'unit': data['requested_unit'],
            'page_evidence_id': data['evidence'][0]['id'],
            'dimensions': sorted(spec['dimensions'], key=lambda item: roles.index(item['role'])), 'diameter_mm': diameter,
            'ordered_operations': [{'feature': name} for name in
                                   ('正交圆柱 A', '正交圆柱 B', '两实体取交集')]}
