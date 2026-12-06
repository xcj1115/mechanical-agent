"""JSON line entry point for the Windows desktop app and its CAD subprocesses."""
from __future__ import annotations

import ctypes
import base64
from dataclasses import asdict, replace
import json
import os
from pathlib import Path
from shutil import copy2, rmtree
import subprocess
import sys

from api_providers import provider_action, provider_index
from cad_sources import EXTENSIONS, cad_environment_status, cad_launch_target, fingerprint, running_app, worker as read_worker
from connections import (EFFORT_ORDER, Settings, WorkbenchError, chat_completion, is_buchuo_vision_alias, make_profile,
                         model_details, reasoning_kind, reasoning_options, resolve_effort, save_json, settings_path)
from drawing_templates import read_library, update_library
from native_execution import run_native, worker as execute_worker
from pdf_input import PHOTO_FORMATS, pdf_image, read_drawing_photo, read_pdf_page
import prompt_cache
from workflow_steps import ACCEPTANCE_RULES, ARTIFACTS, CancelFile, INPUT, MODEL_PHASES, MODEL_PLAN, STAGE_CHECKS
from workflows import (MAX_REWORK, ROLES, drawing_readback, read_drawing_definition, resolve_routes,
                       review_drawing_candidate, run_task)

MAX_BATCH = 12
MAX_CHAT_REPLY = 400_000


def emit(kind, **values):
    print(json.dumps({'type': kind, **values}, ensure_ascii=False, allow_nan=False), flush=True)


def attribute(data, field, limit, required=False):
    value = data.get(field, '')
    if not isinstance(value, str) or len(value) > limit or '\0' in value or (required and not value.strip()):
        raise WorkbenchError(f'请检查 {field}。')
    return value


def path_attribute(data, field, optional=False):
    value = attribute(data, field, 4096, required=not optional)
    if not value and optional:
        return None
    path = Path(value)
    if not path.is_absolute():
        raise WorkbenchError('请选择有效的绝对路径。')
    return path.resolve()


def settings_snapshot(settings):
    def public(profile):
        return {**{k: v for k, v in asdict(profile).items() if k not in {'secret', 'meta'}},
                'hasKey': bool(profile.secret), 'reasoningOptions': list(reasoning_options(profile)),
                'reasoningKind': reasoning_kind(profile), 'details': model_details(profile)}
    return {'profiles': [public(profile) for profile in settings.profiles], 'routes': settings.routes,
            'workflowStages': {module: [{'id': key, 'label': label, 'description': instruction,
                                        'checks': STAGE_CHECKS[module][key]}
                                        for key, label, instruction, _ in phases]
                               for module, phases in MODEL_PHASES.items()},
            'acceptanceRules': ACCEPTANCE_RULES,
            'providers': [provider.public() for provider in provider_index(settings).values()]}


def settings_action(command, data):
    settings = user_settings()
    profiles = {profile.id: profile for profile in settings.profiles}
    ident = attribute(data, 'id', 64)
    if command in {'providers-save', 'providers-delete', 'providers-discover'}:
        outcome = provider_action(command, data, settings)
        return outcome if command == 'providers-discover' else {**settings_snapshot(settings), **outcome}
    if command == 'settings-save':
        if ident and ident not in profiles:
            raise WorkbenchError('连接已变更，请刷新连接列表。')
        clear = data.get('clearKey') is True
        prev = profiles.get(ident)
        base_url = attribute(data, 'base_url', 2048, True)
        key = attribute(data, 'key', 4096)
        saved = prev.secret if prev and not clear else ''
        if saved and not key and base_url.strip().rstrip('/') != prev.base_url.rstrip('/'):
            raise WorkbenchError('修改接收地址时请重新输入 API Key，或清除已保存密钥。')
        profile = make_profile(ident, attribute(data, 'name', 80, True), base_url,
                               attribute(data, 'model', 180, True), key, saved)
        settings.put_profile(replace(profile, reasoning=prev.reasoning) if prev else profile)
        return {**settings_snapshot(settings), 'selected': profile.id}
    if command == 'settings-delete':
        if ident not in profiles:
            raise WorkbenchError('找不到该连接。')
        settings.remove_profile(ident)
    if command == 'settings-test':
        if ident not in profiles:
            raise WorkbenchError('请先保存连接。')
        result = chat_completion(profiles[ident], [{'role': 'user', 'content': 'Reply with OK only.'}],
                                 timeout=20, stream=False)
        return {'message': '连接成功，模型已响应。', 'latency': result['duration'], 'model': result['model'],
                'usage': result['usage']}
    if command == 'routes-save':
        module = data.get('module')
        route = data.get('route')
        if module not in MODEL_PHASES or not isinstance(route, dict):
            raise WorkbenchError('模型分工设置不完整。')
        phases = {key: label for key, label, _, _ in MODEL_PHASES[module]}
        if set(route) == set(ROLES) and all(isinstance(value, str) for value in route.values()):
            if any(value and value not in profiles for value in route.values()):
                raise WorkbenchError('模型连接已变更，请刷新后重选。')
            route = {**settings.routes.get(module, {}), **route}
        else:
            if set(route) != set(phases):
                raise WorkbenchError('模型分工设置不完整。')
            for key, choice in route.items():
                if not isinstance(choice, dict) or set(choice) != {'modelId', 'effort'}:
                    raise WorkbenchError('环节模型设置格式不正确。')
                ident, effort = choice['modelId'], choice['effort']
                if not isinstance(ident, str) or (ident and ident not in profiles):
                    raise WorkbenchError(f'「{phases[key]}」的模型连接已变更，请重新选择。')
                levels = reasoning_options(profiles[ident]) if ident else EFFORT_ORDER
                if not isinstance(effort, str) or effort not in ('', 'default', *levels):
                    raise WorkbenchError(f'「{phases[key]}」的思考强度不受支持。')
        settings.commit(settings.profiles, {**settings.routes, module: route})
    return settings_snapshot(settings)


BASE_PROMPT = ('你是 Mechanical Agent，面向机械设计、工程制图和 CAD（SolidWorks、AutoCAD）的助手。'
               '使用用户的语言回答，默认简体中文，结构清楚，可使用 Markdown。'
               '给出尺寸、公差、材料或标准条款时说明依据；不确定的数据写明需要核实，不要编造 GB/T 条款号或数值。'
               '需要宏、脚本或代码时给出完整可运行的代码块。')
