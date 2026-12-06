"""Staged & batched assembly orchestrator: breaks large multi-part assemblies into small sequential steps.

Instead of asking an LLM to plan a 15–30 part assembly manifest in one monolithic turn (which often causes
long CoT stalls or gateway timeouts), this module executes assembly as a deterministic 5-stage pipeline:
  Stage 1: Local datum aggregation + Assembly architecture & logical batching (3–5 parts per batch).
  Stage 2: Sequential batch-by-batch pose placement (each turn places only 3–5 parts, fed with previously
           placed world coordinates & bounding boxes, sharing one append-only PrefixSession for ~90% KV-cache hit).
  Stage 3: Deterministic full manifest compilation & global envelope preflight check.
  Stage 4: Native SolidWorks assembly build, STEP/preview export, flat 模型/ sync, and interference detection.
  Stage 5: Conditional localized interference repair (only when unexpected_count > 0; adjusts only colliding parts).
"""
from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import re
import time
from typing import Callable

from assembly_schema import (
    SAFE_NAME_RE,
    compile_assembly_manifest,
    infer_standard_fastener_from_meta,
)
from assembly_verifier import audit_manifest_geometry, auto_repair_manifest_geometry
import connections
from connections import Profile, WorkbenchError, model_details, save_json
from parallel_part_agents import batch_inspect_parts
from pdf_input import pdf_image, read_pdf_page
import prompt_cache

MAX_BATCH_SIZE = 5
STAGE_TIMEOUT_S = 180.0
SAFE_ASSEMBLY_CLEAN_RE = re.compile(r'[^A-Za-z0-9_\-\u4e00-\u9fff]+')


def _extract_json_object(text: str) -> dict:
    """Parse a JSON object from raw model output, tolerating code fences and brief wrapper prose."""
    raw = (text or '').strip()
    if raw.startswith('```'):
        raw = re.sub(r'^```(?:json)?\s*', '', raw, flags=re.IGNORECASE)
        raw = re.sub(r'\s*```\s*$', '', raw).strip()
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    except ValueError:
        pass
    decoder = json.JSONDecoder()
    for match in re.finditer(r'\{', raw):
        try:
            obj, _ = decoder.raw_decode(raw, match.start())
            if isinstance(obj, dict):
                return obj
        except ValueError:
            continue
    raise ValueError('回复中未找到可解析的 JSON 对象')


def _cap_stage_effort(profile: Profile, effort: str, *, prefer_fast: bool = False) -> str:
    """Keep each focused assembly sub-step crisp; use 'low' for fast structured batching/placement and 'medium' for audit."""
    eff = (effort or 'default').strip() or 'default'
    opts = list(model_details(profile).get('reasoningOptions') or [])
    if prefer_fast and eff in {'max', 'xhigh', 'high', 'medium', 'default'}:
        if 'low' in opts:
            return 'low'
        if 'medium' in opts:
            return 'medium'
        return 'default'
    if eff in {'max', 'xhigh', 'high'}:
        if 'medium' in opts:
            return 'medium'
        if 'low' in opts:
            return 'low'
        return 'default'
    return eff


def _safe_assembly_name(raw: str | None, fallback: str = 'Assembly') -> str:
    cleaned = SAFE_ASSEMBLY_CLEAN_RE.sub('_', str(raw or '').strip()).strip('_')[:48]
    if cleaned and SAFE_NAME_RE.match(cleaned):
        return cleaned
    fb = SAFE_ASSEMBLY_CLEAN_RE.sub('_', fallback).strip('_')[:48]
    return fb if (fb and SAFE_NAME_RE.match(fb)) else 'Assembly'


def _norm_item(raw) -> str:
    text = str(raw or '').strip()
    if text.startswith('#'):
        text = text[1:].strip()
    return text


def _sort_item_key(item: str):
    m = re.match(r'^(\d+)(.*)$', item)
    return (0, int(m.group(1)), m.group(2)) if m else (1, 0, item)


def _format_local_aabb(aabb) -> str:
    if isinstance(aabb, (list, tuple)) and len(aabb) == 6:
        x0, y0, z0, x1, y1, z1 = (round(float(v), 2) for v in aabb)
        return f"局部AABB=X[{x0}..{x1}],Y[{y0}..{y1}],Z[{z0}..{z1}]"
    if isinstance(aabb, dict) and 'min_mm' in aabb and 'max_mm' in aabb:
        mn, mx = aabb['min_mm'], aabb['max_mm']
        return f"局部AABB=X[{mn[0]}..{mx[0]}],Y[{mn[1]}..{mx[1]}],Z[{mn[2]}..{mx[2]}]"
    return '局部AABB=未知'


def _compact_part_line(part: dict) -> str:
    """Format a part's complete datum & interface card without truncating critical hole/boss/segment coordinates."""
    item = _norm_item(part.get('item_no') or '')
    label = str(part.get('name') or part.get('folder_label') or f'零件{item}').strip()
    kind = str(part.get('kind') or 'unknown')
    iface = part.get('interfaces') if isinstance(part.get('interfaces'), dict) else {}
    axis = str(part.get('axis') or iface.get('axis') or '+X')
    aabb_str = _format_local_aabb(part.get('local_aabb_mm'))
    qty = int(part.get('qty') or 1)
    iface_clean = {k: v for k, v in iface.items() if k != 'axis' and v not in (None, '', [], {})}
    iface_str = ''
    if iface_clean:
        iface_str = json.dumps(iface_clean, ensure_ascii=False, separators=(',', ':'))
        if len(iface_str) > 2400:
            iface_str = iface_str[:2397] + '...'
    return f"#{item} {label} (qty={qty}, kind={kind}) | 局部坐标:{axis} | {aabb_str}" + (
        f" | 完整接口:{iface_str}" if iface_str else ''
    )


