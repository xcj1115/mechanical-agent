"""Native top-level BOM and model-attached item references for small assemblies."""
from __future__ import annotations

from collections import Counter, defaultdict
import json
from math import dist, isclose
from pathlib import Path
import re

import pythoncom
from win32com.client import VARIANT

from drawing_format import DIM_LAYER, sheet_note, text_format
from native_sw import require
from connections import WorkbenchError

HEADERS = ('序号', '代号', '名称', '数量', '材料', '备注')
WIDTHS = (.014, .037, .054, .014, .035, .026)
ROW_HEIGHT = .008
BOTTOM = .054
# Leave space for the text bounding box past the SolidWorks table grid.
RIGHT = .407
MAX_INSTANCES = 128
MAX_BOM_ROWS = 24
MISSING = '—'


class AssemblyAnnotationError(WorkbenchError):
    pass


def top_level_bom_members(structure):
    """Compute expected native top-level rows before reading the actual table."""
    definitions = {row['id']: row for row in structure['definitions']}
    children = defaultdict(list)
    for row in structure['instances']:
        children[row['parent_id']].append(row)

    def identity(row):
        ref = definitions[row['definition_id']]
        return row['name'], ref['configuration'], (ref['local_path'] or '').casefold()

    listed, owners = [], {}

    def bind(row, owner):
        if row['state'] == 'resolved':
            owners[identity(row)] = owner
            for child in children[row['id']]:
                bind(child, owner)

    def collect(parent):
        for row in children[parent]:
            if row['state'] != 'resolved' or row['effective_bom_excluded']:
                continue
            ref = definitions[row['definition_id']]
            if ref['kind'] == 'assembly':
                policy = row.get('child_bom_policy')
                if policy == 'promote_children':
                    collect(row['id'])
                    continue
                if policy not in {'show_children', 'hide_children'}:
                    raise WorkbenchError('子装配在明细栏中的显示策略无法核对。')
            if not ref['local_path'] or not ref['configuration'] or ref['kind'] not in {'assembly', 'part'}:
                raise WorkbenchError('组件的文件、类型或引用配置无法用于明细回读。')
            owner = identity(row)
            listed.append(owner)
            bind(row, owner)

    collect(None)
    return Counter(listed), owners


def bom_plan(app, structure):
    try:
        members, owners = top_level_bom_members(structure)
    except WorkbenchError as error:
        return None, str(error)
    count = sum(members.values())
    if not 2 <= count <= MAX_INSTANCES:
        return None, f'明细有效实例数 {count} 超出自动核对范围（2 至 {MAX_INSTANCES}）。'
    groups = {entry[1:] for entry in members}
    if len(groups) > MAX_BOM_ROWS:
        return None, f'明细组数 {len(groups)} 超出单页版面范围（最多 {MAX_BOM_ROWS} 组）。'
    template = (Path(app.invoke('GetExecutablePath')) / 'lang' / 'chinese-simplified'
                / 'gb-bom-material.sldbomtbt')
    if not template.is_file():
        return None, '本机 SolidWorks 缺少 GB 明细栏模板。'
    return {'members': members, 'owners': owners, 'max_rows': len(groups), 'template': template,
            'scope': 'native_top_level_with_configuration_promotion'}, ''


def member(component):
    return (str(component.invoke('Name2')), str(component.invoke('ReferencedConfiguration')),
            str(component.invoke('GetPathName') or '').casefold())


def read_bom(table, config, members):
    rows, actual, cells = {}, Counter(), []
    require(table.invoke('Type') == 2 and table.invoke('ColumnCount') == len(HEADERS),
            '明细栏类型或列数与方案不一致。')
    for row in range(table.invoke('RowCount')):
        values = tuple(table.invoke('DisplayedText2', row, col, False) for col in range(len(HEADERS)))
        cells.append(values)
        components = table.invoke('GetComponents2', row, config) or ()
        if not components:
            require(values == HEADERS, '明细栏存在没有组件来源的条目。')
            continue
        item, _, _, quantity, _, _ = values
        require(item.isdecimal() and item not in rows and quantity == str(len(components)), '明细序号或数量回读不符。')
        owners = sorted(member(c) for c in components)
        require(len({owner[1:] for owner in owners}) == 1, '明细项合并了不同的零件文件或配置。')
        actual.update(owners)
        rows[item] = {'cells': values, 'instances': owners}
    require(actual == members and len(rows) == len({item[1:] for item in members})
            and len(cells) == len(rows) + 1 and cells[-1] == HEADERS,
            '明细栏与活动配置内应列示的组件不一致。')
    return rows, cells


