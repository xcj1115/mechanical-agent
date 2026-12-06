"""Parallel vision-backed indexer for multi-page / split CAD PDF sheets (classifies cover, assembly BOM, and part sheets)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import threading
import time

from connections import WorkbenchError, chat_completion, model_details, resolve_effort, save_json
from pdf_input import pdf_image, read_pdf_page
import prompt_cache
from workflows import reply_json

SHEET_INDEX_PROMPT = """你是一位严谨的机械工程识图专家。请观察这张工程图 PDF 页面，严格按以下 JSON 格式返回结构化信息（禁止编造图中没有的文字或尺寸）：
{
  "sheet_type": "cover_instructions | assembly_drawing | part_drawing | unknown",
  "item_no": null,
  "drawing_no": null,
  "title": "",
  "scale": null,
  "summary": "",
  "bom": [],
  "assembly_relations": []
}
填写规则：
1. sheet_type：
   - 题面说明/封面/纯文字要求 -> "cover_instructions"
   - 含多个零件装配关系和明细表(BOM)的总装图/部件图 -> "assembly_drawing"
   - 单个机械零件的工程图 -> "part_drawing"
2. item_no：标题栏或图面中明确写出的零件序号（字符串如 "1"、"6"、"11"），没有填 null。
3. drawing_no：图号（如 "WJ-01"），没有填 null。
4. title：零件名称、装配体名称或页标题（如 "尾架体"、"车床尾架"、"手柄"、"赛题说明"）。
5. scale：比例（如 "1:2"、"1:1"），没有填 null。
6. summary：简明概括本页核心工程信息（零件图写主要结构与关键总尺寸；题面写文件命名与提交要求；总装图写总体尺寸如总长、中心高、底座宽与主要装配链）。
7. bom：仅当 sheet_type 为 "assembly_drawing" 时逐行抄录明细表，每项格式：
   {"item": "1", "drawing_or_std": "WJ-01", "name": "尾架体", "material": "HT150", "qty": 1, "is_standard": false}
   标准件（GB/T 螺钉、螺母、垫圈、销、键等）设 is_standard=true；非总装图填 []。
