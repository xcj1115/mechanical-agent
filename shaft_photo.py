"""Read and cross-check drawings of horizontal stepped shafts from image evidence."""
from copy import deepcopy
from io import BytesIO
import json
from math import asin, cos, pi, sin, sqrt
import re
import unicodedata

import numpy as np
from PIL import Image

from connections import WorkbenchError, chat_completion, model_details, reasoning_options
from pdf_input import pdf_image
import prompt_cache
from shaft_reconstruction import diameter_radii, feature_rows, require, shaft_part_plan, value

DIMENSIONS = """抄录这张水平阶梯轴的主视图标注，输出一个 JSON 对象 {"diameters":[],"axial":[],"overall":null}。
diameters 按实体台阶段从左到右原样抄直径文本，带直径符号和配合代号；同一公称直径出现两次就抄两次。忽略很窄的环槽、倒角和圆弧。
axial 是主视图下方所有横向尺寸的数字数组，不含总长。逐行查全，也抄录从中间轴肩跨越多个轴段到某端面的尺寸。
overall 是最下面从左端面至右端面的总长。
逐个看竖排文字，区分 30m6、32k7 一类标注中的数字和字母。数字读不清时写 null，禁止用像素测距离或编造数字。只返回 JSON。"""

DETAILS = """读图中的阶梯轴回转特征。仅返回 JSON，键为 grooves、blends、chamfers。没有对应标注返回空数组。
grooves 行为 {"width":毫米,"depth":毫米}，只数画出的环形退刀槽，注写宽×径向深；孤立的键槽横向定位数字不是环槽。
blends 行为 {"radius":毫米,"third":"left、middle 或 right"}，沿 R 引线确定圆角在轴总长的左、中、右哪三分之一；注意保留小数点。
chamfers 行为 {"end":"left 或 right","size":毫米,"angle":度}，读最外侧两个轴端的实际倒角标注。"""

SLOTS = """只抄录阶梯轴主视图键槽上方的标注。输出一个 JSON 对象，键为 slots、section_direction。
slots 每行为 {"section":"A一类单个字母","offset":毫米,"length":毫米}。从左到右沿槽两端圆头向上追踪引出线。
length 为槽两圆头最外端之间标出的全长。offset 为距对应轴肩很近的单独短尺寸，带标准尺寸箭头。
忽略粗糙度、小环槽的宽×深、轴颈直径以及轴段长度。不得使用左端到右端的轴段长度当 offset。
section_direction 写主视图中的移出断面箭头统一指向 "right" 或 "left"，无箭头或不一致则写 null。"""

SECTIONS = """读阶梯轴的移出断面图，忽略标题栏。仅输出 {"sections":[]}。
每个有键槽的断面返回 {"section":"A一类单个字母","width":毫米,"opposite_to_floor":毫米,"opening":"right 或 left"}。
先逐个找到标号及其下方的圆形断面，再读尺寸。一个断面对应一行，逐个核对行数，不得把两个断面合并或重复使用同一标号。
width 是矩形凹口两平行侧壁间的名义标注；opposite_to_floor 是圆最远侧外缘到矩形凹口平底的标注（并非槽深）。
公差上下偏差不计入名义数值。opening 是缺口在断面上实际开口侧。读不清的值给 null，禁止用像素量尺寸。"""


def runs(row, minimum=1):
    change = np.flatnonzero(np.diff(np.r_[False, row, False]))
    return [(int(a), int(b)) for a, b in zip(change[::2], change[1::2]) if b-a >= minimum]


