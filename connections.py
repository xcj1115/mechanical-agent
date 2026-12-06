from __future__ import annotations

from dataclasses import asdict, dataclass
import base64
import http.client
import json
import os
from pathlib import Path
import socket
import time
import uuid
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import win32crypt

import api_wire


def settings_path():
    root = os.environ.get('MECH_AGENT_PROFILE_DIR')
    return (Path(root) if root else Path(os.environ['LOCALAPPDATA']) / 'CadWorkbench') / 'settings.json'


EFFORT_ORDER = ('off', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'on')
# Wire protocols for reasoning effort. Each lists every level the protocol can express;
# a model may narrow this list in its metadata.
REASONING_LEVELS = {
    'none': (),
    'compatible': ('low', 'medium', 'high'),
    'compatible_xhigh': ('low', 'medium', 'high', 'xhigh'),
    'openai': ('off', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'),
    'deepseek': ('off', 'low', 'high', 'max'),
    'openrouter': ('off', 'minimal', 'low', 'medium', 'high', 'xhigh'),
    'qwen': ('off', 'low', 'medium', 'high'),
    'thinking_toggle': ('off', 'on'),
    'anthropic': ('off', 'low', 'medium', 'high', 'max'),
    'gemini': ('off', 'low', 'medium', 'high', 'max'),
}
REASONING_MODES = {'auto', *REASONING_LEVELS}
QWEN_BUDGET = {'low': 4096, 'medium': 16384, 'high': 32768}
ANTHROPIC_BUDGET = {'low': 4096, 'medium': 10000, 'high': 24000, 'max': 48000}
API_PROTOCOLS = ('openai-chat', 'openai-responses', 'anthropic', 'gemini')
GEMINI_BUDGET = {'off': 0, 'low': 1024, 'medium': 8192, 'high': 24576, 'max': 32768}
META_KEYS = {'label', 'context', 'maxOutput', 'vision', 'defaultEffort', 'levels'}

# Reference values used when a model has no saved metadata. Matching is by ID prefix, longest first.
KNOWN_MODELS = (
    ('deepseek-v4', {'context': 1_000_000, 'maxOutput': 256_000}),
    ('deepseek-flash', {'context': 1_000_000, 'maxOutput': 256_000, 'vision': True}),
    ('deepseek-reasoner', {'context': 128_000, 'maxOutput': 64_000}),
    ('deepseek-chat', {'context': 128_000, 'maxOutput': 8_000}),
    ('deepseek', {'context': 128_000, 'maxOutput': 8_000}),
    ('gpt-5', {'context': 400_000, 'maxOutput': 128_000, 'vision': True}),
    ('gpt-4.1', {'context': 1_000_000, 'maxOutput': 32_768, 'vision': True}),
    ('gpt-4o', {'context': 128_000, 'maxOutput': 16_384, 'vision': True}),
    ('gpt-oss', {'context': 131_072, 'maxOutput': 32_768}),
    ('o4-mini', {'context': 200_000, 'maxOutput': 100_000, 'vision': True}),
    ('o3', {'context': 200_000, 'maxOutput': 100_000, 'vision': True}),
    ('o1', {'context': 200_000, 'maxOutput': 100_000, 'vision': True}),
    ('claude', {'context': 200_000, 'maxOutput': 64_000, 'vision': True}),
    ('gemini', {'context': 1_048_576, 'maxOutput': 65_536, 'vision': True}),
    ('qwen3-vl', {'context': 262_144, 'maxOutput': 32_768, 'vision': True}),
    ('qwen-vl', {'context': 131_072, 'maxOutput': 8_192, 'vision': True}),
    ('qwen3-max', {'context': 262_144, 'maxOutput': 65_536}),
    ('qwen3', {'context': 131_072, 'maxOutput': 32_768}),
    ('qwen-plus', {'context': 1_000_000, 'maxOutput': 32_768}),
    ('qwen-max', {'context': 131_072, 'maxOutput': 8_192}),
    ('qwen', {'context': 131_072, 'maxOutput': 8_192}),
    ('qwq', {'context': 131_072, 'maxOutput': 8_192}),
    ('glm-4.5v', {'context': 65_536, 'maxOutput': 16_384, 'vision': True}),
    ('glm-4.6', {'context': 200_000, 'maxOutput': 128_000}),
    ('glm', {'context': 128_000, 'maxOutput': 96_000}),
    ('kimi-k2', {'context': 262_144, 'maxOutput': 32_768}),
    ('moonshot', {'context': 131_072, 'maxOutput': 8_192}),
    ('doubao-seed', {'context': 262_144, 'maxOutput': 32_768, 'vision': True}),
    ('doubao', {'context': 131_072, 'maxOutput': 16_384}),
    ('grok', {'context': 256_000, 'maxOutput': 32_768}),
)


class WorkbenchError(Exception):
    pass


class IncompleteModelReply(WorkbenchError):
    """A provider returned no usable final content."""


class ModelTimeoutError(WorkbenchError):
    """A model call exceeded its allotted time budget."""


def save_json(path: Path, value: object) -> None:
    temporary = path.with_name(f'.{path.name}.{uuid.uuid4().hex}.tmp')
    try:
        temporary.write_text(
            json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8'
        )
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def chat_endpoint(base_url: str) -> str:
    try:
        url = urlsplit(base_url.strip())
        url.port
    except ValueError as exc:
        raise WorkbenchError('API 地址格式不正确。') from exc
    if (
        url.scheme not in {'http', 'https'} or not url.hostname or url.username is not None
        or url.password is not None or url.query or url.fragment
        or any(c.isspace() or ord(c) < 32 for c in base_url.strip())
    ):
        raise WorkbenchError('请填写 HTTP 或 HTTPS 地址，密钥请填在 API Key 一栏。')
    path = url.path.rstrip('/') or '/v1'
    if not path.endswith('/chat/completions'):
        path += '/chat/completions'
    return urlunsplit((url.scheme, url.netloc, path, '', ''))


@dataclass(frozen=True)
class Profile:
    id: str
    name: str
    base_url: str
    model: str
    secret: str = ''
    reasoning: str = 'auto'
    meta: str = ''  # JSON object with user-set model details; kept as text so the profile stays hashable.
    api: str = 'openai-chat'  # Wire protocol: OpenAI Chat Completions, OpenAI Responses, Anthropic Messages or Gemini.

    @property
    def details(self) -> dict:
        try:
            value = json.loads(self.meta) if self.meta else {}
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}

    def api_key(self) -> str:
        if not self.secret:
            return ''
        try:
            return win32crypt.CryptUnprotectData(base64.b64decode(self.secret), None, None, None, 1)[1].decode('utf-8')
        except Exception as exc:
            raise WorkbenchError('当前 Windows 用户无法读取此 API Key，请重新填写。') from exc


