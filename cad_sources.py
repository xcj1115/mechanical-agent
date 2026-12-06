from __future__ import annotations

from collections import Counter
from contextlib import suppress
import ctypes
from ctypes import wintypes
import hashlib
import json
import math
import os
import re
from shutil import copyfile
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import sleep
import winreg

import pythoncom
import pywintypes

from connections import WorkbenchError, save_json


MAX_ENTITIES = 1800
MAX_FILE_BYTES = 128 * 1024 * 1024
MODULES = {'cad_to_sw': 'CAD → SolidWorks', 'sw_to_cad': 'SolidWorks → CAD'}
EXTENSIONS = {'cad_to_sw': {'.dwg', '.dxf'}, 'sw_to_cad': {'.sldprt', '.sldasm'}}
COM_IDS = {'AutoCAD': 'AutoCAD.Application', 'SolidWorks': 'SldWorks.Application'}
CAD_EXECUTABLES = {'SolidWorks': 'sldworks.exe', 'AutoCAD': 'acad.exe'}
CAD_REVISION = {'SolidWorks': 'RevisionNumber', 'AutoCAD': 'Version'}

# AutoCAD release numbers are not a year offset after 2019.
AUTOCAD_YEARS = {
    (19, 0): 2013, (19, 1): 2014, (20, 0): 2015, (20, 1): 2016, (21, 0): 2017,
    (22, 0): 2018, (23, 0): 2019, (23, 1): 2020, (24, 0): 2021, (24, 1): 2022,
    (24, 2): 2023, (24, 3): 2024, (25, 0): 2025, (25, 1): 2026, (26, 0): 2027,
}


def fingerprint(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _registered_command(progid: str) -> str:
    try:
        clsid = winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, progid + r'\CLSID')
        return winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, rf'CLSID\{clsid}\LocalServer32')
    except OSError:
        return ''


def environment() -> dict[str, str]:
    return {name: _registered_command(progid) for name, progid in COM_IDS.items()}


def _registry_subkeys(root, path: str = '') -> list[str]:
    try:
        with winreg.OpenKey(root, path) as key:
            return [winreg.EnumKey(key, i) for i in range(winreg.QueryInfoKey(key)[0])]
    except OSError:
        return []


def _versioned_progids(name: str, entries: list[str]) -> list[str]:
    pattern = re.compile(re.escape(COM_IDS[name]) + r'\.(\d+(?:\.\d+)?)', re.I)
    matches = [(tuple(map(int, m[1].split('.'))), entry) for entry in entries if (m := pattern.fullmatch(entry))]
    return [entry for _, entry in sorted(matches, reverse=True)]


def cad_release(name: str, revision: str) -> int | None:
    match = re.match(r'R?(\d+)(?:\.(\d+))?', revision, re.I)
    if not match:
        return None
    major, minor = int(match[1]), int(match[2] or 0)
    if name == 'SolidWorks':
        return major + 1992 if 17 <= major < 100 else None
    return AUTOCAD_YEARS.get((major, minor))


def _file_revision(path: Path) -> str:
    import win32api

    try:
        version = win32api.GetFileVersionInfo(str(path), '\\')
        return '.'.join(str(part) for key in ('ProductVersionMS', 'ProductVersionLS')
                        for part in divmod(version[key], 65536))
    except pywintypes.error:
        return ''


def _vendor_executables(name: str):
    hive = winreg.HKEY_LOCAL_MACHINE
    if name == 'SolidWorks':
        base = r'SOFTWARE\SOLIDWORKS'
        keys = [(rf'{base}\{item}\Setup', 'SolidWorks Folder') for item in _registry_subkeys(hive, base)
                if re.fullmatch(r'SOLIDWORKS \d{4}', item, re.I)]
    else:
        base = r'SOFTWARE\Autodesk\AutoCAD'
        keys = [(rf'{base}\{release}\{item}', 'AcadLocation') for release in _registry_subkeys(hive, base)
                if re.fullmatch(r'R\d+\.\d+', release, re.I)
                for item in _registry_subkeys(hive, rf'{base}\{release}') if item.upper().startswith('ACAD-')]
    for key, field in keys:
        with suppress(OSError):
            with winreg.OpenKey(hive, key) as handle:
                folder, _ = winreg.QueryValueEx(handle, field)
            path = Path(os.path.expandvars(folder)) / CAD_EXECUTABLES[name]
            if path.is_absolute() and path.is_file():
                yield path


