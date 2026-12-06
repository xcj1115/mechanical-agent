"""Prompt KV-cache architecture, prefix warmup registry, append-only session manager, and cache telemetry.

Design goals:
1. Keep one immutable, high-signal engineering system manual (`SHARED_CAD_MANUAL`) shared across
   PDF sheet indexing (`pdf_sheet_index.py`), 6-stage workflows (`workflows.py`), and specialized
   vision recognizers (`shaft_photo.visual_json`).
2. Respect provider-specific KV-cache mechanics:
   - Gateways that strip `role: "system"` (e.g. `buchuo.cloud` aliases `glm-5.3-flash`, `glm-5.4`,
     `deepseek-v4.1-flash`) fold the shared manual into a warmed `[user, assistant]` handshake so
     all parallel branches and subsequent turns hit 90%+ prefix KV-cache.
   - Standard providers (`openai-chat`, `openai-responses`, `anthropic`, `gemini`, DeepSeek, Qwen,
     BigModel) keep the manual in `role: "system"`, with Anthropic `cache_control: {"type": "ephemeral"}`
     breakpoints and OpenAI Responses `prompt_cache_key`.
3. Never resend images or re-serialize growing `previous_stages` in multi-turn sessions; place the
   canonical image bytes FIRST in the per-document anchor turn and append every subsequent stage,
   verification, specialized vision call, or retry strictly append-only.
4. Track exact `input` / `cached` / `output` / `reasoning` token accounting per task and batch.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import threading
import time
from urllib.parse import urlsplit

import connections
from connections import Profile, is_buchuo_vision_alias

# ---------------------------------------------------------------------------
# Unified immutable engineering manual (~2,000 tokens of real GB/T + CAD rules)
# Shared across pdf_sheet_index, workflows (cad_to_sw & sw_to_cad), and visual_json
# so warming it once serves the entire batch & every downstream modeling stage.
# ---------------------------------------------------------------------------
SHARED_CAD_MANUAL = """【Mechanical Agent 机械制图、装配识读与原生 CAD 建模统一工程规范 v1】

一、核心工程原则与零编造准则
1. 本工作台使用当前连接的 SolidWorks 与 AutoCAD 进行原生工程建模与出图，所有几何尺寸、公差、配合、倒角、圆角、螺纹、粗糙度、材料与标准件代号均须严格忠实于原始图纸、三维模型或源证据 JSON，严禁凭视觉像素比例估算或编造图面未标注的尺寸、条款号或序号。
2. 默认长度单位为毫米（mm）、角度单位为度（°）。仅当图面显式标注非毫米单位或存在单位冲突时，将单位列为待确认/待补证项；练习图、赛题拆分单图或简化 DXF 缺少标题栏、比例、投影法符号或显式“单位：mm”文字且无冲突时，按毫米名义尺寸继续推进，不得无故阻塞。
3. 严格区分：图面原始标注值（公称尺寸与公差代号）、显示覆盖值、矢量/模型实测几何值以及待确认值。矢量或图像定位仅用于轮廓配准、拓扑对齐、顺序确认与错误复核，建模驱动尺寸必须取自图面公称标注。
4. 涉及国标时遵循现行通用机械制图与紧固件体系：图样画法与视图剖视（GB/T 4458.1）、图线（GB/T 4457.4）、尺寸注法（GB/T 4458.4）、极限与配合（GB/T 1800）、未注公差（GB/T 1804）、几何公差（GB/T 1182/1184）、表面结构（GB/T 131）、平键键槽（GB/T 1095/1096）、圆柱销（GB/T 119）、内六角螺钉（GB/T 70）、开槽紧定螺钉（GB/T 75）、六角螺母（GB/T 6170）、平垫圈（GB/T 97.1）。不得编造不存在的具体条款编号。

二、图纸页自动分类与总装明细表（BOM）提取规范
1. 页面类型 `sheet_type` 仅允许以下四个枚举值：
   - `cover_instructions`：赛题说明、考试须知、封面、任务要求、提交规范或纯文字页；
   - `assembly_drawing`：包含多个零件装配关系、指引线序号、配合代号与明细表（BOM）的总装图或部件装配图；
   - `part_drawing`：单个机械零件的工程图（含单视图全剖、双视图或多视图零件图、局部放大图、移出断面图）；
   - `unknown`：纯印章页、空白页或无法辨识任何工程信息的异常页。
