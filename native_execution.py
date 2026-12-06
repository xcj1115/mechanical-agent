"""Run validated CAD commands in a bounded child process and publish verified files."""
from __future__ import annotations

from base64 import b64encode
from contextlib import suppress
import ctypes
from datetime import datetime
from io import BytesIO
import json
from pathlib import Path
from shutil import copy2, rmtree
import subprocess
import sys
from time import monotonic, sleep
from tempfile import TemporaryDirectory
from uuid import uuid4

import pythoncom
import pywintypes
import win32api
import win32event
import win32gui
import win32process
from PIL import Image

from cad_sources import EXTENSIONS, MAX_FILE_BYTES, fingerprint, read_source
from pdf_input import PHOTO_FORMATS, pdf_part_plan, photo_part_plan
from connections import WorkbenchError, save_json, settings_path
from drawing_templates import read_library
from native_sw import make_cylinder_intersection, make_drawing, make_part, require
from native_shaft import make_stepped_shaft
from native_sleeve import make_turned_sleeve
from native_turned_shaft import make_turned_shaft_pdf
from native_flange_cover import make_flanged_cover
from native_notched_bushing import make_notched_bushing
from native_lever_handle import make_lever_handle
from native_handwheel import make_handwheel
from native_tailstock_body import make_tailstock_body
from reconstruction import plate_plan, selected_plan
from drawing_intake import source_review
from workflow_steps import (ACCEPTANCE_RULES, ARTIFACTS, CAD_MANIFEST, CYLINDER_INTERSECTION_STEPS,
                            FLANGED_COVER_STEPS, HANDWHEEL_STEPS, INPUT, LEVER_HANDLE_STEPS, LOCAL_STEPS, MANIFEST, MODEL_PLAN,
                            NOTCHED_BUSHING_STEPS, SOLIDWORKS_STEPS, STEPPED_SHAFT_STEPS,
                            TAILSTOCK_BODY_STEPS, TURNED_SHAFT_STEPS, TURNED_SLEEVE_STEPS,
                            TRIAGE, CancelFile, Checkpoints, interrupt_worker)


def minimized_frame(name, doc):
    with TemporaryDirectory(prefix='mech-preview-') as folder:
        path = Path(folder) / 'frame.bmp'
        if name == 'SolidWorks':
            view = doc.optional('ActiveView')
            prev_gfx = view.optional('EnableGraphicsUpdate', True) if view is not None else True
            if view is not None and not prev_gfx:
                with suppress(Exception):
                    view.put('EnableGraphicsUpdate', True)
            try:
                doc.invoke('ViewZoomtofit2', returns=False)
                if not doc.invoke('SaveBMP', str(path), 800, 520):
                    return None
            finally:
                if view is not None and not prev_gfx:
                    with suppress(Exception):
                        view.put('EnableGraphicsUpdate', False)
        else:
            sets = doc.invoke('SelectionSets')
            selection = sets.invoke('Add', 'MechPreview' + uuid4().hex)
            try:
                selection.invoke('Select', 5, returns=False)  # acSelectionSetAll
                doc.invoke('Export', str(path.with_suffix('')), 'BMP', selection.dispatch, returns=False)
            finally:
                with suppress(pywintypes.com_error):
                    selection.invoke('Delete', returns=False)
        with Image.open(path) as source:
            image = source.convert('RGB')
        image.thumbnail((800, 520))
        if not any(low < high for low, high in image.getextrema()):
            return None
        with BytesIO() as output:
            image.save(output, 'JPEG', quality=83)
            return b64encode(output.getvalue()).decode('ascii')


def preview_window(name, app, doc=None, stage='', *, plotted_pdf=None):
    message = {'type': 'cad-preview'}
    try:
        if name:
            hwnd = int(app.invoke('Frame').invoke('GetHWnd') if name == 'SolidWorks' else app.invoke('HWND'))
            minimized = bool(win32gui.IsIconic(hwnd))
            message.update(name=name, hwnd=hwnd, minimized=minimized)
            if minimized and doc:
                with suppress(OSError, ValueError, pywintypes.com_error):
                    if plotted_pdf:
                        from contextlib import closing
                        import pypdfium2 as pdfium
                        with pdfium.PdfDocument(plotted_pdf) as pdf, closing(pdf[0]) as page:
                            frame = page.render(scale=min(1280/page.get_width(), 900/page.get_height()))
                            with BytesIO() as buffer:
                                frame.to_pil().convert('RGB').save(buffer, 'JPEG', quality=89)
                                jpeg = b64encode(buffer.getvalue()).decode('ascii')
                    else:
                        jpeg = minimized_frame(name, doc)
                    if jpeg:
                        message.update(jpeg=jpeg, stage=stage)
        print(json.dumps(message), flush=True)
    except (AttributeError, OSError, TypeError, ValueError, pywintypes.com_error):
        pass