def _host(profile: Profile) -> str:
    try:
        return (urlsplit(chat_endpoint(profile.base_url)).hostname or '').lower()
    except WorkbenchError:
        return ''


def _openai_levels(model: str) -> tuple[str, ...]:
    """Reasoning levels published for OpenAI-style model families; empty for non-reasoning models."""
    name = model.lower().rsplit('/', 1)[-1]
    if name.startswith(('o1', 'o3', 'o4', 'gpt-oss')):
        return ('low', 'medium', 'high')
    if name.startswith('gpt-5'):
        version = name[5:].lstrip('.-')
        minor = int(version.split('-')[0].split('.')[0]) if version[:1].isdigit() else 0
        if 'chat' in name:
            return ()
        if minor >= 2 or 'codex-max' in name:
            return ('off', 'low', 'medium', 'high', 'xhigh')
        if minor == 1:
            return ('off', 'low', 'medium', 'high')
        return ('minimal', 'low', 'medium', 'high')
    if name.startswith(('gemini-2.5', 'gemini-3')):
        return ('off', 'low', 'medium', 'high')
    if name.startswith('grok-3-mini'):
        return ('low', 'high')
    return ()


def detect_reasoning(profile: Profile) -> tuple[str, tuple[str, ...]]:
    """Infer the effort protocol and levels from the API host and model ID."""
    host = _host(profile)
    model = profile.model.lower()
    name = model.rsplit('/', 1)[-1]
    if profile.api == 'anthropic':
        legacy = name.startswith(('claude-3-5', 'claude-3-haiku', 'claude-3-opus', 'claude-3-sonnet', 'claude-2', 'claude-instant'))
        return 'anthropic', () if legacy else REASONING_LEVELS['anthropic']
    if profile.api == 'gemini':
        if name.startswith(('gemini-2.5-pro', 'gemini-3')):
            return 'gemini', ('low', 'medium', 'high', 'max')
        return 'gemini', REASONING_LEVELS['gemini'] if name.startswith('gemini-2.5') else ()
    if profile.api == 'openai-responses':
        return 'openai', _openai_levels(model)
    if host == 'api.deepseek.com':
        return 'deepseek', REASONING_LEVELS['deepseek']
    if host.endswith('openrouter.ai'):
        return 'openrouter', ('off', 'minimal', 'low', 'medium', 'high')
    if host.endswith('anthropic.com') and name.startswith('claude'):
        return 'anthropic', REASONING_LEVELS['anthropic']
    if host.startswith('dashscope') or host.endswith('siliconflow.cn') or host.endswith('siliconflow.com'):
        if name.startswith(('qwen3', 'qwq', 'qwen-plus', 'qwen-turbo', 'qwen-flash', 'deepseek-v3.1', 'deepseek-v3.2', 'glm-4.5', 'glm-4.6')):
            return 'qwen', REASONING_LEVELS['qwen']
        return 'none', ()
    if host in {'open.bigmodel.cn', 'api.z.ai'} or host.endswith('volces.com'):
        if name.startswith(('glm-4.5', 'glm-4.6', 'glm-4.7', 'glm-5', 'doubao-seed', 'deepseek-v3')):
            return 'thinking_toggle', REASONING_LEVELS['thinking_toggle']
        return 'none', ()
    levels = _openai_levels(model)
    if levels:
        return 'openai', levels
    return 'none', ()


