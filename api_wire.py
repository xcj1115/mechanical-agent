"""Request and response formats for the supported model APIs.

The rest of the app speaks OpenAI-style messages; this module maps them to OpenAI Chat Completions,
OpenAI Responses, Anthropic Messages and Google Gemini, and maps replies back.
"""
from __future__ import annotations

from urllib.parse import quote, urlsplit, urlunsplit

ANTHROPIC_VERSION = '2023-06-01'


def _base(base_url: str) -> tuple[str, str, str]:
    url = urlsplit(base_url.strip())
    return url.scheme, url.netloc, url.path.rstrip('/')


def _join(scheme, netloc, path, query=''):
    return urlunsplit((scheme, netloc, path, query, ''))


def chat_url(api: str, base_url: str, model: str, stream: bool) -> str:
    scheme, netloc, path = _base(base_url)
    if api == 'openai-responses':
        path = (path.removesuffix('/chat/completions').removesuffix('/responses') or '/v1') + '/responses'
    elif api == 'anthropic':
        path = path.removesuffix('/messages')
        path = (path if path.endswith('/v1') else path + '/v1') + '/messages'
    elif api == 'gemini':
        path = path.split('/models')[0] if '/models' in path else path
        if not path.endswith(('/v1beta', '/v1')):
            path += '/v1beta'
        action = 'streamGenerateContent' if stream else 'generateContent'
        return _join(scheme, netloc, f'{path}/models/{quote(model, safe="-._")}:{action}', 'alt=sse' if stream else '')
    else:
        path = path or '/v1'
        if not path.endswith('/chat/completions'):
            path += '/chat/completions'
    return _join(scheme, netloc, path)


def models_url(api: str, base_url: str) -> str:
    scheme, netloc, path = _base(base_url)
    if api == 'anthropic':
        path = path.removesuffix('/messages')
        return _join(scheme, netloc, (path if path.endswith('/v1') else path + '/v1') + '/models', 'limit=1000')
    if api == 'gemini':
        path = path.split('/models')[0] if '/models' in path else path
        if not path.endswith(('/v1beta', '/v1')):
            path += '/v1beta'
        return _join(scheme, netloc, path + '/models', 'pageSize=1000')
    path = (path or '/v1').removesuffix('/chat/completions').removesuffix('/responses')
    return _join(scheme, netloc, path + '/models')


def auth_headers(api: str, key: str, *, prompt_caching: bool = False) -> dict:
    if api == 'anthropic':
        headers = {'anthropic-version': ANTHROPIC_VERSION}
        if prompt_caching:
            headers['anthropic-beta'] = 'prompt-caching-2024-07-31'
        if key:
            headers['x-api-key'] = key
        return headers
    if api == 'gemini':
        return {'x-goog-api-key': key} if key else {}
    return {'Authorization': f'Bearer {key}'} if key else {}


def _parts(content):
    """Split OpenAI-style content into text and (mime, base64) images."""
    if isinstance(content, str):
        return content, []
    text, images = [], []
    for part in content:
        if part.get('type') == 'text':
            text.append(part['text'])
        elif part.get('type') == 'image_url':
            url = part['image_url']['url']
            head, _, data = url.partition(',')
            images.append((head.removeprefix('data:').split(';')[0], data))
    return '\n'.join(text), images


def _anthropic_mark_ephemeral(message: dict) -> None:
    """Attach Anthropic ephemeral cache_control to the final content block of a message."""
    content = message.get('content')
    if isinstance(content, str):
        message['content'] = [{'type': 'text', 'text': content, 'cache_control': {'type': 'ephemeral'}}]
    elif isinstance(content, list) and content:
        last = dict(content[-1])
        last['cache_control'] = {'type': 'ephemeral'}
        message['content'] = [*content[:-1], last]


