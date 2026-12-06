"""Deterministic 3D pre-CAD geometric assembly verifier (0 LLM tokens, <5 ms).

Checks a compiled assembly manifest against host-part datum interfaces before launching SolidWorks:
  1. 3D World AABB connectivity graph (detects floating/disconnected parts).
  2. Global envelope sanity vs expected drawing envelope.
  3. Coaxial alignment of fasteners, bushings, and set screws against real host hole/boss coordinates.
  4. Flanged-cover counterbore outward polarity check (detects 180° flipped covers).
"""
from __future__ import annotations

from collections import deque
from math import hypot


def compute_world_aabb(inst_compiled: dict, local_aabb) -> list[float] | None:
    """Transform a 6-element local AABB [x0, y0, z0, x1, y1, z1] into world AABB [min_x..max_z]."""
    if not (isinstance(local_aabb, (list, tuple)) and len(local_aabb) == 6):
        return None
    ox, oy, oz = (float(v) for v in inst_compiled['origin_mm'])
    xa = [float(v) for v in inst_compiled['x_axis']]
    ya = [float(v) for v in inst_compiled['y_axis']]
    za = [float(v) for v in inst_compiled['z_axis']]
    x0, y0, z0, x1, y1, z1 = (float(v) for v in local_aabb)
    xs, ys, zs = [], [], []
    for lx in (x0, x1):
        for ly in (y0, y1):
            for lz in (z0, z1):
                xs.append(ox + xa[0] * lx + ya[0] * ly + za[0] * lz)
                ys.append(oy + xa[1] * lx + ya[1] * ly + za[1] * lz)
                zs.append(oz + xa[2] * lx + ya[2] * ly + za[2] * lz)
    return [
        round(min(xs), 3), round(min(ys), 3), round(min(zs), 3),
        round(max(xs), 3), round(max(ys), 3), round(max(zs), 3),
    ]


def _local_to_world(inst_compiled: dict, pt_local: tuple[float, float, float]) -> tuple[float, float, float]:
    ox, oy, oz = (float(v) for v in inst_compiled['origin_mm'])
    xa = [float(v) for v in inst_compiled['x_axis']]
    ya = [float(v) for v in inst_compiled['y_axis']]
    za = [float(v) for v in inst_compiled['z_axis']]
    lx, ly, lz = pt_local
    return (
        ox + xa[0] * lx + ya[0] * ly + za[0] * lz,
        oy + xa[1] * lx + ya[1] * ly + za[1] * lz,
        oz + xa[2] * lx + ya[2] * ly + za[2] * lz,
    )


def _aabb_gap(a: list[float], b: list[float]) -> float:
    dx = max(0.0, a[0] - b[3], b[0] - a[3])
    dy = max(0.0, a[1] - b[4], b[1] - a[4])
    dz = max(0.0, a[2] - b[5], b[2] - a[5])
    return (dx * dx + dy * dy + dz * dz) ** 0.5


