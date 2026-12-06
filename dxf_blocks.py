"""Build non-destructive, handle-addressable evidence for rigid, planar DXF blocks."""
from __future__ import annotations

from math import isclose, isfinite

from ezdxf.math import Matrix44, Vec3
from ezdxf.xclip import XClip

MAX_NESTED_LEVELS = 8
PRIMITIVES = {'LINE', 'LWPOLYLINE', 'CIRCLE', 'ARC'}


class UnsupportedBlock(Exception):
    pass


def is_rigid_xy(insert):
    return (Vec3(insert.dxf.extrusion).isclose((0, 0, 1))
            and all(isclose(scale, 1., rel_tol=0., abs_tol=1e-10)
                    for scale in (insert.dxf.xscale, insert.dxf.yscale, insert.dxf.zscale))
            and all(isfinite(v) for v in (*insert.dxf.insert, insert.dxf.rotation))
            and abs(insert.dxf.insert.z) <= 1e-10)


def expand_model_blocks(doc, record, *, limit):
    rows, resolved, blocked = [], [], []
    visits = max(1, limit) * 4

    def style_on_layer(layer, style):
        if style.upper() == 'BYLAYER' and layer in doc.layers:
            return doc.layers.get(layer).dxf.linetype
        return style

    def visit(insert, parent, path, ancestors, layer, linetype, out):
        nonlocal visits
        visits -= 1
        if visits < 0 or len(out) >= limit:
            raise UnsupportedBlock('超出块引用证据上限')
        name = str(insert.dxf.name)
        key = name.casefold()
        if len(path) > MAX_NESTED_LEVELS or key in ancestors:
            raise UnsupportedBlock('块引用层数过深或存在循环')
        if name.startswith('*') or insert.mcount != 1 or insert.attribs:
            raise UnsupportedBlock('匿名、阵列或带属性的块暂不用于自动建模')
        if not is_rigid_xy(insert):
            raise UnsupportedBlock('块不是 XY 平面内的单位缩放旋转/平移')
        clip = XClip(insert)
        if clip.has_clipping_path and clip.is_clipping_enabled:
            raise UnsupportedBlock('块启用了 XCLIP 裁剪')
        layout = insert.block()
        if layout is None or layout.block.is_xref or layout.block.is_xref_overlay:
            raise UnsupportedBlock('缺少块定义或引用了外部文件')
        transform = Matrix44.chain(insert.matrix44(), parent)
        ancestors = {*ancestors, key}
        for entity in layout:
            visits -= 1
            if visits < 0 or len(out) >= limit:
                raise UnsupportedBlock('超出块引用证据上限')
            handle = entity.dxf.get('handle', None)
            if not handle:
                raise UnsupportedBlock('块内图元缺少原生句柄')
            trace = [*path, handle]
            effective_layer = layer if entity.dxf.layer == '0' else entity.dxf.layer
            style = entity.dxf.linetype
            if style.upper() == 'BYBLOCK':
                style = linetype
            style = style_on_layer(effective_layer, style)
            if entity.dxftype() == 'INSERT':
                visit(entity, transform, trace, ancestors, effective_layer, style, out)
                continue
            if entity.dxftype() not in PRIMITIVES or entity.dxf.invisible:
                raise UnsupportedBlock(f'块包含不支持的图元：{entity.dxftype()}')
            duplicate = entity.copy().transform(transform)
            duplicate.dxf.layer = effective_layer
            row = record(duplicate, 'Model')
            row.update(id='@' + '/'.join(trace), linetype=style,
                       provenance={'kind': 'dxf_block_instance', 'handle_path': trace})
            if entity.dxftype() == 'LWPOLYLINE' and not row.get('vertices_xy_bulge'):
                raise UnsupportedBlock('块内多段线缺少完整顶点记录')
            out.append(row)

    for insert in doc.modelspace().query('INSERT'):
        ident = insert.dxf.handle
        try:
            branch = []
            layer = insert.dxf.layer
            visit(insert, Matrix44(), [ident], set(), layer, style_on_layer(layer, insert.dxf.linetype), branch)
            if not branch or len(rows) + len(branch) > limit:
                raise UnsupportedBlock('块没有可用轮廓，或超出累计证据上限')
        except (UnsupportedBlock, ValueError, TypeError, AttributeError) as error:
            message = str(error) if isinstance(error, UnsupportedBlock) else '块坐标无法可靠转换'
            blocked.append({'id': ident, 'reason': message})
        else:
            resolved.append(ident)
            rows.extend(branch)
    return rows, {'resolved': resolved, 'blocked': blocked, 'emitted_entities': len(rows)}