def build_payload(api: str, model: str, messages: list[dict], *, stream: bool, effort: str, kind: str,
                  max_tokens: int | None, openai_params: dict, budgets: dict, tools=None,
                  cache_key: str | None = None, cache_control: bool = False) -> dict:
    system = '\n\n'.join(_parts(m['content'])[0] for m in messages if m['role'] == 'system')
    turns = [m for m in messages if m['role'] != 'system']
    if api == 'openai-responses':
        items = []
        for m in turns:
            text, images = _parts(m['content'])
            if images:
                items.append({'role': m['role'], 'content': [
                    *({'type': 'input_image', 'image_url': f'data:{mime};base64,{data}'} for mime, data in images),
                    {'type': 'input_text', 'text': text},
                ]})
            else:
                items.append({'role': m['role'], 'content': text})
        payload = {'model': model, 'input': items, 'stream': stream, 'store': False}
        if cache_key:
            payload['prompt_cache_key'] = cache_key
        if system:
            payload['instructions'] = system
        if max_tokens:
            payload['max_output_tokens'] = max_tokens
        if effort != 'default':
            payload['reasoning'] = {'effort': 'none' if effort == 'off' else effort, **({} if effort == 'off' else {'summary': 'auto'})}
        return payload
    if api == 'anthropic':
        items = []
        for m in turns:
            text, images = _parts(m['content'])
            if images:
                items.append({'role': m['role'], 'content': [*({'type': 'image', 'source': {'type': 'base64', 'media_type': mime, 'data': data}}
                                                               for mime, data in images), {'type': 'text', 'text': text}]})
            else:
                items.append({'role': m['role'], 'content': text})
        if cache_control and items:
            # Mark the first user turn (image/source anchor) and the latest prior user turn for rolling KV-cache hits.
            user_indices = [i for i, item in enumerate(items) if item.get('role') == 'user']
            if len(user_indices) >= 2:
                _anthropic_mark_ephemeral(items[user_indices[0]])
                _anthropic_mark_ephemeral(items[user_indices[-2]])
            elif len(user_indices) == 1 and isinstance(items[user_indices[0]].get('content'), list):
                _anthropic_mark_ephemeral(items[user_indices[0]])
        budget = budgets['anthropic'].get(effort) if effort not in {'default', 'off'} else None
        payload = {'model': model, 'messages': items, 'stream': stream,
                   'max_tokens': max(max_tokens or 8192, (budget or 0) + 4096)}
        if system:
            if cache_control:
                payload['system'] = [{'type': 'text', 'text': system, 'cache_control': {'type': 'ephemeral'}}]
            else:
                payload['system'] = system
        if budget:
            payload['thinking'] = {'type': 'enabled', 'budget_tokens': budget}
        return payload
    if api == 'gemini':
        contents = []
        for m in turns:
            text, images = _parts(m['content'])
            parts = [{'text': text}, *({'inline_data': {'mime_type': mime, 'data': data}} for mime, data in images)]
            contents.append({'role': 'model' if m['role'] == 'assistant' else 'user', 'parts': parts})
        config = {}
        if max_tokens:
            config['maxOutputTokens'] = max_tokens
        if effort != 'default':
            config['thinkingConfig'] = {'thinkingBudget': budgets['gemini'][effort], 'includeThoughts': effort != 'off'}
        payload = {'contents': contents}
        if system:
            payload['systemInstruction'] = {'parts': [{'text': system}]}
        if config:
            payload['generationConfig'] = config
        return payload
    if tools:
        openai_params = {**openai_params, 'tools': tools, 'tool_choice': 'auto'}
    payload = {'model': model, 'messages': messages, 'stream': stream,
               **({'stream_options': {'include_usage': True}} if stream else {}),
               **({'max_tokens': max_tokens} if max_tokens else {}), **openai_params}
    return payload