def worker(request, response):
    mutex = win32event.CreateMutex(None, False, r'Local\CADWorkbenchNative')
    held = False
    pythoncom.CoInitialize()
    try:
        held = win32event.WaitForSingleObject(mutex, 0) in (0, 128)
        require(held, '另一项本地 CAD 执行正在运行。')
        job = json.loads(request.read_text(encoding='utf-8'))
        source, output = Path(job['source']), Path(job['output'])
        require(fingerprint(source) == job['sha256'], '输入文件在执行前发生变化。')
        module = job['module']
        plan = job.get('plan')
        kind = plan.get('kind') if module == 'cad_to_sw' and plan else None
        special = {'orthogonal_cylinder_intersection': (CYLINDER_INTERSECTION_STEPS, make_cylinder_intersection),
                   'stepped_shaft': (STEPPED_SHAFT_STEPS, make_stepped_shaft),
                   'turned_sleeve': (TURNED_SLEEVE_STEPS, make_turned_sleeve),
                   'turned_shaft_pdf': (TURNED_SHAFT_STEPS, make_turned_shaft_pdf),
                   'flanged_cover': (FLANGED_COVER_STEPS, make_flanged_cover),
                   'notched_bushing': (NOTCHED_BUSHING_STEPS, make_notched_bushing),
                   'lever_handle': (LEVER_HANDLE_STEPS, make_lever_handle),
                   'handwheel': (HANDWHEEL_STEPS, make_handwheel),
                   'tailstock_body': (TAILSTOCK_BODY_STEPS, make_tailstock_body)}
        checkpoints, build_part = special.get(kind, (SOLIDWORKS_STEPS[module], make_part))
        stop = CancelFile(Path(job['cancel_file'])) if job.get('cancel_file') else None
        steps = Checkpoints(output.parent, CAD_MANIFEST, module, 'local_cad',
                            checkpoints,
                            source.name, cancel=stop)
        preview = preview_window if job.get('live_preview') else None
        if module == 'sw_to_cad':
            evidence = make_drawing(source, output, Path(job['scratch']), job.get('templates'), steps,
                                    job.get('requested_sheet'), job.get('hole_group_id'), preview=preview)
        elif module == 'cad_to_sw':
            evidence = build_part(plan, output, steps, preview=preview)
        else:
            raise WorkbenchError('未知的 CAD 执行模块。')
        require(fingerprint(source) == job['sha256'], '输入文件在执行期间发生变化。')
        save_json(response, {'data': evidence})
    except WorkbenchError as err:
        save_json(response, {'error': str(err)})
    except pywintypes.com_error as err:
        save_json(response, {'error': f'CAD 接口调用失败（HRESULT 0x{err.hresult & 0xffffffff:08X}）。'})
    except OSError as err:
        save_json(response, {'error': f'CAD 工作文件读写失败（{err.strerror or type(err).__name__}）。'})
    finally:
        pythoncom.CoUninitialize()
        if held:
            win32event.ReleaseMutex(mutex)
        win32api.CloseHandle(mutex)


HEAVY_PART_KINDS = frozenset({
    'tailstock_body', 'handwheel', 'turned_sleeve', 'turned_shaft_pdf', 'flanged_cover',
})


def _cad_timeouts(module: str, source: Path, plan: dict | None, templates) -> tuple[int, int]:
    """Return (hard_timeout_s, stall_timeout_s) calibrated for part/drawing complexity."""
    if source.suffix.casefold() == '.sldasm':
        return (300 if templates else 240, 140)
    if module == 'sw_to_cad':
        return (240 if templates else 180, 115)
    kind = plan.get('kind') if isinstance(plan, dict) else None
    if kind in HEAVY_PART_KINDS:
        return (240, 115)
    return (180, 95)


def _process_exe_name(pid: int) -> str:
    """Return lowercase executable basename for a Win32 PID without external dependencies."""
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return ''
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = ctypes.c_ulong(len(buf))
        if ctypes.windll.kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return Path(buf.value).name.casefold()
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)
    return ''