2. 标题栏与序号读取：准确提取零件序号 `item_no`（字符串如 `"1"`、`"6"`、`"19"`）、图号 `drawing_no`（如 `"WJ-01"`）、零件/装配体名称 `title`、比例 `scale`（如 `"1:1"`、`"1:2"`）。图面未标注则填 `null`。
3. 总装图明细表 `bom` 逐行抄录，每项包含 `item`、`drawing_or_std`、`name`、`material`、`qty`、`is_standard`：
   - 凡代号含 `GB/T`、`GB`、`ISO`、`DIN` 或明确属于标准紧固件（螺钉、螺栓、螺母、垫圈、圆柱销/圆锥销、平键、挡圈、滚动轴承等）一律设 `is_standard: true`；
   - 专用加工件（箱体、尾架体、端盖、轴套、衬套、手轮、手柄、螺杆、顶尖、专用垫圈等带专用图号者）设 `is_standard: false`。
4. 总装图装配关系 `assembly_relations` 须提取总体包络尺寸（总长、总高、中心高、底座宽度）、关键配合代号（如 `Ø62 H8/h7`、`Ø30 H7/f7`、`Ø12 H7/js6`）及相邻零件轴孔/销孔/螺纹接口关系，供并行子智能体交叉校核印刷勘误。

三、零件分类与多视图几何读图规范（图纸建模 `cad_to_sw`）
1. 视图识别与线型分离：中心线（点画线）、尺寸界线、尺寸线、剖面线（45°细实线）与图框属于辅助细线，绝不进入实体轮廓；粗实线表示可见轮廓与剖切实体边界，虚线表示不可见隐藏结构。
2. 贯穿与盲孔证据判定：
   - 孔标注明确写有“通孔”“贯穿”“THRU”，或在轴向全剖视图中孔壁粗实线连通零件左右/上下两端面，即构成充分贯穿证据，不得以缺少额外视图为由误判缺证据；
   - 盲孔、阶梯沉孔、螺纹底孔必须沿尺寸界线核对实际深度与总厚/总长关系，区分螺纹有效深度与光孔底孔深度；
   - 若仅有轴测图且只看到孔口、无任何深度或贯穿说明，则列为待补证，阻止生成猜测实体。
3. 典型机械零件族读图要点：
   - 回转轴/螺杆/顶尖/心轴类（`turned_shaft`）：以左端面与主轴线交点为原点，沿轴向从左到右逐段建立闭合尺寸链（外径、锥度/尖锥角、退刀槽宽×深、外螺纹规格及长度、端面倒角、轴肩圆角）；横向销孔注明轴向站位与宿主轴径；键槽按移出断面或局部视图读取槽宽 `b` 与最远侧至槽底距 `d-t1`（轴）或 `d+t2`（轮毂）。
   - 轴套/套筒/带缺口衬套类（`sleeve` / `notched_bushing`）：分别读取外轮廓各阶梯段与内孔各阶梯段（含内螺纹与退刀槽），确保内外轮廓同轴且壁厚合理；偏心圆弧缺口须核对偏心圆心坐标、半径与贯穿切除方向。
   - 端盖/法兰盘类（`flanged_cover`）：结合全剖主视图与端视图核对法兰外径、总长、各阶梯外圆与内孔、螺栓分度圆直径、均布螺栓孔数量与通孔径、沉孔直径×深度及端面倒角圆角。
   - 手轮类（`handwheel`）：核对轮缘内外径与总宽、轮毂外径与长度、中心孔与键槽（按 GB/T 1095 区分槽宽与 `d+t2`）、倾斜轮辐数量/截面直径及轮缘手柄安装螺纹孔。
   - 球头倾斜手柄类（`lever_handle`）：核对球头直径 `SØ`、削平高度（须严格小于球径）、中心孔径、倾斜锥杆角度与长度、锥杆两端直径、端球 `SR`、横向销孔直径及杆-球过渡圆角；若原图印刷存在几何自相矛盾（如中心孔径接近或大于削平弦径）须显式指出并结合装配接口提示核实。
   - 尾架体/箱体支架类（`tailstock_body`）：以套筒左端面 `x=0`、底座底面 `y=0`、套筒轴线 `z=0` 建立统一基准系，逐项读取底座长宽高与底面导向槽、套筒内外径与中心高、立板壁厚与拱形空腔、夹紧凸台内外径及切缝、端面与底面各组螺纹安装孔坐标与规格。
   - 圆环/平垫圈/隔套类（`plain_ring` / `disc`）：核对外径、内径与厚度三要素及端面倒角，确认同轴通孔与单视图对称轴关系。