def audit_manifest_geometry(
    compiled: dict,
    by_item: dict[str, dict],
    *,
    base_item: str = '1',
    expected_envelope_mm: list | None = None,
) -> dict:
    """Run deterministic 3D geometric sanity checks on a compiled manifest.

    Returns {'ok': bool, 'issues': [dict...], 'world_aabbs': [list|None...], 'envelope_mm': [lx, ly, lz]|None}.
    """
    instances = compiled.get('instances') or []
    issues: list[dict] = []
    world_aabbs: list[list[float] | None] = []

    for inst in instances:
        entry = by_item.get(str(inst['item'])) or {}
        world_aabbs.append(compute_world_aabb(inst, entry.get('local_aabb_mm')))

    valid_boxes = [b for b in world_aabbs if b is not None]
    total_env = None
    if valid_boxes:
        mn = [min(b[i] for b in valid_boxes) for i in range(3)]
        mx = [max(b[i + 3] for b in valid_boxes) for i in range(3)]
        total_env = [round(mx[i] - mn[i], 2) for i in range(3)]

    # 1. Global envelope sanity vs assembly drawing expectation
    if total_env and isinstance(expected_envelope_mm, (list, tuple)) and len(expected_envelope_mm) == 3:
        try:
            exp = [float(v) for v in expected_envelope_mm]
            axis_names = ('X(长)', 'Y(高)', 'Z(宽)')
            for i in range(3):
                if exp[i] > 10.0 and total_env[i] > exp[i] * 1.28:
                    issues.append({
                        'code': 'ENVELOPE_BLOAT',
                        'severity': 'warning',
                        'message': (
                            f'预计总包络 {axis_names[i]}={total_env[i]} mm 超出总装图预期 {exp[i]} mm 达 '
                            f'{round(100 * (total_env[i] / exp[i] - 1), 1)}%，请检查是否有零件悬空或偏离安装位。'
                        ),
                    })
        except (TypeError, ValueError):
            pass

    # 2. 3D AABB Connectivity Graph (BFS from base_item) -> detect floating parts
    base_idx = next((i for i, inst in enumerate(instances) if str(inst['item']) == str(base_item)), 0)
    if instances and world_aabbs[base_idx] is not None:
        visited = {base_idx}
        q = deque([base_idx])
        while q:
            u = q.popleft()
            bu = world_aabbs[u]
            if bu is None:
                continue
            for v in range(len(instances)):
                if v in visited or world_aabbs[v] is None:
                    continue
                if _aabb_gap(bu, world_aabbs[v]) <= 3.5:
                    visited.add(v)
                    q.append(v)
        for idx, inst in enumerate(instances):
            if idx not in visited and world_aabbs[idx] is not None:
                entry = by_item.get(str(inst['item'])) or {}
                nearest_gap = min(
                    (_aabb_gap(world_aabbs[idx], world_aabbs[u]) for u in visited if world_aabbs[u] is not None),
                    default=999.0,
                )
                issues.append({
                    'code': 'FLOATING_PART',
                    'instance_index': idx,
                    'item': str(inst['item']),
                    'message': (
                        f'实例 [{idx}] #{inst["item"]} {entry.get("name", "")} 悬空未与主体接触'
                        f'（距最近实体 {round(nearest_gap, 1)} mm，世界AABB={world_aabbs[idx]}），请核对其安装面/孔位坐标！'
                    ),
                })

    # Collect exact world host features (bolt holes, vertical clamp bosses, vertical top holes, handwheel rim/hub, horizontal shafts)
    bolt_holes_x: list[dict] = []       # holes with axis along ±X: {'x': ..., 'y': ..., 'z': ..., 'host': ...}
    vertical_bores_y: list[dict] = []   # vertical holes along Y: {'x': ..., 'z': ..., 'y_range': ..., 'kind': ..., 'host': ...}
    handwheel_handles: list[dict] = []  # axial handle holes on handwheel rims
    handwheel_bores: list[dict] = []    # horizontal handwheel hub bores
    shaft_cylinders: list[dict] = []    # horizontal turned-shaft cylindrical journals
    shaft_threads: list[dict] = []      # horizontal turned-shaft external threads
    base_box = world_aabbs[base_idx] if instances else None

    for idx, inst in enumerate(instances):
        entry = by_item.get(str(inst['item'])) or {}
        kind = str(entry.get('kind') or '')
        iface = entry.get('interfaces') if isinstance(entry.get('interfaces'), dict) else {}
        hlabel = f'#{inst["item"]} {entry.get("name", "")}'

        if kind == 'tailstock_body':
            eb = iface.get('end_bolts') or {}
            centers_yz = eb.get('centers_yz') or []
            for fx_key in ('left_face_x', 'right_face_x'):
                if fx_key in eb:
                    fx = float(eb[fx_key])
                    for cy, cz in centers_yz:
                        wx, wy, wz = _local_to_world(inst, (fx, float(cy), float(cz)))
                        bolt_holes_x.append({'x': wx, 'y': wy, 'z': wz, 'host': hlabel})
            cb = iface.get('clamp_boss') or {}
            if cb.get('x') is not None and cb.get('z') is not None:
                wx, _, wz = _local_to_world(inst, (float(cb['x']), 0.0, float(cb['z'])))
                vertical_bores_y.append({
                    'x': wx, 'z': wz, 'y_range': cb.get('bore_y_range'),
                    'diameter': cb.get('bore_diameter'), 'kind': 'clamp_boss', 'host': hlabel,
                })
            th = iface.get('top_hole') or {}
            if th.get('x') is not None:
                wx, _, wz = _local_to_world(inst, (float(th['x']), 0.0, float(th.get('z') or 0.0)))
                vertical_bores_y.append({
                    'x': wx, 'z': wz, 'y_range': [th.get('bore_top_y'), th.get('y_top')],
                    'diameter': th.get('nominal'), 'kind': 'top_hole', 'host': hlabel,
                })

        elif kind == 'flanged_cover':
            bc = iface.get('bolt_circle') or {}
            flange_mid = 0.5 * (float(bc.get('flange_from') or 0.0) + float(bc.get('flange_to') or 0.0))
            for c in bc.get('centers') or []:
                if isinstance(c, dict) and c.get('y') is not None and c.get('z') is not None:
                    wx, wy, wz = _local_to_world(inst, (flange_mid, float(c['y']), float(c['z'])))
                    bolt_holes_x.append({'x': wx, 'y': wy, 'z': wz, 'host': hlabel})

            # 4. Check flanged-cover counterbore outward polarity!
            cb = bc.get('counterbore') or {}
            from_face = str(cb.get('from_face') or '').lower()
            wbox = world_aabbs[idx]
            if base_box is not None and wbox is not None and from_face in {'left', 'right'}:
                # Direction of counterbore opening in local X: right -> +1, left -> -1
                local_open_dir = 1.0 if from_face == 'right' else -1.0
                world_open_x = local_open_dir * float(inst['x_axis'][0])
                cover_mid_x = 0.5 * (wbox[0] + wbox[3])
                base_mid_x = 0.5 * (base_box[0] + base_box[3])
                # Cover on left side of base must open toward -X; cover on right side must open toward +X
                if cover_mid_x < base_mid_x - 20.0 and world_open_x > 0.5:
                    issues.append({
                        'code': 'COVER_FLIPPED_180',
                        'instance_index': idx,
                        'item': str(inst['item']),
                        'message': (
                            f'实例 [{idx}] #{inst["item"]} {entry.get("name", "")} 位于主体左侧，但沉孔开口指向 +X（朝内撞壳体）！'
                            '必须使用 align={"x":"-X","y":"+Y"} 翻转 180° 使沉孔朝左外侧、止口朝右进入主孔。'
                        ),
                    })
                elif cover_mid_x > base_mid_x + 20.0 and world_open_x < -0.5:
                    issues.append({
                        'code': 'COVER_FLIPPED_180',
                        'instance_index': idx,
                        'item': str(inst['item']),
                        'message': (
                            f'实例 [{idx}] #{inst["item"]} {entry.get("name", "")} 位于主体右侧，但沉孔开口指向 -X（朝内撞壳体）！'
                            '必须翻转 180° 使沉孔朝右外侧。'
                        ),
                    })

        elif kind == 'handwheel':
            overall_w = float(iface.get('overall_width_mm') or 42.0)
            hub_l = float(iface.get('hub_length_mm') or 20.0)
            rim_od = float(iface.get('rim_od_mm') or 0.0)
            rim_id = float(iface.get('rim_id_mm') or 0.0)
            rim_range = iface.get('rim_x_range_mm') or (
                [0.0, round((rim_od - rim_id) / 2.0, 3)] if rim_od > rim_id > 0 else [0.0, min(20.0, overall_w)]
            )
            hub_range = iface.get('hub_x_range_mm') or [round(overall_w - hub_l, 3), round(overall_w, 3)]
            ht = iface.get('handle_thread') or {}
            if ht.get('radius') is not None:
                r_rim = float(ht['radius'])
                hr = ht.get('rim_x_range') or rim_range
                p0 = _local_to_world(inst, (float(hr[0]), r_rim, 0.0))
                p1 = _local_to_world(inst, (float(hr[1]), r_rim, 0.0))
                handwheel_handles.append({
                    'x': p1[0], 'y': p1[1], 'z': p1[2],
                    'p0': p0, 'p1': p1,
                    'axis': [float(v) for v in inst['x_axis']],
                    'nominal': float(ht.get('nominal') or 0.0),
                    'radius': r_rim,
                    'wheel_origin': [float(v) for v in inst['origin_mm']],
                    'host': hlabel,
                })
            if iface.get('bore_diameter_mm') is not None and abs(float(inst['x_axis'][0])) > 0.9:
                handwheel_bores.append({
                    'idx': idx, 'item': str(inst['item']), 'name': str(entry.get('name') or ''),
                    'p0': _local_to_world(inst, (float(hub_range[0]), 0.0, 0.0)),
                    'p1': _local_to_world(inst, (float(hub_range[1]), 0.0, 0.0)),
                    'axis': [float(v) for v in inst['x_axis']],
                    'bore_d': float(iface['bore_diameter_mm']),
                    'host': hlabel,
                })

        elif kind == 'turned_shaft_pdf' and abs(float(inst['x_axis'][0])) > 0.9:
            for seg in iface.get('segments') or []:
                if not isinstance(seg, dict):
                    continue
                d_val = seg.get('diameter')
                if isinstance(d_val, (int, float)) and seg.get('from') is not None and seg.get('to') is not None:
                    shaft_cylinders.append({
                        'item': str(inst['item']), 'name': str(entry.get('name') or ''),
                        'p0': _local_to_world(inst, (float(seg['from']), 0.0, 0.0)),
                        'p1': _local_to_world(inst, (float(seg['to']), 0.0, 0.0)),
                        'axis': [float(v) for v in inst['x_axis']],
                        'diameter': float(d_val),
                        'callout': str(seg.get('callout') or ''),
                        'local_from': float(seg['from']), 'local_to': float(seg['to']),
                    })
            for th in iface.get('threads') or []:
                if isinstance(th, dict) and th.get('nominal') is not None:
                    t0 = float(th.get('from') or 0.0)
                    t1 = float(th.get('to') or (t0 + 14.0))
                    shaft_threads.append({
                        'item': str(inst['item']), 'name': str(entry.get('name') or ''),
                        'p0': _local_to_world(inst, (t0, 0.0, 0.0)),
                        'p1': _local_to_world(inst, (t1, 0.0, 0.0)),
                        'axis': [float(v) for v in inst['x_axis']],
                        'nominal': float(th['nominal']),
                        'minor': float(th.get('minor') or 0.0),
                        'callout': str(th.get('callout') or ''),
                    })

    # 3. Verify fastener / bushing coaxial alignment against real host hole/boss coordinates
    for idx, inst in enumerate(instances):
        entry = by_item.get(str(inst['item'])) or {}
        kind = str(entry.get('kind') or '')
        ox, oy, oz = (float(v) for v in inst['origin_mm'])
        xa = [float(v) for v in inst['x_axis']]

        # Socket cap screws along ±X must align with a real bolt hole center (y, z)
        if kind == 'standard_socket_cap_screw' and bolt_holes_x and abs(xa[0]) > 0.9:
            best = min(bolt_holes_x, key=lambda h: hypot(oy - h['y'], oz - h['z']) + 0.05 * abs(ox - h['x']))
            radial_err = hypot(oy - best['y'], oz - best['z'])
            if radial_err > 2.0:
                issues.append({
                    'code': 'HOLE_MISMATCH',
                    'instance_index': idx,
                    'item': str(inst['item']),
                    'message': (
                        f'实例 [{idx}] #{inst["item"]} {entry.get("name", "")} 中心 (y={round(oy,1)}, z={round(oz,1)}) '
                        f'偏离宿主 {best["host"]} 实测螺栓孔 (y={round(best["y"],1)}, z={round(best["z"],1)}) 达 {round(radial_err,1)} mm！'
                        '请直接使用宿主 end_bolts.centers_yz / bolt_circle.centers 坐标。'
                    ),
                })

        # Vertical notched bushings or slotted set screws must align with real clamp_boss / top_hole (x, z)
        if kind == 'notched_bushing' and vertical_bores_y and abs(xa[1]) > 0.9:
            cb_bores = [b for b in vertical_bores_y if b['kind'] == 'clamp_boss'] or vertical_bores_y
            best = min(cb_bores, key=lambda h: hypot(ox - h['x'], oz - h['z']))
            radial_err = hypot(ox - best['x'], oz - best['z'])
            if radial_err > 2.0:
                issues.append({
                    'code': 'BOSS_MISMATCH',
                    'instance_index': idx,
                    'item': str(inst['item']),
                    'message': (
                        f'实例 [{idx}] #{inst["item"]} {entry.get("name", "")} 轴线 (x={round(ox,1)}, z={round(oz,1)}) '
                        f'偏离宿主 {best["host"]} 夹紧孔 (x={round(best["x"],1)}, z={round(best["z"],1)}, y范围={best.get("y_range")}) '
                        f'达 {round(radial_err,1)} mm！请将其装入真实夹紧凸台孔内。'
                    ),
                })

        if kind == 'standard_slotted_set_screw' and vertical_bores_y and abs(xa[1]) > 0.9:
            th_bores = [b for b in vertical_bores_y if b['kind'] == 'top_hole'] or vertical_bores_y
            best = min(th_bores, key=lambda h: hypot(ox - h['x'], oz - h['z']))
            radial_err = hypot(ox - best['x'], oz - best['z'])
            if radial_err > 2.0:
                issues.append({
                    'code': 'HOLE_MISMATCH',
                    'instance_index': idx,
                    'item': str(inst['item']),
                    'message': (
                        f'实例 [{idx}] #{inst["item"]} {entry.get("name", "")} 轴线 (x={round(ox,1)}, z={round(oz,1)}) '
                        f'偏离宿主 {best["host"]} 顶部螺孔 (x={round(best["x"],1)}, z={round(best["z"],1)}, y范围={best.get("y_range")}) '
                        f'达 {round(radial_err,1)} mm！'
                    ),
                })

        # Handwheel must align with main horizontal shaft axis (±X), NEVER mounted vertically on the clamp boss (±Y)
        if kind == 'handwheel' and vertical_bores_y and abs(xa[1]) > 0.9:
            cb_bores = [b for b in vertical_bores_y if b['kind'] == 'clamp_boss'] or vertical_bores_y
            best = min(cb_bores, key=lambda h: hypot(ox - h['x'], oz - h['z']))
            radial_err = hypot(ox - best['x'], oz - best['z'])
            issues.append({
                'code': 'HANDWHEEL_AXIS_MISMATCH',
                'instance_index': idx,
                'item': str(inst['item']),
                'message': (
                    f'实例 [{idx}] #{inst["item"]} {entry.get("name", "")} 轴向为竖直方向 {xa}（靠近 {best["host"]} 夹紧凸台，径向距 {round(radial_err, 1)} mm）！'
                    '手轮属于水平主轴/螺杆传动末端，严禁装到竖直压紧螺杆或夹紧凸台上；应沿主孔水平轴向 ±X 装配。'
                ),
            })

        # Handwheel handle (turned shaft whose single thread matches handwheel handle_thread nominal) must be coaxial & engaged with rim hole
        if kind == 'turned_shaft_pdf' and handwheel_handles:
            iface_s = entry.get('interfaces') if isinstance(entry.get('interfaces'), dict) else {}
            threads = iface_s.get('threads') or []
            name_s = str(entry.get('name') or entry.get('label') or '')
            if ('手把' in name_s or 'handle' in name_s.lower() or (len(threads) == 1 and not iface_s.get('cross_holes') and not iface_s.get('keyways'))) and threads:
                th0 = threads[0]
                nom = float(th0.get('nominal') or 0.0)
                match_hw = next((h for h in handwheel_handles if not h['nominal'] or abs(h['nominal'] - nom) < 0.6), None)
                if match_hw is not None:
                    dot_axis = abs(xa[0] * match_hw['axis'][0] + xa[1] * match_hw['axis'][1] + xa[2] * match_hw['axis'][2])
                    if dot_axis < 0.9:
                        issues.append({
                            'code': 'HANDLE_ORIENTATION_ERROR',
                            'instance_index': idx,
                            'item': str(inst['item']),
                            'message': (
                                f'实例 [{idx}] #{inst["item"]} {name_s} 轴向 {xa} 与宿主 {match_hw["host"]} 轮缘手把螺孔轴向 {match_hw["axis"]} 不平行！'
                                f'手把应沿轮缘轴向伸出（入口坐标约 ({round(match_hw["x"],1)}, {round(match_hw["y"],1)}, {round(match_hw["z"],1)})），严禁径向朝下！'
                            ),
                        })
                    else:
                        # Verify radial coaxiality and axial engagement of handle thread inside rim hole [p0..p1]!
                        t_from = float(th0.get('from') or 0.0)
                        t_to = float(th0.get('to') or 17.0)
                        tp0 = _local_to_world(inst, (t_from, 0.0, 0.0))
                        tp1 = _local_to_world(inst, (t_to, 0.0, 0.0))
                        hp0, hp1 = match_hw['p0'], match_hw['p1']
                        u = match_hw['axis']
                        # Perpendicular distance from tp0 to rim hole line through hp0 with direction u
                        dv = (tp0[0] - hp0[0], tp0[1] - hp0[1], tp0[2] - hp0[2])
                        proj = dv[0] * u[0] + dv[1] * u[1] + dv[2] * u[2]
                        perp = (dv[0] - proj * u[0], dv[1] - proj * u[1], dv[2] - proj * u[2])
                        rad_err = (perp[0] ** 2 + perp[1] ** 2 + perp[2] ** 2) ** 0.5
                        # Axial overlap along u
                        h_s0 = hp0[0] * u[0] + hp0[1] * u[1] + hp0[2] * u[2]
                        h_s1 = hp1[0] * u[0] + hp1[1] * u[1] + hp1[2] * u[2]
                        t_s0 = tp0[0] * u[0] + tp0[1] * u[1] + tp0[2] * u[2]
                        t_s1 = tp1[0] * u[0] + tp1[1] * u[1] + tp1[2] * u[2]
                        h_lo, h_hi = min(h_s0, h_s1), max(h_s0, h_s1)
                        t_lo, t_hi = min(t_s0, t_s1), max(t_s0, t_s1)
                        axial_overlap = min(h_hi, t_hi) - max(h_lo, t_lo)
                        if rad_err > 2.0 or axial_overlap < 3.0:
                            # Recommend origin so thread end t_to sits flush at rim outer face hp1 (extending along +u)
                            rec_x = round(hp1[0] - t_to * xa[0], 1)
                            rec_y = round(hp1[1] - t_to * xa[1], 1)
                            rec_z = round(hp1[2] - t_to * xa[2], 1)
                            issues.append({
                                'code': 'HANDLE_POSITION_MISMATCH',
                                'instance_index': idx,
                                'item': str(inst['item']),
                                'message': (
                                    f'实例 [{idx}] #{inst["item"]} {name_s} 螺纹段未旋入宿主 {match_hw["host"]} 轮缘孔内'
                                    f'（径向偏心 {round(rad_err, 1)} mm，轴向啮合仅 {round(axial_overlap, 1)} mm，轮缘孔世界范围 '
                                    f'X=[{round(min(hp0[0], hp1[0]), 1)}..{round(max(hp0[0], hp1[0]), 1)}] at Y={round(hp1[1], 1)}, Z={round(hp1[2], 1)}）！'
                                    f'请将手把原点移至约 [{rec_x}, {rec_y}, {rec_z}]，使螺纹段完全旋入轮缘孔、台阶面紧贴轮缘端面！'
                                ),
                            })

        # Standard hex nut along ±X must engage a coaxial matching external thread on a shaft (if one exists in assembly)
        if kind == 'standard_hex_nut' and shaft_threads and abs(xa[0]) > 0.9:
            fspec = (entry.get('interfaces') or {}).get('fastener') if isinstance(entry.get('interfaces'), dict) else {}
            bore_d = float((fspec or {}).get('bore_d') or 0.0)
            nut_m = float((fspec or {}).get('m') or 10.0)
            matching_threads = [
                t for t in shaft_threads
                if bore_d > 0 and (0.76 * t['nominal'] <= bore_d <= 0.96 * t['nominal'])
            ]
            if matching_threads:
                np0 = _local_to_world(inst, (0.0, 0.0, 0.0))
                np1 = _local_to_world(inst, (nut_m, 0.0, 0.0))
                nx_lo, nx_hi = min(np0[0], np1[0]), max(np0[0], np1[0])
                engaged = False
                for t in matching_threads:
                    rad_e = hypot(np0[1] - t['p0'][1], np0[2] - t['p0'][2])
                    tx_lo, tx_hi = min(t['p0'][0], t['p1'][0]), max(t['p0'][0], t['p1'][0])
                    if rad_e <= 2.0 and min(nx_hi, tx_hi) - max(nx_lo, tx_lo) >= 2.0:
                        engaged = True
                        break
                if not engaged:
                    ref = matching_threads[0]
                    tx_lo, tx_hi = round(min(ref['p0'][0], ref['p1'][0]), 1), round(max(ref['p0'][0], ref['p1'][0]), 1)
                    issues.append({
                        'code': 'NUT_THREAD_MISMATCH',
                        'instance_index': idx,
                        'item': str(inst['item']),
                        'message': (
                            f'实例 [{idx}] #{inst["item"]} {entry.get("name", "")} 位于 X=[{round(nx_lo,1)}..{round(nx_hi,1)}]，'
                            f'未旋合在 #{ref["item"]} {ref["name"]} 的 {ref["callout"]} 外螺纹（当前世界 X=[{tx_lo}..{tx_hi}]）上！'
                            f'请检查 #{ref["item"]} 轴向正反（是否需 align x:-X 翻转 180°）及螺母轴向位置。'
                        ),
                    })

    # 4. Verify each horizontal handwheel hub bore actually receives its matching coaxial shaft journal!
    for hb in handwheel_bores:
        matching_cyls = [c for c in shaft_cylinders if abs(c['diameter'] - hb['bore_d']) <= 0.8]
        if not matching_cyls:
            continue
        hx_lo, hx_hi = min(hb['p0'][0], hb['p1'][0]), max(hb['p0'][0], hb['p1'][0])
        seated = False
        for c in matching_cyls:
            rad_e = hypot(hb['p0'][1] - c['p0'][1], hb['p0'][2] - c['p0'][2])
            cx_lo, cx_hi = min(c['p0'][0], c['p1'][0]), max(c['p0'][0], c['p1'][0])
            if rad_e <= 2.0 and min(hx_hi, cx_hi) - max(hx_lo, cx_lo) >= 5.0:
                seated = True
                break
        if not seated:
            ref = matching_cyls[0]
            cx_lo, cx_hi = round(min(ref['p0'][0], ref['p1'][0]), 1), round(max(ref['p0'][0], ref['p1'][0]), 1)
            issues.append({
                'code': 'HANDWHEEL_BORE_EMPTY',
                'instance_index': hb['idx'],
                'item': hb['item'],
                'message': (
                    f'实例 [{hb["idx"]}] {hb["host"]} 轮毂孔 Ø{hb["bore_d"]:g}（世界 X=[{round(hx_lo,1)}..{round(hx_hi,1)}]）悬空！'
                    f'配合轴 #{ref["item"]} {ref["name"]} 的 {ref["callout"] or "Ø" + str(ref["diameter"])} 轴段'
                    f'（局部 x={ref["local_from"]}..{ref["local_to"]}）当前位于世界 X=[{cx_lo}..{cx_hi}]，未穿入轮毂孔！'
                    f'请核对 #{ref["item"]} 是否装反（需 align={{"x":"-X","y":"+Y"}} 翻转 180° 使 M12/Ø16 端朝右侧手轮、M24 螺纹端朝左侧轴套）！'
                ),
            })

    blocking = [i for i in issues if i.get('severity', 'error') != 'warning']
    return {
        'ok': len(blocking) == 0,
        'issues': issues,
        'blocking_count': len(blocking),
        'world_aabbs': world_aabbs,
        'envelope_mm': total_env,
    }