def reasoning_kind(profile: Profile) -> str:
    if profile.api in {'anthropic', 'gemini'}:
        return profile.api
    if profile.api == 'openai-responses':
        return profile.reasoning if profile.reasoning in {'none', 'openai'} else 'openai'
    if profile.reasoning != 'auto':
        return profile.reasoning
    return detect_reasoning(profile)[0]


def reasoning_options(profile: Profile) -> tuple[str, ...]:
    kind = reasoning_kind(profile)
    allowed = REASONING_LEVELS[kind]
    chosen = profile.details.get('levels')
    if isinstance(chosen, list) and chosen:
        return tuple(level for level in allowed if level in chosen)
    if profile.reasoning == 'auto' or profile.api in {'anthropic', 'gemini'} or (profile.api == 'openai-responses' and profile.reasoning != 'openai'):
        return detect_reasoning(profile)[1] if kind != 'none' else ()
    return allowed


def is_buchuo_vision_alias(profile: Profile) -> bool:
    return (profile.api == 'openai-chat' and profile.model in {'glm-5.3-flash', 'glm-5.4', 'deepseek-v4.1-flash'}
            and _host(profile) in {'api.buchuo.cloud', 'api.buchuo.xyz'})


def model_details(profile: Profile) -> dict:
    """Saved details merged over model family and verified gateway references."""
    name = profile.model.lower().rsplit('/', 1)[-1]
    reference = next((dict(values) for prefix, values in KNOWN_MODELS if name.startswith(prefix)), {})
    if is_buchuo_vision_alias(profile):
        reference['vision'] = True
    saved = profile.details
    merged = {**reference, **{k: v for k, v in saved.items() if k in META_KEYS and v not in (None, '')}}
    merged.setdefault('vision', False)
    merged['reference'] = sorted(set(reference) - set(k for k in saved if saved[k] not in (None, '')))
    return merged