四、模型出图规范（`sw_to_cad`）
1. 证据来源于 SolidWorks 原生读取的特征树、模型包围盒、实测内孔与外圆圆柱段、装配层级统计与视图投影。圆柱轴分量按 `(X, Y, Z)` 对应编号 `0, 1, 2`。
2. 轴区间仅证明单圆柱段两个圆边端点，整件贯穿须对比实体两端范围；装配体零件总件数不得由截取样本推断。
3. 工程图方案阶段须明确主视图投射方向、必要剖视图（全剖/半剖/局部剖）与移出断面、纸幅（A4/A3）与主比例试排方案、尺寸归组与不重复标注原则；未执行的 CAD 实际回读与重开复测统一单列为待实测项（`requires_cad_check`），不得声称已在 CAD 中完成验证。

五、六阶段工作流、阶段核验与返修纪律
1. 工作流按固定阶段顺序推进，每轮调用均基于同一份已锁定的图纸/模型源证据追加上下文；历史已验收的阶段结果已保留在前序对话中，后续阶段只需聚焦本阶段目标与增量交付，避免冗长重复。
2. 阶段核验状态严格限定为：
   - `pass`：当前阶段交付完整、证据闭环、无阻断性冲突（尚未执行的下游 CAD 实测记录在 `detail` 中即可判 `pass`）；
   - `rework`：现有证据足以修正的方案缺陷、漏项或格式偏差，须指定最早责任阶段 `return_to` 及明确修正动作；
   - `missing_evidence`：源图纸本身缺失关键外形/孔深/贯穿依据、纯印章/封面无零件图或存在不可解几何冲突；只要任意一项为 `missing_evidence`，`return_to` 必须为 `null`。
3. 最终验收清单 `acceptance` 仅允许 `requires_cad_check`、`missing_evidence`、`conflict`、`not_applicable` 四种状态，方案阶段不得提前输出通过。