def cad_installations(name: str, entries: list[str] | None = None) -> list[tuple[dict, Path]]:
    """Return one launch target per executable, with the default COM registration first."""
    progid = COM_IDS[name]
    if entries is None:
        entries = _registry_subkeys(winreg.HKEY_CLASSES_ROOT)
    by_path = {}
    for key in (progid, *_versioned_progids(name, entries)):
        path = automation_binary(name, _registered_command(key))
        if path is not None:
            by_path.setdefault(os.path.normcase(str(path)), (path, key == progid))
    for path in _vendor_executables(name):
        by_path.setdefault(os.path.normcase(str(path)), (path, False))
    records = []
    for canonical, (path, default) in by_path.items():
        revision = _file_revision(path)
        release = cad_release(name, revision)
        label = f'{name} {release}' if release else f'{name} {revision or path.parent.name}'
        ident = hashlib.sha256(canonical.encode('utf-8')).hexdigest()[:20]
        records.append(({'id': ident, 'label': label, 'release': release, 'version': revision,
                         'default': default}, path))
    return sorted(records, key=lambda row: (not row[0]['default'], -(row[0]['release'] or 0), str(row[1]).casefold()))


def value(item):
    if isinstance(item, str):
        return item[:400]
    if isinstance(item, (float, int)):
        return item if math.isfinite(item) else None
    if item is None:
        return None
    return [value(part) for part in item]


DXF_FIELDS = {
    'LINE': ('start', 'end'), 'CIRCLE': ('center', 'radius', 'extrusion'),
    'ARC': ('center', 'radius', 'start_angle', 'end_angle', 'extrusion'),
    'ELLIPSE': ('center', 'major_axis', 'ratio', 'start_param', 'end_param', 'extrusion'),
    'DIMENSION': ('defpoint', 'defpoint2', 'defpoint3', 'text_midpoint', 'dimtype', 'text', 'dimstyle'),
    'TEXT': ('insert', 'text', 'height', 'rotation'), 'MTEXT': ('insert', 'text', 'char_height', 'rotation'),
    'INSERT': ('name', 'insert', 'rotation', 'xscale', 'yscale', 'zscale', 'extrusion', 'row_count', 'column_count'),
}


def dxf_entity_record(entity, space):
    import ezdxf

    kind = entity.dxftype()
    record = {'id': entity.dxf.handle, 'type': kind, 'layer': entity.dxf.layer, 'space': space}
    for field in DXF_FIELDS.get(kind, ()):
        record[field] = value(entity.dxf.get(field, None))
    if kind == 'DIMENSION':
        try:
            record['measurement'] = value(entity.get_measurement())
            override = entity.override()
            for field in ('dimlfac', 'dimpost'):
                record[field] = value(override.get(field))
        except (ezdxf.DXFError, AttributeError, TypeError, ValueError):
            record['measurement'] = None
            record['incomplete'] = 'DIMENSION:measurement'
    elif kind == 'LWPOLYLINE':
        record['closed'] = entity.closed
        if len(entity) <= 200:
            record['vertices_xy_bulge'] = [list(p) for p in entity.get_points('xyb')]
            record['extrusion'] = value(entity.dxf.extrusion)
            record['elevation'] = value(entity.dxf.elevation)
        else:
            record['incomplete'] = 'LWPOLYLINE:vertices'
    elif kind == 'POLYLINE':
        if entity.is_2d_polyline and len(entity.vertices) <= 200:
            record['closed'] = entity.is_closed
            record['extrusion'] = value(entity.dxf.extrusion)
            record['elevation'] = value(entity.dxf.elevation)
            record['vertices_xyz_bulge'] = [value(v.dxf.location) + [v.dxf.bulge] for v in entity.vertices]
        else:
            record['incomplete'] = 'POLYLINE:vertices'
    elif kind == 'INSERT':
        record['attributes'] = [{'tag': a.dxf.tag, 'text': value(a.dxf.text)} for a in entity.attribs[:20]]
    return record