def _set_pose(raw_inst: dict, origin: list[float], align: dict[str, str], fixes: list[dict], idx: int, label: str, reason: str):
    """Update raw instance pose only when changed by >0.15 mm or orientation differs; record fix."""
    new_orig = [round(float(v), 3) for v in origin]
    old_orig = raw_inst.get('origin_mm')
    old_align = raw_inst.get('align')
    orig_same = (
        isinstance(old_orig, (list, tuple)) and len(old_orig) == 3
        and all(abs(float(a) - b) <= 0.15 for a, b in zip(old_orig, new_orig))
        and raw_inst.get('relative_to') is None
    )
    align_same = (old_align == align and not raw_inst.get('rot_xyz_deg'))
    if orig_same and align_same:
        return False
    raw_inst['origin_mm'] = new_orig
    raw_inst.pop('relative_to', None)
    raw_inst['align'] = dict(align)
    raw_inst.pop('rot_xyz_deg', None)
    fixes.append({
        'instance_index': idx,
        'item': str(raw_inst.get('item', '')),
        'label': label,
        'origin_mm': new_orig,
        'align': dict(align),
        'reason': reason,
    })
    return True


def auto_repair_manifest_geometry(
    raw_instances: list[dict],
    compiled: dict,
    by_item: dict[str, dict],
    *,
    base_item: str = '1',
) -> list[dict]:
    """Deterministically snap kinematic mating chains in <2 ms using exact host datum geometry.

    Driven purely by part kinds and interface dimensions (no hardcoded BOM numbers):
      A. End flanged covers: seat spigot inside housing bore, counterbore facing outward.
      B. End flange socket cap screws: seat on cover bolt-circle (y, z) and counterbore bottom X.
      C. Morse-taper center in sleeve taper bore: match cone diameters cleanly.
      D. Horizontal leadscrew -> thrust ring -> handwheel -> flat key -> lock washer -> hex nut -> rim handle.
      E. Vertical eccentric-notched clamping bushings -> clamp screw -> lever handle -> dowel pin.
      F. Top slotted set screw -> housing top tapped hole.
    Returns list of applied fix records (mutating raw_instances in place).
    """
    c_insts = compiled.get('instances') or []
    if len(c_insts) != len(raw_instances) or not raw_instances:
        return []
    fixes: list[dict] = []

    def _entry(idx: int) -> dict:
        return by_item.get(str(raw_instances[idx].get('item', ''))) or {}

    def _kind(idx: int) -> str:
        return str(_entry(idx).get('kind') or '')

    def _iface(idx: int) -> dict:
        val = _entry(idx).get('interfaces')
        return val if isinstance(val, dict) else {}

    def _label(idx: int) -> str:
        e = _entry(idx)
        return f'#{raw_instances[idx].get("item", "")} {e.get("name") or e.get("label") or ""}'.strip()

    # Locate base housing (tailstock_body)
    base_idx = next((i for i in range(len(raw_instances)) if _kind(i) == 'tailstock_body'), None)
    if base_idx is None:
        base_idx = next((i for i in range(len(raw_instances)) if str(raw_instances[i].get('item')) == str(base_item)), 0)
    base_c = c_insts[base_idx]
    base_if = _iface(base_idx)
    barrel = base_if.get('barrel') if isinstance(base_if.get('barrel'), dict) else {}
    has_body = _kind(base_idx) == 'tailstock_body' and bool(barrel)
    if has_body:
        bx0, by_axis, bz_axis = _local_to_world(base_c, (0.0, float(barrel.get('center_height') or 0.0), 0.0))
        bx1, _, _ = _local_to_world(base_c, (float(barrel.get('length') or 0.0), float(barrel.get('center_height') or 0.0), 0.0))
        body_left_x, body_right_x = min(bx0, bx1), max(bx0, bx1)
        body_mid_x = 0.5 * (body_left_x + body_right_x)
    else:
        body_left_x = body_right_x = body_mid_x = 0.0
        by_axis = bz_axis = 0.0

    # --- A. End flanged covers (spigot inside housing bore, counterbore facing outward) ---
    covers: dict[str, dict] = {}
    if has_body:
        for i in range(len(raw_instances)):
            if _kind(i) != 'flanged_cover':
                continue
            cif = _iface(i)
            bc = cif.get('bolt_circle') or {}
            cb = bc.get('counterbore') or {}
            flange_from = float(bc.get('flange_from') or 0.0)
            from_face = str(cb.get('from_face') or 'right').lower()
            cb_face_x = float(cb.get('face_x') or bc.get('flange_to') or cif.get('length_mm') or 0.0)
            cb_depth = float(cb.get('depth') or 0.0)
            cb_bot_local = cb_face_x - cb_depth if from_face == 'right' else cb_face_x + cb_depth
            wbox = compute_world_aabb(c_insts[i], _entry(i).get('local_aabb_mm'))
            cx_mid = 0.5 * (wbox[0] + wbox[3]) if wbox else float(c_insts[i]['origin_mm'][0])
            side = 'left' if cx_mid < body_mid_x else 'right'
            if side == 'left':
                align = {'x': '-X', 'y': '+Y'} if from_face == 'right' else {'x': '+X', 'y': '+Y'}
                ox = body_left_x + flange_from if from_face == 'right' else body_left_x - flange_from
                cb_world_x = ox - cb_bot_local if align['x'] == '-X' else ox + cb_bot_local
                screw_dir = '+X'
            else:
                align = {'x': '+X', 'y': '+Y'} if from_face == 'right' else {'x': '-X', 'y': '+Y'}
                ox = body_right_x - flange_from if from_face == 'right' else body_right_x + flange_from
                cb_world_x = ox + cb_bot_local if align['x'] == '+X' else ox - cb_bot_local
                screw_dir = '-X'
            _set_pose(
                raw_instances[i], [ox, by_axis, bz_axis], align, fixes, i, _label(i),
                f'端盖止口装入壳体{("左" if side == "left" else "右")}主孔、法兰紧贴端面且沉孔朝外',
            )
            bore_list = cif.get('bore') or []
            step_x = (ox + float(bore_list[0]['to'])) if (len(bore_list) >= 2 and align['x'] == '+X') else None
            covers[side] = {
                'idx': i, 'origin_x': ox, 'align': align, 'cb_world_x': cb_world_x,
                'screw_dir': screw_dir, 'centers': bc.get('centers') or [],
                'bore': bore_list, 'internal_step_x': step_x,
                'length_mm': float(cif.get('length_mm') or 0.0),
            }

    # --- B. End flange socket cap screws -> snap to exact cover bolt-circle & counterbore bottom ---
    if covers:
        screw_idxs = [i for i in range(len(raw_instances)) if _kind(i) == 'standard_socket_cap_screw']
        by_side: dict[str, list[int]] = {'left': [], 'right': []}
        for i in screw_idxs:
            sx = float(c_insts[i]['origin_mm'][0])
            side = 'left' if sx < body_mid_x else 'right'
            if side in covers:
                by_side[side].append(i)
        for side, s_list in by_side.items():
            cov = covers.get(side)
            if not cov or not s_list:
                continue
            holes = []
            for c in cov['centers']:
                if isinstance(c, dict) and c.get('y') is not None and c.get('z') is not None:
                    # With align y='+Y', z flips sign when align x='-X', so symmetric 0/90/180/270 set is identical;
                    # compute exact transformed center using right-handed z_axis = x × y
                    cy_l, cz_l = float(c['y']), float(c['z'])
                    z_sign = -1.0 if cov['align']['x'] == '-X' else 1.0
                    holes.append((by_axis + cy_l, bz_axis + z_sign * cz_l))
            if not holes:
                continue
            used = set()
            for i in s_list:
                _, sy, sz = (float(v) for v in c_insts[i]['origin_mm'])
                best_j = min(
                    (j for j in range(len(holes)) if j not in used),
                    key=lambda j: hypot(sy - holes[j][0], sz - holes[j][1]),
                    default=None,
                )
                if best_j is None:
                    best_j = min(range(len(holes)), key=lambda j: hypot(sy - holes[j][0], sz - holes[j][1]))
                used.add(best_j)
                hy, hz = holes[best_j]
                _set_pose(
                    raw_instances[i], [cov['cb_world_x'], hy, hz], {'x': cov['screw_dir'], 'y': '+Y'},
                    fixes, i, _label(i),
                    f'螺钉对齐{("左" if side == "left" else "右")}端盖螺栓孔并坐落沉孔底面 X={round(cov["cb_world_x"], 2)}',
                )

    # --- C. Sleeve & Morse-taper center alignment ---
    sleeve_idx = next((i for i in range(len(raw_instances)) if _kind(i) == 'turned_sleeve'), None)
    sleeve_ox = float(raw_instances[sleeve_idx].get('origin_mm', [0.0])[0]) if sleeve_idx is not None else 0.0
    sleeve_threads = (_iface(sleeve_idx).get('threads') or []) if sleeve_idx is not None else []
    if sleeve_idx is not None and has_body:
        # Ensure sleeve clears left end cover spigot and aligns guide slot with top set-screw hole
        left_cov = covers.get('left')
        if left_cov is not None:
            left_inner_x = float(left_cov['origin_x'])  # right face of left cover spigot inside bore
            th_x = float((base_if.get('top_hole') or {}).get('x') or 0.0)
            s_slots = _iface(sleeve_idx).get('slots') or []
            min_clear_ox = left_inner_x + 13.0
            if sleeve_ox < min_clear_ox:
                target_s_ox = min_clear_ox
                if s_slots and th_x > 0:
                    sl0 = s_slots[0]
                    sl_lo, sl_hi = float(sl0['x']), float(sl0['x']) + float(sl0['length'])
                    # Keep top_hole cleanly inside sleeve guide slot [target_s_ox + sl_lo .. target_s_ox + sl_hi]
                    max_s_ox = th_x - sl_lo - 6.0
                    min_s_ox = th_x - sl_hi + 6.0
                    target_s_ox = max(min_clear_ox, min(max_s_ox, max(min_s_ox, target_s_ox)))
                sleeve_ox = round(target_s_ox, 3)
                _set_pose(
                    raw_instances[sleeve_idx], [sleeve_ox, by_axis, bz_axis], {'x': '+X', 'y': '+Y'},
                    fixes, sleeve_idx, _label(sleeve_idx),
                    f'轴套左端避让前端盖止口并与顶部导向键槽对正 X={sleeve_ox:g}',
                )
        s_bore = _iface(sleeve_idx).get('bore') or []
        taper_bore = next((b for b in s_bore if b.get('form') == 'taper' and isinstance(b.get('diameter'), list)), None)
        if taper_bore:
            bd_left, bd_right = float(taper_bore['diameter'][0]), float(taper_bore['diameter'][1])
            b_from = float(taper_bore['from'])
            for i in range(len(raw_instances)):
                if _kind(i) != 'turned_shaft_pdf':
                    continue
                segs = _iface(i).get('segments') or []
                taper_seg = next(
                    (s for s in segs if s.get('form') == 'taper' and isinstance(s.get('diameter'), list)
                     and float(s['diameter'][0]) > 5.0 and float(s['diameter'][1]) > 5.0),
                    None,
                )
                if taper_seg is None:
                    continue
                sd_l, sd_r = float(taper_seg['diameter'][0]), float(taper_seg['diameter'][1])
                s_from, s_to = float(taper_seg['from']), float(taper_seg['to'])
                # Check matching cone direction (both tapering down toward +X) and similar diameter range
                if sd_l > sd_r and bd_left > bd_right and abs(sd_r - bd_right) <= 0.5 and abs(sd_l - bd_left) <= 1.5:
                    slope = (sd_l - sd_r) / max(s_to - s_from, 1e-6)
                    # Axial station on center where center diameter == bore mouth diameter bd_left
                    x_match = s_from + max(0.0, (sd_l - bd_left) / slope)
                    target_ox = sleeve_ox + b_from - x_match
                    _set_pose(
                        raw_instances[i], [target_ox, by_axis, bz_axis], {'x': '+X', 'y': '+Y'},
                        fixes, i, _label(i),
                        f'顶尖 1:20 莫氏锥面与轴套锥孔 Ø{bd_left:g}..Ø{bd_right:g} 精确贴合（零过盈）',
                    )

    # --- D. Horizontal leadscrew -> thrust ring -> handwheel -> key -> washer -> nut -> rim handle ---
    hw_idx = next((i for i in range(len(raw_instances)) if _kind(i) == 'handwheel'), None)
    hw_if = _iface(hw_idx) if hw_idx is not None else {}
    hw_bore_d = float(hw_if.get('bore_diameter_mm') or 0.0)
    lead_idx = None
    lead_journal = None
    if hw_idx is not None and hw_bore_d > 0:
        for i in range(len(raw_instances)):
            if _kind(i) != 'turned_shaft_pdf':
                continue
            sif = _iface(i)
            segs = sif.get('segments') or []
            ths = sif.get('threads') or []
            j_seg = next(
                (s for s in segs if s.get('form') == 'cylinder' and isinstance(s.get('diameter'), (int, float))
                 and abs(float(s['diameter']) - hw_bore_d) <= 0.8),
                None,
            )
            if j_seg is None:
                continue
            # Confirm this shaft also has a thread matching sleeve or has >=2 threads/segments (not a tiny pin)
            sleeve_noms = {float(t.get('nominal') or 0.0) for t in sleeve_threads if isinstance(t, dict)}
            if any(abs(float(t.get('nominal') or 0.0) - sn) <= 0.6 for t in ths for sn in sleeve_noms) or len(segs) >= 5:
                lead_idx = i
                lead_journal = j_seg
                break

    if lead_idx is not None and hw_idx is not None and has_body:
        lif = _iface(lead_idx)
        l_segs = lif.get('segments') or []
        l_ths = lif.get('threads') or []
        l_kws = lif.get('keyways') or []
        # Determine polarity: journal end faces right (+X handwheel), sleeve-thread end faces left (-X sleeve)
        big_th = max(l_ths, key=lambda t: float(t.get('nominal') or 0.0)) if l_ths else None
        j_mid = 0.5 * (float(lead_journal['from']) + float(lead_journal['to']))
        flip_lead = bool(big_th is not None and float(big_th.get('from') or 0.0) > j_mid)
        lead_align = {'x': '-X', 'y': '+Y'} if flip_lead else {'x': '+X', 'y': '+Y'}

        # Find thrust collar (largest-diameter cylinder on leadscrew) & right cover internal step
        right_cov = covers.get('right')
        collar = max(
            (s for s in l_segs if s.get('form') == 'cylinder' and isinstance(s.get('diameter'), (int, float))),
            key=lambda s: float(s['diameter']),
            default=None,
        )
        lead_ox = None
        collar_w_lo = collar_w_hi = None
        if right_cov and right_cov.get('internal_step_x') is not None and collar is not None:
            bore0_d = float(right_cov['bore'][0].get('diameter') or 0.0)
            bore1_d = float(right_cov['bore'][1].get('diameter') or 0.0)
            col_d = float(collar['diameter'])
            if bore1_d < col_d < bore0_d:
                step_x = float(right_cov['internal_step_x'])
                if flip_lead:
                    # collar local [from..to] -> world [ox - to .. ox - from], right face ox - from == step_x
                    lead_ox = step_x + float(collar['from'])
                    collar_w_lo = lead_ox - float(collar['to'])
                    collar_w_hi = lead_ox - float(collar['from'])
                else:
                    lead_ox = step_x - float(collar['to'])
                    collar_w_lo = lead_ox + float(collar['from'])
                    collar_w_hi = lead_ox + float(collar['to'])

        if lead_ox is not None:
            _set_pose(
                raw_instances[lead_idx], [lead_ox, by_axis, bz_axis], lead_align, fixes, lead_idx, _label(lead_idx),
                f'螺杆翻转至正确极性({lead_align["x"]})并使 Ø{collar["diameter"]:g} 止推轴肩紧贴后端盖台阶 X={round(collar_w_hi, 2)}',
            )

            # Thrust plain ring (#9) seated right against left face of thrust collar inside cover cavity
            for i in range(len(raw_instances)):
                if _kind(i) != 'plain_ring':
                    continue
                rif = _iface(i)
                r_od = 2.0 * float(rif.get('outer_radius_mm') or 0.0)
                r_depth = float(rif.get('depth_mm') or 0.0)
                bore0_d = float(right_cov['bore'][0].get('diameter') or 0.0) if right_cov else 0.0
                if r_depth > 0 and bore0_d > r_od > 0 and collar_w_lo is not None:
                    _set_pose(
                        raw_instances[i], [collar_w_lo - r_depth, by_axis, bz_axis], {'x': '+Y', 'z': '+X'},
                        fixes, i, _label(i),
                        f'止推垫圈装入后端盖内腔并紧贴螺杆止推轴肩左侧 X=[{round(collar_w_lo - r_depth, 2)}..{round(collar_w_lo, 2)}]',
                    )

            # Compute exact world X range of leadscrew's handwheel journal
            if flip_lead:
                j_w_lo = lead_ox - float(lead_journal['to'])
                j_w_hi = lead_ox - float(lead_journal['from'])
            else:
                j_w_lo = lead_ox + float(lead_journal['from'])
                j_w_hi = lead_ox + float(lead_journal['to'])

            overall_w = float(hw_if.get('overall_width_mm') or 42.0)
            hub_l = float(hw_if.get('hub_length_mm') or 20.0)
            hub_range = hw_if.get('hub_x_range_mm') or [round(overall_w - hub_l, 3), round(overall_w, 3)]
            rim_od = float(hw_if.get('rim_od_mm') or 130.0)
            rim_id = float(hw_if.get('rim_id_mm') or 90.0)
            rim_range = hw_if.get('rim_x_range_mm') or [0.0, round((rim_od - rim_id) / 2.0, 3)]

            # Handwheel seated so hub_range aligns exactly with leadscrew journal [j_w_lo..j_w_hi]
            hw_ox = j_w_lo - float(hub_range[0])
            hub_w_hi = hw_ox + float(hub_range[1])
            rim_w_hi = hw_ox + float(rim_range[1])
            _set_pose(
                raw_instances[hw_idx], [hw_ox, by_axis, bz_axis], {'x': '+X', 'y': '+Y'},
                fixes, hw_idx, _label(hw_idx),
                f'手轮轮毂孔 Ø{hw_bore_d:g} 与螺杆轴段 X=[{round(j_w_lo, 2)}..{round(j_w_hi, 2)}] 精确对正',
            )

            # Flat key seated inside leadscrew keyway
            if l_kws:
                kw = l_kws[0]
                kw_x, kw_len, kw_floor = float(kw['x']), float(kw['length']), float(kw['floor'])
                kw_w_lo = (lead_ox - (kw_x + kw_len)) if flip_lead else (lead_ox + kw_x)
                for i in range(len(raw_instances)):
                    if _kind(i) == 'standard_flat_key':
                        _set_pose(
                            raw_instances[i], [kw_w_lo, by_axis + kw_floor, bz_axis], {'x': '+X', 'y': '+Y'},
                            fixes, i, _label(i),
                            f'平键落入螺杆与手轮键槽 X=[{round(kw_w_lo, 2)}..{round(kw_w_lo + kw_len, 2)}], Y={round(by_axis + kw_floor, 2)}',
                        )

            # Lock washer + hex nut seated flush on hub outer face (hub_w_hi), engaging small end thread
            small_th = min(l_ths, key=lambda t: float(t.get('nominal') or 999.0)) if l_ths else None
            small_nom = float(small_th.get('nominal') or 0.0) if small_th else 0.0
            nut_start_x = hub_w_hi
            for i in range(len(raw_instances)):
                if _kind(i) != 'standard_plain_washer':
                    continue
                fspec = _iface(i).get('fastener') or {}
                w_id = float(fspec.get('id') or 0.0)
                w_t = float(fspec.get('t') or 0.0)
                if small_nom > 0 and small_nom - 0.5 <= w_id <= small_nom + 3.0 and w_t > 0:
                    _set_pose(
                        raw_instances[i], [hub_w_hi, by_axis, bz_axis], {'x': '+X', 'y': '+Y'},
                        fixes, i, _label(i),
                        f'平垫圈紧贴手轮轮毂右端面 X={round(hub_w_hi, 2)}',
                    )
                    nut_start_x = hub_w_hi + w_t
                    break
            for i in range(len(raw_instances)):
                if _kind(i) != 'standard_hex_nut':
                    continue
                fspec = _iface(i).get('fastener') or {}
                bore_d = float(fspec.get('bore_d') or 0.0)
                if small_nom > 0 and 0.76 * small_nom <= bore_d <= 0.96 * small_nom:
                    _set_pose(
                        raw_instances[i], [nut_start_x, by_axis, bz_axis], {'x': '+X', 'y': '+Y'},
                        fixes, i, _label(i),
                        f'锁紧螺母旋合在螺杆 M{small_nom:g} 外螺纹并紧贴垫圈 X={round(nut_start_x, 2)}',
                    )
                    break

            # Handwheel handle (#12) seated flush on rim outer face (rim_w_hi), thread engaged inside rim hole!
            ht = hw_if.get('handle_thread') or {}
            if ht.get('radius') is not None:
                r_rim = float(ht['radius'])
                ht_nom = float(ht.get('nominal') or 0.0)
                for i in range(len(raw_instances)):
                    if i == lead_idx or _kind(i) != 'turned_shaft_pdf':
                        continue
                    sif = _iface(i)
                    ths = sif.get('threads') or []
                    name_s = str(_entry(i).get('name') or _entry(i).get('label') or '')
                    is_handle = (
                        len(ths) == 1 and not sif.get('cross_holes') and not sif.get('keyways')
                        and (not ht_nom or abs(float(ths[0].get('nominal') or 0.0) - ht_nom) < 0.6)
                    ) or ('手把' in name_s or 'handle' in name_s.lower())
                    if is_handle and ths:
                        t_to = float(ths[0].get('to') or 17.0)
                        h_ox = rim_w_hi - t_to
                        _set_pose(
                            raw_instances[i], [h_ox, by_axis + r_rim, bz_axis], {'x': '+X', 'y': '+Y'},
                            fixes, i, _label(i),
                            f'手把 M{ht_nom:g} 螺纹段完全旋入手轮轮缘孔 X=[{round(h_ox, 2)}..{round(rim_w_hi, 2)}] 并使台阶面紧贴轮缘',
                        )
                        break

    # Even without a leadscrew, still snap any misplaced handwheel handle onto its handwheel rim hole!
    elif hw_idx is not None:
        ht = hw_if.get('handle_thread') or {}
        if ht.get('radius') is not None:
            r_rim = float(ht['radius'])
            ht_nom = float(ht.get('nominal') or 0.0)
            rim_od = float(hw_if.get('rim_od_mm') or 130.0)
            rim_id = float(hw_if.get('rim_id_mm') or 90.0)
            rim_range = hw_if.get('rim_x_range_mm') or [0.0, round((rim_od - rim_id) / 2.0, 3)]
            hp1 = _local_to_world(c_insts[hw_idx], (float(rim_range[1]), r_rim, 0.0))
            hw_xa = [float(v) for v in c_insts[hw_idx]['x_axis']]
            h_align = {'x': '+X', 'y': '+Y'} if hw_xa[0] >= 0 else {'x': '-X', 'y': '+Y'}
            sign_x = 1.0 if hw_xa[0] >= 0 else -1.0
            for i in range(len(raw_instances)):
                if _kind(i) != 'turned_shaft_pdf':
                    continue
                sif = _iface(i)
                ths = sif.get('threads') or []
                name_s = str(_entry(i).get('name') or _entry(i).get('label') or '')
                if ('手把' in name_s or 'handle' in name_s.lower()) and ths:
                    t_to = float(ths[0].get('to') or 17.0)
                    _set_pose(
                        raw_instances[i], [hp1[0] - sign_x * t_to, hp1[1], hp1[2]], h_align,
                        fixes, i, _label(i),
                        f'手把螺纹段旋入手轮轮缘孔并紧贴轮缘端面 X={round(hp1[0], 2)}',
                    )
                    break

    # --- E. Vertical eccentric-notched clamping bushings + clamp screw + lever handle + dowel pin ---
    cb_info = base_if.get('clamp_boss') if has_body and isinstance(base_if.get('clamp_boss'), dict) else {}
    if cb_info.get('x') is not None and cb_info.get('z') is not None:
        cb_x, _, cb_z = _local_to_world(base_c, (float(cb_info['x']), 0.0, float(cb_info['z'])))
        z_to_quill = '+Z' if bz_axis > cb_z else '-Z'
        upper_top_y = float(cb_info.get('y_top') or 0.0)
        lower_thread_nom = 0.0
        for i in range(len(raw_instances)):
            if _kind(i) != 'notched_bushing':
                continue
            nif = _iface(i)
            bore = nif.get('bore') or {}
            notch = nif.get('notch') or {}
            ncx = float(notch.get('cx') or 0.0)
            if ncx <= 0:
                continue
            if bore.get('form') == 'thread':
                # Lower threaded bushing: notch hugs lower half of quill, local +X points UP (+Y), local +Y points toward quill
                _set_pose(
                    raw_instances[i], [cb_x, by_axis - ncx, cb_z], {'x': '+Y', 'y': z_to_quill},
                    fixes, i, _label(i),
                    f'下衬套偏心弧槽朝向主轴套({z_to_quill})并精确贴合轴套下圆面',
                )
                lower_thread_nom = float((bore.get('thread') or {}).get('nominal') or 0.0)
            else:
                # Upper plain bushing: notch hugs upper half of quill, local +X points DOWN (-Y), local +Y points toward quill
                upper_top_y = by_axis + ncx
                _set_pose(
                    raw_instances[i], [cb_x, upper_top_y, cb_z], {'x': '-Y', 'y': z_to_quill},
                    fixes, i, _label(i),
                    f'上衬套偏心弧槽朝向主轴套({z_to_quill})并精确贴合轴套上圆面',
                )

        # Vertical clamp screw (turned_shaft_pdf with cross_hole and thread matching lower bushing)
        clamp_screw_idx = None
        for i in range(len(raw_instances)):
            if i == lead_idx or _kind(i) != 'turned_shaft_pdf':
                continue
            sif = _iface(i)
            if sif.get('cross_holes'):
                clamp_screw_idx = i
                break
        if clamp_screw_idx is not None and upper_top_y > 0:
            cs_if = _iface(clamp_screw_idx)
            cs_segs = cs_if.get('segments') or []
            cs_collar = max(
                (s for s in cs_segs if s.get('form') == 'cylinder' and isinstance(s.get('diameter'), (int, float))),
                key=lambda s: float(s['diameter']),
                default=None,
            )
            if cs_collar is not None:
                cs_oy = upper_top_y - float(cs_collar['from'])
                collar_top_y = cs_oy + float(cs_collar['to'])
                # Local +X -> world +Y, local +Y -> world +X => local +Z aligns with world -Z (coaxial with lever Z pin hole!)
                _set_pose(
                    raw_instances[clamp_screw_idx], [cb_x, cs_oy, cb_z], {'x': '+Y', 'y': '+X'},
                    fixes, clamp_screw_idx, _label(clamp_screw_idx),
                    f'压紧螺杆轴肩紧坐上衬套顶面 Y={round(upper_top_y, 2)} 且横向销孔沿 Z 轴对齐手柄',
                )
                ch_y = cs_oy + float(cs_if['cross_holes'][0]['x'])
                # Lever handle seated flush on top of clamp screw collar
                lever_idx = next((i for i in range(len(raw_instances)) if _kind(i) == 'lever_handle'), None)
                if lever_idx is not None:
                    h_hub = float(_iface(lever_idx).get('hub_height_mm') or 17.0)
                    lever_y = max(collar_top_y + h_hub / 2.0, ch_y)
                    _set_pose(
                        raw_instances[lever_idx], [cb_x, lever_y, cb_z], {'x': '+X', 'y': '+Y'},
                        fixes, lever_idx, _label(lever_idx),
                        f'手柄球头底面紧贴压紧螺杆轴肩顶面 Y={round(collar_top_y, 2)}',
                    )
                    # Dowel pin centered at clamp screw cross hole along Z
                    pin_idx = next((i for i in range(len(raw_instances)) if _kind(i) == 'standard_dowel_pin'), None)
                    if pin_idx is not None:
                        _set_pose(
                            raw_instances[pin_idx], [cb_x, ch_y, cb_z], {'x': '+Z', 'y': '+Y'},
                            fixes, pin_idx, _label(pin_idx),
                            f'圆柱销沿 Z 轴穿入压紧螺杆与手柄横向销孔 Y={round(ch_y, 2)}',
                        )

    # --- F. Top slotted set screw -> housing top tapped hole ---
    th_info = base_if.get('top_hole') if has_body and isinstance(base_if.get('top_hole'), dict) else {}
    if th_info.get('x') is not None and th_info.get('y_top') is not None:
        tx, ty, tz = _local_to_world(base_c, (float(th_info['x']), float(th_info['y_top']), float(th_info.get('z') or 0.0)))
        for i in range(len(raw_instances)):
            if _kind(i) == 'standard_slotted_set_screw':
                _set_pose(
                    raw_instances[i], [tx, ty, tz], {'x': '-Y', 'y': '+X'},
                    fixes, i, _label(i),
                    f'紧定螺钉对正顶部螺孔 ({round(tx, 1)}, {round(ty, 1)}, {round(tz, 1)}) 并朝下旋入',
                )
                break

    return fixes
