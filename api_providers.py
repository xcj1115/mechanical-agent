"""Provider catalogs backed by the model IDs already used by desktop task routing."""
from __future__ import annotations

from dataclasses import dataclass, replace
import json
import re
from uuid import uuid4

from urllib.parse import urlsplit

from connections import (API_PROTOCOLS, META_KEYS, REASONING_LEVELS, REASONING_MODES, Profile, Settings, WorkbenchError, api_json,
                         chat_endpoint, detect_reasoning, make_profile, model_details, models_endpoint, reasoning_kind,
                         reasoning_options, remove_route_models)
import api_wire

# Preset vendors offered in the editor; 'custom' is any compatible gateway.
KINDS = {'custom', 'deepseek', 'openai', 'anthropic', 'gemini', 'qwen', 'zhipu', 'moonshot', 'doubao', 'siliconflow',
         'openrouter', 'xai', 'ollama'}
PROVIDER_ID = re.compile(r'[a-z][a-z0-9-]{0,63}')
MAX_MODELS = 32


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    kind: str
    profiles: tuple[Profile, ...]

    @property
    def connection(self):
        return self.profiles[0]

    def public(self):
        return {'id': self.id, 'name': self.name, 'kind': self.kind, 'api': self.connection.api,
                'base_url': self.connection.base_url, 'hasKey': bool(self.connection.secret),
                'models': [model_public(p) for p in self.profiles]}

    def stored(self):
        return {'name': self.name, 'kind': self.kind, 'members': [p.id for p in self.profiles]}


def model_public(profile: Profile) -> dict:
    detected, detected_levels = detect_reasoning(profile)
    return {'id': profile.id, 'model': profile.model, 'reasoning': profile.reasoning, 'meta': profile.details,
            'details': model_details(profile), 'reasoningKind': reasoning_kind(profile),
            'reasoningOptions': list(reasoning_options(profile)),
            'detected': {'kind': detected, 'levels': list(detected_levels)}}


def clean_meta(raw, kind: str) -> dict:
    """Validate user-entered model details from the provider editor."""
    if raw in (None, ''):
        return {}
    if not isinstance(raw, dict) or not set(raw) <= META_KEYS:
        raise WorkbenchError('模型详情格式无效。')
    meta = {}
    label = raw.get('label', '')
    if label:
        if not isinstance(label, str) or len(label) > 80 or any(ord(c) < 32 for c in label):
            raise WorkbenchError('模型显示名称最多 80 个字符。')
        meta['label'] = label.strip()
    for key, ceiling in (('context', 10_000_000), ('maxOutput', 2_000_000)):
        value = raw.get(key)
        if value in (None, ''):
            continue
        if not isinstance(value, int) or isinstance(value, bool) or not 1_000 <= value <= ceiling:
            raise WorkbenchError('上下文窗口和最大输出请填写 1K 以上的有效 token 数。')
        meta[key] = value
    if raw.get('vision') is not None:
        if not isinstance(raw['vision'], bool):
            raise WorkbenchError('请检查模型是否支持图片。')
        meta['vision'] = raw['vision']
    allowed = REASONING_LEVELS.get(kind, ())
    levels = raw.get('levels')
    if levels not in (None, []):
        if not isinstance(levels, list) or any(level not in allowed for level in levels):
            raise WorkbenchError('所选思考档位不属于该协议。')
        meta['levels'] = [level for level in allowed if level in levels]
    preferred = raw.get('defaultEffort', '')
    if preferred and preferred != 'default':
        if preferred not in (meta.get('levels') or allowed):
            raise WorkbenchError('默认思考强度须是该模型可用的档位。')
        meta['defaultEffort'] = preferred
    return {k: v for k, v in meta.items() if v not in ('', None)}


def provider_index(settings: Settings) -> dict[str, Provider]:
    profiles = {p.id: p for p in settings.profiles}
    assigned = set()
    providers = {}
    for ident, meta in settings.provider_groups.items():
        if (not PROVIDER_ID.fullmatch(ident) or not isinstance(meta, dict)
                or not isinstance(meta.get('name'), str) or not meta['name'].strip()
                or meta.get('kind') not in KINDS or not isinstance(meta.get('members'), list)
                or not meta['members'] or any(not isinstance(i, str) for i in meta['members'])):
            raise WorkbenchError('供应商设置无法读取，请检查配置文件。')
        ids = meta['members']
        if len(set(ids)) != len(ids) or assigned.intersection(ids) or not set(ids) <= profiles.keys():
            raise WorkbenchError('供应商的模型目录不完整，请检查配置文件。')
        group = tuple(profiles[i] for i in ids)
        if len({(p.base_url, p.secret, p.api) for p in group}) != 1 or len({p.model for p in group}) != len(group):
            raise WorkbenchError('同一供应商的地址、凭据或模型目录不一致。')
        providers[ident] = Provider(ident, meta['name'], meta['kind'], group)
        assigned.update(ids)
    for profile in settings.profiles:
        if profile.id not in assigned:
            # Old installs saved one connection per model; keep each account and route intact.
            alias = f'legacy-{profile.id}'
            if not PROVIDER_ID.fullmatch(alias) or alias in providers:
                raise WorkbenchError('旧连接与供应商 ID 冲突，请检查配置文件。')
            providers[alias] = Provider(alias, profile.name, 'custom', (profile,))
    return providers


def field(data, key, limit, *, required=False):
    value = data.get(key, '')
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise WorkbenchError(f'请检查 {key} 的长度或字符。')
    value = value.strip()
    if required and not value:
        raise WorkbenchError(f'请填写 {key}。')
    return value