def dxf_summary(path: Path) -> dict:
    import ezdxf
    try:
        doc = ezdxf.readfile(path)
    except (OSError, ezdxf.DXFError) as exc:
        raise WorkbenchError('DXF 无法解析，请在 CAD 中打开检查后另存。') from exc
    items: list[dict] = []
    counts: Counter = Counter()
    incomplete: Counter = Counter()
    incomplete_model: Counter = Counter()
    scanned = 0
    truncated = False
    for space in (*doc.layouts, *[b for b in doc.blocks if not b.name.startswith('*') and not b.block.is_xref]):
        for entity in space:
            scanned += 1
            kind = entity.dxftype()
            counts[kind] += 1
            if len(items) >= MAX_ENTITIES or scanned > MAX_ENTITIES * 4:
                truncated = True
                break
            if kind not in DXF_FIELDS and kind not in {'LWPOLYLINE', 'POLYLINE'}:
                incomplete[kind] += 1
                if space.name.casefold() == 'model':
                    incomplete_model[kind] += 1
                continue
            record = dxf_entity_record(entity, space.name)
            if issue := record.pop('incomplete', None):
                incomplete[issue] += 1
            items.append(record)
        if truncated:
            break
    blocks = {'resolved': [], 'blocked': [], 'emitted_entities': 0}
    if not truncated and counts['INSERT']:
        from dxf_blocks import expand_model_blocks
        derived, blocks = expand_model_blocks(doc, dxf_entity_record, limit=MAX_ENTITIES - len(items))
        items.extend(derived)
    metadata = {
        'format': 'DXF', 'version': doc.dxfversion, 'insunits_code': doc.units,
        'root_spaces': [layout.name for layout in doc.layouts],
        'xref_blocks': [block.name for block in doc.blocks if block.block.is_xref or block.block.is_xref_overlay],
        'scanned_entity_types': dict(counts), 'incomplete_entity_types': dict(incomplete),
        'unsupported_model_entities': dict(incomplete_model),
        'truncated': truncated, 'evidence': items, 'block_expansion': blocks,
    }
    return metadata


DWG_FIELDS = {
    'AcDbLine': ('StartPoint', 'EndPoint'), 'AcDbArc': ('Center', 'Radius', 'StartAngle', 'EndAngle', 'Normal'),
    'AcDbCircle': ('Center', 'Radius', 'Normal'), 'AcDbPolyline': ('Coordinates', 'Closed', 'Normal', 'Elevation'),
    'AcDbText': ('TextString', 'InsertionPoint', 'Height', 'Rotation'),
    'AcDbMText': ('TextString', 'InsertionPoint', 'Height', 'Rotation'),
    'AcDbBlockReference': ('Name', 'InsertionPoint', 'Rotation', 'XScaleFactor', 'YScaleFactor', 'ZScaleFactor', 'Normal'),
}


class CadDispatch:
    """Read CAD automation objects without win32com's generated wrappers."""

    def __init__(self, instance):
        self.dispatch = instance.QueryInterface(pythoncom.IID_IDispatch)
        self.ids = {}

    @staticmethod
    def wrap(result):
        if isinstance(result, pythoncom.TypeIIDs[pythoncom.IID_IDispatch]):
            return CadDispatch(result)
        if isinstance(result, tuple):
            return tuple(CadDispatch.wrap(item) for item in result)
        return result

    @staticmethod
    def when_ready(call):
        for delay in (0.12, 0.3, 0.65, None):
            try:
                return call()
            except pywintypes.com_error as err:
                if delay is None or err.hresult not in (-2147418111, -2147417846):
                    raise
                # COM rejected the call before execution; the server may still be repainting.
                pythoncom.PumpWaitingMessages()
                sleep(delay)

    def invoke(self, name, *args, returns=True):
        if name not in self.ids:
            self.ids[name] = self.when_ready(lambda: self.dispatch.GetIDsOfNames(name))
        flags = (pythoncom.DISPATCH_METHOD | pythoncom.DISPATCH_PROPERTYGET
                 if returns else pythoncom.DISPATCH_METHOD)
        result = self.when_ready(lambda: self.dispatch.Invoke(self.ids[name], 0, flags, returns, *args))
        return self.wrap(result)

    def optional(self, name, default=None, *args):
        try:
            return self.invoke(name, *args)
        except pywintypes.com_error:
            return default

    def put(self, name, val, *indices):
        dispid = self.when_ready(lambda: self.dispatch.GetIDsOfNames(name))
        self.when_ready(lambda: self.dispatch.Invoke(dispid, 0, pythoncom.DISPATCH_PROPERTYPUT, False, *indices, val))

    def __iter__(self):
        return (self.invoke('Item', i) for i in range(self.invoke('Count')))