def row_height(rows):
    return .006 if rows > 12 else (.007 if rows > 8 else ROW_HEIGHT)


def table_top(rows):
    return BOTTOM + row_height(rows) * (rows + 1)


_STD_FASTENER_CODES = (
    (re.compile(r'GB/T\s*[\d.\-]+', re.IGNORECASE), None),
    (re.compile(r'紧定螺钉|M10[×x]22|开槽长圆柱', re.IGNORECASE), 'GB/T 75-2000'),
    (re.compile(r'螺钉.*M\d+.*(?:20|16|12|25|30|35|40)|内六角', re.IGNORECASE), 'GB/T 70.1-2000'),
    (re.compile(r'销\s*[AB]?\d+[×x]\d+|圆柱销', re.IGNORECASE), 'GB/T 119.1-2000'),
    (re.compile(r'螺母\s*M\d+', re.IGNORECASE), 'GB/T 6170-2000'),
    (re.compile(r'键\s*\d+[×x]\d+[×x]\d+|平键', re.IGNORECASE), 'GB/T 1096-2003'),
    (re.compile(r'垫圈\s*\d+\b|平垫圈', re.IGNORECASE), 'GB/T 97.1-2002'),
)


def _infer_std_code(name: str, source_hint: str = '') -> str:
    combined = f'{name} {source_hint}'
    m = re.search(r'GB/T\s*[\d.]+(?:-\d{4})?', combined, re.IGNORECASE)
    if m:
        return m.group(0).upper().replace(' ', ' ')
    for pat, code in _STD_FASTENER_CODES[1:]:
        if pat.search(combined):
            return code
    return MISSING


