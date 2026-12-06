"""Read compact SolidWorks feature and face evidence for single-part workflows."""

from collections import Counter
from math import isfinite, sqrt


SURFACES = {4001: 'plane', 4002: 'cylinder', 4003: 'cone', 4004: 'sphere', 4005: 'torus',
            4006: 'spline', 4007: 'blend', 4008: 'offset', 4009: 'extruded_surface',
            4010: 'revolved_surface'}
FACE_LIMIT = 600


def canonical_axis(direction):
    length = sqrt(sum(value ** 2 for value in direction))
    if length == 0:
        return None
    first = next(value for value in direction if abs(value) > length * 1e-7)
    sign = 1 if first > 0 else -1
    return tuple(round(value / length * sign, 6) for value in direction)


def positive_mm(value):
    if isinstance(value, (int, float)) and isfinite(value) and value > 0:
        return round(value * 1000, 6)
    return None


def part_signals(doc):
    from native_sw import features

    feature_types = Counter()
    thread_features = []
    for feature in features(doc):
        if feature.optional('IsSuppressed', False):
            continue
        kind = str(feature.invoke('GetTypeName2'))
        feature_types[kind] += 1
        if kind != 'HoleWzd' or (definition := feature.optional('GetDefinition')) is None:
            continue
        designation = definition.optional('FastenerSize', '')
        diameter = positive_mm(definition.optional('ThreadDiameter'))
        depth = positive_mm(definition.optional('ThreadDepth'))
        if isinstance(designation, str) and designation.strip() and diameter is not None and depth is not None:
            thread_class = definition.optional('ThreadClass')
            thread_class = thread_class.strip() if isinstance(thread_class, str) else ''
            thread_features.append({
                'designation': designation.strip(),
                'thread_diameter_mm': diameter,
                'thread_depth_mm': depth,
                'tap_drill_diameter_mm': positive_mm(definition.optional('TapDrillDiameter')),
                'tap_drill_depth_mm': positive_mm(definition.optional('TapDrillDepth')),
                'thread_class': thread_class or None,
            })
    bodies = doc.invoke('GetBodies2', 0, False) or ()
    total_faces = sum(body.invoke('GetFaceCount') for body in bodies)
    inventory = {'feature_types': dict(feature_types), 'face_count': total_faces,
                 'hole_wizard_threads': sorted({row['designation'] for row in thread_features}),
                 'hole_wizard_thread_features': thread_features}
    if total_faces > FACE_LIMIT:
        return {**inventory, 'faces_sampled': False}

    surfaces = Counter()
    cylinders = Counter()
    planes = Counter()
    for body in bodies:
        for face in body.invoke('GetFaces') or ():
            surface = face.invoke('GetSurface')
            kind = surface.invoke('Identity')
            surfaces[SURFACES.get(kind, str(kind))] += 1
            if kind == 4001 and (direction := canonical_axis(face.invoke('Normal'))):
                planes[direction] += face.invoke('GetArea') * 1e6
            if kind == 4002:
                *center, dx, dy, dz, radius = surface.invoke('CylinderParams')
                direction = canonical_axis((dx, dy, dz))
                if direction is None:
                    continue
                along = sum(a * b for a, b in zip(center, direction))
                origin = tuple(round((p - along * d) * 1000, 3) for p, d in zip(center, direction))
                interior = bool(face.invoke('FaceInSurfaceSense'))
                cylinders[interior, direction, origin, round(2 * radius * 1000, 4)] += 1
    return {
        **inventory, 'faces_sampled': True,
        'surfaces': dict(surfaces),
        'cylinders': [
            {'interior': interior, 'direction': list(direction), 'axis_origin_mm': list(origin),
             'diameter_mm': diameter, 'faces': count}
            for (interior, direction, origin, diameter), count in sorted(cylinders.items())
        ],
        'plane_pairs': [
            {'direction': list(direction), 'total_area_mm2': round(area, 4)}
            for direction, area in planes.most_common()
        ],
    }
