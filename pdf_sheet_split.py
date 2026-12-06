"""Detect and split multi-part grid cells on a vector PDF engineering drawing page."""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing
from pathlib import Path

from connections import WorkbenchError
from pdf_vectors import page_strokes

SNAP_PT = 2.5
MIN_CELL_WIDTH_PT = 150.0
MIN_CELL_HEIGHT_PT = 110.0
BORDER_SPAN_RATIO = 0.94
PAD_PT = 3.0


def _merge_axis_segments(edges, kind, min_width_pt=0.0):
    """Merge collinear axis-parallel segments into (coord, start, end, max_width) tuples."""
    grouped = defaultdict(list)
    for x0, y0, x1, y1, width, curve in edges:
        if curve is not None or width < min_width_pt:
            continue
        if kind == 'h' and abs(y0 - y1) <= 1.0 and abs(x1 - x0) > 4.0:
            grouped[round((y0 + y1) / 2.0)].append((min(x0, x1), max(x0, x1), width))
        elif kind == 'v' and abs(x0 - x1) <= 1.0 and abs(y1 - y0) > 4.0:
            grouped[round((x0 + x1) / 2.0)].append((min(y0, y1), max(y0, y1), width))

    # Cluster nearby coordinates within SNAP_PT so double-stroked/slightly offset borders merge.
    keys = sorted(grouped)
    clusters = []
    for k in keys:
        if clusters and k - clusters[-1][0] <= SNAP_PT:
            clusters[-1][1].append(k)
            clusters[-1][2].extend(grouped[k])
        else:
            clusters.append([k, [k], list(grouped[k])])

    merged = []
    for _, coords, spans in clusters:
        coord = sum(coords) / len(coords)
        spans.sort()
        cur_a, cur_b, cur_w = spans[0]
        for a, b, w in spans[1:]:
            if a <= cur_b + SNAP_PT:
                cur_b = max(cur_b, b)
                cur_w = max(cur_w, w)
            else:
                merged.append((coord, cur_a, cur_b, cur_w))
                cur_a, cur_b, cur_w = a, b, w
        merged.append((coord, cur_a, cur_b, cur_w))
    return merged


def _pick_inner_edge(candidates, *, from_high):
    """Pick the inner drawing border when a standard double frame exists, without stepping into a title strip."""
    ordered = sorted(candidates, key=lambda r: r[0], reverse=from_high)
    if len(ordered) >= 2 and abs(ordered[0][0] - ordered[1][0]) <= 36.0:
        return ordered[1]
    return ordered[0]


def _find_inner_frame(h_lines, v_lines, width_pt, height_pt):
    """Locate the inner drawing border enclosing >= 65% of page width and height."""
    long_h = [row for row in h_lines if (row[2] - row[1]) >= 0.72 * width_pt]
    long_v = [row for row in v_lines if (row[2] - row[1]) >= 0.72 * height_pt]
    top_candidates = [row for row in long_h if row[0] < 0.25 * height_pt]
    bot_candidates = [row for row in long_h if row[0] > 0.75 * height_pt]
    left_candidates = [row for row in long_v if row[0] < 0.25 * width_pt]
    right_candidates = [row for row in long_v if row[0] > 0.75 * width_pt]
    if not (top_candidates and bot_candidates and left_candidates and right_candidates):
        return None
    top = _pick_inner_edge(top_candidates, from_high=False)
    bot = _pick_inner_edge(bot_candidates, from_high=True)
    left = _pick_inner_edge(left_candidates, from_high=False)
    right = _pick_inner_edge(right_candidates, from_high=True)
    if (right[0] - left[0]) < 0.65 * width_pt or (bot[0] - top[0]) < 0.65 * height_pt:
        return None
    frame_width = min(top[3], bot[3], left[3], right[3])
    return (left[0], top[0], right[0], bot[0]), frame_width


def _coverage(segments, lo, hi):
    """Total covered length of [lo, hi] by clipped segments."""
    clipped = sorted((max(lo, a), min(hi, b)) for a, b in segments if b > lo and a < hi)
    if not clipped:
        return 0.0
    total = 0.0
    cur_a, cur_b = clipped[0]
    for a, b in clipped[1:]:
        if a <= cur_b + SNAP_PT:
            cur_b = max(cur_b, b)
        else:
            total += cur_b - cur_a
            cur_a, cur_b = a, b
    total += cur_b - cur_a
    return total