def _normalize_catalog(parts_dir: Path, assembly_sheets: list[dict] | None) -> tuple[list[dict], dict[str, dict], dict]:
    """Merge local batch_inspect_parts() results with assembly sheet BOM (filling qty & missing standard fasteners)."""
    scanned = batch_inspect_parts(parts_dir)
    by_item: dict[str, dict] = {}
    bom_by_item: dict[str, dict] = {}
    assembly_relations: list[str] = []
    sheet_summaries: list[str] = []

    for sheet in assembly_sheets or []:
        if not isinstance(sheet, dict):
            continue
        if sheet.get('summary'):
            sheet_summaries.append(str(sheet['summary'])[:400])
        for rel in sheet.get('assembly_relations') or []:
            text = str(rel).strip()
            if text and text not in assembly_relations:
                assembly_relations.append(text)
        for row in sheet.get('bom') or []:
            if not isinstance(row, dict):
                continue
            ino = _norm_item(row.get('item') or row.get('item_no'))
            if ino:
                bom_by_item[ino] = row

    next_auto = 1
    for card in scanned.get('parts') or []:
        if not isinstance(card, dict) or not card.get('part_file'):
            continue
        ino = _norm_item(card.get('item_no'))
        if not ino:
            while str(next_auto) in by_item:
                next_auto += 1
            ino = str(next_auto)
        bom = bom_by_item.get(ino) or {}
        name = str(bom.get('name') or card.get('folder_label') or f'零件{ino}').strip()
        name = re.sub(r'^\d+[_\-\s]+', '', name).strip() or f'零件{ino}'
        qty = 1
        try:
            q_val = int(bom.get('qty') or 1)
            if 1 <= q_val <= 64:
                qty = q_val
        except (TypeError, ValueError):
            qty = 1
        entry = {
            'item_no': ino,
            'name': name,
            'filename': f'{ino}.SLDPRT',
            'source': str(card['part_file']),
            'part_file': str(card['part_file']),
            'kind': card.get('kind') or 'unknown',
            'origin': card.get('origin') or '',
            'axis': card.get('axis') or '',
            'local_aabb_mm': card.get('local_aabb_mm'),
            'interfaces': card.get('interfaces') or {},
            'qty': qty,
            'is_standard': str(card.get('kind') or '').startswith('standard_') or bool(bom.get('is_standard')),
            'drawing_or_std': str(bom.get('drawing_or_std') or ''),
        }
        by_item[ino] = entry

    # Fill any standard fastener present in BOM that wasn't modeled as a separate folder
    for ino, bom in bom_by_item.items():
        if ino in by_item:
            continue
        inferred = infer_standard_fastener_from_meta(bom.get('name') or '', bom.get('drawing_or_std') or '')
        if not inferred:
            continue
        qty = 1
        try:
            q_val = int(bom.get('qty') or 1)
            if 1 <= q_val <= 64:
                qty = q_val
        except (TypeError, ValueError):
            qty = 1
        by_item[ino] = {
            'item_no': ino,
            'name': str(bom.get('name') or inferred['kind']).strip(),
            'filename': f'{ino}.SLDPRT',
            'fastener': inferred,
            'kind': f"standard_{inferred['kind']}",
            'origin': '头部支承面或左端面 x=0，主轴 +X',
            'axis': '+X',
            'local_aabb_mm': None,
            'interfaces': {'fastener': inferred},
            'qty': qty,
            'is_standard': True,
            'drawing_or_std': str(bom.get('drawing_or_std') or ''),
        }

    ordered = sorted(by_item.values(), key=lambda x: _sort_item_key(x['item_no']))
    meta = {
        'part_count': len(ordered),
        'assembly_relations': assembly_relations[:24],
        'sheet_summaries': sheet_summaries[:3],
    }
    return ordered, by_item, meta


def _manifest_parts_from_catalog(ordered_catalog: list[dict], item_filter: set[str] | None = None) -> list[dict]:
    parts = []
    for entry in ordered_catalog:
        if item_filter is not None and entry['item_no'] not in item_filter:
            continue
        row = {
            'item': entry['item_no'],
            'name': entry['name'],
            'filename': entry['filename'],
        }
        if entry.get('source'):
            row['source'] = entry['source']
        elif entry.get('fastener'):
            row['fastener'] = entry['fastener']
        parts.append(row)
    return parts


def _normalize_batches(raw_batches, ordered_catalog: list[dict], base_item: str) -> list[dict]:
    """Guarantee every catalog item appears in exactly one batch of size 1..MAX_BATCH_SIZE, with base_item in Batch 1."""
    valid_items = [p['item_no'] for p in ordered_catalog]
    valid_set = set(valid_items)
    seen: set[str] = set()
    cleaned: list[dict] = []

    for idx, b in enumerate(raw_batches or [], 1):
        if not isinstance(b, dict):
            continue
        name = str(b.get('name') or f'批次{idx}').strip()[:40]
        raw_items = b.get('items') if isinstance(b.get('items'), list) else []
        items = []
        for x in raw_items:
            ino = _norm_item(x)
            if ino in valid_set and ino not in seen:
                seen.add(ino)
                items.append(ino)
        for chunk_idx in range(0, len(items), MAX_BATCH_SIZE):
            chunk = items[chunk_idx:chunk_idx + MAX_BATCH_SIZE]
            suffix = f'（{chunk_idx // MAX_BATCH_SIZE + 1}）' if len(items) > MAX_BATCH_SIZE else ''
            cleaned.append({'name': f'{name}{suffix}', 'items': chunk})

    missing = [ino for ino in valid_items if ino not in seen]
    # Split missing into non-standard first, then standard fasteners
    non_std = [ino for ino in missing if not next(p for p in ordered_catalog if p['item_no'] == ino)['is_standard']]
    std_only = [ino for ino in missing if next(p for p in ordered_catalog if p['item_no'] == ino)['is_standard']]
    for label, group in (('补充自制零件', non_std), ('标准紧固件', std_only)):
        for chunk_idx in range(0, len(group), MAX_BATCH_SIZE):
            chunk = group[chunk_idx:chunk_idx + MAX_BATCH_SIZE]
            suffix = f' {chunk_idx // MAX_BATCH_SIZE + 1}' if len(group) > MAX_BATCH_SIZE else ''
            cleaned.append({'name': f'{label}{suffix}', 'items': chunk})

    if not cleaned and valid_items:
        for chunk_idx in range(0, len(valid_items), MAX_BATCH_SIZE):
            cleaned.append({'name': f'第 {chunk_idx // MAX_BATCH_SIZE + 1} 批', 'items': valid_items[chunk_idx:chunk_idx + MAX_BATCH_SIZE]})

    # Ensure base_item is in Batch 1 so relative_to references always resolve cleanly
    if base_item in valid_set and cleaned and base_item not in cleaned[0]['items']:
        for b in cleaned:
            if base_item in b['items']:
                b['items'].remove(base_item)
                break
        cleaned = [b for b in cleaned if b['items']]
        if len(cleaned[0]['items']) >= MAX_BATCH_SIZE:
            cleaned.insert(0, {'name': '基准主件', 'items': [base_item]})
        else:
            cleaned[0]['items'].insert(0, base_item)

    return cleaned