def usage_fields(raw) -> dict:
    """Raw usage objects from any protocol, flattened for normalize_usage."""
    if not isinstance(raw, dict):
        return {}
    if 'promptTokenCount' in raw or 'candidatesTokenCount' in raw:
        return {'prompt_tokens': raw.get('promptTokenCount'),
                'completion_tokens': (raw.get('candidatesTokenCount') or 0) + (raw.get('thoughtsTokenCount') or 0),
                'reasoning_tokens': raw.get('thoughtsTokenCount'), 'prompt_cache_hit_tokens': raw.get('cachedContentTokenCount')}
    flat = dict(raw)
    if isinstance(raw.get('output_tokens_details'), dict):
        flat['reasoning_tokens'] = raw['output_tokens_details'].get('reasoning_tokens')
    if isinstance(raw.get('input_tokens_details'), dict):
        flat['prompt_cache_hit_tokens'] = raw['input_tokens_details'].get('cached_tokens')
    if isinstance(raw.get('prompt_tokens_details'), dict) and flat.get('prompt_cache_hit_tokens') is None:
        flat['prompt_cache_hit_tokens'] = raw['prompt_tokens_details'].get('cached_tokens')
    if raw.get('cache_read_input_tokens') is not None:
        flat['prompt_cache_hit_tokens'] = raw['cache_read_input_tokens']
        flat['input_tokens'] = (raw.get('input_tokens') or 0) + raw['cache_read_input_tokens'] + (raw.get('cache_creation_input_tokens') or 0)
    if flat.get('prompt_cache_hit_tokens') is None and raw.get('cached_tokens') is not None:
        flat['prompt_cache_hit_tokens'] = raw.get('cached_tokens')
    return flat


def parse_full(api: str, result: dict) -> dict:
    """Whole (non-streamed) reply -> text, reasoning, usage, finish, model."""
    text, thought, finish = [], [], None
    if api == 'openai-responses':
        for item in result.get('output') or []:
            if item.get('type') == 'message':
                text += [c.get('text', '') for c in item.get('content') or [] if c.get('type') == 'output_text']
            elif item.get('type') == 'reasoning':
                thought += [s.get('text', '') for s in item.get('summary') or []]
        finish = 'length' if result.get('status') == 'incomplete' else 'stop'
        return {'content': ''.join(text), 'reasoning': '\n'.join(thought), 'usage': usage_fields(result.get('usage')),
                'finish': finish, 'model': result.get('model')}
    if api == 'anthropic':
        for block in result.get('content') or []:
            if block.get('type') == 'text':
                text.append(block.get('text', ''))
            elif block.get('type') == 'thinking':
                thought.append(block.get('thinking', ''))
        finish = 'length' if result.get('stop_reason') == 'max_tokens' else 'stop'
        return {'content': ''.join(text), 'reasoning': ''.join(thought), 'usage': usage_fields(result.get('usage')),
                'finish': finish, 'model': result.get('model')}
    if api == 'gemini':
        event = parse_event(api, result)
        return {'content': ''.join(p for p, _ in event['pieces']), 'reasoning': ''.join(t for _, t in event['pieces']),
                'usage': event['usage'] or {}, 'finish': event['finish'], 'model': event['model']}
    choice = result['choices'][0]
    message = choice.get('message') or {}
    reasoning = next((message[k] for k in ('reasoning_content', 'reasoning') if isinstance(message.get(k), str)), '')
    calls = [{'index': i, 'id': call.get('id'), 'name': (call.get('function') or {}).get('name'),
              'arguments': (call.get('function') or {}).get('arguments') or ''}
             for i, call in enumerate(message.get('tool_calls') or []) if isinstance(call, dict)]
    return {'content': message.get('content') or '', 'reasoning': reasoning, 'usage': result.get('usage') or {},
            'finish': choice.get('finish_reason'), 'model': result.get('model'), 'tool_calls': calls}