六、输出格式强约束
1. 除普通工作台自由对话外，所有识页、阶段分析、阶段核验与专项识图回复都必须严格输出单个可解析的合法 JSON 对象，从 `{` 开始、以 `}` 结束，不输出多余解释文字、思考过程或冗余代码块。
2. 必须严格匹配当前轮次要求的根字段集合与字段类型，不得缺键、不得擅自新增未约定键名，证据引用 `evidence_ids` 仅可填写源证据中明确存在的 ID 或空数组 `[]`。"""

WARMUP_SUFFIX = '\n\n请仅回复 OK 确认已载入上述 Mechanical Agent 共享工程规范。'

LOCAL_HOSTS = {'localhost', '127.0.0.1', '::1'}
WARMUP_TTL_SECONDS = 240.0  # Stay safely inside 5-minute provider KV-cache TTL

_WARMUP_LOCK = threading.Lock()
_WARMUP_KEY_LOCKS: dict[tuple, threading.Lock] = {}
_WARMUP_CACHE: dict[tuple, tuple[float, list[dict]]] = {}  # key -> (monotonic_ts, prefix_messages)

_TLS = threading.local()


def _profile_host(profile: Profile) -> str:
    try:
        return (urlsplit(profile.base_url.strip()).hostname or '').lower()
    except ValueError:
        return ''


def should_use_prefix_cache(profile: Profile, *, complete_fn=None, chat_fn=None) -> bool:
    """Enable prefix KV-cache for all real remote endpoints while preserving local mock tests."""
    override = os.environ.get('MECH_AGENT_PREFIX_CACHE', '').strip().lower()
    if override in {'0', 'false', 'off', 'no'}:
        return False
    if override in {'1', 'true', 'on', 'yes'}:
        return True
    if complete_fn is not None and complete_fn is not connections.complete:
        return False
    if chat_fn is not None and chat_fn is not connections.chat_completion:
        return False
    host = _profile_host(profile)
    if not host or host in LOCAL_HOSTS or host.endswith('.invalid') or host.endswith('.local'):
        return False
    return True


def prefix_cache_key(profile: Profile, namespace: str = 'cad') -> str:
    """Deterministic OpenAI Responses prompt_cache_key derived from profile + namespace."""
    digest = hashlib.sha256(f'{namespace}:{profile.model}:{SHARED_CAD_MANUAL[:120]}'.encode('utf-8')).hexdigest()[:16]
    return f'mech-agent-{namespace}-{digest}'


def manual_hash(text: str = SHARED_CAD_MANUAL) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]


def ensure_prefix_warmed(profile: Profile, manual: str = SHARED_CAD_MANUAL, *,
                         cancel: threading.Event | None = None) -> list[dict]:
    """Ensure the shared manual KV-cache prefix is warm on the provider and return the exact prefix messages.

    - On `buchuo.cloud` (`is_buchuo_vision_alias`), the gateway drops `role: 'system'`, so we warm a
      `[user(manual + WARMUP_SUFFIX)]` leaf once per TTL and return `[user(...), assistant(reply)]`.
      Every parallel worker & every multi-turn stage then branches off that exact KV prefix!
    - On standard providers (`openai-chat`, `openai-responses`, `anthropic`, `gemini`, DeepSeek, Qwen,
      BigModel), we warm `[system(manual), user('请仅回复 OK。')]` once per TTL and return
      `[{'role': 'system', 'content': manual}]`.
    """
    if cancel and cancel.is_set():
        raise connections.WorkbenchError('任务已停止。')

    buchuo = is_buchuo_vision_alias(profile)
    key = (profile.id, profile.model, profile.api, manual_hash(manual), buchuo)
    now = time.monotonic()

    with _WARMUP_LOCK:
        cached = _WARMUP_CACHE.get(key)
        if cached and (now - cached[0]) < WARMUP_TTL_SECONDS:
            return [dict(m) for m in cached[1]]
        key_lock = _WARMUP_KEY_LOCKS.setdefault(key, threading.Lock())

    with key_lock:
        now = time.monotonic()
        with _WARMUP_LOCK:
            cached = _WARMUP_CACHE.get(key)
            if cached and (now - cached[0]) < WARMUP_TTL_SECONDS:
                return [dict(m) for m in cached[1]]

        if cancel and cancel.is_set():
            raise connections.WorkbenchError('任务已停止。')

        levels = connections.reasoning_options(profile)
        warm_effort = 'off' if 'off' in levels else 'low' if 'low' in levels else 'default'

        if buchuo:
            warm_user = {'role': 'user', 'content': manual + WARMUP_SUFFIX}
            try:
                res = connections.chat_completion(
                    profile, [warm_user], effort=warm_effort, timeout=45, stream=False,
                    max_tokens=16, retry_transient=True, cache_key=prefix_cache_key(profile),
                )
                reply_text = (res.get('content') or 'OK').strip() or 'OK'
            except Exception:
                reply_text = 'OK'
            prefix = [warm_user, {'role': 'assistant', 'content': reply_text}]
        else:
            sys_msg = {'role': 'system', 'content': manual}
            try:
                connections.chat_completion(
                    profile, [sys_msg, {'role': 'user', 'content': '请仅回复 OK。'}],
                    effort=warm_effort, timeout=45, stream=False, max_tokens=16,
                    retry_transient=True, cache_key=prefix_cache_key(profile),
                )
            except Exception:
                pass
            prefix = [sys_msg]

        with _WARMUP_LOCK:
            _WARMUP_CACHE[key] = (time.monotonic(), prefix)
        return [dict(m) for m in prefix]


def clear_warmup_cache() -> None:
    """Clear in-memory warmup state (primarily for tests)."""
    with _WARMUP_LOCK:
        _WARMUP_CACHE.clear()


# ---------------------------------------------------------------------------
# Thread-local / hierarchical usage & cache hit rate telemetry
# ---------------------------------------------------------------------------
@dataclass
class CacheTracker:
    calls: int = 0
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    local_hits: int = 0
    by_model: dict[str, dict] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def record(self, model: str, usage: dict | None) -> None:
        if not isinstance(usage, dict):
            return
        inp = int(usage.get('input') or 0)
        cached = int(usage.get('cached') or 0)
        out = int(usage.get('output') or 0)
        reason = int(usage.get('reasoning') or 0)
        if not (inp or cached or out or reason):
            return
        with self._lock:
            self.calls += 1
            self.input_tokens += inp
            self.cached_tokens += cached
            self.output_tokens += out
            self.reasoning_tokens += reason
            row = self.by_model.setdefault(model or 'unknown', {'calls': 0, 'input': 0, 'cached': 0, 'output': 0, 'reasoning': 0})
            row['calls'] += 1
            row['input'] += inp
            row['cached'] += cached
            row['output'] += out
            row['reasoning'] += reason

    def record_local_hit(self, count: int = 1) -> None:
        with self._lock:
            self.local_hits += int(count)

    def merge(self, other: 'CacheTracker | dict | None') -> None:
        if other is None:
            return
        snap = other.snapshot() if isinstance(other, CacheTracker) else other
        if not isinstance(snap, dict):
            return
        with self._lock:
            self.calls += int(snap.get('calls') or 0)
            self.input_tokens += int(snap.get('input_tokens') or 0)
            self.cached_tokens += int(snap.get('cached_tokens') or 0)
            self.output_tokens += int(snap.get('output_tokens') or 0)
            self.reasoning_tokens += int(snap.get('reasoning_tokens') or 0)
            self.local_hits += int(snap.get('local_hits') or 0)
            for model, row in (snap.get('by_model') or {}).items():
                if not isinstance(row, dict):
                    continue
                dst = self.by_model.setdefault(model, {'calls': 0, 'input': 0, 'cached': 0, 'output': 0, 'reasoning': 0})
                for k in ('calls', 'input', 'cached', 'output', 'reasoning'):
                    dst[k] += int(row.get(k) or 0)

    def snapshot(self) -> dict:
        with self._lock:
            hit_rate = round(100.0 * self.cached_tokens / self.input_tokens, 1) if self.input_tokens > 0 else 0.0
            models = {}
            for model, row in self.by_model.items():
                m_rate = round(100.0 * row['cached'] / row['input'], 1) if row['input'] > 0 else 0.0
                models[model] = {**row, 'hit_rate_pct': m_rate}
            return {
                'calls': self.calls,
                'input_tokens': self.input_tokens,
                'cached_tokens': self.cached_tokens,
                'output_tokens': self.output_tokens,
                'reasoning_tokens': self.reasoning_tokens,
                'hit_rate_pct': hit_rate,
                'local_hits': self.local_hits,
                'by_model': models,
            }


def _tracker_stack() -> list[CacheTracker]:
    stack = getattr(_TLS, 'trackers', None)
    if stack is None:
        stack = []
        _TLS.trackers = stack
    return stack


@contextmanager
def track_usage(tracker: CacheTracker | None = None):
    """Push a CacheTracker onto the current thread's telemetry stack."""
    active = tracker or CacheTracker()
    stack = _tracker_stack()
    stack.append(active)
    try:
        yield active
    finally:
        stack.pop()