def view_crops(jpeg):
    image = Image.open(BytesIO(jpeg)).convert('L')
    w, h = image.size
    dark = np.asarray(image) < 150
    margin = max(5, round(min(w,h)*.014))
    ink = dark.copy()
    ink[:, :margin] = ink[:, -margin:] = False
    ink[:margin, :] = ink[-margin:, :] = False
    gaps = runs(np.sum(ink, axis=1) < 2, max(7, round(h*.012)))
    gaps = [(a,b) for a,b in gaps if .34*h <= a < b <= .78*h]
    require(gaps, '未能分开轴主视图和移出断面，请提供两者之间有留白的清晰原图。')
    a, b = max(gaps, key=lambda row: row[1]-row[0])
    main = image.crop((margin, margin, w-margin, a+2))
    lower = image.crop((margin, b-2, w-margin, h-margin))
    return main, lower, ink[:a+2], {'main_crop_px': [margin, margin, w-margin, a+2],
                                   'section_crop_px': [margin, b-2, w-margin, h-margin]}


def image_url(image):
    if image.width < 1100:
        image = image.resize((image.width*2, image.height*2), Image.Resampling.LANCZOS)
    image.thumbnail((1360, 1020), Image.Resampling.LANCZOS)
    out = BytesIO()
    image.save(out, 'JPEG', quality=88, optimize=True)
    return pdf_image(out.getvalue())


