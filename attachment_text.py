"""Text extraction for chat attachments: Office files and CAD evidence summaries."""
from __future__ import annotations

import json
from pathlib import Path
import re
from xml.etree import ElementTree
import zipfile

from connections import WorkbenchError

TEXT_LIMIT = 200_000
W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
S = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
A = '{http://schemas.openxmlformats.org/drawingml/2006/main}'
R = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
CAD_MODULE = {'.dxf': 'cad_to_sw', '.dwg': 'cad_to_sw', '.sldprt': 'sw_to_cad', '.sldasm': 'sw_to_cad'}


def _xml(archive: zipfile.ZipFile, name: str):
    info = archive.getinfo(name)
    if info.file_size > 60_000_000:
        raise WorkbenchError('文档内容过大，无法读取。')
    return ElementTree.fromstring(archive.read(name))


def _docx(archive):
    body = _xml(archive, 'word/document.xml').find(f'{W}body')
    lines = []
    for block in body if body is not None else []:
        if block.tag == f'{W}p':
            text = ''.join(node.text or '' if node.tag == f'{W}t' else '\t' if node.tag == f'{W}tab' else '\n'
                           for node in block.iter() if node.tag in {f'{W}t', f'{W}tab', f'{W}br'})
            lines.append(text)
        elif block.tag == f'{W}tbl':
            for row in block.iter(f'{W}tr'):
                cells = [''.join(t.text or '' for t in cell.iter(f'{W}t')).strip() for cell in row.iter(f'{W}tc')]
                lines.append('| ' + ' | '.join(cells) + ' |')
            lines.append('')
    return '\n'.join(lines), ''


def _xlsx(archive):
    shared = []
    if 'xl/sharedStrings.xml' in archive.namelist():
        shared = [''.join(t.text or '' for t in item.iter(f'{S}t')) for item in _xml(archive, 'xl/sharedStrings.xml').iter(f'{S}si')]
    book = _xml(archive, 'xl/workbook.xml')
    rels = _xml(archive, 'xl/_rels/workbook.xml.rels')
    targets = {rel.get('Id'): rel.get('Target') for rel in rels}
    parts, count = [], 0
    for sheet in book.iter(f'{S}sheet'):
        target = targets.get(sheet.get(f'{R}id'), '')
        name = 'xl/' + target.lstrip('/').removeprefix('xl/')
        if name not in archive.namelist():
            continue
        count += 1
        rows = []
        for row in _xml(archive, name).iter(f'{S}row'):
            values = []
            for cell in row.iter(f'{S}c'):
                kind, value = cell.get('t'), cell.find(f'{S}v')
                if kind == 's' and value is not None and value.text and value.text.isdigit() and int(value.text) < len(shared):
                    values.append(shared[int(value.text)])
                elif kind == 'inlineStr':
                    values.append(''.join(t.text or '' for t in cell.iter(f'{S}t')))
                else:
                    values.append(value.text if value is not None and value.text else '')
            if any(values):
                rows.append('\t'.join(values))
            if len(rows) >= 5000:
                rows.append('…（其余行已省略）')
                break
        parts.append(f'## 工作表：{sheet.get("name")}\n' + '\n'.join(rows))
    return '\n\n'.join(parts), f'{count} 个工作表'


def _pptx(archive):
    slides = sorted((n for n in archive.namelist() if re.fullmatch(r'ppt/slides/slide\d+\.xml', n)),
                    key=lambda n: int(re.search(r'(\d+)', n.rsplit('/', 1)[1]).group(1)))
    parts = []
    for index, name in enumerate(slides, 1):
        root = _xml(archive, name)
        paragraphs = [''.join(t.text or '' for t in p.iter(f'{A}t')) for p in root.iter(f'{A}p')]
        parts.append(f'## 第 {index} 页\n' + '\n'.join(p for p in paragraphs if p.strip()))
    return '\n\n'.join(parts), f'{len(slides)} 页幻灯片'


def office_text(path: Path) -> tuple[str, str]:
    readers = {'.docx': _docx, '.xlsx': _xlsx, '.pptx': _pptx}
    try:
        with zipfile.ZipFile(path) as archive:
            return readers[path.suffix.lower()](archive)
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as exc:
        raise WorkbenchError(f'{path.name} 不是有效的 Office 文档，或已加密。旧版 .doc/.xls 请另存为新格式。') from exc


def cad_text(path: Path) -> tuple[str, str]:
    from cad_sources import read_source
    from workflows import safe_context

    module = CAD_MODULE[path.suffix.lower()]
    context = safe_context(read_source(module, path))
    note = f'CAD 读取摘要，含 {context["sent_evidence_count"]} 条证据' + ('（已截断）' if context['context_truncated'] else '')
    return json.dumps(context, ensure_ascii=False, indent=1), note


def extract(path: Path) -> dict:
    suffix = path.suffix.lower()
    if not path.is_file():
        raise WorkbenchError(f'{path.name} 不存在。')
    if suffix in CAD_MODULE:
        text, note = cad_text(path)
    elif suffix in {'.docx', '.xlsx', '.pptx'}:
        text, note = office_text(path)
    else:
        raise WorkbenchError(f'暂不支持读取 {suffix or "此类"} 文件。')
    text = text.strip()
    if not text:
        raise WorkbenchError(f'{path.name} 中没有可读取的文字。')
    truncated = len(text) > TEXT_LIMIT
    return {'text': text[:TEXT_LIMIT], 'note': note, 'truncated': truncated}
