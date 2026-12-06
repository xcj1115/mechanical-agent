"""Bounded conversion of source-evidenced planar profiles into extrusion plans."""
from __future__ import annotations

from collections import defaultdict
from itertools import combinations
from math import dist, isclose, isfinite
import re

from connections import WorkbenchError
from native_sw import require


TOL = 0.002


def polygon_area(points):
    return abs(sum(x * v - u * y for (x, y), (u, v)
                   in zip(points, points[1:] + points[:1]))) / 2


def segment_distance(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    along = max(0, min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy)))
    return dist(p, (a[0] + along * dx, a[1] + along * dy))


def cross(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def inside(point, edges):
    x, y = point
    return sum((a[1] > y) != (b[1] > y)
               and x < a[0] + (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1])
               for a, b in edges) % 2 == 1


def entity_rows(data):
    replaced = set((data.get('block_expansion') or {}).get('resolved', ()))
    return {str(e['id']).upper(): e for e in data['evidence']
            if e.get('id') and e['id'] not in replaced and str(e['space']).casefold() in ('model', '*model_space')}


def geometry_points(row):
    points = row.get('vertices_xy_bulge')
    require(points and (row.get('closed') or row.get('Closed'))
            and (row.get('extrusion') or row.get('Normal') or [0., 0., 1.]) == [0., 0., 1.]
            and not (row.get('elevation') or row.get('Elevation'))
            and all(abs(p[2]) < 1e-12 for p in points), '只支持 XY 平面内由直线构成的闭合多段线。')
    return [tuple(p[:2]) for p in points]


def line_ends(row):
    a, b = (row.get('start') or row.get('StartPoint')), (row.get('end') or row.get('EndPoint'))
    require(a and b and abs(a[2]) < TOL and abs(b[2]) < TOL, '轮廓或佐证线必须在 XY 平面。')
    return tuple(a[:2]), tuple(b[:2])


def ordered_polygon(rows):
    if len(rows) == 1 and rows[0]['type'] in ('LWPOLYLINE', 'AcDbPolyline'):
        return geometry_points(rows[0])
    require(3 <= len(rows) <= 40 and all(r['type'] in ('LINE', 'AcDbLine') for r in rows),
            '所选轮廓必须为一条闭合直线多段线，或按环路相连的 3–40 根线。')
    edges = [line_ends(r) for r in rows]
    points = list(edges.pop(0))
    while edges:
        matches = [(i, edge[b]) for i, edge in enumerate(edges) for b in (0, 1)
                   if dist(points[-1], edge[1-b]) < TOL]
        require(len(matches) == 1, '所选轮廓线未闭合、分叉或重复。')
        i, next_point = matches[0]
        edges.pop(i)
        points.append(next_point)
    require(dist(points[-1], points[0]) < TOL, '所选轮廓没有闭合。')
    return points[:-1]