def visual_json(picture, prompt, profile, alternatives, cancel, validate, *, attempts=None, purpose='',
                tries=None, max_tokens=1800):
    choices = [profile, *(p for p in alternatives if p.id != profile.id)]
    use_cache = prompt_cache.should_use_prefix_cache(profile, chat_fn=chat_completion)
    if not use_cache:
        picture_url = image_url(picture)
        last = None
        count = tries if tries is not None else (4 if len(choices) >= 2 else 3)
        sequence = [choices[i % len(choices)] for i in range(count)]
        for prof in sequence:
            if cancel.is_set():
                raise WorkbenchError('任务已停止。')
            levels = reasoning_options(prof)
            effort = 'off' if 'off' in levels else 'low' if 'low' in levels else 'default'
            try:
                repair = f'\n上一次识读未通过，请回到图面逐项复读。校验结果：{last}' if isinstance(last, WorkbenchError) else ''
                reply = chat_completion(prof, [{'role': 'user', 'content': [
                    {'type': 'text', 'text': prompt + repair}, {'type': 'image_url', 'image_url': {'url': picture_url}}]}],
                    effort=effort, timeout=75, stream=False, max_tokens=max_tokens)
                content = reply['content'].strip()
                fence = re.fullmatch(r'```(?:json)?\s*([\s\S]*?)\s*```', content)
                result = json.loads(fence[1] if fence else content)
                if not isinstance(result, dict) or reply['finish'] == 'length':
                    raise ValueError
                checked = validate(result)
                if attempts is not None:
                    attempts.append({'purpose': purpose, 'model': prof.model, 'status': 'pass'})
                return checked, {'model': prof.model, 'effort': effort}
            except (WorkbenchError, ValueError) as error:
                last = error if isinstance(error, WorkbenchError) else WorkbenchError('模型未返回有效 JSON。')
                if attempts is not None:
                    attempts.append({'purpose': purpose, 'model': prof.model, 'status': 'retry', 'detail': str(last)})
        raise WorkbenchError(f'{purpose or "图纸"}取证请求未成功：{last}') from last

    # Prefix KV-cache path: stay on the hot primary model for initial + first repair retry, then fallback.
    sess = prompt_cache.active_session()
    same_full_page = (
        sess is not None and sess.full_page_size is not None
        and getattr(picture, 'size', None) == sess.full_page_size
    )
    encoded_pic = None if same_full_page else image_url(picture)
    count = tries if tries is not None else (4 if len(choices) >= 2 else 3)
    if len(choices) >= 2 and count >= 3:
        sequence = [choices[0], choices[0], *(choices[(i % (len(choices) - 1)) + 1] for i in range(count - 2))]
    else:
        sequence = [choices[i % len(choices)] for i in range(count)]

    last = None
    per_prof_state: dict[tuple, tuple[list[dict], list[dict]]] = {}  # key -> (base_prefix_msgs, tail_msgs)
    for prof in sequence:
        if cancel.is_set():
            raise WorkbenchError('任务已停止。')
        levels = reasoning_options(prof)
        effort = 'off' if 'off' in levels else 'low' if 'low' in levels else 'default'
        pkey = (prof.id, prof.model, prof.api)
        raw_content = None
        try:
            if pkey not in per_prof_state:
                if sess is not None:
                    extra_img = None if (same_full_page and sess.is_anchored(prof)) else (
                        sess.picture_url if same_full_page else encoded_pic
                    )
                    task_text = (
                        '请严格对照上文已提供的完整工程图原图，执行以下专项识图取证并只输出单个合法 JSON 对象：\n' + prompt
                        if (same_full_page and sess.is_anchored(prof)) else prompt
                    )
                    if isinstance(last, WorkbenchError):
                        task_text += f'\n请特别注意规避此前模型的识读校验错误：{last}'
                    full_msgs, first_user = sess.build_turn_messages(
                        prof, task_text, extra_image_url=extra_img, cancel=cancel,
                    )
                    per_prof_state[pkey] = (full_msgs[:-1], [first_user])
                else:
                    if encoded_pic is None:
                        encoded_pic = image_url(picture)
                    warmed = prompt_cache.ensure_prefix_warmed(prof, cancel=cancel)
                    text = prompt + (f'\n请特别注意规避此前模型的识读校验错误：{last}' if isinstance(last, WorkbenchError) else '')
                    first_user = {'role': 'user', 'content': [
                        {'type': 'image_url', 'image_url': {'url': encoded_pic}},
                        {'type': 'text', 'text': text},
                    ]}
                    per_prof_state[pkey] = (warmed, [first_user])
            base_prefix, tail = per_prof_state[pkey]
            send_msgs = base_prefix + tail
            reply = chat_completion(
                prof, send_msgs, effort=effort, timeout=75, stream=False, max_tokens=max_tokens,
                cache_key=prompt_cache.prefix_cache_key(prof, 'vision'),
            )
            raw_content = reply['content'].strip()
            fence = re.fullmatch(r'```(?:json)?\s*([\s\S]*?)\s*```', raw_content)
            result = json.loads(fence[1] if fence else raw_content)
            if not isinstance(result, dict) or reply['finish'] == 'length':
                raise ValueError
            checked = validate(result)
            if sess is not None:
                sess.commit_messages(prof, [*tail, {'role': 'assistant', 'content': raw_content}])
            if attempts is not None:
                attempts.append({'purpose': purpose, 'model': prof.model, 'status': 'pass'})
            return checked, {'model': prof.model, 'effort': effort}
        except (WorkbenchError, ValueError) as error:
            last = error if isinstance(error, WorkbenchError) else WorkbenchError('模型未返回有效 JSON。')
            if pkey in per_prof_state and raw_content:
                # Append-only repair turn preserves 95%+ KV-cache prefix on retry!
                per_prof_state[pkey][1].append({'role': 'assistant', 'content': raw_content[:6000]})
                per_prof_state[pkey][1].append({'role': 'user', 'content': (
                    f'上一次识读未通过校验：{last}。请对照原图逐项复读修正，直接重新输出完整的单个合法 JSON 对象。'
                )})
            if attempts is not None:
                attempts.append({'purpose': purpose, 'model': prof.model, 'status': 'retry', 'detail': str(last)})
    raise WorkbenchError(f'{purpose or "图纸"}取证请求未成功：{last}') from last