8. assembly_relations：仅当 sheet_type 为 "assembly_drawing" 时列出关键配合代号、总体包络尺寸及相邻零件接口关系（如 "总长 411"、"Ø62 H8/h7 轴套2配尾架体1"、"手柄6中心孔配压紧螺杆19 Ø12 销A4×25"）；非总装图填 []。
只返回合法 JSON 对象，不要包含额外解释文字。"""

VALID_TYPES = {'cover_instructions', 'assembly_drawing', 'part_drawing', 'unknown'}


def _parse_index_reply(raw_text: str) -> dict:
    data = reply_json(raw_text)
    if not isinstance(data, dict):
        raise ValueError('返回不是 JSON 对象')
    stype = str(data.get('sheet_type') or 'unknown').strip()
    if stype not in VALID_TYPES:
        stype = 'unknown'
    bom = []
    if isinstance(data.get('bom'), list):
        for row in data['bom'][:64]:
            if isinstance(row, dict) and row.get('name'):
                qty = row.get('qty', 1)
                bom.append({
                    'item': str(row.get('item', '')).strip(),
                    'drawing_or_std': str(row.get('drawing_or_std') or '').strip(),
                    'name': str(row.get('name') or '').strip(),
                    'material': str(row.get('material') or '').strip(),
                    'qty': int(qty) if isinstance(qty, (int, float)) and qty >= 1 else 1,
                    'is_standard': bool(row.get('is_standard', False)),
                })
    relations = [str(x).strip()[:200] for x in (data.get('assembly_relations') or []) if str(x).strip()][:30]
    return {
        'sheet_type': stype,
        'item_no': str(data['item_no']).strip() if data.get('item_no') not in (None, '') else None,
        'drawing_no': str(data['drawing_no']).strip() if data.get('drawing_no') not in (None, '') else None,
        'title': str(data.get('title') or '').strip()[:120],
        'scale': str(data['scale']).strip() if data.get('scale') not in (None, '') else None,
        'summary': str(data.get('summary') or '').strip()[:800],
        'bom': bom,
        'assembly_relations': relations,
    }


def inspect_pdf_sheet(pdf_path: Path | str, page: int, profile, effort: str = 'default',
                      *, cancel: threading.Event | None = None, tries: int = 2,
                      source_sha256: str | None = None) -> dict:
    """Render one PDF page and extract its engineering metadata (sheet type, title block, BOM, relations) via vision model."""
    pdf_path = Path(pdf_path).resolve()
    if not pdf_path.is_file() or pdf_path.suffix.lower() != '.pdf':
        raise WorkbenchError(f'PDF 文件不存在或格式无效：{pdf_path}')
    if not model_details(profile)['vision']:
        raise WorkbenchError(f'当前模型 {profile.model} 未启用图片输入，无法视觉识读工程图页。')
    if cancel and cancel.is_set():
        raise WorkbenchError('任务已停止。')

    sha = source_sha256 or prompt_cache.file_sha256(pdf_path)
    page_info, jpeg = read_pdf_page(pdf_path, page)
    picture = pdf_image(jpeg)
    use_cache = prompt_cache.should_use_prefix_cache(profile, chat_fn=chat_completion)
    if use_cache:
        warmed = prompt_cache.ensure_prefix_warmed(profile, cancel=cancel)
        messages = [
            *warmed,
            {'role': 'user', 'content': [
                {'type': 'image_url', 'image_url': {'url': picture}},
                {'type': 'text', 'text': SHEET_INDEX_PROMPT},
            ]},
        ]
    else:
        messages = [
            {'role': 'system', 'content': '你是机械制图与装配识图专家，严格输出单个合法 JSON 对象，禁止编造图中没有的尺寸或序号。'},
            {'role': 'user', 'content': [
                {'type': 'text', 'text': SHEET_INDEX_PROMPT},
                {'type': 'image_url', 'image_url': {'url': picture}},
            ]},
        ]
    last_error = None
    eff = resolve_effort(profile, effort)
    cache_key = prompt_cache.prefix_cache_key(profile, 'sheet_index') if use_cache else None
    for attempt in range(tries):
        if cancel and cancel.is_set():
            raise WorkbenchError('任务已停止。')
        raw_reply = None
        try:
            use_effort = 'low' if attempt > 0 else eff
            resp = chat_completion(profile, messages, effort=use_effort, timeout=90, stream=False, cache_key=cache_key)
            raw_reply = resp['content']
            parsed = _parse_index_reply(raw_reply)
            return {
                'ok': True,
                'file': str(pdf_path),
                'name': pdf_path.name,
                'page': page_info['page'],
                'page_count': page_info['page_count'],
                'source_sha256': sha,
                'model': resp.get('model') or profile.model,
                **parsed,
            }
        except (WorkbenchError, ValueError, KeyError, TypeError) as err:
            last_error = str(err)
            if use_cache and raw_reply and attempt + 1 < tries:
                messages = [
                    *messages,
                    {'role': 'assistant', 'content': raw_reply[:4000]},
                    {'role': 'user', 'content': f'上一次返回解析失败（{last_error}），请直接重新输出单个合法 JSON 对象，不要包含额外文字。'},
                ]
    return {
        'ok': False,
        'file': str(pdf_path),
        'name': pdf_path.name,
        'page': page_info['page'],
        'page_count': page_info['page_count'],
        'source_sha256': sha,
        'sheet_type': 'unknown',
        'error': last_error or '视觉识页失败',
    }


def index_split_sheets(targets: list[tuple[Path, int]], profile, effort: str = 'default',
                       *, max_workers: int = 4, cancel: threading.Event | None = None,
                       event=lambda *_: None, save_to: Path | None = None,
                       force: bool = False) -> dict:
    """Visually classify and index a batch of PDF sheets in parallel (cover / assembly BOM / part sheets).

    Reuses local `图纸索引.json` entries keyed by `(file_sha256, page, model)` unless `force=True`,
    and warms the shared KV-cache prefix once before fanning out uncached sheets in parallel.
    """
    if not targets:
        raise WorkbenchError('没有需要识读的 PDF 图纸页。')
    if not model_details(profile)['vision']:
        raise WorkbenchError(f'当前模型 {profile.model} 未启用图片输入，请切换到支持图片的模型。')
    workers = max(1, min(int(max_workers), len(targets), 6))
    t0 = time.monotonic()
    ordered: list[dict | None] = [None] * len(targets)
    tracker = prompt_cache.CacheTracker()

    # Check local disk hash cache first (0 tokens on repeat scans of unchanged PDFs!)
    cached_by_hash = {} if force else prompt_cache.load_cached_sheet_rows(save_to, targets, profile.model)
    uncached: list[tuple[int, Path, int, str]] = []
    for i, (raw_p, pg) in enumerate(targets):
        pdf_path = Path(raw_p).resolve()
        sha = prompt_cache.file_sha256(pdf_path) if pdf_path.is_file() else ''
        hit = cached_by_hash.get((sha, int(pg))) if sha else None
        if hit is not None:
            reused = {**hit, 'file': str(pdf_path), 'name': pdf_path.name, 'cached_local': True}
            ordered[i] = reused
            tracker.record_local_hit(1)
            status = f"{reused.get('sheet_type')} · {reused.get('title') or reused.get('name')}（本地缓存）"
            event('识页完成', f'[{i + 1}/{len(targets)}] {reused["name"]} -> {status}')
        else:
            uncached.append((i, pdf_path, int(pg), sha))

    with prompt_cache.track_usage(tracker):
        if uncached and prompt_cache.should_use_prefix_cache(profile, chat_fn=chat_completion):
            event('预热提示词缓存', f'预热共享工程识图规范前缀（待识读 {len(uncached)}/{len(targets)} 页）')
            prompt_cache.ensure_prefix_warmed(profile, cancel=cancel)

        def _run_one(idx: int, pdf_path: Path, page: int, sha: str):
            with prompt_cache.track_usage(tracker):
                event('并行识页', f'[{idx + 1}/{len(targets)}] {pdf_path.name} 第 {page} 页')
                return idx, inspect_pdf_sheet(pdf_path, page, profile, effort, cancel=cancel, source_sha256=sha)

        if uncached:
            with ThreadPoolExecutor(max_workers=min(workers, len(uncached))) as pool:
                futs = [pool.submit(_run_one, i, p, pg, sha) for i, p, pg, sha in uncached]
                for fut in as_completed(futs):
                    idx, row = fut.result()
                    ordered[idx] = row
                    status = f"{row.get('sheet_type')} · {row.get('title') or row.get('name')}" if row.get('ok') else f"失败：{row.get('error')}"
                    event('识页完成', f'[{idx + 1}/{len(targets)}] {row["name"]} -> {status}')

    rows = [r for r in ordered if r is not None]
    covers = [r for r in rows if r.get('sheet_type') == 'cover_instructions']
    assemblies = [r for r in rows if r.get('sheet_type') == 'assembly_drawing']
    parts = [r for r in rows if r.get('sheet_type') == 'part_drawing']
    others = [r for r in rows if r.get('sheet_type') not in {'cover_instructions', 'assembly_drawing', 'part_drawing'}]
    cache_stats = tracker.snapshot()

    summary = {
        'ok': all(r.get('ok') for r in rows),
        'total_sheets': len(rows),
        'succeeded': sum(1 for r in rows if r.get('ok')),
        'failed': sum(1 for r in rows if not r.get('ok')),
        'workers_used': workers,
        'elapsed_seconds': round(time.monotonic() - t0, 2),
        'cache_meta': {'version': 1, 'model': profile.model},
        'cache_stats': cache_stats,
        'cover_sheets': covers,
        'assembly_sheets': assemblies,
        'part_sheets': parts,
        'other_sheets': others,
        'sheets': rows,
    }
    if save_to is not None:
        save_json(save_to, summary)
    return summary
