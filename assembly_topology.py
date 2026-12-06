"""Read configured SolidWorks assembly occurrences without flattening or changing the source."""
from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
from math import isfinite
import os
from pathlib import Path
from tempfile import gettempdir

from cad_sources import fingerprint
from connections import WorkbenchError

MAX_OCCURRENCES = 2048
MAX_DEPTH = 24
MAX_DEPENDENCY_BYTES = 2 * 1024**3
BOM_POLICY = {1: 'hide_children', 2: 'show_children', 3: 'promote_children'}


def stable_id(prefix, *parts):
    return prefix + sha256('\0'.join(parts).encode('utf-8')).hexdigest()[:20]


def position_in_root(component):
    matrix = component.optional('Transform2')
    values = matrix.optional('ArrayData') if matrix is not None else None
    if not values or len(values) < 13 or not all(isfinite(v) for v in values[:13]) or values[12] == 0:
        return None
    return {'matrix3x3': list(values[:9]), 'translation_mm': [v*1000 for v in values[9:12]], 'scale': values[12]}


def dependency_is_embedded(path):
    temporary = Path(gettempdir())
    if not path.is_relative_to(temporary):
        return False
    rest = path.relative_to(temporary).parts
    return bool(rest and rest[0].casefold().startswith('swx'))


def grouped_counts(occurrences, predicate):
    grouped = defaultdict(list)
    for row in occurrences:
        if predicate(row):
            grouped[row['definition_id']].append(row['id'])
    return [{'definition_id': key, 'quantity': len(value), 'instance_ids': value} for key, value in sorted(grouped.items())]