def resolve_effort(profile: Profile, effort: str) -> str:
    if effort == 'default':
        preferred = profile.details.get('defaultEffort')
        if isinstance(preferred, str) and preferred in reasoning_options(profile):
            return preferred
    return effort


def reasoning_parameters(profile: Profile, effort: str) -> dict:
    effort = resolve_effort(profile, effort)
    if effort == 'default':
        return {}
    if effort not in reasoning_options(profile):
        raise WorkbenchError(f'模型 {profile.model} 不支持所选思考强度。请改用默认强度或修改模型能力。')
    kind = reasoning_kind(profile)
    if kind == 'deepseek':
        if effort == 'off':
            return {'thinking': {'type': 'disabled'}}
        return {'thinking': {'type': 'enabled'}, 'reasoning_effort': effort}
    if kind == 'openrouter':
        return {'reasoning': {'enabled': False}} if effort == 'off' else {'reasoning': {'effort': effort}}
    if kind == 'qwen':
        if effort == 'off':
            return {'enable_thinking': False}
        return {'enable_thinking': True, 'thinking_budget': QWEN_BUDGET[effort]}
    if kind == 'thinking_toggle':
        return {'thinking': {'type': 'disabled' if effort == 'off' else 'enabled'}}
    if kind == 'anthropic':
        if effort == 'off':
            return {'thinking': {'type': 'disabled'}}
        return {'thinking': {'type': 'enabled', 'budget_tokens': ANTHROPIC_BUDGET[effort]}}
    return {'reasoning_effort': 'none' if effort == 'off' else effort}


def make_profile(profile_id: str, name: str, base_url: str, model: str, key: str, old_key: str) -> Profile:
    if not name.strip() or not model.strip():
        raise WorkbenchError('请填写连接名称和模型 ID。')
    endpoint = chat_endpoint(base_url)
    key = key.strip()
    if key and (not key.isascii() or any(ord(c) < 33 or ord(c) > 126 for c in key)):
        raise WorkbenchError('API Key 含有空格或无效字符。')
    if key or old_key:
        url = urlsplit(endpoint)
        if url.scheme == 'http' and url.hostname not in {'localhost', '127.0.0.1', '::1'}:
            raise WorkbenchError('带 API Key 的远程地址请使用 HTTPS。本机回环地址可使用 HTTP。')
    secret = base64.b64encode(win32crypt.CryptProtectData(key.encode(), None, None, None, None, 1)).decode() if key else old_key
    return Profile(profile_id or uuid.uuid4().hex, name.strip(), base_url.strip(), model.strip(), secret)


def route_model_id(selection):
    return selection.get('modelId', '') if isinstance(selection, dict) else selection


def remove_route_models(routes, removed):
    return {module: {stage: selection for stage, selection in route.items()
                     if route_model_id(selection) not in removed}
            for module, route in routes.items()}