def parse_event(api: str, chunk: dict) -> dict:
    """One streamed event -> text/reasoning pieces plus optional usage, finish, model and error."""
    out = {'pieces': [], 'usage': None, 'finish': None, 'model': None, 'error': None}
    if api == 'openai-responses':
        kind = chunk.get('type', '')
        if kind == 'response.output_text.delta':
            out['pieces'].append((chunk.get('delta', ''), ''))
        elif kind in {'response.reasoning_summary_text.delta', 'response.reasoning_text.delta'}:
            out['pieces'].append(('', chunk.get('delta', '')))
        elif kind in {'response.completed', 'response.incomplete'}:
            response = chunk.get('response') or {}
            out['usage'] = usage_fields(response.get('usage'))
            out['model'] = response.get('model')
            out['finish'] = 'length' if kind == 'response.incomplete' else 'stop'
        elif kind in {'error', 'response.failed'}:
            error = chunk.get('error') or (chunk.get('response') or {}).get('error') or {}
            out['error'] = str(error.get('message') or '接口返回错误。')
        return out
    if api == 'anthropic':
        kind = chunk.get('type', '')
        if kind == 'message_start':
            message = chunk.get('message') or {}
            out['model'] = message.get('model')
            out['usage'] = usage_fields(message.get('usage'))
        elif kind == 'content_block_delta':
            delta = chunk.get('delta') or {}
            if delta.get('type') == 'text_delta':
                out['pieces'].append((delta.get('text', ''), ''))
            elif delta.get('type') == 'thinking_delta':
                out['pieces'].append(('', delta.get('thinking', '')))
        elif kind == 'message_delta':
            if (chunk.get('delta') or {}).get('stop_reason'):
                out['finish'] = 'length' if chunk['delta']['stop_reason'] == 'max_tokens' else 'stop'
            out['usage'] = {'output_tokens': (chunk.get('usage') or {}).get('output_tokens')}
        elif kind == 'error':
            out['error'] = str((chunk.get('error') or {}).get('message') or '接口返回错误。')
        return out
    if api == 'gemini':
        if isinstance(chunk.get('error'), dict):
            out['error'] = str(chunk['error'].get('message') or '接口返回错误。')
            return out
        for candidate in chunk.get('candidates') or []:
            for part in (candidate.get('content') or {}).get('parts') or []:
                if isinstance(part.get('text'), str):
                    out['pieces'].append(('', part['text']) if part.get('thought') else (part['text'], ''))
            if candidate.get('finishReason'):
                out['finish'] = 'length' if candidate['finishReason'] == 'MAX_TOKENS' else 'stop'
        if chunk.get('usageMetadata'):
            out['usage'] = usage_fields(chunk['usageMetadata'])
        out['model'] = chunk.get('modelVersion')
        return out
    if isinstance(chunk.get('error'), dict):
        out['error'] = str(chunk['error'].get('message') or '接口返回错误。')
        return out
    out['model'] = chunk.get('model')
    if chunk.get('usage'):
        out['usage'] = chunk['usage']
    for choice in chunk.get('choices') or []:
        delta = choice.get('delta') if isinstance(choice.get('delta'), dict) else {}
        piece = delta.get('content') if isinstance(delta.get('content'), str) else ''
        thought = next((delta[k] for k in ('reasoning_content', 'reasoning') if isinstance(delta.get(k), str)), '')
        if piece or thought:
            out['pieces'].append((piece, thought))
        # Function calls arrive in fragments keyed by index; chat_completion joins them.
        for call in delta.get('tool_calls') or []:
            if isinstance(call, dict):
                function = call.get('function') or {}
                out.setdefault('tool_calls', []).append({'index': call.get('index', 0), 'id': call.get('id'),
                                                         'name': function.get('name'), 'arguments': function.get('arguments') or ''})
        if choice.get('finish_reason'):
            out['finish'] = choice['finish_reason']
    return out


def parse_models(api: str, response) -> list[dict]:
    """Model catalog rows -> [{id, context?, maxOutput?, vision?}]."""
    if not isinstance(response, dict):
        return []
    if api == 'gemini':
        rows = []
        for row in response.get('models') or []:
            if not isinstance(row, dict) or 'generateContent' not in (row.get('supportedGenerationMethods') or ['generateContent']):
                continue
            rows.append({'id': str(row.get('name', '')).removeprefix('models/'), 'context': row.get('inputTokenLimit'),
                         'maxOutput': row.get('outputTokenLimit')})
        return rows
    rows = response.get('data')
    if not isinstance(rows, list):
        return []
    result = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        info = {'id': row.get('id')}
        for target, names in (('context', ('context_length', 'context_window', 'max_context_length', 'max_input_tokens')),
                              ('maxOutput', ('max_completion_tokens', 'max_output_tokens', 'max_tokens'))):
            info[target] = next((row.get(n) for n in names if isinstance(row.get(n), int) and not isinstance(row.get(n), bool)), None)
        if info['maxOutput'] is None and isinstance(row.get('top_provider'), dict):
            info['maxOutput'] = row['top_provider'].get('max_completion_tokens')
        modality = row.get('architecture', {}).get('input_modalities') if isinstance(row.get('architecture'), dict) else None
        if isinstance(modality, list):
            info['vision'] = 'image' in modality
        result.append(info)
    return result