COMPACT_PROMPT = ('把下面的对话压缩成供后续对话继续使用的摘要。保留用户目标、已确认的事实与参数（尺寸、材料、标准、文件名）、'
                  '已做出的决定和未解决的问题，省略寒暄。使用条目式中文，不超过 1500 字。只输出摘要正文。')
IMAGE_TYPES = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp', '.gif': 'image/gif'}
MAX_USER_TEXT = 120_000


def estimate_tokens(value) -> int:
    # About one token per CJK character (3 UTF-8 bytes); conservative for Latin text.
    return len(json.dumps(value, ensure_ascii=False).encode('utf-8')) // 3 + 4


def chat_messages(data):
    messages = data.get('messages')
    if not isinstance(messages, list) or not messages or len(messages) % 2 != 1 or len(messages) > 801:
        raise WorkbenchError('对话上下文无效。')
    conversation = []
    for index, message in enumerate(messages):
        role = 'assistant' if index % 2 else 'user'
        if not isinstance(message, dict) or message.get('role') != role:
            raise WorkbenchError('对话消息顺序无效。')
        content = attribute(message, 'content', MAX_CHAT_REPLY if role == 'assistant' else MAX_USER_TEXT, True)
        conversation.append({'role': role, 'content': content})
    return conversation


def chat_profile(data):
    inference = data.get('inference')
    if not isinstance(inference, dict):
        raise WorkbenchError('请选择对话模型。')
    ident = attribute(inference, 'modelId', 64, True)
    effort = attribute(inference, 'effort', 12, True)
    profile = next((row for row in user_settings().profiles if row.id == ident), None)
    if profile is None:
        raise WorkbenchError('所选模型已移除，请重新选择。')
    return profile, effort


def system_prompt(data):
    instructions = attribute(data, 'instructions', 24_000).strip()
    summary = attribute(data, 'summary', 40_000).strip()
    parts = [BASE_PROMPT]
    if instructions:
        parts.append('用户设置的长期指令（与本轮请求冲突时以本轮请求为准）：\n' + instructions)
    if summary:
        parts.append('较早对话的摘要（原文已压缩）：\n' + summary)
    return '\n\n'.join(parts)


def summarize(profile, summary, messages):
    transcript = '\n\n'.join(f"{'用户' if m['role'] == 'user' else '助手'}：{m['content']}" for m in messages)
    body = (f'已有摘要：\n{summary}\n\n' if summary else '') + '对话：\n' + transcript
    result = chat_completion(profile, [{'role': 'system', 'content': COMPACT_PROMPT}, {'role': 'user', 'content': body}],
                             timeout=100, stream=False)
    return result['content'].strip()[:12_000]