def record_usage(profile: Profile | None, usage: dict | None) -> None:
    """Called automatically by connections.chat_completion on every finished request."""
    stack = getattr(_TLS, 'trackers', None)
    if not stack or not usage:
        return
    model = profile.model if profile is not None else 'unknown'
    for tracker in stack:
        tracker.record(model, usage)


# ---------------------------------------------------------------------------
# Append-only multi-turn PrefixSession (per part / document)
# ---------------------------------------------------------------------------
class PrefixSession:
    """Maintains an append-only conversation prefix per (profile, document) to maximize KV-cache hits.

    Structure for a given profile branch:
      [warmed_shared_manual_prefix...]
      [user: (canonical_image_first?, static_source_anchor + first_task)]
      [assistant: reply_1]
      [user: second_task]             <-- 93%–98% KV-cache hit!
      [assistant: reply_2]
      [user: third_task]              <-- 95%–99% KV-cache hit!
      ...
    """

    def __init__(self, *, module: str, source_anchor: str, picture_url: str | None = None,
                 full_page_size: tuple[int, int] | None = None, manual: str = SHARED_CAD_MANUAL):
        self.module = module
        self.source_anchor = source_anchor
        self.picture_url = picture_url
        self.full_page_size = full_page_size
        self.manual = manual
        self._branches: dict[tuple, list[dict]] = {}
        self._anchored: set[tuple] = set()

    def _branch_key(self, profile: Profile) -> tuple:
        return (profile.id, profile.model, profile.api)

    def ensure_branch(self, profile: Profile, *, cancel: threading.Event | None = None) -> list[dict]:
        key = self._branch_key(profile)
        if key not in self._branches:
            self._branches[key] = ensure_prefix_warmed(profile, self.manual, cancel=cancel)
        return self._branches[key]

    def is_anchored(self, profile: Profile) -> bool:
        return self._branch_key(profile) in self._anchored

    def build_turn_messages(self, profile: Profile, prompt_text: str, *,
                            extra_image_url: str | None = None,
                            fallback_context: str = '',
                            cancel: threading.Event | None = None) -> tuple[list[dict], dict]:
        """Build the full message list for the next append-only turn without mutating committed history.

        Returns `(full_messages, user_message)` so the caller can commit `(user_message, reply)` once
        the turn succeeds (or append retry turns cleanly without mutating the prefix!).
        """
        branch = self.ensure_branch(profile, cancel=cancel)
        key = self._branch_key(profile)

        if key not in self._anchored:
            # First call on this model branch: lock the canonical image FIRST, then static source anchor, then task!
            text_body = f'{self.source_anchor}\n\n'
            if fallback_context:
                text_body += f'{fallback_context}\n\n'
            text_body += prompt_text
            img = extra_image_url or self.picture_url
            if img:
                user_msg = {
                    'role': 'user',
                    'content': [
                        {'type': 'image_url', 'image_url': {'url': img}},
                        {'type': 'text', 'text': text_body},
                    ],
                }
            else:
                user_msg = {'role': 'user', 'content': text_body}
        else:
            # Subsequent turns on this branch: NEVER re-send the anchored image or source JSON!
            if extra_image_url and extra_image_url != self.picture_url:
                user_msg = {
                    'role': 'user',
                    'content': [
                        {'type': 'image_url', 'image_url': {'url': extra_image_url}},
                        {'type': 'text', 'text': prompt_text},
                    ],
                }
            else:
                user_msg = {'role': 'user', 'content': prompt_text}

        return [*branch, user_msg], user_msg

    def commit_turn(self, profile: Profile, user_msg: dict, assistant_reply: str) -> None:
        """Append a completed (user, assistant) exchange to the branch so future turns hit its KV-cache."""
        key = self._branch_key(profile)
        branch = self._branches.setdefault(key, [])
        branch.append(user_msg)
        branch.append({'role': 'assistant', 'content': assistant_reply})
        self._anchored.add(key)

    def commit_messages(self, profile: Profile, tail_messages: list[dict]) -> None:
        """Append an entire sequence of alternating user/assistant messages (e.g. after format retry)."""
        key = self._branch_key(profile)
        branch = self._branches.setdefault(key, [])
        branch.extend(tail_messages)
        self._anchored.add(key)