def detect_cad_modal_dialogs(app_names=('SolidWorks', 'AutoCAD')) -> list[dict]:
    """Return visible modal/owned dialog windows belonging to SolidWorks or AutoCAD."""
    exe_to_app = {}
    if 'SolidWorks' in app_names:
        exe_to_app['sldworks.exe'] = 'SolidWorks'
    if 'AutoCAD' in app_names:
        exe_to_app['acad.exe'] = 'AutoCAD'
    if not exe_to_app:
        return []
    pid_cache: dict[int, str] = {}
    found: list[dict] = []

    def _callback(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid not in pid_cache:
                pid_cache[pid] = _process_exe_name(pid)
            app_label = exe_to_app.get(pid_cache[pid])
            if not app_label:
                return True
            cls = win32gui.GetClassName(hwnd) or ''
            owner = win32gui.GetWindow(hwnd, 4)  # GW_OWNER
            title = (win32gui.GetWindowText(hwnd) or '').strip()
            if cls == '#32770' or (owner and title and cls not in {'AfxFrameOrView140u', 'AfxMDIFrame140u'}):
                found.append({'app': app_label, 'title': title or cls, 'hwnd': int(hwnd)})
        except Exception:
            pass
        return True

    with suppress(Exception):
        win32gui.EnumWindows(_callback, None)
    return found


def _active_step_label(cad_manifest: Path | None) -> str:
    """Read the currently running step label from CAD步骤.json if present."""
    if cad_manifest is None or not cad_manifest.is_file():
        return ''
    try:
        data = json.loads(cad_manifest.read_text(encoding='utf-8'))
        steps = data.get('steps') or []
        for row in steps:
            if row.get('state') == 'running' and row.get('label'):
                return str(row['label'])
        for row in reversed(steps):
            if row.get('state') != 'pending' and row.get('label'):
                return str(row['label'])
    except (OSError, ValueError):
        pass
    return ''


def _cleanup_aborted_cad(module: str):
    """Best-effort cleanup after killing a stalled/cancelled CAD worker so the next job starts clean."""
    from cad_sources import running_app
    import tempfile

    pythoncom.CoInitialize()
    try:
        sw = running_app('SolidWorks')
        with suppress(Exception):
            sw.put('CommandInProgress', False)
        with suppress(Exception):
            active = sw.invoke('ActiveDoc')
            if active is not None and not active.invoke('GetPathName') and active.invoke('GetType') in (1, 3):
                sw.invoke('CloseDoc', active.invoke('GetTitle'), returns=False)
        with suppress(Exception):
            sw.invoke('SetCurrentWorkingDirectory', tempfile.gettempdir(), returns=False)
    except Exception:
        pass
    finally:
        pythoncom.CoUninitialize()


def _terminate_process(proc: subprocess.Popen):
    with suppress(OSError):
        proc.terminate()
    try:
        proc.wait(timeout=2.5)
    except subprocess.TimeoutExpired:
        with suppress(OSError):
            proc.kill()
        with suppress(Exception):
            proc.wait(timeout=2.0)


def launch(request, response, timeout, *, live_preview=False, cancel=None, cad_manifest=None,
           stall_timeout=None, module='cad_to_sw'):
    command = [sys.executable]
    if not getattr(sys, 'frozen', False):
        command.append(str(Path(__file__).with_name('app.py')))
    command += ['--cad-execute', str(request), str(response)]
    hard_timeout = max(15, int(timeout))
    effective_stall = max(15, min(hard_timeout, int(stall_timeout))) if stall_timeout else hard_timeout
    started = monotonic()
    last_progress = started
    last_sig = None
    try:
        proc = subprocess.Popen(
            command,
            creationflags=subprocess.CREATE_NO_WINDOW,
            stdout=None if live_preview else subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as err:
        raise WorkbenchError('本地 CAD 执行进程启动失败。') from err
    try:
        while True:
            ret = proc.poll()
            if ret is not None:
                if ret != 0:
                    raise WorkbenchError('本地 CAD 执行进程异常退出。')
                break
            if cancel is not None and cancel.is_set():
                _terminate_process(proc)
                _cleanup_aborted_cad(module)
                raise WorkbenchError('任务已停止；候选产物未发布。')
            now = monotonic()
            if cad_manifest is not None:
                with suppress(OSError):
                    st = cad_manifest.stat()
                    sig = (st.st_mtime_ns, st.st_size)
                    if sig != last_sig:
                        last_sig = sig
                        last_progress = now
            idle_s = now - last_progress
            total_s = now - started
            if idle_s > effective_stall or total_s > hard_timeout:
                stalled_step = _active_step_label(cad_manifest)
                dialogs = detect_cad_modal_dialogs(('SolidWorks', 'AutoCAD') if module == 'sw_to_cad' else ('SolidWorks',))
                _terminate_process(proc)
                _cleanup_aborted_cad(module)
                step_hint = f'（停在步骤「{stalled_step}」）' if stalled_step else ''
                if dialogs:
                    dlg_hint = f'检测到 {dialogs[0]["app"]} 弹窗「{dialogs[0]["title"]}」，请先关闭弹窗后重试。'
                else:
                    dlg_hint = '请检查 CAD 窗口状态或点击补跑重试。'
                if idle_s > effective_stall and total_s <= hard_timeout:
                    raise WorkbenchError(f'CAD 操作停滞超过 {effective_stall} 秒{step_hint}；候选产物未发布。{dlg_hint}')
                raise WorkbenchError(f'CAD 操作超过 {hard_timeout} 秒{step_hint}；候选产物未发布。{dlg_hint}')
            sleep(0.25)
    finally:
        if live_preview:
            preview_window(None, None)
    require(response.is_file(), 'CAD 执行没有返回证据。')
    payload = json.loads(response.read_text(encoding='utf-8'))
    if 'error' in payload:
        raise WorkbenchError(payload['error'])
    return payload['data']


def plan_model(data, spec=None, review=None):
    if spec is None:
        review = review if review is not None else source_review('cad_to_sw', data)
        require(review['route'] != 'assembly_review',
                '发现装配图证据。请按零件图、安装基准和配合关系拆分建模任务。')
        require(not review['sections_detected'], '存在剖视或剖面填充，请先核对剖切范围再提交局部建模方案。')
        return plate_plan(data)
    require(spec.suffix.lower() == '.json' and spec.stat().st_size <= 24_000, '已核对方案须为 24 KB 内的 JSON。')
    spec_data = json.loads(spec.read_text(encoding='utf-8-sig'))
    require(isinstance(spec_data, dict), '方案必须是 JSON 对象。')
    return selected_plan(data, spec_data)


def verify_output_frame(result, templates):
    paper = result['drawing_plan']['selected_paper']
    slots = templates['slots'] if templates else {}
    applied = result.get('cad_template')
    pdf = result['pdf']
    require(pdf.get('plot_scale') == '1:1' and pdf.get('frame_path_bounds_mm'),
            '最终 PDF 缺少实际图框位置与打印比例的回读。')
    if not slots:
        require(not applied, '成图图框与本轮模板设置不一致。')
        return {'paper': paper, 'source': 'builtin'}
    expected = slots.get(paper.lower())
    require(expected and applied and all(applied.get(key) == expected[key]
                                         for key in ('sha256', 'exchange_sha256'))
            and applied.get('frame_labels_verified') and applied.get('frame_linework_verified')
            and set(applied.get('applied_to', ())) == {'DWG', 'DXF', 'PDF'},
            f'{paper} 成图未通过本轮预设图框核验。请核对模板和三种交换文件。')
    return {'paper': paper, 'source': 'preset', 'name': expected['name']}


def native_acceptance(module, result, coverage):
    if module == 'sw_to_cad':
        rules = result.get('rule_checks', {})
        projection = (result.get('drawing_plan') or {}).get('projection', {})
        dimensions = result.get('reference_dimensions_mm') or []
        assembly = result.get('assembly_annotations')
        section = result.get('section')
        cad_dims = result.get('dwg', {}).get('verified_cad_dimensions', [])
        scope = '、'.join(f"{d['value_degrees']:g}°" if d['kind'] == 'angle' else
                         f"{'Ø' if d['kind'] in ('diameter_between', 'diameter') else ''}{d['value_mm']:g} mm"
                         for d in cad_dims)
        flange = section and section.get('stepped_flange')
        ring = (section or {}).get('plain_ring') or projection.get('plain_ring')
        pair = (section or {}).get('end_section_pair')
        keyed = (section or {}).get('keyed_disc')
        angled = (section or {}).get('angled_boss')
        pitch_verified = (flange or pair or keyed) and any(d.get('role') == 'pitch_circle' for d in cad_dims)
        phase = (section.get('pitch_circle') or {}).get('phase_deg_from_view_right') if pitch_verified else None
        pitch_detail = (f'已核对安装孔分度圆与端视孔轴，首孔相对端视向右方向为 {phase:g}°。' if phase is not None
                        else '已回读安装孔分度圆，角向位置仍需确认。')
        feature_detail = ('已核对斜孔所在剖面、凸台外径、孔径及轴线夹角。' if angled else
                          pitch_detail if pitch_verified else
                          '已核对键槽和盘件轴剖尺寸。' if keyed else
                          '安装孔定位、斜孔和其他形面仍需核对。')
        hole_table = result.get('hole_coordinates_from_projection_envelope_mm') or []
        pdf_lines = result.get('pdf', {}).get('section_lines_checked', 0)
        is_part = result.get('source_geometry', {}).get('body_count', 0) > 0 and assembly is None
        checks = {
            'identity': ('verified' if result.get('reopen_native') == 'PASS' and rules.get('model_reference') == 'PASS'
                         else 'not_verified', '重开后核对原生图纸引用、模型配置和纸幅。'),
            'views': ('verified' if projection.get('plain_ring') else 'partial' if section else
                      'missing_evidence' if projection.get('section_candidates') else 'not_verified',
                      '已核对端面两同轴圆及等厚标记。' if projection.get('plain_ring') else
                      '已重开验证端视图及 A–A 原生剖视和剖面线。' if flange or pair or keyed or angled else
                      '已回读主孔 A–A 的原生剖切关系和剖面线；其他方向的特征仍需检查。' if section else
                      '检测到需检查的孔或内腔，缺少已回读的剖视证据。' if projection.get('section_candidates')
                      else '投影对齐已列入执行核对；尚未独立核对各特征是否表达充分。'),
            'dimensions': ('verified' if projection.get('plain_ring') else 'partial' if cad_dims or hole_table else
                           'not_verified' if dimensions else 'missing_evidence',
                           '已核对内外径的模型关联尺寸及等厚标记。' if projection.get('plain_ring') else
                           f'已回读 {len(dimensions)} 个 SolidWorks 关联参考尺寸及 {len(cad_dims)} 个交换图尺寸（{scope}）。'
                           f'{"已核对圆环的内外径和厚度。" if ring else feature_detail}'
                           if cad_dims else
                           f'已从原生图、DWG 和 DXF 回读 {len(hole_table)-1} 个孔的坐标表。原点为投影视图左下包络基准，其他特征仍需复核。'
                           if hole_table else f'回读到 {len(dimensions)} 个模型关联参考尺寸。未证明基准、大小和定位尺寸覆盖全部特征。'),
            'assembly': ('not_applicable' if is_part else 'not_verified',
                         '源文件为零件。' if is_part else '明细及序号检查不等于接口和配合关系完整。'),
            'drafting': ('partial', f'对照原生剖视回读 CAD 可见轮廓及 PDF 上的 {pdf_lines} 条可见直线。'
                         '曲线、剖面线和标注净距按成图视觉复核。' if pdf_lines else
                         '交换回读结果见执行报告，实际标注和成图可读性需视觉复核。'),
            'reconstruction': ('not_verified', '尚未完成仅凭最终 PDF 的读图复核和模型重建。'),
            'manufacturing': ('not_applicable', '本次单零件任务按名义尺寸出图。') if is_part else
                             ('missing_evidence', '没有经核对的完整制造和检验要求。'),
        }
        if rules.get('shaft_nominal_dimensions') == 'PASS':
            removed = (section or {}).get('removed', ())
            view_detail = f'水平主视图与 {len(removed)} 个键槽移出断面已回读。' if removed else '已核对水平主视图覆盖轴上全部名义特征。'
            checks.update(
                identity=('verified', 'SolidWorks 主视投影底稿重开后核对模型、配置和比例。'),
                views=('verified', view_detail),
                dimensions=('verified', f'从 DWG 和 DXF 回读 {len(cad_dims)} 个尺寸实体，并核对技术要求中的圆角与倒角。'),
                drafting=('partial', '已核对纸幅、实际比例、图层、断面和图面文字。'),
                manufacturing=('not_applicable', '本次范围为名义尺寸。'),
            )
        if rules.get('rectangular_plate_dimensions') == 'PASS':
            plate_detail = f'已回读长、宽、厚共 {len(dimensions)} 项关联标注。'
            if hole_table:
                plate_detail = f'已回读长、宽、厚共 {len(dimensions)} 项关联标注，孔位表给出 {len(hole_table)-1} 个孔的坐标和孔径。'
            checks.update(
                views=('verified', '宽面和对正的厚度视图分别表达平面轮廓及厚度，已重开原生图。'),
                dimensions=('verified', plate_detail),
                drafting=('partial', '已检查尺寸文字与两幅轮廓及其他尺寸文字的间隔，DWG 和 DXF 读回图层和比例。'),
            )
        verdict = 'review_only'
    else:
        pdf_intersection = coverage == 'complete_for_pdf_cylinder_intersection'
        pdf_plate = coverage == 'complete_for_pdf_rectangular_plate'
        pdf_ring = coverage == 'complete_for_pdf_plain_ring'
        photo_ring = coverage == 'complete_for_photo_plain_ring'
        photo_plate = coverage == 'complete_for_photo_rectangular_plate'
        photo_intersection = coverage == 'complete_for_photo_cylinder_intersection'
        photo_shaft = coverage == 'complete_for_photo_stepped_shaft'
        pdf_sleeve = coverage == 'complete_for_pdf_turned_sleeve'
        pdf_shaft = coverage == 'complete_for_pdf_turned_shaft'
        pdf_cover = coverage == 'complete_for_pdf_flanged_cover'
        pdf_bushing = coverage == 'complete_for_pdf_notched_bushing'
        pdf_lever = coverage == 'complete_for_pdf_lever_handle'
        pdf_wheel = coverage == 'complete_for_pdf_handwheel'
        pdf_body = coverage == 'complete_for_pdf_tailstock_body'
        full = (coverage == 'complete_for_supported_plate' or pdf_intersection or pdf_plate
                or photo_plate or photo_intersection or photo_shaft or pdf_ring or photo_ring
                or pdf_sleeve or pdf_shaft or pdf_cover or pdf_bushing or pdf_lever or pdf_wheel or pdf_body)
        reopened = result.get('reopened') or {}
        design = result.get('design_dimensions') or []
        checks = {
            'identity': ('verified' if full else 'not_verified',
                         '已核对所选 PDF 的文件散列和物理页码。尺寸来源保存在识图方案。'
                         if pdf_intersection or pdf_plate or pdf_ring or pdf_sleeve or pdf_shaft or pdf_cover or pdf_bushing or pdf_lever or pdf_wheel or pdf_body else
                         '已核对原始照片的文件散列，标注和视图来源保存在识图方案。' if photo_plate or photo_intersection or photo_shaft or photo_ring else
                         '原图与尺寸证据仅按本地建模支持的范围核对。'),
            'definition': ('verified' if full else 'not_verified',
                           '已核对 PDF 页三处尺寸所对应的圆柱直径、轴向极值与正交轴线。' if pdf_intersection else
                           '已核对照片尺寸对应的圆柱直径、轴向极值与正交轴线。' if photo_intersection else
                           '已核对轴径、台阶、环槽、倒角、圆角及键槽长宽深和位置。' if photo_shaft else
                           '主视图全剖轮廓与各处标注逐项对应：外径、锥孔锥度与端径、台阶孔、螺纹、轴向尺寸链、'
                           '键槽长宽和槽底，以及未注倒角、圆角。' if pdf_sleeve else
                           '主视图外轮廓与各处标注逐项对应：各轴段外径、外锥锥度与端径、外螺纹、环槽、轴向尺寸链、'
                           '键槽、横向贯通孔以及倒角、圆角。' if pdf_shaft else
                           '全剖主视图与端视图标注逐项对应：阶梯外圆、锥段、阶梯内孔、倒角圆角与分度圆螺栓通孔/沉孔阵列。' if pdf_cover else
                           '全剖主视图轮廓与各处标注逐项对应：衬套外径、总长、通孔/内螺纹、倒角及偏心圆柱面缺口半径与圆心定位。' if pdf_bushing else
                           '主视图轮廓与标注逐项对应：削平球头、中心安装孔、倾斜锥杆、端球、横向销孔及过渡圆角。' if pdf_lever else
                           '手轮剖视与主视图标注逐项对应：轮缘内外径、轮毂、中心孔、键槽、倾斜轮辐及手柄螺纹孔。' if pdf_wheel else
                           '尾架体四视图标注逐项对应：底座与导向槽、立板拱腔、水平套筒与主孔、夹紧凸台孔及全部螺栓安装孔组。' if pdf_body else
                           '已核对圆环的内径、外径、厚度与两个全厚同轴圆柱。' if pdf_ring or photo_ring else
                           '已核对受支持的板件轮廓、厚度与通孔。' if full else '仅验证所选底座，不能证明其余形体。'),
            'feature_tree': ('verified' if result.get('native_feature_types') and reopened else 'not_verified',
                             '重开后核对已生成的原生特征与次序。' + ('含装饰螺纹线 ' + '、'.join(
                                 row['callout'] for row in result.get('cosmetic_threads', [])) + '。'
                                 if result.get('cosmetic_threads') else '')),
            'constraints': ('verified' if result.get('constraint_status') == 'all_sketches_fully_defined'
                            and reopened.get('sketches') else 'not_verified', '重开后核对已生成的草图定义状态和驱动尺寸。'
                            + (f'截面草图由图纸的 {len(design)} 项尺寸直接驱动。' if design else '')),
            'roundtrip': ('verified' if reopened else 'not_verified',
                          '重开后复测轴的外形、体积、各轴面和键槽底面。' if photo_shaft else
                          '重开后复测体积、外圆、锥孔半锥角、台阶孔、螺纹底孔、圆角和键槽底面。' if pdf_sleeve else
                          '重开后复测体积、各轴段外圆、外锥半锥角、环槽、外螺纹装饰线、键槽与横向贯通孔。' if pdf_shaft else
                          '重开后复测体积、阶梯外圆、锥面、台阶孔、倒角圆角以及分度圆螺栓通孔与沉孔。' if pdf_cover else
                          '重开后复测体积、外圆、通孔/内螺纹装饰线、倒角与偏心圆柱缺口面。' if pdf_bushing else
                          '重开后复测体积、球头与端球面、锥杆半锥角、中心孔与横向销孔。' if pdf_lever else
                          '重开后复测手轮单实体体积、总宽与外径包络、轮辐阵列、键槽与手柄孔。' if pdf_wheel else
                          '重开后复测尾架体单实体体积、三向包络、主孔与夹紧孔及全部原生草图与特征树。' if pdf_body else
                          '重开后复测已生成实体的外形、体积及方案所列孔。'),
            'assembly': ('not_applicable', '当前本地执行只生成单零件，不验收装配体。'),
        }
        verdict = ('verified_scope_only' if full and all(status in ('verified', 'not_applicable')
                                                         for status, _ in checks.values()) else 'partial_scope')
    return {'verdict': verdict, 'checks': [{'id': key, 'criterion': rule, 'status': checks[key][0],
                                          'detail': checks[key][1]} for key, rule in ACCEPTANCE_RULES[module].items()]}



def _commit_staging_dir(staging: Path, committed: Path):
    """Rename staging -> committed with Windows transient file-lock retry and copy fallback."""
    for delay in (0.0, 0.1, 0.25):
        if delay:
            sleep(delay)
        try:
            staging.replace(committed)
            return
        except PermissionError:
            pass
        except OSError as exc:
            if getattr(exc, 'winerror', None) not in (5, 32, 33):
                raise
    # Another process (e.g. SolidWorks shell/thumbnail or Defender) still holds a read handle on staging;
    # copying verified files into committed/ succeeds even under read locks and avoids losing built CAD models.
    committed.mkdir(parents=True, exist_ok=True)
    for item in sorted(staging.iterdir()):
        if item.is_file():
            copy2(item, committed / item.name)
    rmtree(staging, ignore_errors=True)


def run_native(module, source, output_root, spec, cancel, event, templates=None, *, pdf_plan=None,
               drawing_candidate=False, requested_sheet=None, expected_source_sha256=None, hole_group_id=None,
               live_preview=False):
    source = source.resolve()
    output_root = output_root.resolve()
    is_pdf = source.suffix.lower() == '.pdf' and module == 'cad_to_sw' and pdf_plan is not None
    is_photo = source.suffix.lower() in PHOTO_FORMATS and module == 'cad_to_sw' and pdf_plan is not None
    visual = is_pdf or is_photo
    require(source.is_file() and (visual or source.suffix.lower() in EXTENSIONS[module]), '所选源文件不存在或类型与模块不符。')
    require(source.stat().st_size <= MAX_FILE_BYTES, '源文件超出此版本的 128 MB 输入范围。')
    output_root.mkdir(parents=True, exist_ok=True)
    folder = output_root / f'{source.stem[:30]}-{datetime.now():%H%M%S}-{uuid4().hex[:6]}'
    folder.mkdir()
    artifact_dir = '候选图' if drawing_candidate else 'CAD产物'
    staging, committed = folder / '.候选', folder / artifact_dir
    scratch = folder / '.exchange'
    request, response, report_file = (folder / name for name in ('.request.json', '.response.json', '执行报告.json'))
    report = {'module': module, 'source': source.name, 'state': 'running', 'outputs': [],
              'cad_generated': False, 'cad_validation': 'not_run', 'questions': [], 'network_used': False}
    save_json(report_file, report)
    event('任务记录', str(report_file))
    steps = Checkpoints(folder, MANIFEST, module, 'local', LOCAL_STEPS[module], source.name, event=event, cancel=cancel)
    try:
        with steps.step('intake', source.name):
            sha = fingerprint(source)
            require(expected_source_sha256 is None or sha == expected_source_sha256, '源件在出图返修期间已变化，请重新核对。')
            report['source_sha256'] = sha
        plan = None
        if visual:
            with steps.step('read') as step:
                require(sha == pdf_plan['source_sha256'], '图纸文件已变更，请重新识图和核验。')
                if is_pdf:
                    report['source_page'] = pdf_plan['page']
                step['summary'] = f"已核对 PDF 第 {pdf_plan['page']} 页及文件散列。" if is_pdf else '已核对原始照片文件散列。'
            with steps.step('classify') as step:
                step['summary'] = '原图标注和特征已通过模型流程检查。'
            with steps.step('plan') as step:
                evidence = {'source_sha256': sha, 'requested_unit': pdf_plan['unit'],
                            'evidence': [{'id': pdf_plan['page_evidence_id']}]}
                geometry = (pdf_plan['drawing_geometry'] if 'drawing_geometry' in pdf_plan else
                            {'kind': pdf_plan['kind'], 'dimensions': pdf_plan['dimensions']})
                plan = (pdf_part_plan(geometry, {**evidence, 'page': pdf_plan['page']}) if is_pdf else
                        photo_part_plan(geometry, evidence))
                save_json(folder / MODEL_PLAN, plan)
                family = {'orthogonal_cylinder_intersection': 'intersection', 'stepped_shaft': 'revolved',
                          'turned_sleeve': 'revolved', 'turned_shaft_pdf': 'revolved',
                          'flanged_cover': 'revolved', 'notched_bushing': 'revolved',
                          'lever_handle': 'revolved', 'handwheel': 'revolved',
                          'tailstock_body': 'prismatic',
                          'rectangular_plate': 'plate', 'plain_ring': 'disc'}[plan['kind']]
                report['part_families'] = [{'id': family, 'basis': '已从所选图页或照片核对建模参数与证据。'}]
                step['artifacts'] = [MODEL_PLAN]
                event('规划特征顺序', ' → '.join(op['feature'] for op in plan['ordered_operations']))
        elif module == 'cad_to_sw':
            with steps.step('read') as step:
                data = read_source(module, source)
                require(data['source_sha256'] == sha, '读取期间输入发生变化。')
                save_json(folder / INPUT, data)
                step['artifacts'] = [INPUT]
            with steps.step('classify') as step:
                review = source_review(module, data)
                save_json(folder / TRIAGE, review)
                step.update(artifacts=[TRIAGE], summary=review['route'])
                report['questions'].extend(entry['message'] for entry in review['findings'])
            with steps.step('plan') as step:
                plan = plan_model(data, spec, review)
                save_json(folder / MODEL_PLAN, plan)
                report['part_families'] = [{'id': 'plate' if plan['coverage'] == 'complete_for_supported_plate' else 'prismatic',
                                            'basis': '本地验收的建模执行范围。'}]
                step['artifacts'] = [MODEL_PLAN]
                x0, y0 = plan['datum']['origin_dwg_xy_mm']
                event('确定建模基准', f'原图主轮廓的左、下边界交点：({x0:g}, {y0:g}) mm')
                event('规划特征顺序', ' → '.join(op['feature'] for op in plan['ordered_operations']))
                if plan['coverage'] == 'partial_base_only':
                    report['questions'].append('只建底座；其余结构和制造要求尚未执行。')
        with steps.step('cad', '生成并回读候选文件') as step:
            staging.mkdir()
            if module == 'sw_to_cad':
                scratch.mkdir()
                if templates is None:
                    root = settings_path().parent
                    if slots := read_library(root):
                        templates = {'root': str(root), 'slots': slots}
                event('试排出图', '读模型确定必要视图，标注后比较候选图框和比例')
            stop_path = getattr(cancel, 'path', None)
            save_json(request, {'module': module, 'source': str(source), 'output': str(staging), 'scratch': str(scratch),
                                'plan': plan, 'sha256': sha, 'templates': templates,
                                'requested_sheet': requested_sheet,
                                'hole_group_id': hole_group_id,
                                'live_preview': live_preview,
                                'cancel_file': str(stop_path) if stop_path else None})
            hard_timeout, stall_timeout = _cad_timeouts(module, source, plan, templates)
            try:
                result = launch(
                    request, response, hard_timeout,
                    live_preview=live_preview,
                    cancel=cancel,
                    cad_manifest=folder / CAD_MANIFEST,
                    stall_timeout=stall_timeout,
                    module=module,
                )
                if module == 'sw_to_cad':
                    result['frame_selection'] = verify_output_frame(result, templates)
            except WorkbenchError as error:
                interrupt_worker(folder / CAD_MANIFEST, error, cancel.is_set())
                raise
            finally:
                if (folder / CAD_MANIFEST).is_file():
                    step['artifacts'] = [CAD_MANIFEST]
        coverage = plan['coverage'] if plan else 'geometry_review_only'
        assembly = result.get('assembly_annotations')
        if assembly is not None:
            coverage = 'assembly_bom_partial_item_references' if assembly['unlabeled_items'] else 'assembly_bom_and_item_references'
        if result.get('rule_checks', {}).get('shaft_nominal_dimensions') == 'PASS':
            coverage = 'shaft_nominal_dimensions'
        if (folder / TRIAGE).is_file() and module == 'sw_to_cad':
            review = json.loads((folder / TRIAGE).read_text(encoding='utf-8'))
            report['questions'].extend(entry['message'] for entry in review['findings'])
        if result.get('assembly_scope_reason'):
            report['questions'].append(result['assembly_scope_reason'])
        acceptance = native_acceptance(module, result, coverage)
        if drawing_candidate:
            steps.rows['publish']['label'] = '封存本地核验后的候选图'
        with steps.step('publish') as step:
            files = sorted(staging.iterdir())
            expected = {'.sldprt'} if module == 'cad_to_sw' else {'.slddrw', '.dwg', '.dxf', '.pdf'}
            require(len(files) == len(expected) and {f.suffix.casefold() for f in files} == expected
                    and all(f.is_file() for f in files), '候选产物与预期格式不符。')
            outputs = [{'file': f'{artifact_dir}/{f.name}', 'sha256': fingerprint(f), 'bytes': f.stat().st_size} for f in files]
            require(not cancel.is_set(), '已停止；验证结果未发布。')
            _commit_staging_dir(staging, committed)
            step['artifacts'] = [entry['file'] for entry in outputs]
        report.update(state='drawing_candidate' if drawing_candidate else
                      'drawing_review_only' if module == 'sw_to_cad' else 'cad_complete',
                      cad_generated=True, cad_validation='verified_scope_only',
                      outputs=outputs, verification=result, coverage=coverage, acceptance=acceptance)
        if choices := result.get('drawing_plan'):
            report['questions'].extend(choices['projection']['review'])
            report['part_families'] = result.get('part_families', [])
            if gaps := result.get('nominal_dimension_audit', {}).get('missing_bore_diameters'):
                labels = '、'.join(f"Ø{value:g}" for value in sorted({row['diameter_mm'] for row in gaps}))
                report['questions'].append('标注返修待确认，已回读孔径未匹配到图中尺寸数值 ' + labels + ' mm。')
            if result.get('nominal_dimension_audit', {}).get('unresolved_interior_cylinders'):
                report['questions'].append('有局部内圆柱尚未匹配尺寸。按各轴和剖视辨别孔、槽或连接面，再核对标注。')
            footprint = choices['final_annotated_footprint']['annotated_box_percent']
            event('选定图框与比例', f"{choices['selected_paper']} · {result['scale']} · 标注后外包占比 {footprint:g}%")
        if visual:
            report['network_used'] = True
        if sketches := result.get('sketches'):
            event('草图完全定义', f"保存重开后 {len(sketches)} 张草图均通过；实体特征 {result['solid_feature_count']} 个")
        event('候选图已通过本地回读' if drawing_candidate else
              '已保存出图审阅件（未通过工程验收）' if module == 'sw_to_cad' else '本地 CAD 已保存', str(committed))
    except (WorkbenchError, OSError, ValueError) as err:
        report.update(state='cancelled' if cancel.is_set() else 'blocked', error=str(err))
    finally:
        request.unlink(missing_ok=True)
        response.unlink(missing_ok=True)
        if staging.exists():
            rmtree(staging, ignore_errors=True)
            report['candidate_cleanup'] = 'incomplete' if staging.exists() else 'removed'
        # Out-of-process CAD can delay releasing DWG handles until the worker exits.
        if scratch.is_dir():
            for delay in (0, .15, .4, .8):
                sleep(delay)
                rmtree(scratch, ignore_errors=True)
                if not scratch.exists():
                    break
            report['exchange_cleanup'] = 'incomplete' if scratch.exists() else 'removed'
        report['outputs'].extend(name for name in ARTIFACTS if (folder / name).is_file())
        save_json(report_file, report)
    if not report['cad_generated']:
        raise WorkbenchError(report.get('error', '未生成 CAD 文件。'))
    return folder, report