def validate_plan(points, depth, holes, evidence, coverage, *, combine_through_holes=False):
    require(3 <= len(points) <= 80 and 0.01 <= depth <= 100_000 and all(
        isfinite(v) for point in points for v in point), '轮廓数量、坐标或厚度超出支持范围。')
    require(all(dist(a, b) > TOL for a, b in combinations(points, 2)), '轮廓包含重复顶点。')
    area = polygon_area(points)
    require(area > TOL, '轮廓面积无效。')
    edges = list(zip(points, points[1:] + points[:1]))
    for (a, b), (c, d) in combinations(edges, 2):
        if {a, b} & {c, d}:
            continue
        require(not ((cross(a, b, c) * cross(a, b, d) < 0 and cross(c, d, a) * cross(c, d, b) < 0)
                     or min(segment_distance(p, u, v) for p, u, v in
                            ((a, c, d), (b, c, d), (c, a, b), (d, a, b))) <= TOL),
                '轮廓自交或局部边界重叠。')
    for x, y, radius in holes:
        require(radius > TOL and inside((x, y), edges)
                and min(segment_distance((x, y), a, b) for a, b in edges) > radius + TOL,
                '孔不完全位于外轮廓内或离边界太近。')
    require(all(dist(a[:2], b[:2]) > a[2] + b[2] + TOL for a, b in combinations(holes, 2)), '孔重叠。')
    x0, y0 = min(p[0] for p in points), min(p[1] for p in points)
    combined = bool(holes and combine_through_holes)
    ordered = [{'feature': '拉伸基体', 'sketch': '主视轮廓', 'depth_mm': depth,
                'reason': '已核对的主轮廓沿厚度方向拉伸，一次建立连续基体。'}]
    if combined:
        ordered[0].update(sketch='外轮廓与通孔内环', hole_count=len(holes),
                          reason='外轮廓与全部孔在同一基准面，孔跨全厚且互不相交，可在一次拉伸中形成。')
    elif holes:
        ordered.append({'feature': '贯穿切除', 'sketch': '共面孔位', 'hole_count': len(holes),
                        'reason': '同基准、同方向的通孔在一个草图中定义，合并为一次切除。'})
    source_ids = next((evidence[key] for key in ('main_outline','outline') if key in evidence), [])
    model_datum = {'origin_dwg_xy_mm': [x0, y0], 'references': source_ids if isinstance(source_ids, list) else [source_ids],
                   'source': '已核对主轮廓的左、下边界，按原图方向建立坐标',
                   'axes': {'x': '主图向右', 'y': '主图向上', 'z': '由厚度证据确定的正向拉伸'},
                   'scope': '建模坐标基准；图纸未明确的制造或 GD&T 基准待确认'}
    return {'outer_mm': [(x - x0, y - y0) for x, y in points], 'depth_mm': depth,
            'datum': model_datum, 'ordered_operations': ordered,
            'holes_mm': [(x - x0, y - y0, r) for x, y, r in holes],
            'area_mm2': area, 'envelope_mm': [max(p[0] for p in points) - x0, max(p[1] for p in points) - y0, depth],
            'evidence': evidence, 'coverage': coverage, 'combine_through_holes': combined}


def matching_measurement(row, expected):
    val = row.get('measurement', row.get('Measurement'))
    override = row.get('text', row.get('TextOverride'))
    scale = row.get('dimlfac', row.get('LinearScaleFactor'))
    return ('dimension' in row['type'].casefold() and isinstance(val, (int, float))
            and override in ('', '<>', None) and (scale is None or isclose(scale, 1.))
            and isclose(val, expected, abs_tol=TOL))


def selected_plan(data, spec):
    rows = entity_rows(data)

    def selected(field):
        handles = spec.get(field)
        require(isinstance(handles, list) and 0 < len(handles) <= 40, f'请在 {field} 中填写已核对的图元 ID。')
        ids = [str(h).upper() for h in handles]
        require(len(set(ids)) == len(ids) and set(ids) <= rows.keys(), f'{field} 有重复图元或图元不在模型空间。')
        return [rows[h] for h in ids]

    require(spec.get('operation') == 'partial_base_v1' and spec.get('units') == 'mm'
            and spec.get('source_sha256') == data['source_sha256'],
            '局部建模方案须绑定此图纸版本，并显式指定 mm 和 partial_base_v1。')
    require(data['insunits_code'] in (None, 0, 4) and not data['truncated'],
            '局部建模输入与毫米单位冲突，或未完整读取。')
    outer = selected('outline_ids')
    depth_dimension = selected('depth_dimension_ids')
    require(len(depth_dimension) == 1, '厚度必须对应一个明确的尺寸。')
    depth = depth_dimension[0].get('Measurement', depth_dimension[0].get('measurement'))
    require(isinstance(depth, (int, float)) and matching_measurement(depth_dimension[0], depth),
            '厚度标注无原生测量值或与所标比例不一致。')
    depth_edges = selected('depth_edge_ids')
    require(len(depth_edges) >= 2 and all(e['type'] in {'LINE', 'AcDbLine'} and
                isclose(dist(*line_ends(e)), depth, abs_tol=TOL) for e in depth_edges), '视图几何未支持所选厚度。')
    width = selected('plan_dimension_ids')
    polygon = ordered_polygon(outer)
    plan = validate_plan(polygon, depth, [], {'outline': [r['id'] for r in outer],
                         'thickness_dimensions': [r['id'] for r in depth_dimension],
                         'thickness_edges': [r['id'] for r in depth_edges],
                         'plan_dimensions': [r['id'] for r in width],
                         'units': 'mm from INSUNITS and reviewed spec' if data['insunits_code'] == 4 else 'mm declared in reviewed spec'},
                         'partial_base_only')
    require(len(width) == 2 and all(matching_measurement(d, v) for d, v in zip(width, plan['envelope_mm'])),
            '底座两个平面方向必须与对应原生标注一致。')
    return plan


