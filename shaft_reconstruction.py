"""Dimension-chain validation and nominal geometry for photographed stepped shafts."""
from __future__ import annotations

from decimal import Decimal
from math import isfinite, radians, sqrt, tan
import re

from connections import WorkbenchError


def require(condition, message):
    if not condition:
        raise WorkbenchError(message)


def value(raw):
    if isinstance(raw, str) and re.fullmatch(r'\d+(?:\.\d+)?', raw.strip()):
        raw = float(raw)
    require(type(raw) in (int, float) and isfinite(raw) and 0 < raw <= 10000,
            '轴零件有缺失或无效的正数标注。')
    return float(raw)


def read_stations(rows, count):
    require(isinstance(rows, list) and count <= len(rows) <= 30, '轴向尺寸链未覆盖各台阶。')
    edges = [[] for _ in range(count + 1)]
    for row in rows:
        require(isinstance(row, list) and len(row) == 3, '轴向尺寸须提供两个站号和标注值。')
        left, right, raw = row
        require(type(left) is int and type(right) is int and 0 <= left < right <= count, '轴向站号无效。')
        span = Decimal(str(value(raw)))
        edges[left].append((right, span))
        edges[right].append((left, -span))
    require(any(right == count for right, _ in edges[0]), '轴向尺寸链缺少两端之间的总长。')
    positions, queue = {0: Decimal(0)}, [0]
    for node in queue:
        for nxt, span in edges[node]:
            position = positions[node] + span
            if nxt in positions:
                require(positions[nxt] == position, '轴向尺寸链闭合冲突。')
            else:
                positions[nxt] = position
                queue.append(nxt)
    require(len(queue) == count + 1 and all(positions[i] < positions[i+1] for i in range(count)),
            '轴向标注未唯一确定各台阶位置。')
    return [float(positions[i]) for i in range(count+1)]


def feature_rows(spec, name, keys, maximum):
    rows = spec.get(name)
    require(isinstance(rows, list) and len(rows) <= maximum
            and all(isinstance(row, dict) and row.keys() == keys for row in rows),
            f'轴零件的 {name} 字段缺失或格式无效。')
    return rows


def diameter_radii(printed):
    require(isinstance(printed, list) and 2 <= len(printed) <= 15, '轴零件缺少台阶直径。')
    # Fit letters are preserved with the source callout, while the solid uses nominal geometry.
    numbers = [re.fullmatch(r'[Øø⌀Φφϕɸ∅Фф]?\s*(\d+(?:\.\d+)?)\s*(?:[A-Za-z]{1,2}\d{1,2})?', mark.strip())
               if isinstance(mark, str) else None for mark in printed]
    require(all(numbers), '请逐段读取原图直径及配合代号。')
    return [value(match[1]) / 2 for match in numbers]


