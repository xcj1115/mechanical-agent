"""Classify evidence and unanswered questions before trying to generate CAD."""
from __future__ import annotations

from collections import Counter, defaultdict
from math import isfinite
import re

KINDS = {
    'AcDbLine': 'LINE', 'AcDbPolyline': 'LWPOLYLINE', 'AcDb2dPolyline': 'POLYLINE',
    'AcDbArc': 'ARC', 'AcDbCircle': 'CIRCLE', 'AcDbEllipse': 'ELLIPSE',
    'AcDbBlockReference': 'INSERT', 'AcDbText': 'TEXT', 'AcDbMText': 'MTEXT',
}
CURVES = {'ARC', 'ELLIPSE', 'SPLINE', 'AcDbEllipse', 'AcDbSpline'}
OUTLINES = {'LINE', 'LWPOLYLINE', 'POLYLINE', 'CIRCLE', *CURVES}
MODEL_SPACES = {'model', '*model_space'}
MAX_EXAMPLES = 16


def kind(row):
    name = row.get('type', '')
    return 'DIMENSION' if 'dimension' in name.casefold() else KINDS.get(name, name)


def drawing_rows(source):
    return [row for row in source['evidence']
            if str(row.get('space', '')).casefold() in MODEL_SPACES]


def ids(rows):
    return [row['id'] for row in rows[:MAX_EXAMPLES] if row.get('id')]


def native_measurement(row):
    return row.get('measurement', row.get('Measurement'))


def units_state(source):
    code = source.get('insunits_code')
    if code in (None, 0):
        return 'unknown'
    return 'mm' if code == 4 else 'non_mm'


def contour_candidates(groups, tolerance=0.002):
    """Find closed line components for review; a loop does not establish its view or feature."""
    from reconstruction import polygon_area

    outlines = []
    lines = groups.get('LINE', [])
    if len(lines) > 2048:
        return {'state': 'line_budget_exceeded', 'closed_loop_count': 0, 'examples': []}
    graph = defaultdict(list)
    for row in lines:
        start = row.get('start') or row.get('StartPoint')
        end = row.get('end') or row.get('EndPoint')
        if not start or not end or not all(isfinite(v) for v in (*start, *end)) or max(abs(start[2]), abs(end[2])) >= tolerance:
            continue
        first, last = (tuple(round(value / tolerance) for value in point[:2]) for point in (start, end))
        if first == last:
            continue
        graph[first].append((last, row['id']))
        graph[last].append((first, row['id']))
    visited = set()
    for root in graph:
        if root in visited:
            continue
        queue, vertices, edges = [root], [], set()
        while queue:
            node = queue.pop()
            if node in visited:
                continue
            visited.add(node)
            vertices.append(node)
            for target, key in graph[node]:
                edges.add(key)
                if target not in visited:
                    queue.append(target)
        if not 3 <= len(vertices) == len(edges) <= 80 or any(len(graph[node]) != 2 for node in vertices):
            continue
        ordered, handles, previous, node = [], [], None, root
        for _ in vertices:
            ordered.append([value * tolerance for value in node])
            target, handle = next(edge for edge in graph[node] if edge[0] != previous)
            handles.append(handle)
            previous, node = node, target
        if polygon_area(ordered) > tolerance:
            outlines.append({'type': 'connected_lines', 'evidence_ids': handles,
                             'bounds_xy': [min(p[0] for p in ordered), min(p[1] for p in ordered),
                                           max(p[0] for p in ordered), max(p[1] for p in ordered)]})
    for row in groups.get('LWPOLYLINE', []):
        if (row.get('closed') or row.get('Closed')) and (points := row.get('vertices_xy_bulge')):
            outlines.append({'type': 'closed_polyline', 'evidence_ids': [row['id']],
                             'contains_bulge': any(p[2] != 0 for p in points),
                             'vertex_bounds_xy': [min(p[0] for p in points), min(p[1] for p in points),
                                           max(p[0] for p in points), max(p[1] for p in points)]})
    return {'state': 'candidates_only', 'closed_loop_count': len(outlines), 'examples': outlines[:MAX_EXAMPLES]}


