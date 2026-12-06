"""Parallel part sub-agent orchestrator: concurrent VLM planning + pipelined SolidWorks native CAD queue."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import re
from shutil import copy2
import threading
import time

from assembly_schema import infer_standard_fastener_from_meta, inspect_part_datum
from connections import WorkbenchError, save_json
from native_execution import run_native
from pdf_input import PHOTO_FORMATS
import prompt_cache
from workflow_steps import MODEL_PLAN
from workflows import run_task

SAFE_SUBFOLDER_RE = re.compile(r'[^A-Za-z0-9_\-\u4e00-\u9fff]+')
# Deterministic physical drawing contradictions, unsupported families, or non-part sheets must NOT be auto-retried.
NON_RETRYABLE_PATTERNS = (
    '削平端面', '物理上不可能', '未启用图片输入', '任务已停止', '找不到', '缺少已配置',
    '尚无通过核验且受本地执行器支持的建模方案', '停在预检', '无零件图', '非零件图', '待补证',
)
# Deterministic CAD geometry/sketch validation errors won't be fixed by blindly retrying the same plan.
NON_RETRYABLE_CAD_PATTERNS = (
    '任务已停止', '未完全定义', '不闭合', '与理论值', '包络', '体积', '不符', '缺失',
    '未找到 SolidWorks 模板', '源文件不存在', '类型与模块不符', '图纸文件已变更',
    '检测到 SolidWorks 弹窗', '检测到 AutoCAD 弹窗',
)


def _is_retryable_vision_error(message: str) -> bool:
    return not any(token in (message or '') for token in NON_RETRYABLE_PATTERNS)


def _is_retryable_cad_error(message: str) -> bool:
    text = message or ''
    if not text or any(token in text for token in NON_RETRYABLE_CAD_PATTERNS):
        return False
    return True


def _build_standard_fastener_folder(fastener_spec: dict, sub_root: Path, spec: dict, event, *, app=None, seed=None) -> tuple[Path, dict]:
    """Build a GB/T standard fastener directly via SolidWorks COM without running slow 6-stage VLM loops."""
    import pythoncom
    from cad_sources import running_app
    from native_assembly import build_standard_fastener
    from native_sw import template

    owns_com = app is None
    if owns_com:
        pythoncom.CoInitialize()
    try:
        sw_app = app or running_app('SolidWorks')
        sw_seed = seed or template(sw_app, 'gb_part.prtdot')
        folder = sub_root / '标准件直建'
        cad_dir = folder / 'CAD产物'
        cad_dir.mkdir(parents=True, exist_ok=True)
        prt_path = cad_dir / '可编辑零件.SLDPRT'
        event('标准件快速建模', f'按 {fastener_spec.get("standard", "GB/T")} 参数直建 {fastener_spec["kind"]}')
        metrics = build_standard_fastener(sw_app, sw_seed, fastener_spec, prt_path)
        vol = float(metrics.get('volume_mm3') or 0.0)
        plan_doc = {
            'kind': f'standard_{fastener_spec["kind"]}',
            'coverage': f'complete_for_standard_{fastener_spec["kind"]}',
            'fastener': fastener_spec,
            'source': spec['source'].name,
            'expected_volume_mm3': round(vol, 4),
        }
        save_json(folder / MODEL_PLAN, plan_doc)
        record = {
            'module': 'cad_to_sw',
            'source': spec['source'].name,
            'state': 'cad_complete',
            'cad_generated': True,
            'coverage': plan_doc['coverage'],
            'part_file': str(prt_path),
            'verification': {'volume_mm3': round(vol, 4), 'body_count': metrics.get('body_count', 1)},
            'questions': [],
        }
        save_json(folder / '执行报告.json', record)
        save_json(folder / '建模执行记录.json', plan_doc)
        return folder, record
    finally:
        if owns_com:
            pythoncom.CoUninitialize()


def _complexity_priority(spec: dict) -> int:
    """Order heavier multi-feature parts & mating shafts first (LPT + cross-part dependency ordering)."""
    text = f"{spec.get('title', '')} {spec.get('label', '')}".lower()
    if any(k in text for k in ('尾架', '箱体', '壳体', '座', 'body', 'housing')):
        return 0
    if any(k in text for k in ('轴套', '套筒', '螺杆', '主轴', 'sleeve', 'leadscrew')):
        return 1
    if any(k in text for k in ('手轮', '顶尖', '端盖', 'handwheel', 'cover')):
        return 2
    if any(k in text for k in ('衬套', '手把', 'bushing', 'handle')):
        return 3
    if any(k in text for k in ('手柄', 'lever')):
        return 4
    return 5


def _find_mating_pin_shaft_diameter(completed_rows: list[dict], out_root: Path | None = None) -> tuple[float, str] | None:
    """Find a turned_shaft_pdf part in the same batch that has a radial cross pin hole and return (host_diameter_mm, label)."""
    candidates: list[tuple[Path, str]] = []
    seen_files: set[str] = set()
    for row in completed_rows:
        if not row or not row.get('folder'):
            continue
        folder = Path(row['folder'])
        label = str(row.get('label') or folder.name)
        for base in (folder, folder.parent):
            for fname in (MODEL_PLAN, '建模执行记录.json'):
                pfile = base / fname
                key = str(pfile).casefold()
                if pfile.is_file() and key not in seen_files:
                    seen_files.add(key)
                    candidates.append((pfile, label))
    if out_root is not None and out_root.is_dir():
        for pfile in sorted(out_root.rglob('建模执行记录.json')):
            key = str(pfile).casefold()
            if key not in seen_files:
                seen_files.add(key)
                candidates.append((pfile, pfile.parent.parent.name if pfile.parent.parent != out_root else pfile.parent.name))
    for pfile, label in candidates:
        try:
            plan = json.loads(pfile.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if plan.get('kind') != 'turned_shaft_pdf':
            continue
        holes = plan.get('cross_holes') or ([] if not plan.get('pin_hole') else [plan['pin_hole']])
        for hole in holes:
            if not isinstance(hole, dict):
                continue
            if hole.get('host_diameter'):
                d = float(hole['host_diameter'])
                if 4.0 <= d <= 30.0:
                    return d, label
            if hole.get('x') is not None:
                px = float(hole['x'])
                for seg in plan.get('segments') or []:
                    x0 = float(seg.get('from', seg.get('x0', 0.0)))
                    x1 = float(seg.get('to', seg.get('x1', 0.0)))
                    if x0 - 0.5 <= px <= x1 + 0.5 and seg.get('diameter'):
                        d = float(seg['diameter'])
                        if 4.0 <= d <= 30.0:
                            return d, label
    return None


def _safe_label(raw: str, fallback: str) -> str:
    cleaned = SAFE_SUBFOLDER_RE.sub('_', (raw or '').strip()).strip('_')
    return (cleaned[:48] if cleaned else fallback)


def run_parallel_part_agents(
    tasks: list[dict],
    output_root: Path | str,
    routes: dict | None,
    *,
    max_workers: int = 6,
    max_vision_retries: int = 1,
    max_cad_retries: int = 1,
    preserve_existing: bool = False,
    cancel: threading.Event | None = None,
    event=lambda *_: None,
    task_runner=run_task,
    native_runner=run_native,
    fastener_builder=None,
) -> dict:
    """Spawn parallel part sub-agents (concurrent VLM recognition + pipelined SolidWorks build queue).

    Each item in `tasks` is a dict:
      {"source": str|Path, "page": int (optional, default 1 for PDF), "label": str (optional),
       "item_no": str (optional), "notes": str (optional)}
    """
    if not isinstance(tasks, list) or not 1 <= len(tasks) <= 24:
        raise WorkbenchError('并行零件建模任务列表须包含 1 至 24 个零件。')

    out_root = Path(output_root).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    stop = cancel or threading.Event()
    cad_lock = threading.Lock()
    event_lock = threading.Lock()

    def safe_event(label: str, detail: str = ''):
        with event_lock:
            event(label, detail)

    # Validate & normalize task entries up front
    normalized = []
    used_folders = set()
    for idx, raw in enumerate(tasks, 1):
        if not isinstance(raw, dict) or not raw.get('source'):
            raise WorkbenchError(f'第 {idx} 个零件子任务缺少 source 路径。')
        src = Path(raw['source']).resolve()
        if not src.is_file():
            raise WorkbenchError(f'第 {idx} 个零件源文件不存在：{src}')
        ext = src.suffix.lower()
        is_pdf = ext == '.pdf'
        is_photo = ext in PHOTO_FORMATS
        is_visual = is_pdf or is_photo
        if not is_visual and ext not in {'.dwg', '.dxf'}:
            raise WorkbenchError(f'第 {idx} 个零件文件格式不支持建模：{src.name}')
        if is_visual and not routes:
            raise WorkbenchError('PDF/照片并行建模缺少已配置的视觉模型分工。')
        page = int(raw.get('page') or 1) if is_pdf else None
        if is_pdf and not 1 <= page <= 99999:
            raise WorkbenchError(f'第 {idx} 个零件的 PDF 页码无效：{page}')
        item_no = str(raw.get('item_no') or '').strip()
        title = str(raw.get('title') or '').strip()
        drawing_or_std = str(raw.get('drawing_or_std') or '').strip()
        label = str(raw.get('label') or (f'{item_no}_{src.stem}' if item_no else src.stem)).strip()
        fastener_spec = raw.get('fastener_spec') if isinstance(raw.get('fastener_spec'), dict) else None
        if fastener_spec is None and (raw.get('is_standard') is not False):
            fastener_spec = infer_standard_fastener_from_meta(title, drawing_or_std, label)
        folder_name = _safe_label(label, f'part_{idx:02d}')
        if folder_name.casefold() in used_folders:
            folder_name = f'{folder_name}_{idx:02d}'
        used_folders.add(folder_name.casefold())
        normalized.append({
            'index': idx,
            'source': src,
            'page': page,
            'is_visual': is_visual,
            'item_no': item_no,
            'title': title,
            'drawing_or_std': drawing_or_std,
            'fastener_spec': fastener_spec,
            'label': label,
            'notes': str(raw.get('notes') or '').strip()[:2000],
            'sub_root': out_root / folder_name,
        })

    fastener_specs = [
        s for s in normalized
        if s.get('fastener_spec') and (fastener_builder is not None or native_runner is run_native)
    ]
    vision_specs = sorted(
        [s for s in normalized if s not in fastener_specs],
        key=lambda s: (_complexity_priority(s), s['index']),
    )
    workers = max(1, min(int(max_workers), max(1, len(vision_specs)), 6))
    t0 = time.monotonic()
    results: list[dict | None] = [None] * len(normalized)
    batch_tracker = prompt_cache.CacheTracker()

    # Pre-warm the shared KV-cache prefix once for ALL unique stage models before parallel workers fan out!
    if routes and any(s['is_visual'] for s in vision_specs) and task_runner is run_task:
        warmed_ids = set()
        with prompt_cache.track_usage(batch_tracker):
            for choice in routes.values():
                prof = choice[0] if isinstance(choice, tuple) else choice
                if prof is not None and prof.id not in warmed_ids and prompt_cache.should_use_prefix_cache(prof):
                    warmed_ids.add(prof.id)
                    safe_event('预热并行提示词缓存', f'正在为 {prof.model} 预热共享工程规范前缀…')
                    prompt_cache.ensure_prefix_warmed(prof, cancel=stop)

    def _run_subagent(spec: dict, *, shared_sw=None) -> tuple[int, dict]:
        idx = spec['index'] - 1
        tag = f'[子智能体 {spec["index"]}/{len(normalized)} · {spec["label"]}]'
        sub_t0 = time.monotonic()
        sub_root = spec['sub_root']
        sub_root.mkdir(parents=True, exist_ok=True)
        part_tracker = prompt_cache.CacheTracker()
        row = {
            'index': spec['index'],
            'item_no': spec['item_no'] or None,
            'label': spec['label'],
            'source': str(spec['source']),
            'page': spec['page'],
            'ok': False,
            'stage': 'init',
            'folder': None,
            'part_file': None,
            'coverage': None,
            'volume_mm3': None,
            'expected_volume_mm3': None,
            'questions': [],
            'datum_card': None,
            'cache_stats': None,
            'error': None,
            'elapsed_seconds': 0.0,
        }
        with prompt_cache.track_usage(batch_tracker), prompt_cache.track_usage(part_tracker):
          try:
            if stop.is_set():
                raise WorkbenchError('任务已停止。')

            # Fast-path for recognized GB/T standard fasteners (reuses shared SolidWorks handle in fast-lane!)
            if spec.get('fastener_spec') and (fastener_builder is not None or native_runner is run_native):
                row['stage'] = 'cad_building'
                fspec = spec['fastener_spec']
                safe_event('子智能体标准件快建', f'{tag} 识别为 {fspec.get("standard", "GB/T")} 标准件（{fspec["kind"]}），进入快速参数建模')
                with cad_lock:
                    if stop.is_set():
                        raise WorkbenchError('任务已停止。')
                    if fastener_builder is not None:
                        model_folder, native_record = fastener_builder(
                            fspec, sub_root, spec,
                            lambda step_lbl, detail='': safe_event(f'{tag} {step_lbl}', detail[:300]),
                        )
                    else:
                        sw_app, sw_seed = shared_sw if shared_sw else (None, None)
                        model_folder, native_record = _build_standard_fastener_folder(
                            fspec, sub_root, spec,
                            lambda step_lbl, detail='': safe_event(f'{tag} {step_lbl}', detail[:300]),
                            app=sw_app, seed=sw_seed,
                        )
                row['folder'] = str(model_folder)
                row['coverage'] = native_record.get('coverage')
                verif = native_record.get('verification') or {}
                row['volume_mm3'] = verif.get('volume_mm3')
                prt = model_folder / 'CAD产物' / '可编辑零件.SLDPRT'
                row['part_file'] = str(prt) if prt.is_file() else None
                try:
                    row['datum_card'] = inspect_part_datum(model_folder)
                except (WorkbenchError, KeyError, TypeError):
                    row['datum_card'] = None
                row['ok'] = bool(native_record.get('cad_generated')) and prt.is_file()
                row['stage'] = 'complete' if row['ok'] else 'cad_failed'
                safe_event('子智能体建模完成',
                           f'{tag} 标准件快建完成（体积 {row["volume_mm3"]:.1f} mm³）'
                           if isinstance(row['volume_mm3'], (int, float)) else f'{tag} 标准件快建完成')
                row['elapsed_seconds'] = round(time.monotonic() - sub_t0, 2)
                return idx, row

            plan = None
            task_folder = sub_root
            if spec['is_visual']:
                row['stage'] = 'vision_planning'
                safe_event('子智能体启动识图', f'{tag} 开始并行六阶段识图与矢量配准')
                last_vis_err = None
                effective_notes = spec['notes']
                mating_resolved = False
                attempt = 0
                max_attempts = max(0, int(max_vision_retries)) + 1
                while attempt < max_attempts:
                    if stop.is_set():
                        raise WorkbenchError('任务已停止。')
                    try:
                        if attempt > 0 and not mating_resolved:
                            safe_event('子智能体识图重试', f'{tag} 第 {attempt + 1} 次识图复核（上次：{last_vis_err}）')
                        task_folder, report = task_runner(
                            'cad_to_sw', spec['source'], sub_root, effective_notes, None, routes, stop,
                            lambda step_lbl, detail='': safe_event(f'{tag} {step_lbl}', detail[:300]),
                            staged=True, pdf_page=spec['page'],
                        )
                        row['folder'] = str(task_folder)
                        row['questions'] = list(report.get('questions') or [])
                        if not report.get('visual_model_ready'):
                            raise WorkbenchError('图纸尚无通过核验且受本地执行器支持的建模方案。')
                        plan = json.loads((task_folder / MODEL_PLAN).read_text(encoding='utf-8'))
                        row['expected_volume_mm3'] = plan.get('expected_volume_mm3')
                        safe_event('子智能体排队建模', f'{tag} 识图完成（{plan.get("kind")}），进入 SolidWorks 建模队列')
                        break
                    except WorkbenchError as err:
                        last_vis_err = str(err)
                        # Immediate cross-part bore resolution if mating pin-hole shaft is already finished in this batch.
                        if '削平端面' in last_vis_err and not effective_notes and not mating_resolved:
                            mating = _find_mating_pin_shaft_diameter([r for r in results if r is not None], out_root=out_root)
                            if mating is not None:
                                mate_d, mate_label = mating
                                effective_notes = f'中心孔按配合接口 Ø{mate_d:g} 建模（同批配合件：{mate_label}）'
                                mating_resolved = True
                                safe_event('跨零件配合即时补正', f'{tag} 依据同批已完件 {mate_label} 接口 Ø{mate_d:g} 立即复核重建')
                                continue
                        attempt += 1
                        if attempt >= max_attempts or not _is_retryable_vision_error(last_vis_err):
                            raise

            if stop.is_set():
                raise WorkbenchError('任务已停止。')

            row['stage'] = 'cad_building'
            last_cad_err = None
            cad_attempts = max(0, int(max_cad_retries)) + 1
            for cad_try in range(cad_attempts):
                if stop.is_set():
                    raise WorkbenchError('任务已停止。')
                try:
                    with cad_lock:
                        if stop.is_set():
                            raise WorkbenchError('任务已停止。')
                        if cad_try > 0:
                            safe_event('子智能体 CAD 重试', f'{tag} 第 {cad_try + 1} 次执行 SolidWorks 建模（上次：{last_cad_err}）')
                        else:
                            safe_event('子智能体执行 SolidWorks', f'{tag} 正在生成原生特征并重开核验')
                        model_folder, native_record = native_runner(
                            'cad_to_sw', spec['source'], task_folder, None, stop,
                            lambda step_lbl, detail='': safe_event(f'{tag} {step_lbl}', detail[:300]),
                            pdf_plan=plan, live_preview=False,
                        )
                    break
                except WorkbenchError as err:
                    last_cad_err = str(err)
                    if cad_try + 1 >= cad_attempts or not _is_retryable_cad_error(last_cad_err):
                        raise

            row['folder'] = str(model_folder)
            row['coverage'] = native_record.get('coverage')
            row['questions'] = list(dict.fromkeys(row['questions'] + list(native_record.get('questions') or [])))
            verif = native_record.get('verification') or {}
            row['volume_mm3'] = verif.get('volume_mm3') or (verif.get('reopened') or {}).get('volume_mm3')
            prt = model_folder / 'CAD产物' / '可编辑零件.SLDPRT'
            row['part_file'] = str(prt) if prt.is_file() else None
            try:
                row['datum_card'] = inspect_part_datum(model_folder)
            except (WorkbenchError, KeyError, TypeError):
                row['datum_card'] = None
            row['ok'] = bool(native_record.get('cad_generated')) and native_record.get('state') not in {'blocked', 'failed', 'cancelled'}
            row['stage'] = 'complete' if row['ok'] else 'cad_failed'
            safe_event('子智能体建模完成',
                       f'{tag} 完成（{row["coverage"]}，体积 {row["volume_mm3"]:.1f} mm³）'
                       if isinstance(row['volume_mm3'], (int, float)) else f'{tag} 完成')
          except Exception as exc:
            row['ok'] = False
            row['error'] = str(exc) if isinstance(exc, WorkbenchError) else f'{type(exc).__name__}: {exc}'
            safe_event('子智能体阻塞', f'{tag} {row["error"]}')
          finally:
            row['elapsed_seconds'] = round(time.monotonic() - sub_t0, 2)
            pstats = part_tracker.snapshot()
            if pstats.get('calls'):
                row['cache_stats'] = pstats
        return idx, row

    def _run_fastener_lane():
        if not fastener_specs:
            return
        shared_sw = None
        owns_com = False
        if fastener_builder is None:
            import pythoncom
            from cad_sources import running_app
            from native_sw import template
            pythoncom.CoInitialize()
            owns_com = True
            try:
                with cad_lock:
                    sw_app = running_app('SolidWorks')
                    sw_seed = template(sw_app, 'gb_part.prtdot')
                shared_sw = (sw_app, sw_seed)
            except Exception:
                shared_sw = None
        try:
            for spec in fastener_specs:
                idx, row = _run_subagent(spec, shared_sw=shared_sw)
                results[idx] = row
        finally:
            if owns_com:
                import pythoncom
                pythoncom.CoUninitialize()

    safe_event(
        '启动并行子智能体池',
        f'共 {len(normalized)} 件（定制识图 {len(vision_specs)} 件并发={workers} + 标准件快车道 {len(fastener_specs)} 件），SolidWorks 流水线就绪',
    )
    fast_thread = None
    if fastener_specs:
        fast_thread = threading.Thread(target=_run_fastener_lane, name='fastener-fast-lane', daemon=True)
        fast_thread.start()
    if vision_specs:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(_run_subagent, spec) for spec in vision_specs]
            for fut in as_completed(futures):
                idx, row = fut.result()
                results[idx] = row
    if fast_thread is not None:
        fast_thread.join()

    # Pass 2: Cross-part physical contradiction resolution (e.g. lever handle bore typo resolved by mating pin-hole shaft in same batch)
    if not stop.is_set():
        mating = _find_mating_pin_shaft_diameter([r for r in results if r is not None], out_root=out_root)
        if mating is not None:
            mate_d, mate_label = mating
            for i, row in enumerate(results):
                if (row and not row.get('ok') and '削平端面' in (row.get('error') or '')
                        and not normalized[i].get('notes')):
                    patched = {**normalized[i], 'notes': f'中心孔按配合接口 Ø{mate_d:g} 建模（同批配合件：{mate_label}）'}
                    safe_event('跨零件配合补正重跑', f'[子智能体 {patched["index"]}/{len(normalized)} · {patched["label"]}] 按同批配合件 {mate_label} 接口 Ø{mate_d:g} 自动复核重建')
                    _, rerun_row = _run_subagent(patched)
                    results[i] = rerun_row

    final_rows = [r for r in results if r is not None]
    if preserve_existing and (out_root / '并行建模汇总.json').is_file():
        try:
            prev_doc = json.loads((out_root / '并行建模汇总.json').read_text(encoding='utf-8'))
            prev_rows = prev_doc.get('results') if isinstance(prev_doc, dict) else None
            if isinstance(prev_rows, list) and prev_rows:
                by_label = {str(r.get('label') or ''): r for r in final_rows if r.get('label')}
                by_source = {str(r.get('source') or '').casefold(): r for r in final_rows if r.get('source')}
                merged: list[dict] = []
                matched: set[int] = set()
                for old in prev_rows:
                    lbl = str(old.get('label') or '')
                    src_k = str(old.get('source') or '').casefold()
                    repl = by_label.get(lbl) or by_source.get(src_k)
                    if repl is not None:
                        merged.append({**repl, 'index': old.get('index', repl.get('index'))})
                        matched.add(id(repl))
                    else:
                        merged.append(old)
                for r in final_rows:
                    if id(r) not in matched:
                        merged.append(r)
                final_rows = merged
        except (OSError, ValueError):
            pass
    succeeded = [r for r in final_rows if r['ok']]
    failed = [r for r in final_rows if not r['ok']]
    # Export a flat `模型/` folder containing ONLY the generated model files (no subfolders).
    models_dir = out_root / '模型'
    exported_models: list[str] = []
    if succeeded:
        models_dir.mkdir(parents=True, exist_ok=True)
        used_names: set[str] = set()
        for row in succeeded:
            prt_str = row.get('part_file')
            if not prt_str:
                continue
            prt = Path(prt_str)
            if not prt.is_file():
                continue
            stem = _safe_label(str(row.get('label') or prt.stem), f'part_{row.get("index", 0):02d}')
            dest_name = f'{stem}{prt.suffix or ".SLDPRT"}'
            if dest_name.casefold() in used_names:
                dest_name = f'{stem}_{row.get("index", 0):02d}{prt.suffix or ".SLDPRT"}'
            used_names.add(dest_name.casefold())
            dest = models_dir / dest_name
            try:
                copy2(prt, dest)
                exported_models.append(str(dest))
            except OSError:
                pass
    cache_stats = batch_tracker.snapshot()
    summary = {
        'ok': len(failed) == 0,
        'ready_for_assembly': len(failed) == 0 and len(succeeded) > 0,
        'output_root': str(out_root),
        'models_dir': str(models_dir) if exported_models else None,
        'model_files': exported_models,
        'total': len(final_rows),
        'succeeded': len(succeeded),
        'failed': len(failed),
        'workers_used': workers,
        'elapsed_seconds': round(time.monotonic() - t0, 2),
        'cache_stats': cache_stats,
        'results': final_rows,
        'blocked_parts': [{'index': r['index'], 'item_no': r['item_no'], 'label': r['label'],
                           'source': r['source'], 'stage': r['stage'], 'error': r['error']} for r in failed],
    }
    save_json(out_root / '并行建模汇总.json', summary)
    cache_note = (
        f' · 提示词缓存命中率 {cache_stats["hit_rate_pct"]:.1f}%（{cache_stats["cached_tokens"]:,}/{cache_stats["input_tokens"]:,} tokens）'
        if cache_stats.get('input_tokens') else ''
    )
    safe_event('并行零件建模汇总',
               f'成功 {len(succeeded)}/{len(final_rows)} 件（耗时 {summary["elapsed_seconds"]}s）{cache_note}'
               + (f'；{len(failed)} 件待确认/补跑' if failed else '；全部就绪，可进入总装配！'))
    return summary


def batch_inspect_parts(root_dir: Path | str) -> dict:
    """Scan a modeling output root and return standardized datum cards for every verified part found."""
    root = Path(root_dir).resolve()
    if not root.is_dir():
        raise WorkbenchError(f'目录不存在：{root}')
    # Load optional item/label map from 并行建模汇总.json so each datum card carries its exact BOM item_no and label.
    meta_by_part: dict[str, dict] = {}
    summary_file = root / '并行建模汇总.json'
    if summary_file.is_file():
        try:
            sdoc = json.loads(summary_file.read_text(encoding='utf-8'))
            for row in sdoc.get('results') or []:
                pf = row.get('part_file')
                if isinstance(pf, str) and pf:
                    meta_by_part[str(Path(pf).resolve()).casefold()] = {
                        'item_no': row.get('item_no'),
                        'label': row.get('label'),
                        'index': row.get('index'),
                    }
        except (OSError, ValueError):
            pass

    cards = []
    seen = set()
    for rep in sorted(root.rglob('执行报告.json')):
        try:
            data = json.loads(rep.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if data.get('module') != 'cad_to_sw' or not data.get('cad_generated'):
            continue
        prt = rep.parent / 'CAD产物' / '可编辑零件.SLDPRT'
        if not prt.is_file():
            continue
        key = str(prt.resolve()).casefold()
        if key in seen:
            continue
        seen.add(key)
        try:
            card = inspect_part_datum(rep.parent)
            card['source_name'] = data.get('source')
            rel_parts = rep.relative_to(root).parts
            top_folder = rel_parts[0] if len(rel_parts) > 1 else rep.parent.name
            meta = meta_by_part.get(key) or {}
            card['folder_label'] = meta.get('label') or top_folder
            if meta.get('item_no'):
                card['item_no'] = str(meta['item_no'])
            else:
                m_num = re.match(r'^#?(\d+)(?:[_\s\-]|$)', top_folder)
                if m_num:
                    card['item_no'] = m_num.group(1)
            cards.append(card)
        except WorkbenchError:
            continue

    def _sort_key(c):
        raw_no = str(c.get('item_no') or '')
        return (0, int(raw_no)) if raw_no.isdigit() else (1, str(c.get('folder_label') or ''))

    cards.sort(key=_sort_key)
    return {'root': str(root), 'count': len(cards), 'parts': cards}