def shaft_part_plan(spec, data):
    require(set(spec) == {'kind', 'diameters', 'chain', 'grooves', 'blends', 'chamfers', 'slots', 'sections'},
            '轴零件的标注记录缺少所需字段。')
    printed = spec['diameters']
    radii = diameter_radii(printed)
    count = len(radii)
    stations = read_stations(spec['chain'], count)
    lands = [{'nominal': mark, 'start': x, 'end': end, 'radius': radius}
             for mark, x, end, radius in zip(printed, stations[:-1], stations[1:], radii, strict=True)]
    usable = [[land['start'], land['end']] for land in lands]
    edges = [[(land['start'], land['radius']), (land['end'], land['radius'])] for land in lands]
    arcs = {}

    def used_land(index):
        require(type(index) is int and 0 <= index < count, '轴特征的台阶段索引无效。')
        return lands[index]

    for row in feature_rows(spec, 'grooves', {'land', 'from', 'width', 'depth'}, count):
        index, side = row['land'], row['from']
        land = used_land(index)
        width, depth = value(row['width']), value(row['depth'])
        require(side in ('left', 'right') and depth < land['radius'], '环槽位置或径向深度有误。')
        lo, hi = usable[index]
        r, reduced = land['radius'], land['radius'] - depth
        if side == 'left':
            require(edges[index][0] == (land['start'], r) and lo + width < hi, '环槽与其他轴端特征重叠。')
            edges[index][0:1] = [(lo, reduced), (lo+width, reduced), (lo+width, r)]
            usable[index][0] += width
        else:
            require(edges[index][-1] == (land['end'], r) and hi - width > lo, '环槽与其他轴端特征重叠。')
            edges[index][-1:] = [(hi-width, r), (hi-width, reduced), (hi, reduced)]
            usable[index][1] -= width

    chamfer_ends = set()
    for row in feature_rows(spec, 'chamfers', {'end', 'size', 'angle'}, 2):
        side, size, angle = row['end'], value(row['size']), value(row['angle'])
        require(side in ('left', 'right') and side not in chamfer_ends and angle < 90, '倒角端位置重复或角度无效。')
        chamfer_ends.add(side)
        index = 0 if side == 'left' else count - 1
        lo, hi = usable[index]
        r = radii[index]
        height = size * tan(radians(angle))
        require(height < r and size < hi-lo, '倒角超出对应的轴径或长度。')
        if side == 'left':
            require(lo == 0, '左端倒角与环槽重叠。')
            edges[0][0:1] = [(0., r-height), (size, r)]
            usable[0][0] += size
        else:
            require(hi == stations[-1], '右端倒角与环槽重叠。')
            edges[index][-1:] = [(hi-size, r), (hi, r-height)]
            usable[index][1] -= size

    for row in feature_rows(spec, 'blends', {'shoulder', 'radius'}, count-1):
        station, fillet = row['shoulder'], value(row['radius'])
        require(type(station) is int and 0 < station < count and station not in arcs, '轴肩圆角站号重复或无效。')
        x, before, after = stations[station], radii[station-1], radii[station]
        require(fillet < abs(before-after) and usable[station-1][1] == x == usable[station][0],
                '轴肩圆角与相邻直径或环槽冲突。')
        if before > after:
            center = (x+fillet, after+fillet)
            edges[station][0] = (x+fillet, after)
            start, end = (x, after+fillet), edges[station][0]
            usable[station][0] += fillet
        else:
            center = (x-fillet, before+fillet)
            edges[station-1][-1] = (x-fillet, before)
            start, end = edges[station-1][-1], (x, before+fillet)
            usable[station-1][1] -= fillet
        # Walk from left end to right end along the upper turning section.
        arcs[station] = (start, end, center)

    outline = []
    previous = (0., 0.)
    for index, points in enumerate(edges):
        if index in arcs:
            start, end, center = arcs[index]
            if previous != start:
                outline.append((previous, start))
            outline.append((start, end, center, 1))
            previous = end
        for point in points:
            if point != previous:
                outline.append((previous, point))
                previous = point
    outline.extend(((previous, (stations[-1], 0.)), ((stations[-1], 0.), (0., 0.))))

    sections = {}
    for row in feature_rows(spec, 'sections', {'section', 'width', 'opposite_to_floor', 'opening'}, 6):
        label = row['section']
        require(isinstance(label, str) and re.fullmatch(r'[A-Z]', label) and label not in sections
                and row['opening'] in ('right', 'left'), '移出断面未唯一给出键槽截面和开口侧。')
        sections[label] = row

    slots = []
    for row in feature_rows(spec, 'slots', {'section', 'land', 'from', 'offset', 'length'}, 6):
        label, index, side = row['section'], row['land'], row['from']
        require(isinstance(label, str) and label in sections and side in ('left', 'right'), '键槽未对应到移出断面或定位端。')
        section = sections.pop(label)
        # Looking along the axis towards the right, an opening on section-right is on the main-view-facing side.
        require(section['opening'] == 'right', '此轴建模类型只支持与主视图可见槽一致的右向观察剖切。')
        land = used_land(index)
        length, offset = value(row['length']), value(row['offset'])
        width, r = value(section['width']), land['radius']
        floor = value(section['opposite_to_floor']) - r
        x = land['start'] + offset if side == 'left' else land['end'] - offset - length
        require(length > width and 0 < floor and floor**2+(width/2)**2 < r*r
                and usable[index][0] <= x < x+length <= usable[index][1],
                f'{label} 键槽的长、宽、深或轴向定位与台阶轮廓冲突。')
        slots.append({'section': label, 'x': x, 'length': length, 'width': width, 'floor': floor,
                      'depth': r-floor, 'radius': r})
    require(not sections and all(a['x']+a['length'] < b['x'] for a, b in zip(
        sorted(slots, key=lambda slot: slot['x']), sorted(slots, key=lambda slot: slot['x'])[1:])),
        '有未配对的键槽断面或两个槽相交。')
    return {'kind': 'stepped_shaft', 'source_sha256': data['source_sha256'], 'unit': data['requested_unit'],
            'page_evidence_id': data['evidence'][0]['id'], 'drawing_geometry': spec,
            'lands': lands, 'outline': outline, 'slots': sorted(slots, key=lambda slot: slot['x']),
            'coverage': 'complete_for_photo_stepped_shaft',
            'ordered_operations': [{'feature': '轴截面回转'}, *({'feature': f"键槽 {slot['section']}"} for slot in slots)]}