def shaft_projection(ink, radii, overall):
    """Register drawing strokes only to associate printed numbers with landmarks."""
    h, w = ink.shape
    dimension = [(end-start, y, start, end) for y in range(round(h*.7), h)
                 for start, end in runs(ink[y], round(w*.36))]
    require(dimension, '未找到可与两个轴端配准的总长尺寸线。')
    _, bottom, x0, xr = max(dimension)
    snap = max(3, round(w*.006))
    vertical = ink[round(h*.4):bottom].sum(axis=0)
    x0, xr = (max(range(max(0,x-snap), min(w,x+snap+1)), key=lambda index: vertical[index])
              for x in (x0, xr))
    scale = (xr-x0) / overall
    require(scale >= 2, '照片分辨率不足，无法交叉校验各台阶。')
    y_radii = [round(r*scale) for r in radii]
    pad = max(1, round(scale*.29))
    # Dilate along Y only, so extension-line endpoints remain distinguishable along X.
    horizontal = np.logical_or.reduce([np.roll(ink, dy, 0) for dy in range(-pad, pad+1)])
    centers = range(max(y_radii)+pad, bottom-max(y_radii)-pad)
    require(centers, '轴径、总长和图面比例无法配准。')
    def support(c):
        return np.stack([horizontal[c-r, x0:xr] & horizontal[c+r, x0:xr] for r in y_radii])
    center = max(centers, key=lambda c: support(c).any(axis=0).sum())
    match = support(center)
    # Maximize the registered support in left-to-right order, leaving space for each visible land.
    length = match.shape[1]
    minimum = max(3, round(scale*2))
    scores = np.full(length+1, -10**6, dtype=int)
    scores[0] = 0
    parents = []
    for row in match:
        prefix = np.r_[0, row.cumsum()]
        best, start = -10**6, -1
        choice = np.full(length+1, -1, dtype=int)
        current = np.full_like(scores, -10**6)
        for end in range(minimum, length+1):
            candidate = end-minimum
            gain = scores[candidate]-prefix[candidate]
            if gain >= best:
                best, start = gain, candidate
            if start >= 0:
                current[end], choice[end] = best+prefix[end], start
        parents.append(choice)
        scores = current
    require(scores[length] >= length*.82, 'OCR 直径与上下轮廓不一致，不能建立台阶。')
    edges = [length]
    for p in reversed(parents):
        edges.append(int(p[edges[-1]]))
    edges.reverse()
    require(all(row[a:b].mean() >= .65 for row,a,b in zip(match,edges[:-1],edges[1:],strict=True)),
            '有台阶段无法分别对应到标注的直径。')
    stations = [x0+i for i in edges]
    for i, x in enumerate(stations[1:-1], 1):
        lo, hi = sorted(y_radii[i-1:i+1])
        span = range(lo+1, hi)
        if span:
            limit = round(scale*3)
            stations[i] = max(range(max(stations[i-1]+1,x-limit), min(stations[i+1],x+limit+1)),
                              key=lambda col: (sum(int(ink[center-y,col])+int(ink[center+y,col]) for y in span),
                                               -abs(col-x)))
    return x0, xr, center, scale, stations


def registered_chain(numbers, overall, stations, scale):
    chain = [[0, len(stations)-1, overall]]
    for raw in numbers:
        dim = value(raw)
        matches = [(abs((b-a)/scale-dim), i,j) for i,a in enumerate(stations)
                   for j,b in enumerate(stations) if j > i and abs((b-a)/scale-dim) < 2.1]
        matches.sort()
        require(matches and (len(matches) == 1 or matches[1][0]-matches[0][0] > .6),
                f'轴向标注 {dim:g} 无法唯一配对到两条台阶边线。')
        _, i, j = matches[0]
        chain.append([i, j, dim])
    return chain


def ink_fraction(ink, points):
    h,w = ink.shape
    hit = 0
    for x,y in points:
        x,y = round(x), round(y)
        patch = ink[max(0,y-1):min(h,y+2), max(0,x-1):min(w,x+2)]
        hit += bool(patch.any())
    return hit / len(points)


