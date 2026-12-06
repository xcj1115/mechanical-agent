import tempfile
from pathlib import Path
import unittest

from pdf_input import read_pdf_page
from pdf_sheet_split import detect_page_cells, export_page_cells


def _make_grid_pdf(path: Path, width: float, height: float, strokes: list[tuple[float, float, float, float, float]]) -> None:
    """Create a minimal vector PDF using top-left coordinates converted to PDF bottom-left."""
    commands = []
    for x0, y0_top, x1, y1_top, w in strokes:
        commands.append(f'{w:.2f} w {x0:.2f} {height - y0_top:.2f} m {x1:.2f} {height - y1_top:.2f} l S')
    stream = '\n'.join(commands).encode('ascii')
    objects = [
        b'<< /Type /Catalog /Pages 2 0 R >>',
        b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
        f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width:.2f} {height:.2f}] /Contents 4 0 R >>'.encode('ascii'),
        b'<< /Length ' + str(len(stream)).encode('ascii') + b' >>\nstream\n' + stream + b'\nendstream',
    ]
    out = bytearray(b'%PDF-1.4\n')
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f'{number} 0 obj\n'.encode('ascii') + body + b'\nendobj\n'
    xref = len(out)
    out += f'xref\n0 {len(objects) + 1}\n0000000000 65535 f \n'.encode('ascii')
    out += b''.join(f'{offset:010d} 00000 n \n'.encode('ascii') for offset in offsets)
    out += f'trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode('ascii')
    path.write_bytes(bytes(out))


def _rect_strokes(x0, y0, x1, y1, w=1.0):
    return [(x0, y0, x1, y0, w), (x0, y1, x1, y1, w), (x0, y0, x0, y1, w), (x1, y0, x1, y1, w)]


class PdfSheetSplitTests(unittest.TestCase):
    def test_single_part_page_stays_single_cell(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / 'single.pdf'
            strokes = _rect_strokes(20, 20, 822, 575, 0.8) + _rect_strokes(45, 45, 797, 550, 1.0)
            # Title strip at bottom (height 26 pt) must not split the page.
            strokes.append((45, 524, 797, 524, 0.8))
            _make_grid_pdf(pdf, 842, 595, strokes)
            result = detect_page_cells(pdf, 1)
            self.assertFalse(result['multi_part'])
            self.assertEqual(result['cell_count'], 1)

    def test_t_split_multi_part_page_keeps_bottom_title_strips_and_exports_valid_pdfs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / 't_split.pdf'
            strokes = (
                _rect_strokes(20, 30, 575, 812, 0.8)
                + _rect_strokes(47, 57, 547, 785, 1.0)
                # Row divider + title strip line 26 pt above it
                + [(47, 395, 547, 395, 0.9), (47, 421, 547, 421, 1.0)]
                # Bottom row vertical divider + bottom title strip line 26 pt above bottom border
                + [(297, 421, 297, 785, 1.0), (47, 759, 547, 759, 0.9)]
            )
            _make_grid_pdf(pdf, 595, 842, strokes)
            detected = detect_page_cells(pdf, 1)
            self.assertTrue(detected['multi_part'])
            self.assertEqual(detected['cell_count'], 3)
            self.assertEqual([c['box_pt'] for c in detected['cells']], [
                [47.0, 57.0, 547.0, 421.0],
                [47.0, 421.0, 297.0, 785.0],
                [297.0, 421.0, 547.0, 785.0],
            ])
            exported = export_page_cells(pdf, 1, root / 'split')
            self.assertEqual(len(exported['cells']), 3)
            for cell in exported['cells']:
                cell_pdf = Path(cell['file'])
                self.assertTrue(cell_pdf.is_file())
                meta, jpeg = read_pdf_page(cell_pdf, 1)
                self.assertEqual(meta['page'], 1)
                self.assertTrue(jpeg.startswith(b'\xff\xd8\xff'))


if __name__ == '__main__':
    unittest.main()