POLYLINE_TYPES = {'LWPOLYLINE', 'AcDbPolyline'}
LINE_TYPES = {'LINE', 'AcDbLine'}
CIRCLE_TYPES = {'CIRCLE', 'AcDbCircle'}


def unique_rectangles(outlines, lines):
    results = []
    for row in outlines:
        try:
            pts = geometry_points(row)
        except WorkbenchError:
            continue
        xs, ys = sorted({p[0] for p in pts}), sorted({p[1] for p in pts})
        if len(pts) == 4 and len(xs) == len(ys) == 2 and all(
                isclose(a[0], b[0], abs_tol=TOL) or isclose(a[1], b[1], abs_tol=TOL)
                for a, b in zip(pts, pts[1:]+pts[:1])):
            results.append(((xs[0],ys[0],xs[1],ys[1]), [row['id']]))
    horizontal, vertical = defaultdict(list), defaultdict(list)
    for row in lines:
        (x,y), (u,v) = line_ends(row)
        x,y,u,v = (round(w, 6) for w in (x,y,u,v))
        if y == v and abs(x-u) > TOL:
            horizontal[tuple(sorted((x,u)))].append((y,row['id']))
        elif x == u and abs(y-v) > TOL:
            vertical[(x,*sorted((y,v)))].append(row['id'])
    for (a,c), values in horizontal.items():
        for (b,h1),(d,h2) in combinations(sorted(values), 2):
            v1,v2 = vertical.get((a,b,d), ()), vertical.get((c,b,d), ())
            if d-b > TOL and len(v1) == len(v2) == 1:
                results.append(((a,b,c,d), [h1,h2,v1[0],v2[0]]))
    return results


def boundary_dimensions(rows, box, axis):
    a,b,c,d = box
    targets = (((a,b),(c,b)), ((a,d),(c,d))) if axis == 0 else (((a,b),(a,d)), ((c,b),(c,d)))
    matches = []
    for row in rows:
        kind = row['type']
        if ((kind == 'DIMENSION' and (not isinstance(row.get('dimtype'), int) or row['dimtype'] & 7 not in (0,1)))
                or kind not in ('DIMENSION', 'AcDbAlignedDimension', 'AcDbRotatedDimension')):
            continue
        p,q = row.get('defpoint2') or row.get('ExtLine1Point'), row.get('defpoint3') or row.get('ExtLine2Point')
        if not p or not q or max(abs(p[2]),abs(q[2])) >= TOL:
            continue
        p,q = sorted((p[:2],q[:2]), key=lambda pt: pt[axis])
        if not any(max(dist(p,u), dist(q,v)) < TOL for u,v in targets):
            continue
        require(matching_measurement(row, box[axis+2]-box[axis]), '原生尺寸覆盖了轮廓边，但标注显示值或比例与几何不一致。')
        matches.append(row['id'])
    return matches