def _split_rect(rect, h_lines, v_lines, min_width_pt):
    """Recursively partition a drawing frame into sub-part grid cells."""
    x0, y0, x1, y1 = rect
    rw, rh = x1 - x0, y1 - y0

    # Check full-span horizontal dividers first (typical row-major competition layout).
    h_cuts = []
    for y, a, b, w in h_lines:
        if w < min_width_pt:
            continue
        if y0 + MIN_CELL_HEIGHT_PT <= y <= y1 - MIN_CELL_HEIGHT_PT:
            if a <= x0 + 6.0 and b >= x1 - 6.0 and _coverage([(a, b)], x0, x1) >= BORDER_SPAN_RATIO * rw:
                h_cuts.append(y)
    # Cluster nearby horizontal cuts (e.g. a cell's bottom title-strip top & bottom edges) and keep the bottom-most edge.
    h_clean = []
    for y in sorted(h_cuts):
        if not h_clean:
            h_clean.append(y)
        elif y - h_clean[-1] <= 48.0:
            h_clean[-1] = y
        elif y - h_clean[-1] >= MIN_CELL_HEIGHT_PT:
            h_clean.append(y)
    if h_clean:
        ys = [y0, *h_clean, y1]
        cells = []
        for ya, yb in zip(ys, ys[1:]):
            cells.extend(_split_rect((x0, ya, x1, yb), h_lines, v_lines, min_width_pt))
        return cells

    # Next check full-span vertical dividers inside this row.
    v_cuts = []
    for x, a, b, w in v_lines:
        if w < min_width_pt:
            continue
        if x0 + MIN_CELL_WIDTH_PT <= x <= x1 - MIN_CELL_WIDTH_PT:
            if a <= y0 + 6.0 and b >= y1 - 6.0 and _coverage([(a, b)], y0, y1) >= BORDER_SPAN_RATIO * rh:
                v_cuts.append(x)
    v_clean = []
    for x in sorted(v_cuts):
        if not v_clean or x - v_clean[-1] >= MIN_CELL_WIDTH_PT:
            v_clean.append(x)
    if v_clean:
        xs = [x0, *v_clean, x1]
        cells = []
        for xa, xb in zip(xs, xs[1:]):
            cells.extend(_split_rect((xa, y0, xb, y1), h_lines, v_lines, min_width_pt))
        return cells

    return [rect]


def detect_page_cells(path: Path | str, page: int) -> dict:
    """Detect part grid cells on one PDF page (1-based page index).

    Returns page size in points, whether the page is multi-part, and normalized
    top-left cell rectangles plus PDF bottom-left crop boxes.
    """
    import pypdfium2 as pdfium
    from pdf_vectors import PDFIUM_LOCK

    pdf_path = Path(path)
    if type(page) is not int or page < 1 or not pdf_path.is_file():
        raise WorkbenchError('请选择有效的 PDF 文件和物理页码。')
    try:
        with PDFIUM_LOCK, pdfium.PdfDocument(pdf_path) as doc:
            if page > len(doc):
                raise WorkbenchError(f'PDF 共 {len(doc)} 页，所选第 {page} 页超出范围。')
            with closing(doc[page - 1]) as sheet:
                width_pt, height_pt = sheet.get_size()
    except (OSError, ValueError, pdfium.PdfiumError) as exc:
        raise WorkbenchError('无法打开 PDF 文件检查分页网格。') from exc

    iw, ih = max(1, round(width_pt)), max(1, round(height_pt))
    edges, _ = page_strokes(pdf_path, page, (iw, ih))
    sx, sy = width_pt / iw, height_pt / ih
    edges = [(x0 * sx, y0 * sy, x1 * sx, y1 * sy, w, c) for x0, y0, x1, y1, w, c in edges]
    h_lines = _merge_axis_segments(edges, 'h')
    v_lines = _merge_axis_segments(edges, 'v')
    found = _find_inner_frame(h_lines, v_lines, width_pt, height_pt)

    if found is None:
        raw_cells = [(0.0, 0.0, width_pt, height_pt)]
        frame_rect = None
    else:
        frame_rect, frame_w = found
        raw_cells = _split_rect(frame_rect, h_lines, v_lines, min_width_pt=max(0.25, 0.55 * frame_w))

    cells = []
    for idx, (x0, y0_top, x1, y1_top) in enumerate(raw_cells, 1):
        pad = PAD_PT if len(raw_cells) > 1 else 0.0
        cx0 = max(0.0, x0 - pad)
        cy0_top = max(0.0, y0_top - pad)
        cx1 = min(width_pt, x1 + pad)
        cy1_top = min(height_pt, y1_top + pad)
        crop_pdf = [round(cx0, 2), round(height_pt - cy1_top, 2), round(cx1, 2), round(height_pt - cy0_top, 2)]
        cells.append({
            'index': idx,
            'box_pt': [round(x0, 2), round(y0_top, 2), round(x1, 2), round(y1_top, 2)],
            'box_norm': [round(x0 / width_pt, 4), round(y0_top / height_pt, 4),
                         round(x1 / width_pt, 4), round(y1_top / height_pt, 4)],
            'crop_box_pdf_pt': crop_pdf,
            'size_pt': [round(cx1 - cx0, 1), round(cy1_top - cy0_top, 1)],
        })

    return {
        'page': page,
        'page_size_pt': [round(width_pt, 2), round(height_pt, 2)],
        'frame_pt': [round(v, 2) for v in frame_rect] if frame_rect else None,
        'multi_part': len(cells) > 1,
        'cell_count': len(cells),
        'cells': cells,
    }