def context_budget(profile):
    details = model_details(profile)
    window = details.get('context') or 65_536
    reserve = min(details.get('maxOutput') or 8_192, window // 4)
    return window, max(2_000, int(window * 0.92) - reserve)


def chat_images(data, profile):
    images = data.get('images', [])
    if not isinstance(images, list) or len(images) > 4:
        raise WorkbenchError('每条消息最多附加 4 张图片。')
    if images and not model_details(profile).get('vision'):
        raise WorkbenchError(f'模型 {profile.model} 未标记为支持图片。请换用视觉模型，或在模型详情中开启“支持图片”。')
    parts = []
    for value in images:
        path = path_attribute({'file': value}, 'file')
        mime = IMAGE_TYPES.get(path.suffix.lower())
        if not mime or not path.is_file() or path.stat().st_size > 5_000_000:
            raise WorkbenchError('图片须为 5 MB 以内的 PNG、JPG、WebP 或 GIF。')
        encoded = base64.b64encode(path.read_bytes()).decode()
        parts.append({'type': 'image_url', 'image_url': {'url': f'data:{mime};base64,{encoded}'}})
    return parts


from agent_protocol import STANDARD_AGENT_PROMPT

AGENT_PROMPT = STANDARD_AGENT_PROMPT


def chat_tools(data):
    tools = data.get('tools', [])
    if not isinstance(tools, list) or len(tools) > 24 or len(json.dumps(tools, ensure_ascii=False)) > 60_000:
        raise WorkbenchError('工具定义无效。')
    for tool in tools:
        function = tool.get('function') if isinstance(tool, dict) else None
        if (tool.get('type') != 'function' or not isinstance(function, dict) or not isinstance(function.get('name'), str)
                or not isinstance(function.get('parameters', {}), dict)):
            raise WorkbenchError('工具定义无效。')
    return tools


def chat_turn(data):
    """Tool calls and results produced earlier in the current turn, sent after the last user message."""
    turn = data.get('turn', [])
    if not isinstance(turn, list) or len(turn) > 96:
        raise WorkbenchError('工具调用记录无效。')
    items = []
    for item in turn:
        role = item.get('role') if isinstance(item, dict) else None
        if role == 'assistant' and isinstance(item.get('tool_calls'), list) and item['tool_calls']:
            calls = [{'id': attribute(call, 'id', 120, True), 'type': 'function',
                      'function': {'name': attribute(call, 'name', 64, True), 'arguments': attribute(call, 'arguments', 60_000)}}
                     for call in item['tool_calls'] if isinstance(call, dict)]
            items.append({'role': 'assistant', 'content': attribute(item, 'content', MAX_CHAT_REPLY), 'tool_calls': calls})
        elif role == 'tool':
            items.append({'role': 'tool', 'tool_call_id': attribute(item, 'tool_call_id', 120, True),
                          'content': attribute(item, 'content', 120_000)})
        else:
            raise WorkbenchError('工具调用记录无效。')
    return items


def chat_action(data):
    profile, effort = chat_profile(data)
    conversation = chat_messages(data)
    tools, turn = chat_tools(data), chat_turn(data)
    base = data.get('base', 0)
    if not isinstance(base, int) or isinstance(base, bool) or base < 0:
        raise WorkbenchError('对话上下文无效。')
    summary = attribute(data, 'summary', 40_000).strip()
    images = chat_images(data, profile)
    window, budget = context_budget(profile)
    used = estimate_tokens(system_prompt(data)) + sum(1_000 for _ in images) + estimate_tokens(turn) + estimate_tokens(tools)
    start = len(conversation) - 1
    used += estimate_tokens(conversation[start])
    while start >= 2 and used + estimate_tokens(conversation[start - 2:start]) <= budget:
        start -= 2
        used += estimate_tokens(conversation[start:start + 2])
    if used > budget:
        raise WorkbenchError(f'本条消息约 {used:,} token，超过模型 {profile.model} 的上下文预算。请缩短消息或移除附件。')
    compacted = None
    if start and data.get('autoCompact') is not False:
        emit('progress', event='status', text='正在把较早的对话压缩为摘要…')
        summary = summarize(profile, summary, conversation[:start])
        compacted = {'content': summary, 'upto': base + start}
        data = {**data, 'summary': summary}
    system = system_prompt(data) + ('\n\n' + AGENT_PROMPT if tools else '')
    use_buchuo_chat_cache = is_buchuo_vision_alias(profile) and prompt_cache.should_use_prefix_cache(profile, chat_fn=chat_completion)
    if use_buchuo_chat_cache:
        # buchuo.cloud strips role='system'; warm and fold system into an immutable [user, assistant] prefix for 90%+ KV-cache hits.
        prefix = prompt_cache.ensure_prefix_warmed(profile, system)
        request = [*prefix, *conversation[start:]]
    else:
        request = [{'role': 'system', 'content': system}, *conversation[start:]]
    if images:
        request[-1] = {'role': 'user', 'content': [{'type': 'text', 'text': request[-1]['content']}, *images]}
    request += turn
    stream = data.get('stream') is not False
    cache_key = prompt_cache.prefix_cache_key(profile, 'chat') if prompt_cache.should_use_prefix_cache(profile, chat_fn=chat_completion) else None
    result = chat_completion(profile, request, effort=effort, timeout=140 if resolve_effort(profile, effort) in {'default', 'off'} else 360,
                             stream=stream, tools=tools or None, cache_key=cache_key,
                             on_delta=lambda text, thought: emit('progress', event='delta', content=text, reasoning=thought))
    reply = result['content'].strip().replace('\0', '')
    return {'reply': reply, 'toolCalls': result.get('tool_calls') or [], 'reasoning': result['reasoning'].strip()[:120_000], 'usage': result['usage'],
            'model': result['model'], 'duration': result['duration'], 'ttft': result['ttft'],
            'truncated': result['finish'] == 'length', 'effort': resolve_effort(profile, effort),
            'context': {'used': used, 'window': window, 'budget': budget, 'dropped': start if compacted is None else 0},
            **({'summary': compacted} if compacted else {})}


def compact_action(data):
    profile, _effort = chat_profile(data)
    messages = data.get('messages')
    if not isinstance(messages, list) or len(messages) < 2 or len(messages) % 2:
        raise WorkbenchError('对话太短，无需压缩。')
    conversation = chat_messages({'messages': [*messages, {'role': 'user', 'content': '.'}]})[:-1]
    base = data.get('base', 0)
    if not isinstance(base, int) or isinstance(base, bool) or base < 0:
        raise WorkbenchError('对话上下文无效。')
    summary = summarize(profile, attribute(data, 'summary', 40_000).strip(), conversation)
    return {'summary': {'content': summary, 'upto': base + len(conversation)}}


def _enum_cad_windows_win32():
    """Enumerate top-level SolidWorks / AutoCAD windows (including minimized ones)."""
    import re
    import win32gui

    found = []

    def _cb(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            title = (win32gui.GetWindowText(hwnd) or '').strip()
            if not title or re.search(r'\bMechanical Agent\b', title, re.I):
                return True
            if re.search(r'\bSOLIDWORKS\b', title, re.I):
                app = 'SolidWorks'
            elif re.search(r'\bAutoCAD\b', title, re.I):
                app = 'AutoCAD'
            else:
                return True
            minimized = bool(win32gui.IsIconic(hwnd))
            doc_m = re.search(r'\[([^\]]+)\]', title)
            short_title = f"{'SW' if app == 'SolidWorks' else 'AutoCAD'} · {doc_m.group(1)}" if doc_m else ('SW' if app == 'SolidWorks' else 'AutoCAD')
            found.append({
                'sourceId': f'window:{int(hwnd)}:0',
                'hwnd': int(hwnd),
                'app': app,
                'title': title,
                'shortTitle': short_title,
                'minimized': minimized,
            })
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(_cb, None)
    except Exception:
        return []
    found.sort(key=lambda w: (0 if w['app'] == 'SolidWorks' else 1, w['title']))
    return found


def cad_action(command, data):
    if command == 'cad-windows-win32':
        return _enum_cad_windows_win32()
    if command == 'cad-window-restore':
        import win32con
        import win32gui

        hwnd = int(data.get('hwnd') or 0)
        if hwnd <= 0:
            raise WorkbenchError('无效的窗口句柄。')
        known = {w['hwnd'] for w in _enum_cad_windows_win32()}
        if hwnd not in known:
            raise WorkbenchError('只能恢复已打开的 SolidWorks / AutoCAD 窗口。')
        if win32gui.IsIconic(hwnd):
            flags, _show_cmd, min_pos, max_pos, normal_rect = win32gui.GetWindowPlacement(hwnd)
            win32gui.SetWindowPlacement(hwnd, (flags, win32con.SW_SHOWNOACTIVATE, min_pos, max_pos, normal_rect))
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_SHOWNOACTIVATE)
            win32gui.SetWindowPos(
                hwnd,
                win32con.HWND_BOTTOM,
                0, 0, 0, 0,
                win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE,
            )
        return {'ok': True, 'hwnd': hwnd, 'minimized': bool(win32gui.IsIconic(hwnd))}
    if command == 'cad-minimized-frame':
        from native_execution import minimized_frame
        import win32api
        import win32event

        app_name = str(data.get('app') or '').strip()
        if app_name not in {'SolidWorks', 'AutoCAD'}:
            return {'jpeg': None}
        # Never contend with an active local CAD worker over COM — ViewZoomtofit2/SaveBMP steals STA time!
        mutex = win32event.CreateMutex(None, False, r'Local\CADWorkbenchNative')
        held = False
        try:
            held = win32event.WaitForSingleObject(mutex, 0) in (0, 128)
            if not held:
                return {'jpeg': None, 'busy': True}
            cad = running_app(app_name)
            doc = cad.invoke('ActiveDoc') if app_name == 'SolidWorks' else cad.invoke('ActiveDocument')
            if doc is None:
                return {'jpeg': None}
            jpeg = minimized_frame(app_name, doc)
            return {'jpeg': jpeg}
        except Exception:
            return {'jpeg': None}
        finally:
            if held:
                win32event.ReleaseMutex(mutex)
            win32api.CloseHandle(mutex)
    if command == 'cad-launch':
        name = attribute(data, 'name', 25, True)
        installation_id = data.get('installationId')
        if installation_id is not None and (not isinstance(installation_id, str) or len(installation_id) != 20):
            raise WorkbenchError('CAD 安装编号无效。请刷新 CAD 环境。')
        installation, binary = cad_launch_target(name, installation_id)
        # A system CAD application must not inherit PyInstaller's private DLL search path.
        frozen_root = getattr(sys, '_MEIPASS', None)
        if frozen_root:
            ctypes.windll.kernel32.SetDllDirectoryW(None)
        try:
            subprocess.Popen([str(binary)], cwd=binary.parent, close_fds=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        finally:
            if frozen_root:
                ctypes.windll.kernel32.SetDllDirectoryW(ctypes.c_wchar_p(frozen_root))
        return {'message': f'正在打开 {installation["label"]}。启动完成后可刷新状态。'}
    return cad_environment_status()


def task_stages(record):
    return [{'role': key, 'label': stage.get('label'), 'connection': stage['connection'],
             'model': stage['model'], 'effort': stage.get('effort', 'default'),
             'summary': stage['result']['summary'],
             'rows': next((stage['result'][field] for field in ('findings', 'steps', 'issues')
                           if field in stage['result']), [])}
            for key, stage in record.get('stages', {}).items()]


def run_drawing_with_review(source, folder, record, route, notes, stop, progress, templates):
    report_path = folder / '任务结果.json'
    attempts = record['drawing_attempts'] = []
    expected_sha = record['source_sha256']
    requested = None
    hole_group_id = None
    profile, effort = route['review']
    input_evidence = json.loads((folder / INPUT).read_text(encoding='utf-8'))
    plan = {key: stage['result'] for key, stage in record['stages'].items() if key in ('interpret', 'annotation', 'review')}
    plan['measured_cylinders'] = [
        {key: row[key] for key in ('id', 'type', 'axis_component', 'axis_origin_mm', 'diameter_mm', 'axis_interval_mm')}
        for row in input_evidence['evidence'] if row.get('type') in ('internal_cylinder_segment', 'external_cylinder_segment')
    ][:30]
    record['state'] = 'drawing_in_review'
    previous_dimensions = None
    save_json(report_path, record)

    def checkpoint():
        if stop.is_set():
            raise WorkbenchError('已停止，候选图未发布。')

    try:
        for attempt in range(MAX_REWORK + 1):
            checkpoint()
            progress('生成 CAD 候选图', f'第 {attempt+1} 版')
            def candidate_progress(label, detail):
                if label == '任务记录':
                    native_report = Path(detail).resolve()
                    record['outputs'].append(native_report.relative_to(folder).as_posix())
                    save_json(report_path, record)
                progress('候选图本地记录' if label == '任务记录' else label, detail)

            candidate, native = run_native('sw_to_cad', source, folder, None, stop, candidate_progress, templates,
                                           drawing_candidate=True, requested_sheet=requested,
                                           expected_source_sha256=expected_sha, hole_group_id=hole_group_id,
                                           live_preview=True)
            prefix = candidate.relative_to(folder).as_posix()
            record['outputs'].extend(f'{prefix}/{item}' for item in native['outputs'] if isinstance(item, str))
            readback = drawing_readback([candidate / '执行报告.json'], expected_sha, candidate=True)
            if not readback:
                raise WorkbenchError('候选图文件或本地回读记录发生变化。')
            verification = native['verification']
            dimensions = (
                sorted((kind, round(value, 5), count) for _, kind, value, count in verification['reference_dimensions_mm']),
                sorted((row['kind'], round(row['value_degrees'] if row['kind'] == 'angle' else row['value_mm'], 5), row.get('role', ''))
                       for row in verification['dwg'].get('verified_cad_dimensions', [])),
                sorted(view['name'] for view in verification['views']),
            )
            if previous_dimensions is not None and dimensions != previous_dimensions:
                raise WorkbenchError('候选图返修改变了既有视图或已核验尺寸，候选图未发布。')
            previous_dimensions = dimensions
            if hole_group_id and (readback['hole_position_repair'] != hole_group_id or not readback['hole_coordinates_mm']):
                raise WorkbenchError('指定的孔组未生成并回读孔位表，候选图未发布。')
            pdf, = (item for item in native['outputs'] if isinstance(item, dict) and item['file'].lower().endswith('.pdf'))
            page, image = read_pdf_page(candidate / pdf['file'], 1)
            if page['source_sha256'] != pdf['sha256']:
                raise WorkbenchError('独立读图的 PDF 与已回读的候选文件不一致。')
            preview = candidate / '候选图预览.jpg'
            preview.write_bytes(image)
            record['outputs'].append(preview.relative_to(folder).as_posix())
            save_json(report_path, record)
            picture = pdf_image(image)
            progress('仅凭最终 PDF 独立读图', f'第 {attempt+1} 版 · 核对建模尺寸、基准和特征')
            independent = read_drawing_definition(
                profile, effort, picture, page['evidence'][0]['text'], checkpoint=checkpoint,
                on_retry=lambda reason: progress('独立读图格式重试', reason))
            readback['independent_reading'] = independent
            current = {'attempt': attempt+1, 'paper': readback['paper'], 'scale': readback['scale'],
                       'candidate': prefix, 'requested': requested, 'hole_group_id': hole_group_id,
                       'pdf_sha256': pdf['sha256'], 'independent_reading': independent}
            attempts.append(current)
            save_json(report_path, record)
            progress('核验 CAD 候选图', f"第 {attempt+1} 版 · {readback['paper']} · {readback['scale']}")
            decision = review_drawing_candidate(
                profile, effort, readback, notes, picture, attempts[:-1], plan,
                checkpoint=checkpoint, on_retry=lambda reason: progress('候选图核验格式重试', reason))
            current['decision'] = decision
            save_json(report_path, record)
            verdict = decision['verdict']
            if stop.is_set():
                raise WorkbenchError('已停止，候选图未发布。')
            if verdict == 'pass':
                if fingerprint(source) != expected_sha or not drawing_readback(
                        [candidate / '执行报告.json'], expected_sha, candidate=True):
                    raise WorkbenchError('复验后源件或候选产物发生变化，请重新核对。')
                artifact_dir = folder / 'CAD产物'
                published = [{**entry, 'file': f'CAD产物/{Path(entry["file"]).name}'}
                             for entry in native['outputs'] if isinstance(entry, dict)]
                acceptance = {**native['acceptance'], 'checks': [
                    {**check, 'status': 'partial', 'detail': '独立读图结果已与源模型证据复核。实操重建与回投待验证。'}
                    if check['id'] == 'reconstruction' else check for check in native['acceptance']['checks']
                ]}
                published_report = {**native, 'state': 'drawing_review_only', 'outputs': published,
                                    'acceptance': acceptance,
                                    'promoted_by_model_review': True, 'candidate_report': f'{prefix}/执行报告.json',
                                    'drawing_attempts': attempts}
                final_outputs = record['outputs'] + [entry['file'] for entry in published] + ['执行报告.json']
                success = {**record, 'outputs': final_outputs, 'state': 'drawing_review_only', 'cad_generated': True,
                           'verification': native['verification'], 'cad_validation': native['cad_validation'],
                           'coverage': native['coverage'], 'model_acceptance': record['acceptance'],
                           'acceptance': acceptance}
                pending = folder / '.发布候选'
                pending.mkdir()
                try:
                    for item in published:
                        name = Path(item['file']).name
                        copied = pending / name
                        copy2(candidate / '候选图' / name, copied)
                        if fingerprint(copied) != item['sha256']:
                            raise WorkbenchError('交付副本的散列与候选图不一致。')
                    if stop.is_set():
                        raise WorkbenchError('已停止，候选图未发布。')
                    pending.rename(artifact_dir)
                    try:
                        save_json(folder / '执行报告.json', published_report)
                        save_json(report_path, success)
                    except OSError:
                        artifact_dir.rename(pending)
                        (folder / '执行报告.json').unlink(missing_ok=True)
                        raise
                finally:
                    if pending.exists():
                        rmtree(pending)
                record.update(success)
                progress('已发布出图审阅件', str(artifact_dir))
                return
            if verdict == 'blocked' or attempt == MAX_REWORK:
                message = '候选图待返修' if verdict == 'blocked' else '候选图已达自动返修次数上限'
                raise WorkbenchError(message + '。' + '；'.join(check['detail'] for check in decision['checks'].values()
                                                               if check['status'] == 'fail'))
            requested = decision['sheet']
            if requested:
                progress('退回图框与比例规划', f"{requested['paper']} · {requested['scale']}。{decision['checks']['size_layout']['detail']}")
            else:
                hole_group_id = decision['hole_group_id']
                requested = {'paper': readback['paper'], 'scale': readback['scale']}
                progress('退回标注环节', f"{hole_group_id}。{decision['checks']['annotations']['detail']}")
    except (WorkbenchError, OSError) as error:
        record.update(state='cancelled' if stop.is_set() else 'blocked', error=str(error))
        save_json(report_path, record)
        raise


def run_job(data):
    module, mode = data.get('module'), data.get('mode')
    if module not in EXTENSIONS or mode not in {'local', 'models'}:
        raise WorkbenchError('请选择任务方向和执行方式。')
    selected = data.get('sources')
    if not isinstance(selected, list) or not 1 <= len(selected) <= (MAX_BATCH if mode == 'local' and module == 'sw_to_cad' else 1):
        raise WorkbenchError('请选择一个输入文件。仅本地出图支持一次选择最多 12 个模型。')
    sources = list(dict.fromkeys(path_attribute({'file': value}, 'file') for value in selected))
    reviewed_drawing = data.get('reviewDrawing') is True
    if reviewed_drawing and (mode != 'models' or module != 'sw_to_cad' or sources[0].suffix.lower() != '.sldprt'):
        raise WorkbenchError('出图并核验用于模型协作中的单个 SolidWorks 零件。')
    pdf_page = None
    photo = False
    for source in sources:
        if source.suffix.lower() == '.pdf' and module == 'cad_to_sw' and mode == 'models':
            if not source.is_file():
                raise WorkbenchError(f'找不到 PDF：{source.name}')
            pdf_page = data.get('pdfPage')
            if type(pdf_page) is not int or not 1 <= pdf_page <= 99999:
                raise WorkbenchError('请选择有效的 PDF 物理页码。')
        elif source.suffix.lower() in PHOTO_FORMATS and module == 'cad_to_sw':
            if mode != 'models' or not source.is_file():
                raise WorkbenchError('请选择存在的图纸图片，并使用模型协作建模。')
            photo = True
        elif source.suffix.lower() not in EXTENSIONS[module] or not source.is_file():
            raise WorkbenchError(f'文件不存在或不属于所选方向：{source.name}')
    output = path_attribute(data, 'output')
    stop = CancelFile(path_attribute(data, 'cancelFile'))
    spec = path_attribute(data, 'spec', optional=True)
    if spec and (mode != 'local' or module != 'cad_to_sw' or not spec.is_file()):
        raise WorkbenchError('核对方案只用于本地建模，且须选择现有 JSON 文件。')
    if mode == 'models':
        prefs = user_settings()
        by_id = {p.id: p for p in prefs.profiles}
        inference = data.get('inference', {})
        if not isinstance(inference, dict):
            raise WorkbenchError('模型选项无效。')
        model_id = attribute(inference, 'modelId', 64)
        effort = attribute(inference, 'effort', 12) or 'default'
        if effort not in ('default', *EFFORT_ORDER):
            raise WorkbenchError('思考强度无效。')
        route = resolve_routes(module, prefs.routes.get(module, {}), by_id, model_id, effort)
        if reviewed_drawing and not model_details(route['review'][0])['vision']:
            raise WorkbenchError('出图并核验需要在「原生图重开与交付复核」选择支持图片的模型。')
        image = path_attribute(data, 'image', optional=True)
        if pdf_page or photo:
            if image:
                raise WorkbenchError('任务已有源图，请移除额外参考图片。')
            missing = []
            for key, label, _, _ in MODEL_PHASES[module]:
                profile, _ = route[key]
                if not model_details(profile)['vision']:
                    missing.append(f'「{label}」{profile.model}')
            if missing:
                raise WorkbenchError('PDF 和照片建模的以下环节未启用图片输入：' + '、'.join(missing)
                                     + '。请到「设置 → 任务分工」更换模型，或在供应商的模型详情中确认并开启图片输入。')
        if image:
            key, label, _, _ = MODEL_PHASES[module][0]
            if not model_details(route[key][0])['vision']:
                raise WorkbenchError(f'「{label}」使用的模型需支持图片，才能发送参考图。')
        notes = attribute(data, 'notes', 6000)
        prior_runs = data.get('priorRuns', [])
        if (not isinstance(prior_runs, list) or len(prior_runs) > 4 or any(not isinstance(run, dict) for run in prior_runs)
                or len(json.dumps(prior_runs, ensure_ascii=False)) > 40_000):
            raise WorkbenchError('无法读取上文任务摘要。')
        reports = data.get('priorCadReports', [])
        if not isinstance(reports, list) or len(reports) > 4:
            raise WorkbenchError('无法读取上文 CAD 报告。')
        prior_cad = [path_attribute({'file': path}, 'file') for path in reports]

    templates = None
    if module == 'sw_to_cad':
        root = settings_path().parent
        slots = read_library(root)
        if slots:
            templates = {'root': str(root), 'slots': slots}

    results = []
    for index, source in enumerate(sources, 1):
        if stop.is_set():
            break
        attempted_report = None

        def progress(step, detail):
            nonlocal attempted_report
            if step == '任务记录' and detail.endswith('.json'):
                candidate = Path(detail).resolve()
                if candidate.is_relative_to(output) and candidate.is_file():
                    attempted_report = candidate
            emit('progress', label=step, detail=detail[:1600], index=index, total=len(sources), source=source.name)

        progress('开始处理', source.name)
        try:
            if mode == 'local':
                folder, record = run_native(module, source, output, spec, stop, progress, templates, live_preview=True)
                final_report = '执行报告.json'
            else:
                folder, record = run_task(module, source, output, notes, image, route, stop, progress,
                                          staged=True, prior_runs=prior_runs, prior_cad=prior_cad, pdf_page=pdf_page)
                final_report = '任务结果.json'
                if (pdf_page or photo) and record['visual_model_ready']:
                    progress('开始本地建模', '图纸已通过阶段核验，按核验方案生成原生草图和实体。')
                    plan = json.loads((folder / MODEL_PLAN).read_text(encoding='utf-8'))
                    native_report = None

                    def native_progress(label, detail):
                        nonlocal native_report
                        if label == '任务记录':
                            candidate = Path(detail).resolve()
                            if candidate.is_relative_to(folder):
                                native_report = candidate
                            label = '本地建模记录'
                        progress(label, detail)

                    try:
                        model_folder, native_record = run_native(module, source, folder, None, stop, native_progress,
                                                                 pdf_plan=plan, live_preview=True)
                    except WorkbenchError as error:
                        record.update(state='cancelled' if stop.is_set() else 'blocked', error=str(error))
                        if native_report:
                            directory = native_report.parent
                            record['outputs'].extend(item.relative_to(folder).as_posix()
                                                     for item in (native_report, *(directory / name for name in ARTIFACTS))
                                                     if item.is_file())
                        save_json(folder / final_report, record)
                        raise
                    prefix = model_folder.relative_to(folder).as_posix()
                    record['outputs'].extend(f'{prefix}/{item["file"] if isinstance(item, dict) else item}'
                                             for item in native_record['outputs'])
                    record['outputs'].append(f'{prefix}/执行报告.json')
                    record['model_acceptance'] = record['acceptance']
                    record.update(state=native_record['state'], cad_generated=True,
                                  **({'source_page': pdf_page} if pdf_page else {}),
                                  cad_validation=native_record['cad_validation'], coverage=native_record['coverage'],
                                  verification=native_record['verification'], acceptance=native_record['acceptance'])
                    save_json(folder / final_report, record)
                elif pdf_page or photo:
                    record.update(state='blocked', error='图纸尚无通过核验且受本地执行器支持的建模方案。')
                    save_json(folder / final_report, record)
                    raise WorkbenchError(record['error'] + '请查看阶段记录。')
                elif reviewed_drawing:
                    run_drawing_with_review(source, folder, record, route, notes, stop, progress, templates)
                elif module == 'sw_to_cad':
                    progress('开始本地出图', '使用原生模型生成并回读工程图。')
                    report_path = folder / final_report

                    def drawing_progress(label, detail):
                        if label == '任务记录':
                            path = Path(detail).resolve()
                            if path.is_relative_to(folder):
                                record['outputs'].append(path.relative_to(folder).as_posix())
                                save_json(report_path, record)
                            label = '本地出图记录'
                        progress(label, detail)

                    try:
                        drawing_folder, native = run_native(
                            module, source, folder, None, stop, drawing_progress, templates,
                            expected_source_sha256=record['source_sha256'], live_preview=True)
                    except WorkbenchError as error:
                        record.update(state='cancelled' if stop.is_set() else 'blocked', error=str(error))
                        save_json(report_path, record)
                        raise
                    prefix = drawing_folder.relative_to(folder).as_posix()
                    record['outputs'].extend(f'{prefix}/{item["file"] if isinstance(item, dict) else item}'
                                             for item in native['outputs'])
                    record['questions'] = list(dict.fromkeys(record['questions'] + native['questions']))
                    record['model_acceptance'] = record['acceptance']
                    record.update({key: native[key] for key in (
                        'state', 'cad_generated', 'cad_validation', 'coverage', 'verification', 'acceptance')})
                    save_json(report_path, record)
            files = [entry['file'] if isinstance(entry, dict) else entry for entry in record['outputs']] + [final_report]
            # Export generated CAD model/drawing files into a flat `<output>/模型/` directory (no subfolders).
            if record.get('cad_generated'):
                model_exts = {'.sldprt', '.sldasm', '.slddrw', '.dwg', '.step', '.stp'}
                models_dir = output / '模型'
                for rel in files:
                    src_file = (folder / rel).resolve()
                    if not src_file.is_file() or src_file.suffix.lower() not in model_exts:
                        continue
                    models_dir.mkdir(parents=True, exist_ok=True)
                    dest = models_dir / f'{source.stem}{src_file.suffix}'
                    if dest.exists() and dest.resolve() != src_file:
                        dest = models_dir / f'{source.stem}_{folder.name[-6:]}{src_file.suffix}'
                    try:
                        copy2(src_file, dest)
                    except OSError:
                        pass
            verification = record.get('verification') or {}
            results.append({'ok': True, 'source': source.name, 'folder': str(folder), 'files': files,
                            'state': record['state'], 'questions': record.get('questions', []), 'stages': task_stages(record),
                            'dwg': (verification.get('dwg') or {}).get('status'), 'coverage': record.get('coverage'),
                            'acceptance': record.get('acceptance'),
                            **({'cacheStats': record['cache_stats']} if record.get('cache_stats') else {})})
        except (WorkbenchError, OSError, ValueError) as err:
            message = str(err) if isinstance(err, WorkbenchError) else '无法读取或写入任务文件。请检查选定目录。'
            completed_stages, acceptance, saved_outputs = [], None, []
            if mode == 'models' and attempted_report:
                try:
                    saved = json.loads(attempted_report.read_text(encoding='utf-8'))
                    completed_stages = task_stages(saved)
                    acceptance = saved.get('acceptance')
                    saved_outputs = [name for name in saved.get('outputs', []) if isinstance(name, str)
                                     and (attempted_report.parent / name).resolve().is_relative_to(attempted_report.parent)
                                     and (attempted_report.parent / name).is_file()]
                except (OSError, ValueError, KeyError, TypeError):
                    pass  # Leave the report accessible even if a storage error interrupted the update.
            results.append({'ok': False, 'source': source.name, 'error': message, 'stages': completed_stages,
                            'acceptance': acceptance,
                            'folder': str(attempted_report.parent) if attempted_report else None,
                            'files': list(dict.fromkeys([attempted_report.name, *saved_outputs, *(
                                name for name in ARTIFACTS if (attempted_report.parent / name).is_file())]))
                            if attempted_report else []})
            progress('处理未完成', message)
    completed = sum(row['ok'] for row in results)
    # In a cancellation race preserve a file which already passed CAD checks and was published.
    status = ('complete' if completed == len(sources) else 'cancelled' if stop.is_set()
              else 'partial' if completed else 'failed')
    return {'status': status, 'results': results, 'total': len(sources), 'completed': completed}


def user_settings():
    return Settings(settings_path())


def request(data):
    if not isinstance(data, dict):
        raise WorkbenchError('无效的工作台请求。')
    action = data.get('action')
    if action in {'settings-read', 'settings-save', 'settings-delete', 'settings-test', 'routes-save',
                  'providers-save', 'providers-delete', 'providers-discover'}:
        return settings_action(action, data)
    if action in {'drawing-templates-read', 'drawing-template-import', 'drawing-template-clear'}:
        root = settings_path().parent
        if action == 'drawing-templates-read':
            return {'templates': read_library(root)}
        return {'templates': update_library(root, attribute(data, 'slot', 8, True),
                path_attribute(data, 'file') if action == 'drawing-template-import' else None)}
    if action in {'cad-status', 'cad-launch', 'cad-windows-win32', 'cad-window-restore', 'cad-minimized-frame'}:
        return cad_action(action, data)
    if action == 'pdf-page-preview':
        path = path_attribute(data, 'file')
        if path.suffix.lower() != '.pdf':
            raise WorkbenchError('请选择 PDF 文件。')
        selected, jpeg = read_pdf_page(path, data.get('page'))
        return {'page': selected['page'], 'pageCount': selected['page_count'], 'image': pdf_image(jpeg)}
    if action in {'pdf-page-cells', 'pdf-split-page', 'pdf-split-all'}:
        from pdf_sheet_split import detect_page_cells, export_page_cells, export_pdf_sheets

        path = path_attribute(data, 'file')
        if path.suffix.lower() != '.pdf':
            raise WorkbenchError('请选择 PDF 文件。')
        if action == 'pdf-page-cells':
            return detect_page_cells(path, data.get('page'))
        if action == 'pdf-split-all':
            max_auto = data.get('maxAutoPages')
            if isinstance(max_auto, int) and max_auto > 0 and data.get('pages') is None:
                import pypdfium2 as pdfium
                from pdf_vectors import PDFIUM_LOCK

                with PDFIUM_LOCK, pdfium.PdfDocument(path) as doc:
                    total_pages = len(doc)
                if total_pages > max_auto:
                    return {
                        'source': str(path),
                        'page_count': total_pages,
                        'processed_pages': [],
                        'total_sheets': 0,
                        'output_dir': '',
                        'pages': [],
                        'files': [],
                        'skipped_large': True,
                        'max_auto_pages': max_auto,
                    }
            return export_pdf_sheets(path, path_attribute(data, 'output'), data.get('pages'))
        return export_page_cells(path, data.get('page'), path_attribute(data, 'output'))
    if action == 'part-plan-inspect':
        from assembly_schema import inspect_part_datum

        return inspect_part_datum(path_attribute(data, 'file'))
    if action == 'batch-inspect-parts':
        from parallel_part_agents import batch_inspect_parts

        return batch_inspect_parts(path_attribute(data, 'dir'))
    if action == 'pdf-inspect-sheets':
        from pdf_sheet_index import index_split_sheets

        prefs = user_settings()
        by_id = {p.id: p for p in prefs.profiles}
        inference = data.get('inference') if isinstance(data.get('inference'), dict) else {}
        model_id = str(inference.get('modelId') or '').strip()
        effort = str(inference.get('effort') or 'default').strip() or 'default'
        profile = None
        if model_id and model_id in by_id and model_details(by_id[model_id])['vision']:
            profile = by_id[model_id]
        else:
            try:
                route = resolve_routes('cad_to_sw', prefs.routes.get('cad_to_sw', {}), by_id, model_id, effort)
                cand, eff = route['interpret']
                if model_details(cand)['vision']:
                    profile, effort = cand, eff
            except WorkbenchError:
                pass
        if profile is None:
            profile = next((p for p in prefs.profiles if model_details(p)['vision']), None)
        if profile is None:
            raise WorkbenchError('尚未配置支持图片输入的视觉模型，无法自动分类与读取总装 BOM。')
        targets = []
        save_to = None
        if data.get('dir'):
            folder = path_attribute(data, 'dir')
            if not folder.is_dir():
                raise WorkbenchError(f'图纸拆分目录不存在：{folder}')
            pdfs = sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() == '.pdf')
            targets = [(p, 1) for p in pdfs[:32]]
            save_to = folder / '图纸索引.json'
        elif isinstance(data.get('files'), list) and data['files']:
            for item in data['files'][:32]:
                if isinstance(item, dict):
                    p = path_attribute({'file': item.get('file', '')}, 'file')
                    pg = int(item.get('page') or 1)
                else:
                    p = path_attribute({'file': item}, 'file')
                    pg = 1
                targets.append((p, pg))
            if targets:
                save_to = targets[0][0].parent / '图纸索引.json'
        elif data.get('file'):
            p = path_attribute(data, 'file')
            pages = data.get('pages')
            if isinstance(pages, list) and pages:
                targets = [(p, int(pg)) for pg in pages[:32]]
            else:
                targets = [(p, int(data.get('page') or 1))]
        else:
            raise WorkbenchError('请提供需要识读的 PDF 文件路径、文件列表或拆分目录。')
        max_workers = int(data.get('maxWorkers') or 6)
        force = bool(data.get('force'))
        return index_split_sheets(
            targets, profile, effort, max_workers=max_workers, save_to=save_to, force=force,
            event=lambda label, detail='': emit('progress', label=label, detail=str(detail)[:1600]),
        )
    if action == 'parallel-part-modeling':
        from parallel_part_agents import run_parallel_part_agents

        raw_tasks = data.get('tasks')
        if not isinstance(raw_tasks, list) or not 1 <= len(raw_tasks) <= 24:
            raise WorkbenchError('并行建模 tasks 须为 1–24 项列表。')
        output_dir = path_attribute(data, 'output')
        stop = CancelFile(path_attribute(data, 'cancelFile')) if data.get('cancelFile') else None
        prefs = user_settings()
        by_id = {p.id: p for p in prefs.profiles}
        inference = data.get('inference') or {}
        model_id = attribute(inference, 'modelId', 64) if isinstance(inference, dict) else ''
        effort = (attribute(inference, 'effort', 12) or 'default') if isinstance(inference, dict) else 'default'
        routes = resolve_routes('cad_to_sw', prefs.routes.get('cad_to_sw', {}), by_id, model_id, effort)
        max_workers = int(data.get('maxWorkers') or 6)
        preserve_existing = bool(data.get('preserveExisting'))
        return run_parallel_part_agents(
            raw_tasks, output_dir, routes, max_workers=max_workers, cancel=stop,
            preserve_existing=preserve_existing,
            event=lambda label, detail='': emit('progress', label=label, detail=str(detail)[:1600]),
        )
    if action == 'staged-assembly':
        from staged_assembly import run_staged_assembly

        parts_dir = path_attribute(data, 'partsDir')
        output_dir = path_attribute(data, 'output', optional=True)
        stop = CancelFile(path_attribute(data, 'cancelFile')) if data.get('cancelFile') else None
        prefs = user_settings()
        by_id = {p.id: p for p in prefs.profiles}
        inference = data.get('inference') if isinstance(data.get('inference'), dict) else {}
        model_id = str(inference.get('modelId') or '').strip()
        effort = str(inference.get('effort') or 'default').strip() or 'default'
        profile = by_id.get(model_id) if model_id else None
        if profile is None:
            try:
                route = resolve_routes('cad_to_sw', prefs.routes.get('cad_to_sw', {}), by_id, model_id, effort)
                profile, effort = route.get('plan') or route.get('interpret')
            except WorkbenchError:
                pass
        if profile is None:
            profile = next((p for p in prefs.profiles if model_details(p)['vision']), None) or (prefs.profiles[0] if prefs.profiles else None)
        if profile is None:
            raise WorkbenchError('尚未配置模型连接，请先在「设置 → 模型」中添加模型后再启动分阶段装配。')
        raw_sheets = data.get('assemblySheets') if isinstance(data.get('assemblySheets'), list) else []
        hint = str(data.get('assemblyName') or '').strip()[:64]
        asm_notes = str(data.get('notes') or '').strip()[:2000]
        resume = bool(data.get('resume'))
        return run_staged_assembly(
            parts_dir,
            profile,
            effort,
            output_dir=output_dir,
            assembly_sheets=raw_sheets,
            assembly_name_hint=hint,
            notes=asm_notes,
            resume=resume,
            cancel=stop,
            event=lambda label, detail='': emit('progress', label=label, detail=str(detail)[:1600]),
        )
    if action in {'assembly-validate', 'assembly-build'}:
        from assembly_schema import compile_assembly_manifest

        base_dir = path_attribute(data, 'baseDir', optional=True)
        manifest_file = path_attribute(data, 'file', optional=True)
        raw_manifest = data.get('manifest')
        if manifest_file is not None:
            if not manifest_file.is_file() or manifest_file.stat().st_size > 1_000_000:
                raise WorkbenchError('装配清单 JSON 文件不存在或超出 1 MB 限制。')
            try:
                raw_manifest = json.loads(manifest_file.read_text(encoding='utf-8-sig'))
            except (OSError, ValueError) as exc:
                raise WorkbenchError(f'无法解析装配清单 JSON：{exc}') from exc
            if base_dir is None:
                base_dir = manifest_file.parent
        check_files = data.get('checkFiles', True) is not False
        compiled, summary = compile_assembly_manifest(raw_manifest, base_dir=base_dir, check_files=check_files)
        if action == 'assembly-validate':
            return {'valid': True, 'summary': summary, 'compiled': compiled}
        from native_assembly import make_assembly

        output_dir = path_attribute(data, 'output')
        return make_assembly(compiled, output_dir, base_dir=base_dir,
                             event=lambda label, detail='': emit('progress', label=label, detail=str(detail)[:1600]))
    if action == 'photo-preview':
        selected, jpeg = read_drawing_photo(path_attribute(data, 'file'))
        return {'size': selected['image_size_px'], 'image': pdf_image(jpeg)}
    if action == 'clipboard-files':
        import win32clipboard
        from win32con import CF_HDROP

        try:
            win32clipboard.OpenClipboard()
            try:
                return list(win32clipboard.GetClipboardData(CF_HDROP))[:13] if win32clipboard.IsClipboardFormatAvailable(CF_HDROP) else []
            finally:
                win32clipboard.CloseClipboard()
        except win32clipboard.error:
            return []
    if action == 'chat':
        return chat_action(data)
    if action == 'chat-compact':
        return compact_action(data)
    if action == 'extract-text':
        from attachment_text import extract
        return extract(path_attribute(data, 'file'))
    if action == 'run':
        return run_job(data)
    raise WorkbenchError('不支持该工作台操作。')


def main():
    if len(sys.argv) == 4 and sys.argv[1] in {'--cad-read', '--cad-execute'}:
        action = read_worker if sys.argv[1] == '--cad-read' else execute_worker
        action(Path(sys.argv[2]), Path(sys.argv[3]))
        return
    if sys.argv[1:] != ['--desktop-request']:
        raise SystemExit(2)
    sys.stdout.reconfigure(encoding='utf8')
    try:
        raw = sys.stdin.buffer.read(4_000_001)
        if not 0 < len(raw) <= 4_000_000:
            raise WorkbenchError('任务请求过大或没有内容。')
        emit('result', value=request(json.loads(raw)))
    except (WorkbenchError, OSError, ValueError, TypeError) as error:
        emit('error', message=str(error) if isinstance(error, WorkbenchError) else '无法读取工作台请求或本地文件。')
    except Exception as error:
        emit('error', message=f'工作台执行失败（{type(error).__name__}）。')


if __name__ == '__main__':
    main()