def automation_binary(name, command=None):
    expected = CAD_EXECUTABLES[name]
    registered = _registered_command(COM_IDS[name]) if command is None else command
    match = re.match(r'^(?:"([^"]+\.exe)"|(.+?\.exe))(?:\s|$)', registered.strip(), re.IGNORECASE)
    if match:
        p = Path(match.group(1) or match.group(2))
        if p.is_absolute() and p.name.casefold() == expected and p.is_file():
            return p
    return None


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ('dwSize', wintypes.DWORD),
        ('cntUsage', wintypes.DWORD),
        ('th32ProcessID', wintypes.DWORD),
        ('th32DefaultHeapID', ctypes.c_size_t),
        ('th32ModuleID', wintypes.DWORD),
        ('cntThreads', wintypes.DWORD),
        ('th32ParentProcessID', wintypes.DWORD),
        ('pcPriClassBase', ctypes.c_long),
        ('dwFlags', wintypes.DWORD),
        ('szExeFile', wintypes.WCHAR * 260),
    ]


def _is_process_elevated(handle=None) -> bool | None:
    import win32api
    import win32security

    target = handle if handle is not None else win32api.GetCurrentProcess()
    try:
        tok = win32security.OpenProcessToken(target, win32security.TOKEN_QUERY)
        try:
            return bool(win32security.GetTokenInformation(tok, win32security.TokenElevation))
        finally:
            win32api.CloseHandle(tok)
    except Exception:
        return None


def _session_pids_by_exe(exe_name: str) -> list[int]:
    """List PIDs matching exe_name in the current Windows session using Toolhelp32 (works across UAC)."""
    import win32ts

    TH32CS_SNAPPROCESS = 0x00000002
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    want = exe_name.casefold()
    current_session = win32ts.ProcessIdToSessionId(os.getpid())
    snap = ctypes.windll.kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == INVALID_HANDLE_VALUE or not snap:
        return []
    pids: list[int] = []
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        ok = ctypes.windll.kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if entry.szExeFile.casefold() == want:
                pid = int(entry.th32ProcessID)
                with suppress(Exception):
                    if win32ts.ProcessIdToSessionId(pid) == current_session:
                        pids.append(pid)
            ok = ctypes.windll.kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        ctypes.windll.kernel32.CloseHandle(snap)
    return pids


def diagnose_cad_process(name: str) -> dict:
    """Inspect why COM attachment to SolidWorks/AutoCAD failed (UAC mismatch, multi-instance, or not running)."""
    exe = CAD_EXECUTABLES.get(name)
    if not exe:
        return {'running': False, 'pids': [], 'reason': 'not_running', 'detail': ''}
    pids = _session_pids_by_exe(exe)
    if not pids:
        return {'running': False, 'pids': [], 'reason': 'not_running', 'detail': ''}
    self_elev = bool(_is_process_elevated())
    PROCESS_QUERY_INFORMATION = 0x0400
    ERROR_ACCESS_DENIED = 5
    mismatch = False
    for pid in pids:
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_INFORMATION, False, pid)
        if not handle:
            if ctypes.windll.kernel32.GetLastError() == ERROR_ACCESS_DENIED and not self_elev:
                mismatch = True
                break
        else:
            try:
                if self_elev:
                    target_elev = _is_process_elevated(handle)
                    if target_elev is False:
                        mismatch = True
                        break
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
    if mismatch:
        if not self_elev:
            detail = (f'检测到 {name} 正以「管理员身份」运行，而当前工作台为普通权限（Windows 安全隔离禁止跨权限连接）。'
                      f'请右键「以管理员身份运行」重启 Mechanical Agent，或关闭 {name} 后以普通权限重新打开。')
        else:
            detail = (f'检测到工作台正以「管理员身份」运行，而 {name} 为普通权限（Windows 安全隔离禁止跨权限连接）。'
                      f'请让两者保持相同权限运行后刷新。')
        return {'running': True, 'pids': pids, 'reason': 'permission_mismatch', 'self_elevated': self_elev, 'detail': detail}
    if len(pids) > 1:
        detail = f'检测到 {len(pids)} 个 {name} 进程同时运行（PID: {", ".join(map(str, pids))}），请关闭多余实例并仅保留一个窗口后重试。'
        return {'running': True, 'pids': pids, 'reason': 'multi_instance', 'self_elevated': self_elev, 'detail': detail}
    detail = f'{name} 进程已启动但尚未就绪（可能正在加载或存在启动弹窗），请等待完全打开并关闭弹窗后重试。'
    return {'running': True, 'pids': pids, 'reason': 'not_ready', 'self_elevated': self_elev, 'detail': detail}