def assembly_inventory(doc):
    active = doc.invoke('ConfigurationManager').invoke('ActiveConfiguration')
    root = active.invoke('GetRootComponent3', False)
    if root is None:
        raise WorkbenchError('没有读取到活动配置的装配根节点，请完全解析模型后重试。')
    config = str(active.invoke('Name'))
    paths, definitions, occurrences, findings = {}, {}, [], []
    visited_ids = set()
    truncated = False
    policies = {}

    def inspect(component, parent, parent_def, depth, excluded):
        name = str(component.invoke('Name2'))
        identity = stable_id('i-', parent or config, name)
        if identity in visited_ids:
            raise WorkbenchError('同一装配层级出现重复组件标识，无法唯一关联明细。')
        visited_ids.add(identity)
        full = str(component.invoke('GetPathName') or '')
        referenced = str(component.invoke('ReferencedConfiguration') or '')
        path = Path(full) if full else None
        virtual = bool(component.optional('IsVirtual', False) or (path and dependency_is_embedded(path)))
        key = f'{parent_def}:{path.name if path else name}' if virtual else os.path.normcase(full) or name
        definition = stable_id('d-', key, referenced)
        suppressed = bool(component.invoke('IsSuppressed'))
        model = None if suppressed else component.invoke('GetModelDoc2')
        native_type = model.invoke('GetType') if model is not None else None
        kind = {1: 'part', 2: 'assembly'}.get(native_type)
        if not kind and path:
            kind = {'.sldprt': 'part', '.sldasm': 'assembly'}.get(path.suffix.casefold())
        exclusion = bool(component.optional('ExcludeFromBOM', False))
        state = 'suppressed' if suppressed else 'unresolved' if model is None else 'resolved'
        transform = position_in_root(component) if state == 'resolved' else None
        if kind == 'assembly' and model is not None and definition not in policies:
            subcfg = model.optional('GetConfigurationByName', None, referenced)
            policies[definition] = BOM_POLICY.get(subcfg.optional('ChildComponentDisplayInBOM')) if subcfg else None
        definitions[definition] = {'id': definition, 'file': path.name if path else name, 'configuration': referenced,
                                   'kind': kind or 'unknown', 'embedded': virtual, 'local_path': full or None}
        if full and virtual:
            paths.setdefault(full, False)
        elif full and not suppressed:
            paths[full] = True
        elif state == 'resolved' and not virtual:
            findings.append({'code': 'dependency_path_missing', 'instance_id': identity, 'message': '组件未提供可核对的外部文件路径。'})
        row = {'id': identity, 'parent_id': parent, 'definition_id': definition, 'name': name, 'level': depth,
               'state': state, 'exclude_from_bom': exclusion, 'effective_bom_excluded': excluded or exclusion,
               'root_transform': transform}
        if kind == 'assembly':
            row['child_bom_policy'] = policies.get(definition)
        occurrences.append(row)
        return row, kind

    def walk(components, parent=None, parent_def='root', depth=1, excluded=False):
        nonlocal truncated
        if depth > MAX_DEPTH:
            truncated |= bool(components)
            return
        for component in sorted(components, key=lambda item: str(item.invoke('Name2')).casefold()):
            if len(occurrences) >= MAX_OCCURRENCES:
                truncated = True
                return
            row, kind = inspect(component, parent, parent_def, depth, excluded)
            if row['state'] == 'resolved' and kind == 'assembly':
                walk(component.invoke('GetChildren') or (), row['id'], row['definition_id'], depth + 1,
                     row['effective_bom_excluded'])

    walk(root.invoke('GetChildren') or ())
    if not occurrences:
        raise WorkbenchError('活动装配配置没有组件。')
    resolved = [row for row in occurrences if row['state'] == 'resolved']
    unresolved = [row['id'] for row in occurrences if row['state'] == 'unresolved']
    missing_pose = [row['id'] for row in resolved if not row['root_transform']]
    if unresolved:
        findings.append({'code': 'unresolved_components', 'count': len(unresolved), 'instance_ids': unresolved[:32],
                         'message': '存在未解析或引用缺失的组件。', 'next': '在 SolidWorks 中完全解析，并核对依赖。'})
    if missing_pose:
        findings.append({'code': 'missing_transform', 'count': len(missing_pose), 'instance_ids': missing_pose[:32],
                         'message': '部分已加载组件未读到变换；不能用该记录证明装配位置。'})
    if truncated:
        findings.append({'code': 'hierarchy_truncated', 'message': '组件数或层级超限，须按子装配分别处理。'})
    dependencies, unavailable, used = {}, [], 0
    for full in sorted(p for p, external in paths.items() if external):
        path = Path(full)
        try:
            size = path.stat().st_size if path.is_absolute() else -1
            if size < 0 or used + size > MAX_DEPENDENCY_BYTES:
                raise OSError()
            dependencies[full] = fingerprint(path)
            used += size
        except OSError:
            unavailable.append(path.name)
    if unavailable:
        findings.append({'code': 'dependency_unverified', 'files': unavailable[:32], 'count': len(unavailable),
                         'message': '部分外部依赖缺失、不可读或超出核对预算。'})
    included = lambda row: row['state'] == 'resolved' and not row['effective_bom_excluded']
    top = grouped_counts(occurrences, lambda row: not row['parent_id'] and included(row))
    parts = grouped_counts(occurrences, lambda row: included(row) and definitions[row['definition_id']]['kind'] == 'part')
    nested = sum(row['state'] == 'resolved' and definitions[row['definition_id']]['kind'] == 'assembly' for row in occurrences)
    summary = {'occurrence_count': len(occurrences), 'resolved_count': len(resolved), 'unresolved_count': len(unresolved),
               'suppressed_count': sum(row['state'] == 'suppressed' for row in occurrences), 'subassembly_occurrences': nested,
               'top_level_groups': len(top), 'leaf_part_groups': len(parts), 'max_level': max(row['level'] for row in occurrences),
               'definition_count': len(definitions), 'dependency_count': len(dependencies), 'truncated': truncated}
    scheduled = {row['definition_id'] for row in resolved}
    review_jobs = [{'definition_id': ref['id'], 'file': ref['file'], 'configuration': ref['configuration'],
                    'action': 'subassembly_drawing' if ref['kind'] == 'assembly' else 'part_drawing',
                    'source_mode': 'open_from_parent' if ref['embedded'] else 'external_file'}
                   for ref in definitions.values() if ref['id'] in scheduled and ref['kind'] in {'assembly', 'part'}]
    review_jobs.sort(key=lambda row: (row['action'] != 'subassembly_drawing', row['file'].casefold(), row['configuration']))
    return {'schema': 'mechanical-agent.assembly-structure.v1', 'configuration': config, 'summary': summary,
            'instances': occurrences, 'definitions': list(definitions.values()), 'top_level_counts': top,
            'leaf_counts_for_review': parts, 'findings': findings, 'dependencies': dependencies,
            'embedded_paths': sorted(p for p, external in paths.items() if not external),
            'review_jobs': review_jobs, 'transform_frame': 'root_assembly', 'counts_scope': 'resolved_occurrences_only_not_native_bom',
            'mate_verification': 'not_run', 'interference_verification': 'not_run'}


def model_assembly_info(structure):
    counts = structure['summary']
    blockers = {finding['code'] for finding in structure['findings']}
    if not counts['resolved_count'] or blockers & {'hierarchy_truncated', 'unresolved_components', 'dependency_path_missing', 'dependency_unverified'}:
        raise WorkbenchError('装配结构或外部依赖未完整核对。请查看「装配结构.json」，完全解析后按总成或子装配重试。')
    return {'components_total': counts['occurrence_count'], 'components_resolved': counts['resolved_count'],
            'suppressed_components': sorted(r['name'] for r in structure['instances'] if r['state'] == 'suppressed'),
            'dependencies': structure['dependencies'], 'virtual_or_internal_paths': structure['embedded_paths'],
            'topology': counts}