def valid_model(value):
    return (isinstance(value, str) and 0 < len(value) <= 180
            and not any(c.isspace() or not c.isprintable() for c in value))


def api_protocol(data, previous=None):
    value = data.get('api') or (previous.api if previous else 'openai-chat')
    if value not in API_PROTOCOLS:
        raise WorkbenchError('请选择支持的 API 协议。')
    return value


def configured_connection(data, model, previous=None, name='模型目录'):
    base_url = field(data, 'base_url', 2048, required=True)
    key = field(data, 'key', 4096)
    saved = previous.secret if previous and data.get('clearKey') is not True else ''
    if saved and not key and chat_endpoint(base_url) != chat_endpoint(previous.base_url):
        raise WorkbenchError('API 地址已更改。请重新输入密钥，或勾选清除原密钥。')
    return replace(make_profile('', name, base_url, model, key, saved), api=api_protocol(data, previous))


def commit_provider(settings, provider, previous):
    replaced = {p.id for p in previous.profiles} if previous else set()
    new_profiles = provider.profiles if provider else ()
    new_by_id = {p.id: p for p in new_profiles}
    removed = replaced - new_by_id.keys()
    profiles = [new_by_id.get(p.id, p) for p in settings.profiles if p.id not in removed]
    old_ids = {p.id for p in settings.profiles}
    profiles.extend(p for p in new_profiles if p.id not in old_ids)
    routes = remove_route_models(settings.routes, removed)
    groups = dict(settings.provider_groups)
    if previous:
        groups.pop(previous.id, None)
    if provider:
        groups[provider.id] = provider.stored()
    settings.commit(profiles, routes, groups)


def provider_action(action, data, settings):
    index = provider_index(settings)
    current = field(data, 'current', 64)
    previous = index.get(current)
    if current and not previous:
        raise WorkbenchError('供应商已变更，请刷新设置后再试。')
    if action == 'providers-delete':
        if not previous:
            raise WorkbenchError('请选择需要删除的供应商。')
        commit_provider(settings, None, previous)
        return {}
    if action == 'providers-discover':
        connection = configured_connection(data, 'catalog', previous.connection if previous else None)
        response, key = api_json(connection, models_endpoint(connection), timeout=22)
        rows = api_wire.parse_models(connection.api, response)
        if not rows:
            raise WorkbenchError('接口未返回兼容的模型目录，可手动添加模型 ID。')
        models = set()
        details = {}
        for row in rows:
            ident = row.get('id')
            if valid_model(ident) and not (key and (ident == key or (len(key) >= 8 and key in ident))):
                models.add(ident)
                # OpenRouter, Gemini, LiteLLM and several gateways publish context and output limits with the catalog.
                info = {k: v for k, v in row.items() if k in {'context', 'maxOutput'} and isinstance(v, int) and 1_000 <= v <= 10_000_000}
                if isinstance(row.get('vision'), bool):
                    info['vision'] = row['vision']
                if info:
                    details[ident] = info
        ordered = sorted(models, key=lambda ident: (ident.casefold(), ident))[:400]
        return {'discovered': ordered, 'details': {ident: details[ident] for ident in ordered if ident in details},
                'truncated': len(models) > 400}
    # ID and display name are optional: generate a stable ID and fall back to the vendor or host name.
    ident = field(data, 'provider_id', 64) or (previous.id if previous else f'api-{uuid4().hex[:8]}')
    kind = field(data, 'kind', 16) or 'custom'
    host = urlsplit(field(data, 'base_url', 2048)).hostname or '自定义接口'
    name = field(data, 'name', 80) or (previous.name if previous else field(data, 'preset_name', 80) or host)
    if (not PROVIDER_ID.fullmatch(ident) or kind not in KINDS or (previous and ident != previous.id)
            or (not previous and ident.startswith('legacy-'))):
        raise WorkbenchError('供应商 ID 须以小写字母开头，只能包含小写字母、数字或连字符。')
    if not previous and ident in index:
        raise WorkbenchError('此供应商 ID 已存在，请更换一个 ID。')
    models = data.get('models')
    if (not isinstance(models, list) or not 1 <= len(models) <= MAX_MODELS
            or any(not valid_model(model) for model in models) or len(models) != len(set(models))):
        raise WorkbenchError('请添加 1–32 个不同的模型 ID，ID 中不能有空格。')
    base = configured_connection(data, models[0], previous.connection if previous else None, name)
    modes = data.get('model_reasoning', {})
    if not isinstance(modes, dict) or not modes.keys() <= set(models) or any(
        not isinstance(value, str) or value not in REASONING_MODES for value in modes.values()
    ):
        raise WorkbenchError('请检查模型的思考强度协议。')
    old = {p.model: p for p in previous.profiles} if previous else {}
    metas = data.get('model_meta', {})
    if not isinstance(metas, dict) or not metas.keys() <= set(models):
        raise WorkbenchError('请检查模型详情。')
    profiles = []
    for model in models:
        profile = replace(base, id=old[model].id if model in old else uuid4().hex, model=model,
                          reasoning=modes.get(model, old[model].reasoning if model in old else 'auto'),
                          name=name if len(models) == 1 else f'{name} · {model}',
                          meta=old[model].meta if model in old and model not in metas else '')
        if model in metas:
            meta = clean_meta(metas[model], reasoning_kind(profile))
            profile = replace(profile, meta=json.dumps(meta, ensure_ascii=False) if meta else '')
        profiles.append(profile)
    commit_provider(settings, Provider(ident, name, kind, tuple(profiles)), previous)
    return {'selectedProvider': ident}