def _solidworks_rot(pid: int):
    rot = pythoncom.GetRunningObjectTable()
    context = pythoncom.CreateBindCtx(0)
    for moniker in rot.EnumRunning():
        with suppress(pywintypes.com_error):
            if moniker.GetDisplayName(context, None).casefold().lstrip('!') == f'solidworks_pid_{pid}':
                return rot.GetObject(moniker)
    return None


def _cad_process_id(name: str, cad) -> int:
    if name == 'SolidWorks':
        return int(cad.invoke('GetProcessID'))
    import win32process

    _, pid = win32process.GetWindowThreadProcessId(cad.invoke('HWND'))
    return pid


def running_app(name: str, entries: list[str] | None = None):
    exe = CAD_EXECUTABLES[name]
    pids = _session_pids_by_exe(exe)
    if len(pids) == 1:
        pid = pids[0]
        if name == 'SolidWorks':
            with suppress(pywintypes.error):
                if (instance := _solidworks_rot(pid)) is not None:
                    cad = CadDispatch(instance)
                    if _cad_process_id(name, cad) == pid:
                        return cad
        if entries is None:
            entries = _registry_subkeys(winreg.HKEY_CLASSES_ROOT)
        for progid in (*_versioned_progids(name, entries), COM_IDS[name]):
            with suppress(pywintypes.error):
                cad = CadDispatch(pythoncom.GetActiveObject(progid))
                if _cad_process_id(name, cad) == pid:
                    return cad
    diag = diagnose_cad_process(name)
    raise WorkbenchError(diag['detail'] or f'未连接到 {name}。请先打开需要的版本，再刷新 CAD 环境。')


def cad_environment_status() -> dict:
    entries = _registry_subkeys(winreg.HKEY_CLASSES_ROOT)
    result = {}
    for name in COM_IDS:
        installed = [info for info, _ in cad_installations(name, entries)]
        status = {'state': 'idle' if installed else 'missing', 'installations': installed}
        try:
            cad = running_app(name, entries)
            version = str(cad.invoke(CAD_REVISION[name]))
            status.update(state='connected', version=version, release=cad_release(name, version))
        except (WorkbenchError, pywintypes.error):
            diagnostic = diagnose_cad_process(name)
            reason = diagnostic['reason']
            if reason != 'not_running':
                status.update(state='starting' if reason == 'not_ready' else reason, detail=diagnostic['detail'])
                if reason == 'permission_mismatch':
                    status['self_elevated'] = diagnostic['self_elevated']
        result[name] = status
    return result


def cad_launch_target(name: str, installation_id=None) -> tuple[dict, Path]:
    if name not in COM_IDS:
        raise WorkbenchError('未知的 CAD 软件。')
    if _session_pids_by_exe(CAD_EXECUTABLES[name]):
        raise WorkbenchError(f'{name} 已有运行中的实例。切换版本前请先保存图纸并退出该软件。')
    targets = cad_installations(name)
    if installation_id is None and targets:
        return targets[0]
    for info, path in targets:
        if info['id'] == installation_id:
            return info, path
    raise WorkbenchError(f'未找到所选的 {name} 安装。请刷新 CAD 环境后重新选择。')