def active_session() -> PrefixSession | None:
    stack = getattr(_TLS, 'sessions', None)
    return stack[-1] if stack else None


@contextmanager
def session_scope(session: PrefixSession | None):
    """Bind a PrefixSession to the current thread so downstream visual_json calls reuse its KV-cache."""
    stack = getattr(_TLS, 'sessions', None)
    if stack is None:
        stack = []
        _TLS.sessions = stack
    stack.append(session)
    try:
        yield session
    finally:
        stack.pop()


# ---------------------------------------------------------------------------
# Local disk hash cache helpers (for pdf_sheet_index.py)
# ---------------------------------------------------------------------------
def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as fp:
        for chunk in iter(lambda: fp.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


def load_cached_sheet_rows(save_to: Path | None, targets: list[tuple[Path, int]], model: str) -> dict[tuple[str, int], dict]:
    """Load previously indexed OK rows from `图纸索引.json` matching `(file_sha256, page, model)`."""
    if save_to is None or not save_to.is_file():
        return {}
    try:
        saved = json.loads(save_to.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    if not isinstance(saved, dict):
        return {}
    meta = saved.get('cache_meta')
    if not isinstance(meta, dict) or meta.get('version') != 1 or meta.get('model') != model:
        return {}
    by_hash: dict[tuple[str, int], dict] = {}
    for row in saved.get('sheets') or []:
        if not isinstance(row, dict) or not row.get('ok'):
            continue
        sha = row.get('source_sha256')
        pg = row.get('page')
        if isinstance(sha, str) and len(sha) == 64 and isinstance(pg, int):
            by_hash[(sha, pg)] = row
    return by_hash