def _world_aabb_of_compiled(inst_compiled: dict, local_aabb) -> str:
    if not (isinstance(local_aabb, (list, tuple)) and len(local_aabb) == 6):
        return ''
    ox, oy, oz = (float(v) for v in inst_compiled['origin_mm'])
    xa = [float(v) for v in inst_compiled['x_axis']]
    ya = [float(v) for v in inst_compiled['y_axis']]
    za = [float(v) for v in inst_compiled['z_axis']]
    x0, y0, z0, x1, y1, z1 = (float(v) for v in local_aabb)
    xs, ys, zs = [], [], []
    for lx in (x0, x1):
        for ly in (y0, y1):
            for lz in (z0, z1):
                xs.append(ox + xa[0] * lx + ya[0] * ly + za[0] * lz)
                ys.append(oy + xa[1] * lx + ya[1] * ly + za[1] * lz)
                zs.append(oz + xa[2] * lx + ya[2] * ly + za[2] * lz)
    return f"世界AABB=X[{round(min(xs),1)}..{round(max(xs),1)}],Y[{round(min(ys),1)}..{round(max(ys),1)}],Z[{round(min(zs),1)}..{round(max(zs),1)}]"


def _format_placed_summary(instances: list[dict], by_item: dict[str, dict], compiled_instances: list[dict] | None = None) -> str:
    if not instances:
        return '（尚无已定位零件）'
    lines = []
    for idx, inst in enumerate(instances):
        ino = _norm_item(inst.get('item'))
        entry = by_item.get(ino) or {}
        name = entry.get('name', '')
        orig = inst.get('origin_mm')
        rel = inst.get('relative_to')
        pos_str = f"origin_mm={orig}" if orig is not None else f"relative_to={json.dumps(rel, ensure_ascii=False)}"
        rot_str = ''
        if inst.get('align'):
            rot_str = f", align={json.dumps(inst['align'], ensure_ascii=False)}"
        elif inst.get('rot_xyz_deg'):
            rot_str = f", rot_xyz_deg={inst['rot_xyz_deg']}"
        wbox = ''
        if compiled_instances and idx < len(compiled_instances):
            wbox = _world_aabb_of_compiled(compiled_instances[idx], entry.get('local_aabb_mm'))
        lines.append(f"  [{idx}] #{ino} {name}: {pos_str}{rot_str}" + (f" | {wbox}" if wbox else ''))
    return '\n'.join(lines)