def objectdbx(app, path):
    revision = str(app.invoke('Version'))
    major = re.match(r'R?(\d+)', revision, re.I)
    if not major:
        raise WorkbenchError(f'无法从 AutoCAD 版本号 {revision} 确定 ObjectDBX 接口。')
    try:
        db = app.invoke('GetInterfaceObject', f'ObjectDBX.AxDbDocument.{major[1]}')
    except pywintypes.com_error as exc:
        raise WorkbenchError(f'AutoCAD {revision} 无法加载对应的 ObjectDBX 接口。请检查该版本的安装与注册。') from exc
    db.invoke('Open', str(path), returns=False)
    return db


def autocad_exchange_format(app) -> tuple[str, int, int]:
    revision = str(app.invoke('Version'))
    major = re.match(r'R?(\d+)', revision, re.I)
    if not major or int(major[1]) < 19:
        raise WorkbenchError(f'AutoCAD {revision} 不具备所需的 DWG/DXF 2013 或更新格式。')
    if int(major[1]) < 22:
        return 'AC1027', 60, 61  # ac2013_dwg, ac2013_dxf
    return 'AC1032', 64, 65  # ac2018_dwg, ac2018_dxf


LINEAR_DIMENSIONS = {'AcDbRotatedDimension': 0, 'AcDbAlignedDimension': 1}
CHECKABLE_DIMENSIONS = {**LINEAR_DIMENSIONS, 'AcDbDiametricDimension': 3, 'AcDbRadialDimension': 4}


def read_dwg_dimension_geometry(app, path, pending):
    # Query the drawing header from a private copy. ObjectDBX may omit the header and measurements.
    units = None
    with TemporaryDirectory(prefix='dwg-dimensions-', ignore_cleanup_errors=True) as folder:
        clone, exchange = Path(folder) / 'source.dwg', Path(folder) / 'dimensions.dxf'
        copyfile(path, clone)
        doc = app.invoke('Documents').invoke('Open', str(clone), True)
        if Path(str(doc.invoke('FullName'))).resolve() != clone.resolve():
            return None
        try:
            value = doc.optional('GetVariable', None, 'INSUNITS')
            units = value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 24 else None
            if not pending:
                return units
            try:
                doc.invoke('SaveAs', str(exchange), autocad_exchange_format(app)[2], returns=False)
            except (pywintypes.com_error, WorkbenchError):
                return units
        finally:
            doc.invoke('Close', False, returns=False)
        if not exchange.is_file() or exchange.stat().st_size > 2 * MAX_FILE_BYTES:
            return units
        try:
            export = dxf_summary(exchange)
        except WorkbenchError:
            return units
        if export['truncated'] or export['xref_blocks']:
            return units
    for dimension in export['evidence']:
        record = pending.get(dimension['id'])
        if record and dimension['type'] == 'DIMENSION' and dimension['space'] == 'Model':
            code = dimension.get('dimtype')
            measurement = dimension.get('measurement')
            if (isinstance(code, int) and code & 7 == CHECKABLE_DIMENSIONS[record['type']]
                    and dimension['layer'] == record['layer'] and isinstance(measurement, (int, float))):
                record.update(Measurement=measurement, measurement_source='AutoCAD DXF definition points')
                if record['type'] in LINEAR_DIMENSIONS:
                    record.update(ExtLine1Point=dimension['defpoint2'], ExtLine2Point=dimension['defpoint3'])
                if record['LinearScaleFactor'] is None:
                    record['LinearScaleFactor'] = dimension.get('dimlfac')
    return units if units is not None else export['insunits_code']