def locate_features(spec, plan, ink, x0, cy, scale):
    """Associate radius and keyway callouts with the matching projected profile."""
    station_mm = [l['start'] for l in plan['lands']] + [plan['lands'][-1]['end']]
    lands = plan['lands']
    # A matching cylindrical silhouette is needed on both sides of an annular recess.
    for row in spec['grooves']:
        width, depth = value(row['width']), value(row['depth'])
        hits = []
        for i, l in enumerate(lands):
            for side in ('left','right'):
                u = l['start']+width/2 if side == 'left' else l['end']-width/2
                r = l['radius']-depth
                pts = [(x0+(u+t*width)*scale, cy+s*r*scale) for s in (-1,1) for t in (-.2,0,.2)]
                if r > 0 and ink_fraction(ink, pts) == 1:
                    hits.append((i,side))
        require(len(hits) == 1, '无法唯一定位环槽标注所对应的台阶段。')
        row['land'], row['from'] = hits[0]
    for row in spec['blends']:
        radius = value(row['radius'])
        third = row.pop('third')
        hits = []
        for i, x in enumerate(station_mm[1:-1], 1):
            r1,r2 = lands[i-1]['radius'], lands[i]['radius']
            target = ('left', 'middle', 'right')[min(2, int(x/station_mm[-1]*3))]
            if third != target or radius >= abs(r1-r2):
                continue
            direction = 1 if r1 > r2 else -1
            center = x+direction*radius
            pts = [(x0+(center-direction*radius*cos(t))*scale, cy+s*(min(r1,r2)+radius-radius*sin(t))*scale)
                   for s in (-1,1) for t in (.32,.54,.78)]
            hits.append((ink_fraction(ink, pts), i))
        hits.sort(reverse=True)
        require(hits and hits[0][0] >= .8 and (len(hits) == 1 or hits[0][0]-hits[1][0] > .2),
                '无法唯一定位 R 圆角标注所对应的轴肩。')
        row['shoulder'] = hits[0][1]
    for row in spec['slots']:
        sections = [item for item in spec['sections'] if item['section'] == row['section']]
        require(len(sections) == 1, '键槽与移出断面标记无法配对。')
        radius = value(sections[0]['width'])/2
        length, offset = value(row['length']), value(row['offset'])
        matches = {}
        for i,l in enumerate(lands):
            if length+offset > l['end']-l['start'] or radius >= l['radius'] or length <= 2*radius:
                continue
            for side in ('left','right'):
                start = l['start']+offset if side == 'left' else l['end']-offset-length
                a,b = start+radius,start+length-radius
                vertices = [(a+t*(b-a), s*radius) for s in (-1,1) for t in (.15,.4,.6,.85)]
                vertices += [(u+s*radius*cos(t), radius*sin(t)) for s,u in ((-1,a),(1,b))
                             for t in (-1.,-.6,-.25,.25,.6,1.)]
                score = ink_fraction(ink, [(x0+x*scale, cy+y*scale) for x,y in vertices])
                matches[i, start] = (score,i,side)
        ordered = sorted(matches.values(), reverse=True)
        require(ordered and ordered[0][0] >= .75 and (len(ordered) == 1 or ordered[0][0]-ordered[1][0] > .15),
                f'{row["section"]} 键槽标注无法唯一对应到主视图轮廓。')
        _, row['land'], row['from'] = ordered[0]