def native_plate_plan(data, rows):
    """Recognize an explicitly dimensioned two-view plate without an English sample marker."""
    require(data['insunits_code'] == 4 and not data['truncated'] and not data['xref_blocks'],
            '自动建模需要完整、按毫米 1:1 绘制的图纸；请核对单位和外部参照。')
    allowed = POLYLINE_TYPES | LINE_TYPES | CIRCLE_TYPES | {'TEXT','MTEXT','AcDbText','AcDbMText'}
    require(not data['unsupported_model_entities'] and all(r['type'] in allowed or 'dimension' in r['type'].casefold()
            for r in rows), '图纸有未解释的块、曲线或标注对象；请提交核对后的建模方案。')
    lines = [r for r in rows if r['type'] in LINE_TYPES]
    circles = [r for r in rows if r['type'] in CIRCLE_TYPES]
    outlines = [r for r in rows if r['type'] in POLYLINE_TYPES]
    require(len(lines)+len(outlines)+len(circles) <= 150, '图纸包含多个视图或较复杂的几何，需要先确定建模范围。')
    boxes = unique_rectangles(outlines, lines)
    expected_ids = {r['id'] for r in outlines+lines}
    measures = [r for r in rows if 'dimension' in r['type'].casefold()]
    models = []
    for (a,b,c,d), front in boxes:
        widths = boundary_dimensions(measures, (a,b,c,d), 0)
        heights = boundary_dimensions(measures, (a,b,c,d), 1)
        if not widths or not heights:
            continue
        for (u,v,w,z), side in boxes:
            if z >= b or max(abs(a-u), abs(c-w)) >= TOL or set(front) & set(side):
                continue
            depths = boundary_dimensions(measures, (u,v,w,z), 1)
            if not depths:
                continue
            holes = []
            for row in circles:
                p = row.get('center') or row.get('Center')
                radius = row.get('radius') or row.get('Radius')
                if not (p and radius and abs(p[2]) < TOL and a < p[0] < c and b < p[1] < d
                        and (row.get('extrusion') or row.get('Normal') or [0.,0.,1.]) == [0.,0.,1.]):
                    break
                holes.append((*p[:2], radius))
            if len(holes) != len(circles):
                continue
            required_edges = sorted({round(x+s*r, 6) for x, _, r in holes for s in (-1,1)})
            observed, side_edges = [], []
            for row in lines:
                if row['id'] in (*front, *side):
                    continue
                (x,y),(p,q) = line_ends(row)
                if abs(x-p) < TOL and abs(min(y,q)-v) < TOL and abs(max(y,q)-z) < TOL:
                    observed.append(x)
                    side_edges.append(row['id'])
            if (expected_ids != {*front,*side,*side_edges} or len(observed) != len(required_edges)
                    or any(abs(x-y) >= TOL for x,y in zip(sorted(observed), required_edges))):
                continue
            models.append(validate_plan([(a,b),(c,b),(c,d),(a,d)], z-v, holes,
                          {'main_outline': front, 'side_outline': side, 'width_dimensions': widths,
                           'height_dimensions': heights, 'thickness_dimensions': depths, 'side_edges': side_edges,
                           'holes': [r['id'] for r in circles], 'units': 'mm from INSUNITS',
                           'projection': 'aligned main and lower thickness view; hole edges match both depths'},
                          'complete_for_supported_plate', combine_through_holes=True))
    require(len(models) == 1, '没有唯一可核对的板件：须有对正的主图和厚度图、原生长宽厚标注；通孔还须在厚度图上有贯穿边。')
    return models[0]