class Settings:
    def __init__(self, path: Path | None = None):
        self.path = path or Path(os.environ['LOCALAPPDATA']) / 'CadWorkbench' / 'settings.json'
        self.profiles: list[Profile] = []
        self.routes: dict[str, dict[str, str | dict]] = {}
        self.provider_groups: dict[str, dict] = {}
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding='utf-8'))
                reasoning = data.get('model_reasoning', {})
                if not isinstance(reasoning, dict) or any(
                    not isinstance(mode, str) or mode not in REASONING_MODES for mode in reasoning.values()
                ):
                    raise ValueError('model_reasoning')
                apis = data.get('model_api', {})
                if not isinstance(apis, dict) or any(value not in API_PROTOCOLS for value in apis.values()):
                    raise ValueError('model_api')
                meta = data.get('model_meta', {})
                if not isinstance(meta, dict) or any(not isinstance(value, dict) for value in meta.values()):
                    raise ValueError('model_meta')
                self.profiles = [Profile(**item, reasoning=reasoning.get(item['id'], 'auto'),
                                         meta=json.dumps(meta[item['id']], ensure_ascii=False) if meta.get(item['id']) else '',
                                         api=apis.get(item['id'], 'openai-chat'))
                                 for item in data['profiles']]
                self.routes = data.get('routes', {})
                self.provider_groups = data.get('provider_groups', {})
                if not isinstance(self.provider_groups, dict):
                    raise ValueError('provider_groups')
                if not isinstance(self.routes, dict) or any(
                    not isinstance(route, dict) or any(
                        not isinstance(selection, str) and (
                            not isinstance(selection, dict) or set(selection) != {'modelId', 'effort'}
                            or not isinstance(selection['modelId'], str) or not isinstance(selection['effort'], str)
                        ) for selection in route.values()
                    ) for route in self.routes.values()
                ):
                    raise ValueError('routes')
            except (OSError, ValueError, TypeError, KeyError) as exc:
                raise WorkbenchError(f'配置文件无法读取。请检查或备份 {self.path} 后重新启动。') from exc

    def commit(self, profiles: list[Profile], routes: dict[str, dict[str, str | dict]], groups=None) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if groups is None:
            groups = self.provider_groups
        active = {p.id for p in profiles}
        groups = {ident: {**group, 'members': members} for ident, group in groups.items()
                  if (members := [i for i in group['members'] if i in active])}
        # Keep the original profile schema readable by earlier desktop versions.
        saved = [{k: v for k, v in asdict(p).items() if k not in {'reasoning', 'meta', 'api'}} for p in profiles]
        apis = {p.id: p.api for p in profiles if p.api != 'openai-chat'}
        reasoning = {p.id: p.reasoning for p in profiles if p.reasoning != 'auto'}
        meta = {p.id: p.details for p in profiles if p.details}
        save_json(self.path, {'profiles': saved, 'routes': routes, 'provider_groups': groups,
                              **({'model_reasoning': reasoning} if reasoning else {}),
                              **({'model_meta': meta} if meta else {}),
                              **({'model_api': apis} if apis else {})})
        self.profiles = profiles
        self.routes = routes
        self.provider_groups = groups

    def put_profile(self, profile: Profile) -> None:
        if any(p.id != profile.id and p.name.casefold() == profile.name.casefold() for p in self.profiles):
            raise WorkbenchError('已有同名连接，请更换连接名称。')
        profiles = [profile if p.id == profile.id else p for p in self.profiles]
        if not any(p.id == profile.id for p in profiles):
            profiles.append(profile)
        # A legacy single-model editor can change a connection independently.
        groups = {ident: {**group, 'members': [i for i in group['members'] if i != profile.id]}
                  for ident, group in self.provider_groups.items()}
        self.commit(profiles, self.routes, groups)

    def remove_profile(self, profile_id: str) -> None:
        routes = remove_route_models(self.routes, {profile_id})
        self.commit([p for p in self.profiles if p.id != profile_id], routes)


class BlockRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise WorkbenchError('API 返回重定向，请填写最终地址。')


def _request_headers(profile: Profile, endpoint: str, payload, accept='application/json', *, prompt_caching: bool = False):
    key = profile.api_key()
    headers = {'Accept': accept}
    if payload is not None:
        headers['Content-Type'] = 'application/json'
    if key:
        url = urlsplit(endpoint)
        if url.scheme != 'https' and url.hostname not in {'localhost', '127.0.0.1', '::1'}:
            raise WorkbenchError('带 API Key 的远程地址请使用 HTTPS。')
    headers.update(api_wire.auth_headers(profile.api, key, prompt_caching=prompt_caching))
    return headers, key