def drawing_review(source):
    groups = defaultdict(list)
    for row in drawing_rows(source):
        groups[kind(row)].append(row)
    dimensions = groups['DIMENSION']
    overridden, scaled, unread, ordinary = [], [], [], []
    for row in dimensions:
        factor = row.get('dimlfac', row.get('LinearScaleFactor'))
        if row.get('text', row.get('TextOverride')) not in (None, '', '<>'):
            overridden.append(row)
        elif factor not in (None, 1):
            scaled.append(row)
        elif not isinstance(native_measurement(row), (int, float)):
            unread.append(row)
        else:
            ordinary.append(row)
    problems = []

    def flag(code, description, action, examples=()):
        item = {'code': code, 'message': description, 'next': action}
        if examples:
            item['evidence_ids'] = ids(examples)
        problems.append(item)

    if source.get('truncated'):
        flag('input_truncated', '证据读取达到上限。', '按图页、零件或视图拆文件后重新读取。')
    if source.get('xref_blocks'):
        flag('external_references', '图纸包含未展开的外部参照。', '提供引用图纸，或另存为已绑定参照的副本。')
    unresolved_inserts = (source.get('block_expansion') or {}).get('blocked', [])
    if unresolved_inserts or (groups['INSERT'] and source.get('format') != 'DXF'):
        flag('block_geometry_unresolved', '部分块引用没有可用于实体构造的几何。',
             '检查带裁剪、阵列或非等比缩放的块；DWG 可另存 DXF 副本供分析。', groups['INSERT'])
    units = units_state(source)
    if units == 'unknown':
        flag('unit_confirmation', '图纸单位字段未确认。', '查证原图单位和视图比例。')
    elif units == 'non_mm':
        flag('unit_conversion', '输入单位不是毫米。', '提供核对过的毫米副本，保留原图。')
    if overridden or scaled or unread:
        flag('dimension_authority', f'尺寸含覆盖文字 {len(overridden)}、非单位倍率 {len(scaled)}、未读到原生数值 {len(unread)}。',
             '区分显示值和真实几何；确认比例，再逐项查对跨视图尺寸。', overridden + scaled + unread)
    curved = [row for name in CURVES for row in groups[name]]
    if curved:
        flag('curved_profile', '存在曲线轮廓或圆弧特征。', '确认轮廓拓扑、半径、切接关系及厚度；选择拉伸或旋转前对照其它视图。', curved)
    section_rows = [row for key in ('TEXT', 'MTEXT') for row in groups[key]
                    if re.search(r'剖(?:视|面)|\bSECTION\b', row.get('text') or row.get('TextString') or '', re.I)]
    assembly_rows = [row for key in ('TEXT', 'MTEXT') for row in groups[key]
                     if re.search(r'装配图|明细栏|明细表|\bASSEMBLY\s+DRAWING\b|\bPARTS\s+LIST\b',
                                  row.get('text') or row.get('TextString') or '', re.I)]
    omitted = source.get('unsupported_model_entities') or {}
    section = bool(section_rows or any('hatch' in name.casefold() for name in omitted))
    if section:
        flag('section_review', '发现剖视标识或剖面填充。', '区分剖到的零件、观察方向及未剖区域，确认孔深和内腔。', section_rows)
    if assembly_rows:
        flag('assembly_evidence', '出现装配图或明细栏文字。', '逐件识别代号与数量，收集零件图、安装基准和配合关系。', assembly_rows)
    if omitted:
        flag('unsupported_entities', '存在未转换为几何证据的模型空间图元。', '在原图复核这些图元是否影响零件及视图范围。')
    geometry = sum(len(groups[name]) for name in OUTLINES)
    if not dimensions and not curved and not groups['CIRCLE'] and not assembly_rows:
        route = 'no_dimensioned_part_evidence'
        flag('part_authority_missing', '未发现足以独立识别零件的原生尺寸或内部特征。', '核对文件是否为图框或平面示意；如有零件请提供带尺寸的图纸。')
    elif assembly_rows:
        route = 'assembly_review'
    elif curved or section or unresolved_inserts or omitted or source.get('truncated') or source.get('xref_blocks'):
        route = 'complex_review'
    else:
        route = 'prismatic_candidate'
    spaces = Counter(str(row.get('space', '')) for row in source['evidence'])
    return {'schema': 'mechanical-agent.input-review.v1', 'route': route, 'units': units, 'insunits_code': source.get('insunits_code'),
            'source_sha256': source.get('source_sha256'), 'geometry_count': geometry, 'spaces': dict(spaces),
            'model_entities_by_type': {name: len(rows) for name, rows in sorted(groups.items()) if rows},
            'dimension_counts': {'native': len(ordinary), 'overridden': len(overridden), 'scaled': len(scaled), 'unread': len(unread)},
            'sections_detected': section, 'contour_review': contour_candidates(groups), 'external_references': source.get('xref_blocks', []),
            'unsupported_model_entities': omitted, 'findings': problems}


def source_review(module, data):
    if module == 'cad_to_sw':
        return drawing_review(data)
    assembly = data.get('assembly')
    geometry = data.get('model_geometry') or {}
    findings = []
    if data.get('needs_rebuild'):
        findings.append({'code': 'native_model_requires_rebuild', 'message': '源模型的活动配置需要重建。',
                         'next': '在 SolidWorks 中核对并重建副本，保存后再出图。'})
    if assembly:
        findings.extend(assembly['findings'])
        findings.append({'code': 'mates_and_clearance', 'message': '当前阶段仅读回装配位置和依赖。',
                         'next': '按基准、配合和运动要求另行核对间隙、干涉与极限位置。'})
    if geometry.get('body_count', 0) > 1:
        findings.append({'code': 'multi_body', 'message': '源零件包含多个实体。',
                         'next': '核对实体所属层级及是否应分别出图。'})
    return {'schema': 'mechanical-agent.input-review.v1', 'source_sha256': data.get('source_sha256'),
            'route': 'assembly_review' if assembly else 'part_drawing', 'configuration': data.get('configuration'),
            'model_geometry': geometry, 'assembly_summary': assembly['summary'] if assembly else None, 'findings': findings,
            'part_families': data.get('part_families', [])}
