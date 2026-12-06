"""Inspect and store local DWG sheet templates without opening the originals."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import json
from itertools import islice
from pathlib import Path
import re
from shutil import copyfile
from tempfile import TemporaryDirectory

import ezdxf
from ezdxf import bbox, disassemble
import pythoncom
import pywintypes
import win32event

from cad_sources import autocad_exchange_format, fingerprint, objectdbx, running_app
from connections import WorkbenchError, save_json
from drawing_format import A3, A4
from native_sw import require, same_path

PAPERS = {'a3': A3, 'a4': A4}
LABELS = {'a3': 'A3 横向', 'a4': 'A4 纵向'}
MAX_TEMPLATE_BYTES = 32 * 1024 * 1024
UNSUPPORTED = ('ACAD_PROXY', 'IMAGE', 'UNDERLAY', 'WIPEOUT', 'OLE2FRAME', '3DSOLID', 'REGION', 'SURFACE')


@contextmanager
def open_private(app, path, read_only):
    previous = app.optional('ActiveDocument')
    document = app.invoke('Documents').invoke('Open', str(path), read_only)
    try:
        require(same_path(document.invoke('FullName'), path), 'AutoCAD 打开的文件与出图工作副本不符。')
        yield document
    finally:
        document.invoke('Close', False, returns=False)
        if previous:
            try:
                previous.invoke('Activate', returns=False)
            except pywintypes.com_error:
                pass


def export_template(clone, exchange):
    mutex = win32event.CreateMutex(None, False, r'Local\CADWorkbenchNative')
    pythoncom.CoInitialize()
    locked = False
    try:
        locked = win32event.WaitForSingleObject(mutex, 0) in (0, 128)
        require(locked, '本机正在执行 CAD 任务，结束后再导入出图模板。')
        app = running_app('AutoCAD')
        db = objectdbx(app, clone)
        try:
            require(not any(b.invoke('IsXRef') for b in db.invoke('Blocks')),
                    '模板含外部参照。请绑定或移除外部参照后重新导入。')
        finally:
            del db
        with open_private(app, clone, True) as drawing:
            drawing.invoke('SaveAs', str(exchange), autocad_exchange_format(app)[2], returns=False)
            require(same_path(drawing.invoke('FullName'), exchange), 'AutoCAD 未导出模板工作副本。')
    except pywintypes.com_error as err:
        raise WorkbenchError('AutoCAD 无法读取这份 DWG。请确认文件可正常打开，且 AutoCAD 没有未完成的命令。') from err
    finally:
        if locked:
            win32event.ReleaseMutex(mutex)
        mutex.Close()
        pythoncom.CoUninitialize()


def load_exchange(path):
    require(path.is_file() and 0 < path.stat().st_size <= 4 * MAX_TEMPLATE_BYTES, '模板工作副本缺失或体积过大，请重新导入。')
    try:
        return ezdxf.readfile(path)
    except (ezdxf.DXFError, ValueError) as err:
        raise WorkbenchError('模板无法转换为可读取的图框。') from err


def rectangle(entities):
    extent = bbox.extents(entities, fast=True)
    return (extent.extmin.x, extent.extmin.y, extent.extmax.x, extent.extmax.y) if extent.has_data else None


def within(inner, outer, tol=0.):
    return all(outer[i] - tol <= inner[i] and inner[i+2] <= outer[i+2] + tol for i in range(2))


def shifted(rect, dx, dy):
    return tuple(v + (dx if i % 2 == 0 else dy) for i, v in enumerate(rect))


def paper_size(paper):
    return round(paper.width * 1000), round(paper.height * 1000)


@dataclass(frozen=True)
class Frame:
    outer: tuple
    inner: tuple
    reserved: tuple | None
    placement: tuple
    entities: int


def inspect_frame(doc, paper):
    require(doc.units in (0, 4), '模板单位须为毫米；无单位文件须按毫米实际尺寸绘制。')
    require(not any(e.dxftype() != 'VIEWPORT' for layout in doc.layouts if layout.name != 'Model' for e in layout),
            '模板须在模型空间放置一张图框。请将布局中的图框复制到模型空间后另存为 DWG。')
    require(not any(b.block.is_xref for b in doc.blocks), '模板含外部参照，无法作为独立图框。')
    require(not any(any(token in e.dxftype() for token in UNSUPPORTED) for block in doc.blocks for e in block),
            '模板含外部图片、代理对象或三维实体。请使用可独立打开的二维图框。')
    model = doc.modelspace()
    require(0 < len(model) <= 12_000, '模板须包含单张二维图框，图元数量不能超过 12000。')
    visible = [e for e in model if (layer := doc.layers.get(e.dxf.layer)).dxf.plot
               and not layer.is_off() and not layer.is_frozen()]
    try:
        parts = list(islice(disassemble.recursive_decompose(visible), 30_001))
        whole = bbox.extents(parts, fast=True)
        polys = [(e, rectangle([e])) for e in parts if e.dxftype() in ('LWPOLYLINE', 'POLYLINE') and getattr(e, 'closed', getattr(e, 'is_closed', False))]
    except (RecursionError, ezdxf.DXFError, ValueError) as err:
        raise WorkbenchError('图框包含无法展开的块或几何。') from err
    require(len(parts) <= 30_000 and whole.has_data and max(abs(whole.extmin.z), abs(whole.extmax.z)) <= .05,
            '无法识别单张二维毫米图框。')
    limits = (whole.extmin.x, whole.extmin.y, whole.extmax.x, whole.extmax.y)
    width, height = paper_size(paper)
    size_fits = lambda r: .83 * width <= r[2]-r[0] <= width + .05 and .88 * height <= r[3]-r[1] <= height + .05
    choices = [(e, b) for e, b in polys if b and size_fits(b) and within(limits, b, .6)]
    if choices:
        _, outer = max(choices, key=lambda pair: (pair[1][2]-pair[1][0]) * (pair[1][3]-pair[1][1]))
    else:
        edges = [e for e in parts if e.dxftype() == 'LINE']
        x0, y0, x1, y1 = limits
        sides = [(x0, y0, x1, y0), (x0, y1, x1, y1), (x0, y0, x0, y1), (x1, y0, x1, y1)]
        require(size_fits(limits) and all(any((bound := rectangle([line])) and within(bound, side, .8)
                   and within(side, bound, .8) for line in edges) for side in sides),
                f'无法识别 {LABELS[paper.label.lower()]} 图框。请使用对应纸幅、实际毫米尺寸的单张矩形图框。')
        outer = limits
    inner_boxes = [b for _, b in polys if b and within(b, outer, .1) and b != outer
                   and b[2]-b[0] > width*.60 and b[3]-b[1] > height*.65]
    inner = max(inner_boxes, key=lambda b: (b[2]-b[0]) * (b[3]-b[1]), default=outer)
    dx, dy = ((size - outer[i+2] - outer[i]) / 2 for i, size in enumerate((width, height)))
    # The title block occupies the lower band. Its whole envelope is reserved, including blank cells.
    title_boxes = []
    for e in parts:
        b = rectangle([e])
        if b and b[2]-b[0] < .72*width and b[3]-b[1] < .26*height and b[3] <= inner[1] + .24*height:
            if b[2] > inner[0]+4 and b[0] < inner[2] and b[3] > inner[1]-1:
                title_boxes.append(b)
    reserved = (min(b[0] for b in title_boxes), min(b[1] for b in title_boxes),
                max(b[2] for b in title_boxes), max(b[3] for b in title_boxes)) if title_boxes else None
    return Frame(shifted(outer, dx, dy), shifted(inner, dx, dy),
                 shifted(reserved, dx, dy) if reserved else None, (dx, dy), len(model))


def library_path(root):
    return Path(root) / 'drawing-templates' / 'templates.json'


def read_library(root):
    path = library_path(root)
    try:
        data = json.loads(path.read_text(encoding='utf8'))
        require(isinstance(data, dict) and all(key in PAPERS and isinstance(v, dict)
                and isinstance(v.get('name'), str) and isinstance(v.get('sha256'), str)
                and isinstance(v.get('exchange_sha256'), str)
                and all(re.fullmatch(r'[0-9a-f]{64}', v[k]) for k in ('sha256', 'exchange_sha256'))
                for key, v in data.items()), '出图模板配置无法读取。')
        return data
    except FileNotFoundError:
        return {}
    except (ValueError, OSError) as err:
        raise WorkbenchError('出图模板配置无法读取。') from err


def update_library(root, slot, source=None):
    require(slot in PAPERS, '未知出图模板纸幅。')
    path = library_path(root)
    slots = read_library(root)
    if source is None:
        if slots.pop(slot, None) is not None:
            save_json(path, slots)
        return slots
    require(source.suffix.casefold() == '.dwg' and source.is_file() and 0 < source.stat().st_size <= MAX_TEMPLATE_BYTES,
            '请选择 32 MB 以内的 DWG 模板。')
    with source.open('rb') as stream:
        require(re.fullmatch(rb'AC10\d\d', stream.read(6)), '文件不是有效的 AutoCAD DWG。')
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='import-', dir=path.parent, ignore_cleanup_errors=True) as temp:
        clone, exchange = Path(temp)/'template.dwg', Path(temp)/'template.dxf'
        copyfile(source, clone)
        sha = fingerprint(clone)
        require(sha == fingerprint(source), '读取期间模板发生变化，请重新导入。')
        export_template(clone, exchange)
        paper = PAPERS[slot]
        frame = inspect_frame(load_exchange(exchange), paper)
        exchange_sha = fingerprint(exchange)
        asset = path.parent / sha
        asset.mkdir(exist_ok=True)
        dwg = asset / 'template.dwg'
        target = asset / f'{exchange_sha}.dxf'
        if not dwg.is_file() or fingerprint(dwg) != sha:
            clone.replace(dwg)
        if not target.is_file() or fingerprint(target) != exchange_sha:
            exchange.replace(target)
        slots[slot] = {'name': source.name, 'sha256': sha, 'exchange_sha256': exchange_sha,
                       'paper_mm': list(paper_size(paper)), 'entities': frame.entities}
        save_json(path, slots)
    return slots


def selected_template(root, slots, paper):
    entry = slots.get(paper.label.lower())
    if entry is None:
        return None
    exchange = library_path(root).parent / entry['sha256'] / f"{entry['exchange_sha256']}.dxf"
    require(exchange.is_file() and fingerprint(exchange) == entry['exchange_sha256'],
            f'已保存的 {paper.label} DWG 模板不可用。请在设置中重新导入或切回内置图框。')
    return entry, exchange