def _http_failure(exc: HTTPError, listing: bool) -> WorkbenchError:
    guidance = {
        400: '检查模型 ID、请求格式、API 协议及模型是否支持输入类型或思考强度。',
        401: '检查 API Key。', 403: '检查密钥权限和模型授权。',
        404: ('接口不提供模型目录，可手动添加模型 ID。' if listing else '检查 API 地址、API 协议或模型 ID。'),
        429: '检查接口额度或频率限制。',
    }
    exc.close()
    return WorkbenchError(f'接口返回 HTTP {exc.code}。{guidance.get(exc.code, "请检查接口状态后重试。")}')


def api_json(profile: Profile, endpoint: str, payload=None, timeout: int = 50):
    headers, key = _request_headers(profile, endpoint, payload)
    data = json.dumps(payload, ensure_ascii=False).encode('utf-8') if payload is not None else None
    request = Request(endpoint, data=data, headers=headers)
    limit = 4 * 1024 * 1024
    try:
        with build_opener(BlockRedirect()).open(request, timeout=timeout) as response:
            body = response.read(limit + 1)
    except HTTPError as exc:
        raise _http_failure(exc, payload is None) from None
    except (socket.timeout, TimeoutError) as exc:
        raise WorkbenchError('模型请求超时。') from exc
    except (URLError, OSError, http.client.HTTPException) as exc:
        raise WorkbenchError('无法连接模型接口，请检查地址、证书或网络。') from exc
    if len(body) > limit:
        raise WorkbenchError('模型返回超过 4 MB。')
    try:
        return json.loads(body), key
    except (ValueError, TypeError) as exc:
        raise WorkbenchError('API 未返回有效的 JSON 数据。') from exc


def models_endpoint(profile: Profile) -> str:
    chat_endpoint(profile.base_url)  # validates the address
    return api_wire.models_url(profile.api, profile.base_url)


def complete(profile: Profile, messages: list[dict], timeout: int = 50, *, effort: str = 'default',
             cache_key: str | None = None) -> str:
    keepalive_stream = (is_buchuo_vision_alias(profile)
                        and resolve_effort(profile, effort) in {'medium', 'high', 'xhigh', 'max'})
    kwargs = {'effort': effort, 'timeout': timeout, 'stream': keepalive_stream, 'retry_transient': True}
    if cache_key:
        kwargs['cache_key'] = cache_key
    result = chat_completion(profile, messages, **kwargs)
    if result['finish'] == 'length':
        raise IncompleteModelReply('模型输出达到长度限制。请缩小输入范围或更换模型。')
    return result['content']

def normalize_usage(raw) -> dict:
    """Map provider usage fields to input/output/reasoning/cached token counts."""
    if not isinstance(raw, dict):
        return {}
    def number(*values):
        return next((int(v) for v in values if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0), None)
    output_details = raw.get('completion_tokens_details') if isinstance(raw.get('completion_tokens_details'), dict) else {}
    input_details = raw.get('prompt_tokens_details') if isinstance(raw.get('prompt_tokens_details'), dict) else {}
    alt_input_details = raw.get('input_tokens_details') if isinstance(raw.get('input_tokens_details'), dict) else {}
    usage = {'input': number(raw.get('prompt_tokens'), raw.get('input_tokens')),
             'output': number(raw.get('completion_tokens'), raw.get('output_tokens')),
             'reasoning': number(output_details.get('reasoning_tokens'), raw.get('reasoning_tokens')),
             'cached': number(raw.get('prompt_cache_hit_tokens'), input_details.get('cached_tokens'),
                              alt_input_details.get('cached_tokens'), raw.get('cache_read_input_tokens'),
                              raw.get('cached_tokens'))}
    return {k: v for k, v in usage.items() if v is not None}


