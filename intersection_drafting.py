"""Measured nominal dimensions for a proven equal orthogonal cylinder intersection."""

from math import dist, isclose

from drawing_layout import paper_point
from drafting_exchange import OUTLINE
from native_sw import require
from reconstruction import segment_distance


def intersection_model(geometry, limits, signals):
    cylinders = signals.get('cylinders', ())
    if (geometry.get('body_count') != 1 or not limits or set(signals.get('surfaces', ())) != {'cylinder'}
            or len(cylinders) != 2 or any(row['interior'] for row in cylinders)):
        return None
    first, second = cylinders
    a, b = first['direction'], second['direction']
    u, v = (max(range(3), key=lambda i: abs(direction[i])) for direction in (a, b))
    diameter = first['diameter_mm']
    if (u == v or min(abs(a[u]), abs(b[v])) < .999999
            or not isclose(second['diameter_mm'], diameter, abs_tol=.002, rel_tol=0)):
        return None
    r = diameter / 2
    center = list(first['axis_origin_mm'])
    center[u] = second['axis_origin_mm'][u]
    w = next(i for i in range(3) if i not in (u, v))
    if (abs(center[w] - second['axis_origin_mm'][w]) > .002
            or any(abs(endpoint * 1000 - (center[i] + sign * r)) > .003
                   for i, pair in enumerate(limits) for endpoint, sign in zip(pair, (-1, 1)))
            or not isclose(geometry['volume_mm3'], 16 * r**3 / 3, rel_tol=2e-4)):
        return None
    return {'center_m': [value / 1000 for value in center], 'diameter_mm': diameter, 'axes': [u, v]}


def projected_dimensions(intersection, objects, views, outline_bounds):
    diameter = intersection['diameter_mm']
    rows = []
    axes = []
    for obj, view, box in zip(objects[:3], views[:3], outline_bounds[:3], strict=True):
        transform = obj.invoke('ModelToViewTransform').invoke('ArrayData')
        axis = max(range(3), key=lambda i: abs(transform[i * 3 + 2]))
        axes.append(axis)
        require(abs(transform[axis * 3 + 2]) > .999999, '相贯体投影方向不是模型主轴。')
        x, y = (value * 1000 for value in paper_point(transform, intersection['center_m']))
        scale = transform[12]
        r = diameter * scale / 2
        require(dist(box, [x-r, y-r, x+r, y+r]) < .025, '相贯体导出轮廓、投影中心或比例与模型不符。')
        circular = axis in intersection['axes']
        # Witness the extreme points of the two circular projections or the square projection.
        if circular:
            a, b, at, kind = [x-r, y], [x+r, y], [x, y+r+8.], 'diameter_between'
        else:
            a, b, at, kind = [x-r, y+r], [x+r, y+r], [x, y+r+8.], 'linear'
        rows.append({'kind': kind, 'view': view['name'], 'face': None, 'axis': axis,
                     'role': 'intersection_diameter' if circular else 'intersection_span',
                     'nominal': True, 'a': a, 'b': b, 'at': at, 'scale': scale, 'mm': diameter})
    require(len(set(axes)) == 3, '相贯体需要两个轴向投影及第三个正交投影。')
    return rows


def verify_witnesses(model, rows):
    from ezdxf.path import make_path

    segments = []
    for edge in model:
        if (edge.dxf.layer in {OUTLINE, '1轮廓实线层'}
                and edge.dxftype() in {'LINE', 'ARC', 'CIRCLE', 'ELLIPSE', 'SPLINE', 'LWPOLYLINE', 'POLYLINE'}):
            points = [tuple(p)[:2] for p in make_path(edge).flattening(.003)]
            segments.extend((a, b) for a, b in zip(points, points[1:]) if a != b)
    for row in rows:
        if not str(row.get('role') or '').startswith(('intersection_', 'rod_', 'polygon_head_', 'lug_', 'emblem_')):
            continue
        points = (row['b'],) if row['kind'] == 'radius' else (row['a'],) if row['role'] == 'lug_axis_from_base' else (row['a'], row['b'])
        for point in points:
            require(any(segment_distance(point, a, b) < .015 for a, b in segments),
                    f'尺寸 {row["role"]} 的界线起点 ({point[0]:.3f}, {point[1]:.3f}) 未落到导出轮廓。')