def export_page_cells(path: Path | str, page: int, output_dir: Path | str, prefix: str | None = None) -> dict:
    """Split a PDF page into vector-preserving single-part PDF files (one per detected cell)."""
    import pypdfium2 as pdfium
    from pdf_vectors import PDFIUM_LOCK

    pdf_path = Path(path)
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    detected = detect_page_cells(pdf_path, page)
    stem = prefix or f'{pdf_path.stem}_p{page}'
    exported = []
    with PDFIUM_LOCK, pdfium.PdfDocument(pdf_path) as src_doc:
        for cell in detected['cells']:
            dst = pdfium.PdfDocument.new()
            try:
                dst.import_pages(src_doc, pages=[page - 1])
                sheet = dst[0]
                if detected['multi_part']:
                    x0, y0, x1, y1 = cell['crop_box_pdf_pt']
                    sheet.set_mediabox(x0, y0, x1, y1)
                    sheet.set_cropbox(x0, y0, x1, y1)
                target = out_dir / f'{stem}_cell{cell["index"]}.pdf'
                dst.save(str(target))
                exported.append({**cell, 'file': str(target)})
            finally:
                dst.close()
    return {**detected, 'cells': exported}


def export_pdf_sheets(path: Path | str, output_dir: Path | str, pages: list[int] | None = None) -> dict:
    """Split all (or selected) pages of a multi-page CAD PDF into single-part vector PDFs and save an index JSON."""
    import pypdfium2 as pdfium
    from connections import save_json

    pdf_path = Path(path).resolve()
    out_dir = Path(output_dir).resolve()
    if not pdf_path.is_file() or pdf_path.suffix.lower() != '.pdf':
        raise WorkbenchError('请选择有效的 PDF 文件。')
    try:
        with pdfium.PdfDocument(pdf_path) as doc:
            page_count = len(doc)
    except (OSError, ValueError, pdfium.PdfiumError) as exc:
        raise WorkbenchError('无法打开 PDF 文件读取页数。') from exc
    if pages is None:
        selected = list(range(1, page_count + 1))
    else:
        if not isinstance(pages, list) or not pages or any(type(p) is not int or not 1 <= p <= page_count for p in pages):
            raise WorkbenchError(f'pages 须为 1 至 {page_count} 的整数页码列表。')
        selected = list(dict.fromkeys(pages))
    out_dir.mkdir(parents=True, exist_ok=True)
    sheet_rows = []
    all_files = []
    for page in selected:
        result = export_page_cells(pdf_path, page, out_dir)
        sheet_rows.append({'page': page, 'multi_part': result['multi_part'], 'cell_count': result['cell_count'],
                           'files': [cell['file'] for cell in result['cells']]})
        all_files.extend(cell['file'] for cell in result['cells'])
    manifest = {
        'source': str(pdf_path),
        'page_count': page_count,
        'processed_pages': selected,
        'total_sheets': len(all_files),
        'output_dir': str(out_dir),
        'pages': sheet_rows,
        'files': all_files,
    }
    save_json(out_dir / '拆分清单.json', manifest)
    return manifest