def plate_plan(data):
    """Strictly recognize a documented, axis-aligned plate template, never an arbitrary drawing."""
    rows = list(entity_rows(data).values())
    declarations = [(row, re.fullmatch(r'PLATE\s+(\d+(?:\.\d+)?)\s*x\s*(\d+(?:\.\d+)?)\s*x\s*(\d+(?:\.\d+)?)\s*mm'
                    r'\s*/\s*(\d+)\s*x\s*DIA\s*(\d+(?:\.\d+)?)\s*THRU',
                    str(row.get('text') or row.get('TextString') or ''), re.I)) for row in rows]
    declarations = [(r, m) for r, m in declarations if m]
    if not declarations:
        if not any('dimension' in row['type'].casefold() or row['type'] in ('CIRCLE', 'ARC', 'AcDbCircle', 'AcDbArc')
                   for row in rows):
            raise WorkbenchError('未发现独立零件尺寸或圆弧特征；这类图框不能转实体。')
        return native_plate_plan(data, rows)
    require(len(declarations) == 1 and data['insunits_code'] in (4, None) and not data['truncated']
            and not data['xref_blocks'], '板件输入存在多组要求、单位冲突、外部参照或读取截断。')
    declaration, match = declarations[0]
    w, h, thick, count, dia = map(float, match.groups())

    def rectangle(width, height):
        candidates = []
        for row in rows:
            if row['type'] not in ('LWPOLYLINE', 'AcDbPolyline'):
                continue
            try:
                pts = geometry_points(row)
            except WorkbenchError:
                continue
            xx = sorted({p[0] for p in pts})
            yy = sorted({p[1] for p in pts})
            if len(pts) == 4 and len(xx) == len(yy) == 2 and isclose(xx[1] - xx[0], width, abs_tol=TOL) and isclose(yy[1] - yy[0], height, abs_tol=TOL):
                candidates.append((row, pts))
        require(len(candidates) == 1, '无唯一轮廓与板件宽度、高度或厚度对应。')
        return candidates[0]

    upper, poly = rectangle(w, h)
    side, side_poly = rectangle(w, thick)
    require(upper != side and isclose(min(p[0] for p in poly), min(p[0] for p in side_poly), abs_tol=TOL)
            and max(p[1] for p in side_poly) < min(p[1] for p in poly), '两个视图没有按板件模板对正。')
    circles = [e for e in rows if e['type'] in ('CIRCLE', 'AcDbCircle')]
    holes = []
    require(len(circles) == count <= 32, '贯通孔数量与圆实体不完全匹配。')
    for e in circles:
        center = e.get('center') or e.get('Center')
        radius = e.get('radius', e.get('Radius'))
        require(center and abs(center[2]) < TOL and (e.get('extrusion') or e.get('Normal') or [0., 0., 1.]) == [0., 0., 1.]
                and isclose(radius * 2, dia, abs_tol=TOL), '圆实体不在同一平面或与孔径标注冲突。')
        holes.append((*center[:2], radius))
    dim = [r['id'] for r in rows if matching_measurement(r, w)]
    require(dim, '没有找到能佐证板宽的原生尺寸。')
    predicted = sorted({round(x + sign * r, 5) for x, _, r in holes for sign in (-1, 1)})
    ylo, yhi = sorted({p[1] for p in side_poly})
    observed, side_edges = set(), []
    for row in rows:
        if row['type'] not in ('LINE', 'AcDbLine'):
            continue
        a, b = line_ends(row)
        if abs(a[0] - b[0]) < TOL and abs(min(a[1], b[1]) - ylo) < TOL and abs(max(a[1], b[1]) - yhi) < TOL:
            observed.add(round(a[0], 5))
            side_edges.append(row['id'])
    require(len(predicted) == len(observed)
            and all(isclose(a, b, abs_tol=TOL) for a, b in zip(predicted, sorted(observed))),
            '侧视图的贯通孔边缘与主视圆投影不一致。')
    geometry = [r for r in rows if r['type'] in ('LWPOLYLINE', 'AcDbPolyline', 'LINE', 'AcDbLine',
                                               'CIRCLE', 'AcDbCircle', 'ARC', 'AcDbArc')]
    require({r['id'] for r in geometry} == {upper['id'], side['id'], *side_edges, *(r['id'] for r in circles)}
            and not data['unsupported_model_entities']
            and not any(r['type'] in ('INSERT', 'AcDbBlockReference', 'ELLIPSE', 'POLYLINE') for r in rows),
            '模型空间还有未解释的几何，停止自动生成。')
    return validate_plan(poly, thick, holes, {'main_outline': upper['id'], 'side_outline': side['id'],
                         'declared_spec': declaration['id'], 'width_dimensions': dim, 'side_edges': side_edges,
                         'holes': [r['id'] for r in circles], 'units': 'mm in source declaration'}, 'complete_for_supported_plate')