MAX_STREAM_CHARS = 400_000


def chat_completion(profile: Profile, messages: list[dict], *, effort: str = 'default', timeout: int = 110,
                    stream: bool = True, on_delta=None, max_tokens: int | None = None, tools=None,
                    retry_transient: bool | None = None, cache_key: str | None = None,
                    cache_control: bool | None = None) -> dict:
    """Run one chat request in the provider's protocol, streaming deltas when the endpoint sends events."""
    allow_retry = (not stream) if retry_transient is None else bool(retry_transient)
    if tools and profile.api != 'openai-chat':
        tools = None  # Tool calling is implemented for OpenAI Chat Completions only.
    chat_endpoint(profile.base_url)  # validates the address
    level = resolve_effort(profile, effort)
    openai_params = reasoning_parameters(profile, effort) if profile.api == 'openai-chat' else {}
    if profile.api != 'openai-chat' and level != 'default' and level not in reasoning_options(profile):
        raise WorkbenchError(f'模型 {profile.model} 不支持所选思考强度。请改用默认强度或修改模型能力。')
    if profile.api == 'anthropic' and not max_tokens:
        max_tokens = model_details(profile).get('maxOutput') or 8192
    use_anthropic_cache = (
        profile.api == 'anthropic'
        and (cache_control is True or (cache_control is None and _host(profile) not in {'', 'localhost', '127.0.0.1', '::1'}))
    )
    endpoint = api_wire.chat_url(profile.api, profile.base_url, profile.model, stream)
    payload = api_wire.build_payload(profile.api, profile.model, messages, stream=stream, effort=level,
                                     kind=reasoning_kind(profile), max_tokens=max_tokens, openai_params=openai_params,
                                     budgets={'anthropic': ANTHROPIC_BUDGET, 'gemini': GEMINI_BUDGET}, tools=tools,
                                     cache_key=cache_key, cache_control=use_anthropic_cache)
    headers, key = _request_headers(profile, endpoint, payload, 'text/event-stream, application/json' if stream else 'application/json',
                                    prompt_caching=use_anthropic_cache)
    hide = (lambda text: text.replace(key, '[已隐藏]')) if key else (lambda text: text)
    request = Request(endpoint, data=json.dumps(payload, ensure_ascii=False).encode('utf-8'), headers=headers)
    started = time.monotonic()
    deadline = started + timeout
    content, reasoning, usage, calls = [], [], {}, {}
    state = {'finish': None, 'model': None, 'first': None, 'size': 0, 'flushed': started, 'pending': ['', '']}

    def flush(force=False):
        text, thought = state['pending']
        if on_delta and (text or thought) and (force or time.monotonic() - state['flushed'] >= 0.08):
            on_delta(hide(text), hide(thought))
            state['pending'] = ['', '']
            state['flushed'] = time.monotonic()

    def accept(event):
        nonlocal usage
        if event.get('error'):
            raise WorkbenchError(f'接口返回错误：{hide(event["error"])[:300]}')
        for piece, thought in event['pieces']:
            if not (piece or thought):
                continue
            state['first'] = state['first'] or time.monotonic()
            state['size'] += len(piece) + len(thought)
            if state['size'] > MAX_STREAM_CHARS:
                raise WorkbenchError('模型回复过长，已停止接收。请缩小问题范围。')
            content.append(piece); reasoning.append(thought)
            state['pending'][0] += piece; state['pending'][1] += thought
            flush()
        for part in event.get('tool_calls') or []:
            call = calls.setdefault(part['index'], {'id': None, 'name': '', 'arguments': ''})
            call['id'] = call['id'] or part.get('id')
            call['name'] = call['name'] or part.get('name') or ''
            call['arguments'] += part.get('arguments') or ''
            state['first'] = state['first'] or time.monotonic()
        if event.get('usage'):
            usage = {**usage, **{k: v for k, v in event['usage'].items() if v is not None}}
        state['model'] = state['model'] or event.get('model')
        state['finish'] = event.get('finish') or state['finish']

    for attempt in range(3):
        remaining = deadline - time.monotonic()
        if remaining <= 1:
            raise ModelTimeoutError('模型请求超时。')
        try:
            with build_opener(BlockRedirect()).open(request, timeout=min(remaining, 150) if stream else remaining) as response:
                kind = (response.headers.get('Content-Type') or '').lower()
                if 'text/event-stream' not in kind:
                    body = response.read(4 * 1024 * 1024 + 1)
                    if len(body) > 4 * 1024 * 1024:
                        raise WorkbenchError('模型返回超过 4 MB。')
                    try:
                        result = api_wire.parse_full(profile.api, json.loads(body))
                    except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
                        raise WorkbenchError('接口返回的格式与所选 API 协议不符。请检查 API 协议设置。') from exc
                    accept({'pieces': [(result['content'] or '', result['reasoning'] or '')], 'usage': result['usage'],
                            'finish': result['finish'], 'model': result['model'], 'tool_calls': result.get('tool_calls')})
                else:
                    for raw in response:
                        if time.monotonic() > deadline:
                            raise ModelTimeoutError('模型响应超时，请重试。')
                        line = raw.decode('utf-8', 'replace').strip()
                        if not line.startswith('data:'):
                            continue
                        data = line[5:].strip()
                        if data == '[DONE]':
                            break
                        try:
                            chunk = json.loads(data)
                        except ValueError:
                            continue
                        if isinstance(chunk, dict):
                            accept(api_wire.parse_event(profile.api, chunk))
            break
        except HTTPError as exc:
            if allow_retry and exc.code in {429, 502, 503, 504} and not state['size'] and attempt < 2:
                retry_after = exc.headers.get('Retry-After') if exc.headers else None
                try:
                    delay = float(retry_after) if retry_after is not None else 3.0 * (attempt + 1)
                except ValueError:
                    delay = 3.0 * (attempt + 1)
                delay = min(max(delay, 1.5), 8.0)
                exc.close()
                if time.monotonic() + delay < deadline - 2:
                    time.sleep(delay)
                    continue
            raise _http_failure(exc, False) from None
        except (socket.timeout, TimeoutError) as exc:
            raise ModelTimeoutError('模型请求超时。') from exc
        except (http.client.RemoteDisconnected, ConnectionResetError, ConnectionAbortedError) as exc:
            if allow_retry and not state['size'] and attempt < 1:
                delay = 2.0
                if time.monotonic() + delay < deadline - 5:
                    time.sleep(delay)
                    continue
            raise WorkbenchError('与模型接口的连接中断。') from exc
        except (URLError, http.client.HTTPException) as exc:
            raise WorkbenchError('无法连接模型接口，请检查地址、证书或网络。') from exc
        except OSError as exc:
            raise WorkbenchError('与模型接口的连接中断。') from exc
    flush(True)
    text, thought = hide(''.join(content)), hide(''.join(reasoning))
    tool_calls = [{'id': call['id'] or f'call_{index}', 'name': call['name'], 'arguments': hide(call['arguments'])}
                  for index, call in sorted(calls.items()) if call['name']]
    if not text.strip() and not tool_calls:
        raise IncompleteModelReply('模型输出达到长度限制，未生成正文。' if state['finish'] == 'length' else '模型返回空内容。')
    norm_usage = normalize_usage(usage)
    try:
        import prompt_cache
        prompt_cache.record_usage(profile, norm_usage)
    except Exception:
        pass
    return {'content': text, 'reasoning': thought, 'tool_calls': tool_calls, 'usage': norm_usage, 'finish': state['finish'],
            'model': state['model'] if isinstance(state['model'], str) else profile.model,
            'duration': round(time.monotonic() - started, 3),
            'ttft': round(state['first'] - started, 3) if state['first'] else None}
