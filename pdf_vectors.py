"""Stroked vector geometry of one PDF page, mapped onto the preview image pixels."""
from __future__ import annotations

import ctypes
from contextlib import closing
from math import hypot
import threading

from connections import WorkbenchError

BEZIER_STEPS = 10
# PDFium C library is not thread-safe; serialize all brief (~25 ms) PDFium calls while keeping VLM I/O concurrent.
PDFIUM_LOCK = threading.RLock()


def _matrix(obj):
    import pypdfium2.raw as raw

    m = raw.FS_MATRIX()
    if not raw.FPDFPageObj_GetMatrix(obj, m):
        return (1., 0., 0., 1., 0., 0.)
    return (m.a, m.b, m.c, m.d, m.e, m.f)


def _compose(inner, outer):
    """Matrix applying `inner` first, then `outer` (PDF row-vector convention)."""
    a, b, c, d, e, f = inner
    A, B, C, D, E, F = outer
    return (a*A + b*C, a*B + b*D, c*A + d*C, c*B + d*D, e*A + f*C + E, e*B + f*D + F)


def _device_map(page, size_px):
    """Affine map from page space to preview pixels, sampled at sub-pixel resolution."""
    import pypdfium2.raw as raw

    width, height = size_px
    fine = 64
    out_x, out_y = ctypes.c_int(), ctypes.c_int()

    def device(x, y):
        raw.FPDF_PageToDevice(page, 0, 0, width*fine, height*fine, 0, x, y, out_x, out_y)
        return out_x.value/fine, out_y.value/fine

    ox, oy = device(0., 0.)
    xx, xy = device(1000., 0.)
    yx, yy = device(0., 1000.)
    a, b = (xx-ox)/1000, (xy-oy)/1000
    c, d = (yx-ox)/1000, (yy-oy)/1000
    return lambda x, y: (a*x + c*y + ox, b*x + d*y + oy), (abs(a*d - b*c)) ** .5


def _paths(page):
    import pypdfium2.raw as raw

    stack = [(raw.FPDFPage_GetObject(page, i), (1., 0., 0., 1., 0., 0.))
             for i in range(raw.FPDFPage_CountObjects(page))]
    while stack:
        obj, parent = stack.pop()
        kind = raw.FPDFPageObj_GetType(obj)
        matrix = _compose(_matrix(obj), parent)
        if kind == raw.FPDF_PAGEOBJ_FORM:
            stack.extend((raw.FPDFFormObj_GetObject(obj, i), matrix)
                         for i in range(raw.FPDFFormObj_CountObjects(obj)))
        elif kind == raw.FPDF_PAGEOBJ_PATH:
            yield obj, matrix


def page_strokes(path, page_number, size_px):
    """Stroked edges of a PDF page as (x0, y0, x1, y1, width_pt, curve_id) in preview pixels.

    Straight path segments keep curve_id None. Bezier segments are flattened into chords sharing one id.
    """
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw

    edges = []
    try:
        with PDFIUM_LOCK, pdfium.PdfDocument(path) as document, closing(document[page_number-1]) as sheet:
            to_px, page_scale = _device_map(sheet.raw, size_px)
            curve_id = 0
            for obj, matrix in _paths(sheet.raw):
                fill, stroke = ctypes.c_int(), ctypes.c_int()
                if not raw.FPDFPath_GetDrawMode(obj, fill, stroke) or not stroke.value:
                    continue
                width = ctypes.c_float()
                raw.FPDFPageObj_GetStrokeWidth(obj, width)
                a, b, c, d, e, f = matrix
                width_pt = width.value * abs(a*d - b*c) ** .5
                start = current = None
                pending = []
                for index in range(raw.FPDFPath_CountSegments(obj)):
                    segment = raw.FPDFPath_GetPathSegment(obj, index)
                    x, y = ctypes.c_float(), ctypes.c_float()
                    raw.FPDFPathSegment_GetPoint(segment, x, y)
                    point = to_px(a*x.value + c*y.value + e, b*x.value + d*y.value + f)
                    kind = raw.FPDFPathSegment_GetType(segment)
                    if kind == raw.FPDF_SEGMENT_MOVETO:
                        start = current = point
                    elif kind == raw.FPDF_SEGMENT_LINETO and current is not None:
                        edges.append((*current, *point, width_pt, None))
                        current = point
                    elif kind == raw.FPDF_SEGMENT_BEZIERTO and current is not None:
                        pending.append(point)
                        if len(pending) == 3:
                            p0, (p1, p2, p3) = current, pending
                            curve_id += 1
                            previous = p0
                            for step in range(1, BEZIER_STEPS+1):
                                t = step/BEZIER_STEPS
                                u = 1-t
                                q = tuple(u**3*p0[i] + 3*u*u*t*p1[i] + 3*u*t*t*p2[i] + t**3*p3[i] for i in (0, 1))
                                edges.append((*previous, *q, width_pt, curve_id))
                                previous = q
                            current, pending = p3, []
                    if raw.FPDFPathSegment_GetClose(segment) and start is not None and current is not None \
                            and hypot(current[0]-start[0], current[1]-start[1]) > 1e-6:
                        edges.append((*current, *start, width_pt, None))
                        current = start
    except (OSError, ValueError, pdfium.PdfiumError) as error:
        raise WorkbenchError('无法读取 PDF 页的矢量图线。') from error
    width_px, height_px = size_px
    return [edge for edge in edges
            if hypot(edge[2]-edge[0], edge[3]-edge[1]) > 1e-6
            and max(edge[0], edge[2]) >= -1 and min(edge[0], edge[2]) <= width_px + 1
            and max(edge[1], edge[3]) >= -1 and min(edge[1], edge[3]) <= height_px + 1], page_scale