def _load_manifest_bom_meta(source_dir: Path | None) -> dict[str, dict]:
    """Load real Chinese part names & standard codes from sibling assembly_manifest.json if available."""
    if source_dir is None:
        return {}
    candidates = [
        source_dir / 'assembly_manifest.json',
        source_dir.parent / '装配交付' / 'assembly_manifest.json',
    ]
    manifest_path = next((p for p in candidates if p.is_file()), None)
    if manifest_path is None:
        return {}
    try:
        data = json.loads(manifest_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    meta: dict[str, dict] = {}
    for part in data.get('parts') or []:
        if not isinstance(part, dict):
            continue
        item = str(part.get('item') or '').strip()
        name = str(part.get('name') or '').strip()
        src = str(part.get('source') or '').strip()
        fastener = part.get('fastener') if isinstance(part.get('fastener'), dict) else {}
        std = str(fastener.get('standard') or '').strip() or _infer_std_code(name, src)
        if item and name:
            # Keep BOM text concise so it fits cleanly on a single row at 2.8 mm FangSong.
            short_name = name[:18]
            meta[item.casefold()] = {'name': short_name, 'code': std}
            meta[f'{item}_{short_name}'.casefold()] = {'name': short_name, 'code': std}
    return meta


def insert_bom(drawing, iso, config, plan, frame_right=None, *, source_dir=None):
    right = min(RIGHT, frame_right - .008) if frame_right is not None else RIGHT
    reduction = RIGHT - right
    require(reduction <= .022, '模板的右边距太窄，无法摆放完整的装配明细栏。')
    flexible = (1, 2, 4, 5)
    total = sum(WIDTHS[i] for i in flexible)
    widths = tuple(w * (1 - reduction/total) if i in flexible else w for i, w in enumerate(WIDTHS))
    plan['bom_bounds_mm'] = [(right - sum(widths))*1000, BOTTOM*1000, right*1000, table_top(plan['max_rows'])*1000]
    manifest_meta = _load_manifest_bom_meta(source_dir)
    drawing.invoke('ClearSelection2', True, returns=False)
    table = iso.invoke('InsertBomTable4', False, right, BOTTOM, 4, 2, config, str(plan['template']), False, 0, False)
    require(table is not None and table.invoke('ColumnCount') == 8 and table.invoke('RowCount') <= plan['max_rows']+1,
            'SolidWorks GB 明细栏结构或行数超出可验证范围。')
    for col in (6, 5):
        require(table.invoke('DeleteColumn2', col, False), '无法移除未核实的重量字段。')
    fmt = table.invoke('GetTextFormat')
    fmt.put('TypeFaceName', 'FangSong')
    fmt.put('CharHeight', .0026 if plan['max_rows'] > 12 else .0035)
    require(table.invoke('SetTextFormat', False, fmt.dispatch), '未能设置明细栏字体。')
    table.put('BorderLineWeight', 2)
    table.put('GridLineWeight', 1)
    for col, width in enumerate(widths):
        require(isclose(table.invoke('SetColumnWidth', col, width, 0), width, abs_tol=1e-5),
                '明细栏的列宽超出排版空间。')
    height = row_height(plan['max_rows'])
    for row in range(table.invoke('RowCount')):
        components = table.invoke('GetComponents2', row, config) or ()
        if components:
            names = sorted({Path(c.invoke('GetPathName')).stem for c in components})
            stem = names[0] if len(names) == 1 else ''
            info = manifest_meta.get(stem.casefold()) or {}
            resolved_name = info.get('name') or (stem or MISSING)
            resolved_code = info.get('code') or MISSING
            defaults = {1: resolved_code, 2: resolved_name, 4: MISSING, 5: MISSING}
            for col, fallback in defaults.items():
                value = table.invoke('DisplayedText2', row, col, False).strip()
                if not value or value in {'“图样代号”', '“图样名称”', '材质 <未指定>', '<not specified>'}:
                    table.put('Text2', fallback, row, col, False)
        require(isclose(table.invoke('SetRowHeight', row, height, 0), height, abs_tol=1e-5),
                '明细栏存在过长字段，无法按给定行高排版。')
    require(table.invoke('GetAnnotation').invoke('SetPosition2', right, BOTTOM, 0.),
            '无法将明细栏与标题栏对齐。')
    read_bom(table, config, plan['members'])
    return table


def leader_attachment(note, rows, owners):
    ann = note.invoke('GetAnnotation')
    item = note.invoke('GetBomBalloonText', 1)
    entities = ann.invoke('GetAttachedEntities3') or ()
    require(item in rows and note.invoke('IsBomBalloon') and note.invoke('IsAttached')
            and ann.invoke('Layer') == DIM_LAYER and ann.invoke('GetLeaderCount') == 1
            and len(entities) == 1 and entities[0] is not None, '存在脱离零件的装配序号。')
    component = entities[0].invoke('GetComponent')
    attached = member(component) if component is not None else None
    require(attached is not None and owners.get(attached) in rows[item]['instances'],
            f'序号 {item} 的引出线未指向该明细项的组件或其子件。')
    points = ann.invoke('GetLeaderPointsAtIndex', 0)
    require(points and len(points) >= 6, '无法读取装配序号的引出线。')
    return item, attached, points[-3:]


def insert_item_references(drawing, iso, bounds, table, config, plan):
    drawing.invoke('ClearSelection2', True, returns=False)
    require(drawing.invoke('Extension').invoke('SelectByID2', iso.invoke('GetName2'), 'DRAWINGVIEW',
            0., 0., 0., False, 0, VARIANT(pythoncom.VT_DISPATCH, None), 0), '无法为等轴测图布置装配序号。')
    options = drawing.invoke('CreateAutoBalloonOptions')
    for name, value in (('Layout', 1), ('IgnoreMultiple', True), ('Style', 1), ('Size', 1),
                        ('UpperTextContent', 1), ('Layername', DIM_LAYER), ('ItemOrder', 4),
                        ('ItemNumberStart', 1), ('ItemNumberIncrement', 1),
                        ('LeaderAttachmentToFaces', True)):
        options.put(name, value)
    notes = drawing.invoke('AutoBalloon5', options.dispatch) or ()
    rows, _ = read_bom(table, config, plan['members'])
    placed = []
    for note in notes:
        item, _, target = leader_attachment(note, rows, plan['owners'])
        ann = note.invoke('GetAnnotation')
        _, _, z = ann.invoke('GetPosition')
        placed.append((item, target[:2], z, ann))
    for (_, _, z, ann), (x, y) in balloon_layout(placed, bounds):
        text_format(ann, .0035)
        require(ann.invoke('SetPosition2', x, y, z), '无法排列装配序号。')


def crosses(a, b, c, d):
    def turn(p, q, r):
        return (q[0]-p[0])*(r[1]-p[1]) - (q[1]-p[1])*(r[0]-p[0])

    return turn(a,b,c)*turn(a,b,d) < -1e-18 and turn(c,d,a)*turn(c,d,b) < -1e-18


def column_positions(column, x, lo, hi, gap):
    if not column:
        return []
    # Fit evenly spaced positions to the anchors while keeping the labels inside the view band.
    center = sum(entry[1][1] for entry in column) / len(column)
    half = (len(column)-1)*gap/2
    start = max(lo, min(center-half, hi-2*half))
    return [(entry, (x, start+i*gap)) for i, entry in enumerate(column)]


def balloon_layout(entries, bounds):
    if not entries:
        return []
    x0, y0, x1, y1 = bounds
    lo, hi, gap = y0, y1, .010
    if 2 * (int((hi - lo) / gap) + 1) < len(entries):
        slots = (len(entries) + 1) // 2
        gap = max(.0065, (hi - lo) / max(1, slots - 1))
    capacity = int((hi - lo) / gap) + 1
    require(2 * capacity >= len(entries), '等轴测图旁没有足够的空间排列序号。')
    items = sorted(entries, key=lambda e: int(e[0]))
    choices = []
    # Keep the native BOM numbers. Try cyclic splits and choose the one with the fewest leader crossings.
    for start in range(len(items)):
        order = items[start:] + items[:start]
        for count in range(max(0,len(order)-capacity), min(capacity,len(order))+1):
            if count in (0,len(order)) and start:
                continue
            right = order[:count][::-1]
            left = order[count:]
            points = column_positions(left, x0-.009, lo, hi, gap)
            points += column_positions(right, x1+.009, lo, hi, gap)
            crossings = sum(crosses(pos, a[1], other, b[1]) for i,(a,pos) in enumerate(points)
                            for b,other in points[i+1:])
            length = sum(dist(pos, a[1])**2 for a,pos in points)
            choices.append(((crossings,length), points))
    return min(choices, key=lambda candidate: candidate[0])[1]


def read_item_references(views, rows, owners):
    records = {}
    for view in views:
        for note in view.invoke('GetNotes') or ():
            if not note.invoke('IsBomBalloon'):
                continue
            item, component, target = leader_attachment(note, rows, owners)
            require(item not in records, '装配序号重复。')
            ann = note.invoke('GetAnnotation')
            records[item] = {'view': view.invoke('GetName2'), 'component': component, 'listed_component': owners[component],
                             'position_mm': [round(p*1000, 4) for p in ann.invoke('GetPosition')[:2]],
                             'attachment_mm': [round(p*1000, 4) for p in target[:2]]}
    return records


def read_assembly_annotations(drawing, views, config, plan):
    tables = drawing.invoke('GetFirstView').invoke('GetTableAnnotations') or ()
    require(len(tables) == 1, '重开后明细栏数量不一致。')
    rows, cells = read_bom(tables[0], config, plan['members'])
    items = read_item_references(views, rows, plan['owners'])
    missing = sorted(set(rows) - set(items), key=int)
    clockwise = measured_order(items)
    require(clockwise == sorted(items, key=int), '装配序号未按顺时针顺序排列。')
    return {'scope': plan['scope'], 'rows': rows, 'cells': cells, 'item_references': items, 'unlabeled_items': missing,
            'clockwise_items': clockwise, 'bom_bounds_mm': plan['bom_bounds_mm']}


def measured_order(items):
    columns = {}
    for item, data in items.items():
        x, y = data['position_mm']
        columns.setdefault(x, []).append((y,item))
    require(len(columns) <= 2, '装配序号未按两列对齐。')
    if not columns:
        return []
    if len(columns) == 1:
        column, = columns.values()
        ids = [item for _,item in sorted(column)]
        # A compact assembly may use just one side of the view.
        return sorted(ids, key=int) if ids in (sorted(ids, key=int), sorted(ids,key=int,reverse=True)) else ids
    left, right = (columns[x] for x in sorted(columns))
    order = [item for _,item in sorted(right, reverse=True)] + [item for _,item in sorted(left)]
    start = order.index(min(order, key=int))
    return order[start:] + order[:start]



def label_assembly(drawing, verification):
    # Keep GB/T assembly sheets free of cluttered disclaimer notes; audit details live in 执行报告.json.
    return None