def dwg_summary(path: Path) -> dict:
    app = running_app('AutoCAD')
    app_version = str(app.invoke('Version'))
    try:
        db = objectdbx(app, path)
    except pywintypes.com_error as exc:
        raise WorkbenchError('AutoCAD 无法通过 ObjectDBX 读取该 DWG。可另存一份 DXF 后再读取。') from exc
    items = []
    omitted: Counter = Counter()
    omitted_model: Counter = Counter()
    groups = [db.invoke('ModelSpace')]
    xrefs = []
    for block in db.invoke('Blocks'):
        name = str(block.invoke('Name'))
        if block.invoke('IsXRef'):
            xrefs.append(name)
        elif name.casefold() != '*model_space' and not name.upper().startswith('*D'):
            groups.append(block)
    scanned = 0
    truncated = False
    for group in groups:
        space = group.invoke('Name')
        for entity in group:
            scanned += 1
            if len(items) >= MAX_ENTITIES or scanned > MAX_ENTITIES * 4:
                truncated = True
                break
            kind = str(entity.invoke('ObjectName'))
            if 'Dimension' in kind:
                fields = ('Measurement', 'TextOverride', 'StyleName', 'TextPosition', 'ExtLine1Point', 'ExtLine2Point', 'LinearScaleFactor')
            else:
                fields = DWG_FIELDS.get(kind)
            if fields is None:
                omitted[kind] += 1
                if str(space).casefold() == '*model_space':
                    omitted_model[kind] += 1
                continue
            record = {'id': entity.invoke('Handle'), 'type': kind, 'layer': entity.invoke('Layer'), 'space': space}
            record.update({field: value(entity.optional(field)) for field in fields})
            if kind == 'AcDbPolyline':
                coords = record.pop('Coordinates') or []
                if 0 < len(coords) <= 400 and len(coords) % 2 == 0:
                    record['vertices_xy_bulge'] = [
                        [coords[i * 2], coords[i * 2 + 1], value(entity.invoke('GetBulge', i))]
                        for i in range(len(coords) // 2)
                    ]
                else:
                    omitted['AcDbPolyline:vertices'] += 1
            if kind == 'AcDbBlockReference' and entity.optional('HasAttributes', False):
                record['attributes'] = [
                    {'tag': a.invoke('TagString'), 'text': value(a.invoke('TextString'))}
                    for a in entity.invoke('GetAttributes')[:20]
                ]
            items.append(record)
        if truncated:
            break
    units = db.optional('InsUnits')
    pending = {r['id']: r for r in items if r['type'] in CHECKABLE_DIMENSIONS
               and r['space'].casefold() == '*model_space' and r['Measurement'] is None}
    group = block = entity = None
    groups.clear()
    del db
    if (pending or units is None) and not xrefs and not truncated:
        try:
            verified_units = read_dwg_dimension_geometry(app, path, pending)
            if units is None and verified_units is not None:
                units = verified_units
        except (pywintypes.com_error, OSError, WorkbenchError):
            pass  # Do not promote a dimension whose original evidence is incomplete.
    unresolved = sum(row['Measurement'] is None for row in pending.values())
    if unresolved:
        omitted['Dimension:measurement'] += unresolved
    return {
        'format': 'DWG', 'backend': 'AutoCAD ObjectDBX', 'autocad_version': app_version,
        'insunits_code': units, 'xref_blocks': xrefs, 'evidence': items,
        'scanned_entities': scanned, 'incomplete_entity_types': dict(omitted), 'truncated': truncated,
        'unsupported_model_entities': dict(omitted_model),
        'limitations': ['未读取外部参照内容。若单位字段为空，需从可信的原图说明或操作者处确认。'],
    }


def sw_summary(path: Path) -> dict:
    from assembly_topology import assembly_inventory
    from bore_drafting import bore_evidence, stepped_flange
    from drawing_layout import extremes
    from native_sw import configuration, open_model, part_metrics
    from part_evidence import part_signals
    from part_rules import classify_part

    app = running_app('SolidWorks')
    with open_model(app, path, allow_readonly_load_update=True, allow_pending_rebuild=True) as (doc, load):
        config = configuration(doc)
        feature, items = doc.invoke('FirstFeature'), []
        while feature is not None and len(items) < MAX_ENTITIES:
            items.append({'id': f'f{len(items) + 1}', 'name': str(feature.invoke('Name')),
                          'type': str(feature.invoke('GetTypeName2'))})
            feature = feature.invoke('GetNextFeature')
        assembly = assembly_inventory(doc) if path.suffix.casefold() == '.sldasm' else None
        families = []
        if assembly is not None:
            box = doc.optional('GetBox', None, 0)
            geometry = {'envelope_mm': [(box[i+3]-box[i])*1000 for i in range(3)] if box else None,
                        'envelope_kind': 'native_approximate_box'}
        else:
            bodies = doc.invoke('GetBodies2', 0, False) or ()
            geometry = (part_metrics(doc, expect_one=False) if bodies and not load['needs_rebuild'] else
                        {'body_count': len(bodies)})
            if bodies and not load['needs_rebuild']:
                signals = part_signals(doc)
                families = classify_part(geometry, signals)
                for index, thread in enumerate(signals['hole_wizard_thread_features'], 1):
                    items.append({'id': f'thread-wizard-{index}', 'type': 'hole_wizard_thread', **thread})
            if len(bodies) == 1 and not load['needs_rebuild']:
                bores = bore_evidence(bodies[0], max_faces=300)
                for group in bores:
                    for segment in group['segments']:
                        items.append({'id': f"face-{segment['face']}", 'type': 'internal_cylinder_segment',
                                      'axis_component': group['axis'],
                                      'axis_origin_mm': [v*1000 for v in group['center_m']],
                                      'diameter_mm': round(segment['radius_m']*2000, 6),
                                      'axis_interval_mm': [v*1000 for v in segment['limits_m']]})
                if bores and (flange := stepped_flange(bodies[0], extremes(bodies[0]), bores)):
                    for segment in flange['outside']:
                        items.append({'id': f"face-{segment['face']}", 'type': 'external_cylinder_segment',
                                      'axis_component': flange['axis'],
                                      'axis_origin_mm': [v*1000 for v in flange['center_m']],
                                      'diameter_mm': round(segment['radius_m']*2000, 6),
                                      'axis_interval_mm': [v*1000 for v in segment['limits_m']]})
        if configuration(doc) != config or bool(doc.invoke('GetSaveFlag')) != load['readonly_session_update']:
            raise WorkbenchError('读取期间 SolidWorks 模型或配置发生变化，请重试。')
        return {
            'format': path.suffix.lstrip('.').upper(), 'backend': 'SolidWorks COM',
            'solidworks_version': str(app.invoke('RevisionNumber')), 'configuration': config,
            'evidence': items, 'truncated': feature is not None, 'needs_rebuild': load['needs_rebuild'],
            'model_geometry': geometry, 'assembly': assembly, 'part_families': families,
            'limitations': ['未验证 PMI、设计配合、运动、制造公差或干涉。'],
        }


def worker(source: Path, output: Path) -> None:
    pythoncom.CoInitialize()
    try:
        readers = {'.dxf': dxf_summary, '.dwg': dwg_summary, '.sldprt': sw_summary, '.sldasm': sw_summary}
        before = fingerprint(source)
        data = readers[source.suffix.lower()](source)
        if before != fingerprint(source):
            raise WorkbenchError('读取期间文件发生变化，请重试。')
        data['source_sha256'] = before
        save_json(output, {'data': data})
    except WorkbenchError as exc:
        save_json(output, {'error': str(exc)})
    except Exception as exc:
        save_json(output, {'error': f'CAD 读取失败（{type(exc).__name__}）。请检查文件、软件版本和连接状态。'})
    finally:
        pythoncom.CoUninitialize()


def read_source(module: str, source: Path) -> dict:
    if source.suffix.lower() not in EXTENSIONS[module] or not source.is_file():
        raise WorkbenchError('所选文件不存在，或文件类型与任务模块不符。')
    if source.stat().st_size > MAX_FILE_BYTES:
        raise WorkbenchError('原型支持读取 128 MB 以内的 CAD 文件。')
    with TemporaryDirectory(prefix='cad-workbench-') as temp:
        result = Path(temp) / 'result.json'
        launcher = [] if getattr(sys, 'frozen', False) else [str(Path(__file__).with_name('app.py'))]
        command = [sys.executable, *launcher, '--cad-read', str(source.resolve()), str(result)]
        try:
            subprocess.run(command, timeout=30, check=True, creationflags=subprocess.CREATE_NO_WINDOW,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except subprocess.TimeoutExpired as exc:
            raise WorkbenchError('CAD 读取超过 30 秒，请检查软件是否被对话框阻塞，或改用较小文件。') from exc
        except (OSError, subprocess.CalledProcessError) as exc:
            raise WorkbenchError('本地 CAD 读取进程未能完成。') from exc
        if not result.is_file():
            raise WorkbenchError('本地读取进程未生成结果。')
        output = json.loads(result.read_text(encoding='utf-8'))
        if 'error' in output:
            raise WorkbenchError(output['error'])
        return output['data']