def _compose_review_image(front_bmp: str | None, iso_bmp: str | None, save_to: Path | None = None) -> str | None:
    """Stitch SolidWorks Front + Isometric preview BMPs side-by-side into one compact JPEG data URL for visual audit."""
    paths = [Path(p) for p in (front_bmp, iso_bmp) if p and Path(p).is_file()]
    if not paths:
        return None
    try:
        from PIL import Image

        imgs = []
        for p in paths:
            with Image.open(p) as im:
                rgb = im.convert('RGB')
                rgb.thumbnail((780, 540))
                imgs.append(rgb)
        if len(imgs) == 1:
            canvas = imgs[0]
        else:
            gap = 12
            w = sum(i.width for i in imgs) + gap
            h = max(i.height for i in imgs)
            canvas = Image.new('RGB', (w, h), (245, 245, 245))
            x = 0
            for i in imgs:
                canvas.paste(i, (x, (h - i.height) // 2))
                x += i.width + gap
        buf = BytesIO()
        canvas.save(buf, 'JPEG', quality=86, optimize=True)
        jpeg = buf.getvalue()
        if save_to is not None:
            try:
                save_to.write_bytes(jpeg)
            except OSError:
                pass
        return pdf_image(jpeg)
    except Exception:
        return None


def _run_session_json(
    session: prompt_cache.PrefixSession,
    profile: Profile,
    effort: str,
    prompt_text: str,
    *,
    extra_image_url: str | None = None,
    cancel=None,
    chat_fn=None,
    required_keys: tuple[str, ...] = (),
) -> tuple[dict, str]:
    """Execute one small append-only JSON turn on the shared PrefixSession with 1 format/timeout retry."""
    call_chat = chat_fn or connections.chat_completion
    use_cache = prompt_cache.should_use_prefix_cache(profile, chat_fn=call_chat)
    last_err = ''
    for attempt in range(2):
        if cancel is not None and cancel.is_set():
            raise WorkbenchError('任务已停止。')
        turn_prompt = prompt_text if attempt == 0 else (
            f'上一轮回复未通过解析（{last_err}）。请严格只输出单个合法 JSON 对象，从 {{ 开始到 }} 结束，'
            f'包含所需字段：{", ".join(required_keys) if required_keys else "按要求输出"}。'
        )
        turn_img = extra_image_url if attempt == 0 else None
        if use_cache:
            messages, user_msg = session.build_turn_messages(
                profile, turn_prompt, extra_image_url=turn_img, cancel=cancel,
            )
            cache_key = prompt_cache.prefix_cache_key(profile)
        else:
            # Local mock / uncached fallback: include anchor once on first turn
            branch = getattr(session, '_plain_history', [])
            if not branch:
                text_body = f'{session.source_anchor}\n\n{turn_prompt}'
                img0 = turn_img or session.picture_url
                if img0:
                    user_msg = {'role': 'user', 'content': [
                        {'type': 'image_url', 'image_url': {'url': img0}},
                        {'type': 'text', 'text': text_body},
                    ]}
                else:
                    user_msg = {'role': 'user', 'content': text_body}
                messages = [{'role': 'system', 'content': session.manual}, user_msg]
            else:
                if turn_img:
                    user_msg = {'role': 'user', 'content': [
                        {'type': 'image_url', 'image_url': {'url': turn_img}},
                        {'type': 'text', 'text': turn_prompt},
                    ]}
                else:
                    user_msg = {'role': 'user', 'content': turn_prompt}
                messages = [{'role': 'system', 'content': session.manual}, *branch, user_msg]
            cache_key = None

        try:
            res = call_chat(
                profile,
                messages,
                effort=effort,
                timeout=int(STAGE_TIMEOUT_S),
                stream=True,
                retry_transient=True,
                cache_key=cache_key,
            )
        except Exception as exc:
            last_err = str(exc)
            if attempt == 0 and ('超时' in last_err or 'timeout' in last_err.lower() or '502' in last_err or '503' in last_err):
                continue
            raise

        reply = str(res.get('content') or '').strip()
        try:
            parsed = _extract_json_object(reply)
            if not isinstance(parsed, dict):
                raise ValueError('根节点须为 JSON 对象')
            missing = [k for k in required_keys if k not in parsed]
            if missing:
                raise ValueError(f'缺少必要字段：{", ".join(missing)}')
            if use_cache:
                session.commit_turn(profile, user_msg, reply)
            else:
                hist = getattr(session, '_plain_history', None)
                if hist is None:
                    hist = []
                    setattr(session, '_plain_history', hist)
                hist.extend([user_msg, {'role': 'assistant', 'content': reply}])
            return parsed, reply
        except Exception as exc:
            last_err = str(exc)
            # Commit failed attempt into session so retry turn appends cleanly without breaking cache prefix
            if use_cache:
                session.commit_turn(profile, user_msg, reply or '{}')
            else:
                hist = getattr(session, '_plain_history', None)
                if hist is None:
                    hist = []
                    setattr(session, '_plain_history', hist)
                hist.extend([user_msg, {'role': 'assistant', 'content': reply or '{}'}])
            if attempt == 1:
                raise WorkbenchError(f'装配阶段 JSON 解析失败：{last_err}') from exc

    raise WorkbenchError(f'装配阶段执行失败：{last_err}')


def _render_assembly_sheet_image(assembly_sheets: list[dict] | None, profile: Profile) -> str | None:
    if not assembly_sheets or not model_details(profile).get('vision'):
        return None
    for sheet in assembly_sheets:
        if not isinstance(sheet, dict):
            continue
        raw_file = sheet.get('file')
        if not raw_file:
            continue
        p = Path(raw_file)
        if not p.is_file() or p.suffix.lower() != '.pdf':
            continue
        try:
            page_no = int(sheet.get('page') or 1)
            _, jpeg = read_pdf_page(p, page_no)
            return pdf_image(jpeg)
        except Exception:
            continue
    return None


def run_staged_assembly(
    parts_dir: Path | str,
    profile: Profile,
    effort: str = 'default',
    *,
    output_dir: Path | str | None = None,
    assembly_sheets: list[dict] | None = None,
    assembly_name_hint: str = '',
    notes: str = '',
    resume: bool = False,
    cancel=None,
    event: Callable[[str, str], None] = lambda label, detail='': None,
    chat_fn=None,
    build_fn=None,
) -> dict:
    """Execute full 5-stage / batched assembly pipeline and return structured delivery summary."""
    t0 = time.monotonic()
    base_dir = Path(parts_dir).resolve()
    if not base_dir.is_dir():
        raise WorkbenchError(f'已建模零件目录不存在：{base_dir}')
    out_dir = Path(output_dir).resolve() if output_dir else (base_dir / '装配交付')
    out_dir.mkdir(parents=True, exist_ok=True)
    stage_dir = out_dir / '阶段记录'
    stage_dir.mkdir(parents=True, exist_ok=True)

    fast_effort = _cap_stage_effort(profile, effort, prefer_fast=True)
    stage_effort = _cap_stage_effort(profile, effort, prefer_fast=False)
    event('阶段 1/5 · 汇总零件基准', f'正在扫描 {base_dir.name} 中已建零件与标准件接口…')
    ordered_catalog, by_item, cat_meta = _normalize_catalog(base_dir, assembly_sheets)
    if not ordered_catalog:
        raise WorkbenchError(f'在 {base_dir} 中未找到任何已建好的 .SLDPRT 零件或标准件信息。')

    # Build immutable source anchor once for the entire PrefixSession
    anchor_lines = [
        '【Mechanical Agent 分阶段/分批次原生装配总控任务】',
        f'- 零件总数：{len(ordered_catalog)} 项（总目录：{base_dir}）',
    ]
    if cat_meta['sheet_summaries']:
        anchor_lines.append('- 总装配图摘要：' + ' | '.join(cat_meta['sheet_summaries']))
    if cat_meta['assembly_relations']:
        anchor_lines.append('- 总装配合与尺寸关系：' + '；'.join(cat_meta['assembly_relations']))
    # Warn explicitly if any BOM item from assembly sheets is missing from the built catalog
    missing_bom = []
    for sheet in (assembly_sheets or []):
        for row in (sheet.get('bom') or []) if isinstance(sheet, dict) else []:
            if not isinstance(row, dict):
                continue
            bno = _norm_item(row.get('item_no') or row.get('item'))
            if bno and bno not in by_item:
                missing_bom.append(f'#{bno} {row.get("name", "")}'.strip())
    if missing_bom:
        uniq_missing = list(dict.fromkeys(missing_bom))
        anchor_lines.append(
            f'- ⚠️ 缺件提醒：明细表中的 {", ".join(uniq_missing)} 尚未建模（不在下方清册中）。'
            '严禁将原属于缺失主轴/螺杆上的手轮、手把、键、垫圈或螺母错误安装到垂直压紧螺杆等无关零件上！'
        )
    clean_notes = str(notes or '').strip()
    if clean_notes and clean_notes not in {'继续', '继续装配', '重试', '继续执行'}:
        anchor_lines.append(f'- 用户补充装配要求：{clean_notes[:1200]}')
    anchor_lines.append('- 全部零件基准与接口清册（局部坐标系单位 mm）：')
    for entry in ordered_catalog:
        anchor_lines.append('  ' + _compact_part_line(entry))
    source_anchor = '\n'.join(anchor_lines)

    picture_url = _render_assembly_sheet_image(assembly_sheets, profile)
    session = prompt_cache.PrefixSession(
        module='assembly',
        source_anchor=source_anchor,
        picture_url=picture_url,
    )

    stage_records: list[dict] = []
    tracker = prompt_cache.CacheTracker()

    with prompt_cache.track_usage(tracker):
        # ------------------------------------------------------------------
        # Stage 1: Architecture & Logical Batching (or resume saved Stage 1)
        # ------------------------------------------------------------------
        stage1_file = stage_dir / '阶段1_架构与分批.json'
        resumed_stage1 = None
        if resume and stage1_file.is_file():
            try:
                cand = json.loads(stage1_file.read_text(encoding='utf-8'))
                if isinstance(cand, dict) and isinstance(cand.get('batches'), list) and cand['batches']:
                    resumed_stage1 = cand
            except (OSError, ValueError):
                resumed_stage1 = None

        if resumed_stage1 is not None:
            asm_name = _safe_assembly_name(resumed_stage1.get('assembly_name') or assembly_name_hint, fallback=base_dir.name)
            base_item = _norm_item(resumed_stage1.get('base_item')) or ordered_catalog[0]['item_no']
            if base_item not in by_item:
                base_item = ordered_catalog[0]['item_no']
            batches = _normalize_batches(resumed_stage1.get('batches'), ordered_catalog, base_item)
            stage1_save = resumed_stage1
            stage_records.append(stage1_save)
            batch_brief = ' → '.join(f"{b['name']}({len(b['items'])}件)" for b in batches)
            event('阶段 1/5 已断点续接', f'复用已保存的 {len(batches)} 个装配批次：{batch_brief}')
        else:
            event('阶段 1/5 · 装配架构与分批规划', f'已汇总 {len(ordered_catalog)} 个零件，正在由模型划分装配基准与小批次（每批 ≤ {MAX_BATCH_SIZE} 件）…')
            stage1_prompt = (
                '【当前阶段：阶段 1 — 装配架构与分批规划】\n'
                '请结合上方总装图与零件基准清册，规划世界坐标系、基准固定件以及合理的装配子批次（每批 3~5 个零件，按“主体壳体→主轴传动→锁紧手柄→紧固件/销键垫圈”由主到次顺序排列，确保所有零件号都被分配）。\n'
                '严格只输出单个合法 JSON 对象：\n'
                '{\n'
                '  "assembly_name": "简短装配体名称（如 CCWJT 或 尾架总装）",\n'
                '  "base_item": "1",\n'
                '  "world_frame_note": "世界坐标系说明（如：以 #1 尾架体局部原点为世界原点，主轴沿 +X）",\n'
                '  "expected_envelope_mm": [230, 170, 140],\n'
                '  "batches": [\n'
                '    {"name": "主体与端盖", "items": ["1", "2", "4", "10"]},\n'
                '    {"name": "螺杆与手轮", "items": ["5", "8", "9", "11", "12"]}\n'
                '  ]\n'
                '}'
            )
            plan_doc, _ = _run_session_json(
                session, profile, fast_effort, stage1_prompt,
                cancel=cancel, chat_fn=chat_fn,
                required_keys=('batches',),
            )
            asm_name = _safe_assembly_name(plan_doc.get('assembly_name') or assembly_name_hint, fallback=base_dir.name)
            base_item = _norm_item(plan_doc.get('base_item')) or ordered_catalog[0]['item_no']
            if base_item not in by_item:
                base_item = ordered_catalog[0]['item_no']
            batches = _normalize_batches(plan_doc.get('batches'), ordered_catalog, base_item)
            expected_env = plan_doc.get('expected_envelope_mm')
            stage1_save = {
                'stage': 'architecture_and_batches',
                'assembly_name': asm_name,
                'base_item': base_item,
                'world_frame_note': str(plan_doc.get('world_frame_note') or ''),
                'expected_envelope_mm': expected_env,
                'batches': batches,
            }
            save_json(stage1_file, stage1_save)
            stage_records.append(stage1_save)
            batch_brief = ' → '.join(f"{b['name']}({len(b['items'])}件)" for b in batches)
            event('阶段 1/5 完成', f'已拆分为 {len(batches)} 个装配批次：{batch_brief}')

        # ------------------------------------------------------------------
        # Stage 2: Sequential Batch-by-Batch Pose Placement (~3-5 parts each!)
        # ------------------------------------------------------------------
        accumulated_instances: list[dict] = []
        placed_items: set[str] = set()

        for b_idx, batch in enumerate(batches, 1):
            if cancel is not None and cancel.is_set():
                raise WorkbenchError('任务已停止。')
            b_items = batch['items']
            b_label = batch['name']
            b_file = stage_dir / f'阶段2_第{b_idx}批_{_safe_assembly_name(b_label, f"batch{b_idx}")}.json'
            if resume and b_file.is_file():
                try:
                    saved_b = json.loads(b_file.read_text(encoding='utf-8'))
                    saved_insts = saved_b.get('instances') if isinstance(saved_b, dict) else None
                    if (isinstance(saved_insts, list) and saved_insts
                            and saved_b.get('items') == b_items):
                        test_items = placed_items | set(b_items)
                        compile_assembly_manifest({
                            'kind': 'assembly_manifest',
                            'assembly_name': asm_name,
                            'parts': _manifest_parts_from_catalog(ordered_catalog, item_filter=test_items),
                            'instances': [*accumulated_instances, *saved_insts],
                        }, base_dir=base_dir, check_files=False)
                        accumulated_instances.extend(saved_insts)
                        placed_items.update(b_items)
                        stage_records.append(saved_b)
                        event(f'第 {b_idx}/{len(batches)} 批已断点续接', f'复用已定位的「{b_label}」（{len(saved_insts)} 实例）')
                        continue
                except (OSError, ValueError, WorkbenchError):
                    pass
            event(
                f'阶段 2/5 · 第 {b_idx}/{len(batches)} 批定位',
                f'正在定位「{b_label}」（件号 #{", #".join(b_items)}，共 {len(b_items)} 项）…',
            )
            batch_detail_lines = [_compact_part_line(by_item[ino]) for ino in b_items]
            placed_compiled = None
            if accumulated_instances:
                try:
                    c_so_far, _ = compile_assembly_manifest({
                        'kind': 'assembly_manifest',
                        'assembly_name': asm_name,
                        'parts': _manifest_parts_from_catalog(ordered_catalog, item_filter=placed_items),
                        'instances': accumulated_instances,
                    }, base_dir=base_dir, check_files=False)
                    placed_compiled = c_so_far.get('instances')
                except WorkbenchError:
                    placed_compiled = None
            placed_text = _format_placed_summary(accumulated_instances, by_item, placed_compiled)
            batch_prompt = (
                f'【当前阶段：阶段 2 — 第 {b_idx}/{len(batches)} 批定位：{b_label}】\n'
                f'本批次仅需定位以下 {len(b_items)} 个件号（注意数量 qty>1 时需给出全部对应实例）：\n'
                + '\n'.join(f'  - {line}' for line in batch_detail_lines)
                + f'\n\n前序批次已定位实例与精确世界包围盒（供严格对齐参考）：\n{placed_text}\n\n'
                '严格工程装配定位规则（务必逐条核对局部坐标与接口数值，严禁凭猜测填坐标！）：\n'
                '1. 核对轴向极性：先看每个零件的局部 AABB、segments/outer(from..to)、counterbore.from_face、threads 所在端；若工作端/小径端/沉孔开口端方向与装配图相反，必须用 align 翻转 180°（例如 {"x":"-X","y":"+Y"}），并重新换算 origin_mm！\n'
                '2. 严格复用宿主零件的实测孔位与凸台坐标：例如壳体 clamp_boss 的 (x, z, bore_y_range)、end_bolts 的 centers_yz 与左右端面 x、端盖 bolt_circle 的 centers 与 counterbore.depth、top_hole 的 (x, z, y_top)、手轮 handle_thread 的 hole_axis 与 radius 等，必须直接代入计算，严禁假设分度圆或凸台 x/z 位置！\n'
                '3. 紧固件/螺钉/螺母/垫圈/衬套/手柄必须坐落在真实的沉孔底面、螺纹孔或轴肩上：例如内六角螺钉头部位于局部 [-k, 0]、螺杆 [0, L]，支承面在局部 x=0，故 origin_mm 须放在沉孔底面（不是法兰外表面之外悬空！）；平垫圈与六角螺母须紧贴被压紧件端面。\n'
                '4. 姿态优先用 align（指定局部两正交轴映射到的世界方向，如 {"x":"+X","y":"+Y"} 或 {"x":"-X","y":"+Y"} 或 {"x":"+Y","y":"+X"}）；非 90° 旋转用 rot_xyz_deg: [rx,ry,rz]。\n'
                '- 严格只输出单个合法 JSON 对象：\n'
                '{\n'
                '  "instances": [\n'
                '    {"item": "1", "origin_mm": [0, 0, 0], "align": {"x": "+X", "y": "+Y"}, "note": "基准固定"}\n'
                '  ]\n'
                '}'
            )

            # Place + immediately validate this batch; allow 1 targeted schema repair if needed
            batch_validated = None
            repair_hint = ''
            for b_try in range(2):
                prompt_now = batch_prompt if b_try == 0 else (
                    f'本批次（{b_label}）校验未通过：{repair_hint}\n'
                    '请仅修正本批次这几个零件的 instances JSON，严格遵守 item 在本批件号中、origin_mm 为 3 元数值数组、align 为两个正交世界轴（±X/±Y/±Z）。'
                )
                b_doc, _ = _run_session_json(
                    session, profile, fast_effort, prompt_now,
                    cancel=cancel, chat_fn=chat_fn,
                    required_keys=('instances',),
                )
                raw_insts = b_doc.get('instances') if isinstance(b_doc.get('instances'), list) else []
                clean_insts = []
                for inst in raw_insts:
                    if not isinstance(inst, dict):
                        continue
                    ino = _norm_item(inst.get('item'))
                    if ino not in b_items:
                        continue
                    row = {'item': ino}
                    if 'origin_mm' in inst and inst['origin_mm'] is not None:
                        row['origin_mm'] = inst['origin_mm']
                    elif 'relative_to' in inst and isinstance(inst['relative_to'], dict):
                        row['relative_to'] = inst['relative_to']
                    else:
                        row['origin_mm'] = [0.0, 0.0, 0.0]
                    if inst.get('align'):
                        row['align'] = inst['align']
                    elif inst.get('rot_xyz_deg'):
                        row['rot_xyz_deg'] = inst['rot_xyz_deg']
                    if inst.get('note'):
                        row['note'] = str(inst['note'])[:120]
                    clean_insts.append(row)

                # Ensure every item in this batch has at least 1 instance
                missing_in_batch = [ino for ino in b_items if not any(r['item'] == ino for r in clean_insts)]
                if missing_in_batch:
                    repair_hint = f'缺少本批件号：{", ".join(missing_in_batch)}'
                    if b_try == 0:
                        continue
                    for ino in missing_in_batch:
                        clean_insts.append({'item': ino, 'origin_mm': [0.0, 0.0, 0.0], 'note': '默认补位'})

                # Incremental manifest schema validation on everything placed so far
                test_items = placed_items | set(b_items)
                test_manifest = {
                    'kind': 'assembly_manifest',
                    'assembly_name': asm_name,
                    'parts': _manifest_parts_from_catalog(ordered_catalog, item_filter=test_items),
                    'instances': [*accumulated_instances, *clean_insts],
                }
                try:
                    _, inc_summary = compile_assembly_manifest(test_manifest, base_dir=base_dir, check_files=False)
                    batch_validated = (clean_insts, inc_summary)
                    break
                except WorkbenchError as exc:
                    repair_hint = str(exc)
                    if b_try == 1:
                        raise

            assert batch_validated is not None
            clean_insts, inc_summary = batch_validated
            accumulated_instances.extend(clean_insts)
            placed_items.update(b_items)

            b_record = {
                'stage': f'batch_{b_idx}',
                'batch_name': b_label,
                'items': b_items,
                'instance_count': len(clean_insts),
                'cumulative_instances': len(accumulated_instances),
                'instances': clean_insts,
                'estimated_bounding_box': inc_summary.get('estimated_bounding_box'),
            }
            save_json(stage_dir / f'阶段2_第{b_idx}批_{_safe_assembly_name(b_label, f"batch{b_idx}")}.json', b_record)
            stage_records.append(b_record)
            eb = inc_summary.get('estimated_bounding_box') or {}
            env_str = f"，预计累计包络 {eb.get('envelope_mm')} mm" if eb.get('envelope_mm') else ''
            event(
                f'第 {b_idx}/{len(batches)} 批定位完成',
                f'「{b_label}」已定位 {len(clean_insts)} 个实例（累计 {len(accumulated_instances)} 实例{env_str}）',
            )

        # ------------------------------------------------------------------
        # Stage 3: Full Manifest Compilation & Global Preflight Validation
        # ------------------------------------------------------------------
        if cancel is not None and cancel.is_set():
            raise WorkbenchError('任务已停止。')
        event('阶段 3/5 · 清单汇总与全局预检', f'正在编译全部 {len(ordered_catalog)} 项 BOM、{len(accumulated_instances)} 个实例并核验文件路径…')
        full_manifest = {
            'kind': 'assembly_manifest',
            'assembly_name': asm_name,
            'parts': _manifest_parts_from_catalog(ordered_catalog),
            'instances': accumulated_instances,
        }
        compiled, val_summary = compile_assembly_manifest(full_manifest, base_dir=base_dir, check_files=True)
        # Stage 3.5a: Deterministic Kinematic Auto-Snap (0 LLM tokens, <2 ms!)
        auto_fixes = auto_repair_manifest_geometry(
            accumulated_instances, compiled, by_item, base_item=base_item,
        )
        if auto_fixes:
            full_manifest['instances'] = accumulated_instances
            compiled, val_summary = compile_assembly_manifest(full_manifest, base_dir=base_dir, check_files=True)
            save_json(stage_dir / '阶段3_5_运动学自动对正.json', {
                'applied': len(auto_fixes),
                'fixes': auto_fixes,
            })
            event(
                '阶段 3/5 · 运动学自动对正',
                f'已按宿主真实接口与轴向尺寸链精确自动对正 {len(auto_fixes)} 个实例（0 token / <2 ms）',
            )
        # Stage 3.5b: Deterministic Pre-CAD 3D Geometric Audit (0 LLM tokens, <5 ms!)
        pre_audit = audit_manifest_geometry(
            compiled, by_item, base_item=base_item, expected_envelope_mm=stage1_save.get('expected_envelope_mm'),
        )
        if not pre_audit['ok'] and not (cancel is not None and cancel.is_set()):
            event(
                '阶段 3/5 · 建模前几何预检纠偏',
                f'本地 3D 几何预检发现 {pre_audit["blocking_count"]} 项孔位/极性/悬空偏差，进入 SolidWorks 前先一步纠偏…',
            )
            issue_lines = [f"- [{row['code']}] {row['message']}" for row in pre_audit['issues'][:18]]
            placed_pre_text = _format_placed_summary(accumulated_instances, by_item, compiled.get('instances'))
            pre_fix_prompt = (
                '【当前阶段：阶段 3.5 — SolidWorks 启动前 3D 几何预检纠偏】\n'
                '本地 3D 几何核验引擎发现以下明确坐标/极性/孔位错误，必须在启动 SolidWorks 前修正：\n'
                + '\n'.join(issue_lines)
                + f'\n\n当前全部实例坐标与精确世界 AABB：\n{placed_pre_text}\n\n'
                '请严格按宿主零件真实接口坐标（clamp_boss.x/z/bore_y_range、end_bolts.centers_yz、bolt_circle.centers、top_hole.x、handle_thread）与轴向极性修正上述实例，严格只输出单个合法 JSON 对象：\n'
                '{\n'
                '  "updates": [\n'
                '    {"instance_index": 2, "origin_mm": [2.0, 150.0, 0.0], "align": {"x": "-X", "y": "+Y"}, "reason": "按预检翻转端盖180°"}\n'
                '  ]\n'
                '}'
            )
            try:
                pf_doc, _ = _run_session_json(
                    session, profile, stage_effort, pre_fix_prompt,
                    cancel=cancel, chat_fn=chat_fn,
                    required_keys=('updates',),
                )
                pf_updates = pf_doc.get('updates') if isinstance(pf_doc.get('updates'), list) else []
                pf_applied = 0
                for upd in pf_updates:
                    if not isinstance(upd, dict):
                        continue
                    idx = upd.get('instance_index')
                    if isinstance(idx, int) and 0 <= idx < len(accumulated_instances):
                        changed = False
                        if 'origin_mm' in upd and isinstance(upd['origin_mm'], list) and len(upd['origin_mm']) == 3:
                            accumulated_instances[idx]['origin_mm'] = upd['origin_mm']
                            accumulated_instances[idx].pop('relative_to', None)
                            changed = True
                        if isinstance(upd.get('align'), dict) and len(upd['align']) == 2:
                            accumulated_instances[idx]['align'] = upd['align']
                            accumulated_instances[idx].pop('rot_xyz_deg', None)
                            changed = True
                        elif isinstance(upd.get('rot_xyz_deg'), list) and len(upd['rot_xyz_deg']) == 3:
                            accumulated_instances[idx]['rot_xyz_deg'] = upd['rot_xyz_deg']
                            accumulated_instances[idx].pop('align', None)
                            changed = True
                        if changed:
                            pf_applied += 1
                if pf_applied > 0:
                    full_manifest['instances'] = accumulated_instances
                    compiled, val_summary = compile_assembly_manifest(full_manifest, base_dir=base_dir, check_files=True)
                    pre_audit = audit_manifest_geometry(
                        compiled, by_item, base_item=base_item, expected_envelope_mm=stage1_save.get('expected_envelope_mm'),
                    )
                    save_json(stage_dir / '阶段3_5_几何预检纠偏.json', {
                        'applied': pf_applied, 'updates': pf_updates, 'remaining_blocking': pre_audit['blocking_count'],
                    })
                    event(
                        '阶段 3/5 · 预检纠偏完成',
                        f'已修正 {pf_applied} 个实例（剩余几何阻塞项：{pre_audit["blocking_count"]}）',
                    )
            except Exception as pf_err:
                event('阶段 3/5 预检提示', f'预检纠偏跳过（继续进入 SolidWorks 装配）：{pf_err}')
        manifest_path = out_dir / 'assembly_manifest.json'
        save_json(manifest_path, full_manifest)
        eb = val_summary.get('estimated_bounding_box') or {}
        event(
            '阶段 3/5 预检通过',
            f'清单已保存（{val_summary["bom_item_count"]} 项 BOM / {val_summary["instance_count"]} 实例'
            + (f'，预计总包络 {eb.get("envelope_mm")} mm' if eb.get('envelope_mm') else '')
            + '）',
        )

        # ------------------------------------------------------------------
        # Stage 4: Native SolidWorks Assembly Build & Interference Check
        # ------------------------------------------------------------------
        if cancel is not None and cancel.is_set():
            raise WorkbenchError('任务已停止。')
        event('阶段 4/5 · SolidWorks 原生装配', f'正在 SolidWorks 中装入 {len(accumulated_instances)} 个实例并执行干涉检测…')
        if build_fn is None:
            from native_assembly import make_assembly as _default_make_assembly
            do_build = _default_make_assembly
        else:
            do_build = build_fn

        report = do_build(compiled, out_dir, base_dir=base_dir, event=event)
        isum = report.get('interference_summary') or {}
        unexpected = list(isum.get('unexpected_interferences') or [])
        repair_attempted = False

        # ------------------------------------------------------------------
        # Stage 5: Visual + Geometric Audit & Localized Repair Loop (up to 2 rounds)
        # ------------------------------------------------------------------
        can_visual_audit = bool(model_details(profile).get('vision')) and bool(
            report.get('preview_front_bmp') or report.get('preview_bmp')
        )
        significant_unexpected = [row for row in unexpected if float(row.get('volume_mm3') or 0.0) >= 25.0]
        max_audit_rounds = 1 if (not significant_unexpected and pre_audit.get('ok')) else 2
        for audit_round in range(1, max_audit_rounds + 1):
            if cancel is not None and cancel.is_set():
                break
            if not significant_unexpected and not can_visual_audit:
                if audit_round == 1:
                    event('阶段 5/5 · 干涉复核通过', '无实质非预期碰撞，无需返修微调。')
                break
            if not significant_unexpected and pre_audit.get('ok') and auto_fixes:
                # 0 major interferences + 0 pre-CAD blocking issues + kinematic auto-snap verified -> fast 1-round visual check
                audit_effort = fast_effort
            else:
                audit_effort = stage_effort

            review_img_url = None
            if can_visual_audit:
                review_img_url = _compose_review_image(
                    report.get('preview_front_bmp'),
                    report.get('preview_bmp'),
                    save_to=stage_dir / f'阶段5_第{audit_round}轮_装配视图核验.jpg',
                )
            if not unexpected and not review_img_url:
                if audit_round == 1:
                    event('阶段 5/5 · 干涉复核通过', '非预期碰撞为 0，无需返修微调。')
                break

            event(
                f'阶段 5/5 · 视图与干涉联合复核（第 {audit_round}/{max_audit_rounds} 轮）',
                f'正在结合 SolidWorks 实拍主视图/等轴测图与 {len(unexpected)} 处碰撞报告进行根因核查…',
            )
            collision_lines = []
            for row in unexpected[:16]:
                collision_lines.append(
                    f"- 碰撞对：{' ↔ '.join(row.get('components') or [])} | 干涉体积 {row.get('volume_mm3')} mm³"
                    + (f" | 当前原点 {json.dumps(row.get('origins_mm'), ensure_ascii=False)}" if row.get('origins_mm') else '')
                )
            placed_now_text = _format_placed_summary(accumulated_instances, by_item, compiled.get('instances'))
            repair_prompt = (
                f'【当前阶段：阶段 5 — SolidWorks 装配体视图与干涉联合复核（第 {audit_round}/{max_audit_rounds} 轮）】\n'
                + ('上图左侧为 SolidWorks 实拍主视图（*Front），右侧为等轴测图（*Isometric）。请将其与第 1 轮原始总装配图逐件比对！\n' if review_img_url else '')
                + f'当前 SolidWorks 原生干涉检测发现 {len(unexpected)} 处非预期碰撞（螺纹副啮合已自动排除）：\n'
                + ('\n'.join(collision_lines) if collision_lines else '（无非预期碰撞，请重点通过实拍视图检查是否存在悬空、倒装、装错孔位或朝向错误！）')
                + f'\n\n当前全部实例索引、原点、姿态与精确世界 AABB：\n{placed_now_text}\n\n'
                '【强制返修纪律（严禁破坏装配关系的“躲碰撞”作弊！）】\n'
                '1. 严禁把碰撞零件向空旷处推开/上浮/拉出法兰外悬空来躲避干涉！必须查明真实几何根因：\n'
                '   - 零件是否装错了孔位/凸台坐标？（回查宿主零件完整接口中的 clamp_boss.x/z/bore_y_range、end_bolts.centers_yz、bolt_circle.centers、top_hole.x、handle_thread.radius！）\n'
                '   - 零件是否轴向装反了 180°？（回查 segments/outer/counterbore.from_face/threads，用 align 翻转如 {"x":"-X","y":"+Y"} 并修正 origin_mm！）\n'
                '   - 紧固件（螺母/垫圈/螺钉/销/手把）是否装到了错误的轴或错误朝向？（例如手把应沿手轮轮缘螺纹孔轴向伸出，不能垂直向下悬空；螺钉支承面 x=0 应坐落在沉孔底面而非伸出端盖外！）\n'
                '2. 若视觉与干涉均完全符合总装配图，返回 "visual_ok": true 和 "updates": []。\n'
                '3. 若有需修正项，在 updates 中给出需要修正的 instance_index、精确 origin_mm 及必要的 align（或 rot_xyz_deg），严格输出单个合法 JSON 对象：\n'
                '{\n'
                '  "visual_ok": false,\n'
                '  "issues": ["简述发现的错位/倒装/悬空/装错孔位问题"],\n'
                '  "updates": [\n'
                '    {"instance_index": 3, "origin_mm": [10.0, 150.0, 0.0], "align": {"x": "-X", "y": "+Y"}, "reason": "翻转180°使沉孔朝外并对齐PCD Ø78"}\n'
                '  ]\n'
                '}'
            )
            try:
                rep_doc, _ = _run_session_json(
                    session, profile, audit_effort, repair_prompt,
                    extra_image_url=review_img_url,
                    cancel=cancel, chat_fn=chat_fn,
                    required_keys=('updates',),
                )
                updates = rep_doc.get('updates') if isinstance(rep_doc.get('updates'), list) else []
                applied = 0
                for upd in updates:
                    if not isinstance(upd, dict):
                        continue
                    idx = upd.get('instance_index')
                    if isinstance(idx, int) and 0 <= idx < len(accumulated_instances):
                        changed = False
                        if 'origin_mm' in upd and isinstance(upd['origin_mm'], list) and len(upd['origin_mm']) == 3:
                            accumulated_instances[idx]['origin_mm'] = upd['origin_mm']
                            accumulated_instances[idx].pop('relative_to', None)
                            changed = True
                        if isinstance(upd.get('align'), dict) and len(upd['align']) == 2:
                            accumulated_instances[idx]['align'] = upd['align']
                            accumulated_instances[idx].pop('rot_xyz_deg', None)
                            changed = True
                        elif isinstance(upd.get('rot_xyz_deg'), list) and len(upd['rot_xyz_deg']) == 3:
                            accumulated_instances[idx]['rot_xyz_deg'] = upd['rot_xyz_deg']
                            accumulated_instances[idx].pop('align', None)
                            changed = True
                        if changed:
                            applied += 1
                save_json(stage_dir / f'阶段5_第{audit_round}轮_返修.json', {
                    'round': audit_round,
                    'visual_ok': bool(rep_doc.get('visual_ok')),
                    'issues': rep_doc.get('issues') or [],
                    'updates': updates,
                    'applied': applied,
                })
                if applied == 0:
                    if not unexpected:
                        event('阶段 5/5 · 视图与干涉复核通过', 'SolidWorks 主视图/等轴测图与干涉检测均已核验通过。')
                    break
                repair_attempted = True
                full_manifest['instances'] = accumulated_instances
                compiled, _ = compile_assembly_manifest(full_manifest, base_dir=base_dir, check_files=True)
                save_json(manifest_path, full_manifest)
                event(f'阶段 5/5 · 第 {audit_round} 轮重建复验', f'已修正 {applied} 个实例的坐标/姿态，正在 SolidWorks 重新装配复验…')
                report = do_build(compiled, out_dir, base_dir=base_dir, event=event)
                isum = report.get('interference_summary') or {}
                unexpected = list(isum.get('unexpected_interferences') or [])
                if not unexpected and rep_doc.get('visual_ok') is True:
                    break
            except Exception as rep_err:
                event('阶段 5/5 提示', f'第 {audit_round} 轮复核微调未应用（保留已生成的装配体）：{rep_err}')
                break

    elapsed = round(time.monotonic() - t0, 2)
    cache_stats = tracker.snapshot()
    summary_doc = {
        'ok': True,
        'mode': 'staged_assembly',
        'assembly_name': report.get('assembly_name') or asm_name,
        'parts_dir': str(base_dir),
        'output_dir': str(out_dir),
        'manifest_path': str(manifest_path),
        'sldasm': report.get('sldasm'),
        'stp': report.get('stp'),
        'stp_bytes': report.get('stp_bytes'),
        'preview_bmp': report.get('preview_bmp'),
        'preview_front_bmp': report.get('preview_front_bmp'),
        'bom_item_count': report.get('bom_item_count', len(ordered_catalog)),
        'instance_count': report.get('instance_count', len(accumulated_instances)),
        'batch_count': len(batches),
        'batches': batches,
        'reopened_needs_rebuild': report.get('reopened_needs_rebuild'),
        'reopened_bounding_box': report.get('reopened_bounding_box'),
        'interference_summary': isum,
        'pre_cad_audit': {'ok': pre_audit.get('ok'), 'blocking_count': pre_audit.get('blocking_count'), 'auto_fixes_applied': len(auto_fixes)},
        'repair_attempted': repair_attempted,
        'elapsed_seconds': elapsed,
        'cache_stats': cache_stats,
        'stages': stage_records,
    }
    save_json(out_dir / '分阶段装配汇总.json', summary_doc)
    event(
        '分阶段总装配完成',
        f'{summary_doc["assembly_name"]} · {len(batches)} 批次 · {summary_doc["instance_count"]} 实例 · '
        f'非预期碰撞 {len(unexpected)} 处 · 缓存命中率 {cache_stats["hit_rate_pct"]}% · 耗时 {elapsed}s',
    )
    return summary_doc