def verify_sections(lower, plan, scale):
    """Match independent end-section profiles, including the unhatched slot opening."""
    ink = np.asarray(lower) < 145
    h,w = ink.shape
    result = []
    for slot in plan['slots']:
        r = slot['radius']*scale
        f = slot['floor']*scale
        v = slot['width']/2*scale
        rim = sqrt(r*r-v*v)
        theta = asin(v/r)
        arc = [(r*cos(t), r*sin(t)) for t in np.linspace(theta+.08, 2*pi-theta-.08, 46)]
        floor = [(f, v*t) for t in (-.78,-.45,0.,.45,.78)]
        sides = [(f+s*(rim-f), sign*v) for sign in (-1,1) for s in (.25,.5,.75)]
        pad = max(1, round(scale*.28))
        near = np.logical_or.reduce([np.roll(ink,(dy,dx),(0,1))
                     for dy in range(-pad,pad+1) for dx in range(-pad,pad+1)])

        def score(points):
            votes = np.zeros((h,w), dtype=np.uint8)
            for x,y in points:
                votes += np.roll(near, (-round(y), -round(x)), (0,1))
            return votes / len(points)

        a, b, c = (score(group) for group in (arc, floor, sides))
        valid = (a >= .81) & (b >= .8) & (c >= .67)
        margin = round(r)+pad+1
        valid[:margin, :] = valid[-margin:, :] = False
        valid[:, :margin] = valid[:, -margin:] = False
        require(valid.any(), f'{slot["section"]} 移出断面的槽宽或对边至槽底尺寸与图形不一致。')
        y,x = np.unravel_index(np.argmax(np.where(valid, a+b+c, -1)), valid.shape)
        require(all(abs(int(x)-row['center_px'][0]) > r for row in result), '不同键槽复用了同一移出断面。')
        result.append({'section': slot['section'], 'center_px': [int(x),int(y)], 'coverage': [a[y,x],b[y,x],c[y,x]]})
    return result


def shaft_profiles(profile, routes):
    return list({other.id: other for other,_ in routes.values() if other.id != profile.id
                 and other.base_url.rstrip('/') == profile.base_url.rstrip('/')
                 and other.api == profile.api and other.secret == profile.secret
                 and model_details(other)['vision']}.values())


def read_dimensions(main, ink, profile, routes, cancel, data):
    def validate(raw):
        require(raw.keys() == {'diameters','axial','overall'} and isinstance(raw['axial'], list),
                '模型未返回轴径、总长和轴向标注。')
        radii = diameter_radii(raw['diameters'])
        overall = value(raw['overall'])
        x0, _, cy, scale, stations = shaft_projection(ink, radii, overall)
        spec = {'kind': 'stepped_shaft', 'diameters': raw['diameters'],
                'chain': registered_chain(raw['axial'], overall, stations, scale),
                'grooves': [], 'blends': [], 'chamfers': [], 'slots': [], 'sections': []}
        base = shaft_part_plan(spec, data)
        require(all(abs((observed-x0)/scale-land['start']) < .9
                    for observed,land in zip(stations, base['lands'])),
                '标注尺寸链与主视图台阶位置不一致。')
        return spec, base, (x0, cy, scale), raw, stations

    # Removing the callout row leaves the full dimension chain and all diameter annotations visible.
    detail_crop = main.crop((0, round(main.height*.30), main.width, main.height))
    return visual_json(detail_crop, DIMENSIONS, profile, shaft_profiles(profile, routes), cancel, validate)


def section_mark(raw):
    require(isinstance(raw, str), '键槽或断面的字母标记缺失。')
    label = unicodedata.normalize('NFKC', raw).strip().upper()
    match = re.fullmatch(r'([A-Z])(?:\s*[-‐‑‒–—−]\s*\1)?', label)
    require(match, '键槽或断面标记须为一个字母或相同字母组成的配对标记。')
    return match[1]


def marked_rows(raw, field, keys):
    rows = feature_rows(raw, field, keys, 6)
    marked = [{**row, 'section': section_mark(row['section'])} for row in rows]
    labels = [row['section'] for row in marked]
    require(len(labels) == len(set(labels)), '同一视图重复返回了断面标记：' + '、'.join(labels) + '。')
    return marked


def read_sections(lower, profile, routes, cancel, slots, check, attempts):
    expected = {row['section'] for row in slots}
    required = '、'.join(sorted(expected))

    def validate(raw):
        require(raw.keys() == {'sections'}, '模型未返回键槽移出断面。')
        rows = marked_rows(raw, 'sections', {'section','width','opposite_to_floor','opening'})
        found = {row['section'] for row in rows}
        if found != expected:
            missing = '、'.join(sorted(expected-found)) or '无'
            extra = '、'.join(sorted(found-expected)) or '无'
            raise WorkbenchError(f'主视图与移出断面标记不齐全，缺少 {missing}，多出 {extra}。请重新逐个读断面。')
        for row in rows:
            value(row['width'])
            value(row['opposite_to_floor'])
        return rows, check(rows)

    prompt = SECTIONS + (f'\n主视图报告了 {len(expected)} 个带槽断面，标号为 {required}。逐个对照本图确认标号和尺寸。'
                         '若本图还含其他带槽断面，也要如实抄录。' if expected else '')
    return visual_json(lower, prompt, profile, shaft_profiles(profile, routes), cancel, validate,
                       attempts=attempts, purpose='移出断面')


def read_features(main, lower, ink, base, projection, spec, profile, routes, cancel, data, evidence):
    alternatives = shaft_profiles(profile, routes)
    attempts = evidence.setdefault('vision_attempts', [])

    def validate_slots(raw):
        require(raw.keys() == {'slots','section_direction'}, '轴键槽的识图返回缺少字段。')
        slots = marked_rows(raw, 'slots', {'section','length','offset'})
        require(not slots or raw['section_direction'] == 'right', '键槽右向剖切箭头未得到确认。')
        spans = [land['end']-land['start'] for land in base['lands']]
        for row in slots:
            require(value(row['length']) + value(row['offset']) <= max(spans),
                    f'{row["section"]} 键槽的全长与短偏移合计超出台阶段。')
        evidence['main_view_slot_callouts'] = raw

        def check_sections(sections):
            attempt = {**spec, 'slots': deepcopy(slots), 'sections': sections}
            locate_features(attempt, base, ink, *projection)
            plan = shaft_part_plan(attempt, data)
            return attempt['slots'], verify_sections(lower, plan, projection[2])

        (sections, (slots, contours)), section_model = read_sections(
            lower, routes['classify_views'][0], routes, cancel, slots, check_sections, attempts)
        return raw, slots, sections, contours, section_model

    # The axial chain below the shaft is easy to confuse with a keyway's short offset.
    slot_crop = main.crop((0, 0, main.width, round(main.height*.58)))
    (slot_raw, slots, sections, contours, section_model), slot_model = visual_json(
        slot_crop, SLOTS, profile, alternatives, cancel, validate_slots, attempts=attempts, purpose='主视图键槽')
    evidence.update(section_callouts=sections, checked_section_profiles=contours)

    def validate_turning(raw):
        require(raw.keys() == {'grooves','blends','chamfers'}, '轴回转特征的识图返回缺少字段。')
        for name, keys in (('grooves', {'width','depth'}), ('blends', {'radius','third'}),
                           ('chamfers', {'end','size','angle'})):
            feature_rows(raw, name, keys, 12)
        attempt = {**spec, **deepcopy(raw)}
        locate_features(attempt, base, ink, *projection)
        plan = shaft_part_plan({**attempt, 'slots': slots, 'sections': sections}, data)
        x0, cy, scale = projection
        # Read back the end taper against both visible silhouette lines.
        for (x,y),(end,height),*arc in plan['outline']:
            if not arc and x != end and y != height:
                points = [(x0+(x+t*(end-x))*scale, cy+sign*(y+t*(height-y))*scale)
                          for sign in (-1,1) for t in (.2,.4,.6,.8)]
                require(ink_fraction(ink, points) >= .75, '标注倒角与主视图端部轮廓不一致。')
        return plan, raw

    (plan, raw), turning_model = visual_json(main, DETAILS, profile, alternatives, cancel, validate_turning,
                                            attempts=attempts, purpose='回转特征')
    evidence['main_view_callouts'] = {**raw, **slot_raw}
    return plan, contours, [slot_model, section_model, turning_model]
