from pathlib import Path
from contextlib import closing
from math import cos, dist, radians, sin
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import ezdxf
from ezdxf.xclip import XClip

from assembly_drafting import top_level_bom_members
from assembly_topology import position_in_root
from bore_drafting import cut_groove_dimensions, flange_pattern, same_dimension_layout
from cad_sources import dxf_summary
from drawing_intake import drawing_review
from connections import WorkbenchError
from drafting_exchange import normalize_autocad_pdf_metadata, projection_curve_signature, verify_pdf, verify_section_outlines
from drawing_format import A3, A4
from drawing_templates import Frame
from reconstruction import plate_plan
from sheet_planning import SheetDoesNotFit, configured_papers
from template_exchange import (CUT_ARROW, CUT_DASH, CUT_LINE, TARGET_CENTER, add_title_fields, apply_layers,
                               normalize_generated, strip_builtin_sheet, verify_artwork, verify_title_fields)


class FlangeEvidenceTests(unittest.TestCase):
    def test_native_section_lines_use_the_preset_for_each_role(self):
        doc = ezdxf.new()
        model = doc.modelspace()
        attrs = {'linetype': 'Continuous', 'lineweight': 18}
        cut_end = model.add_line((0, 0), (10, 0), dxfattribs=attrs)
        arrow = model.add_solid([(9, 0), (7, 1), (7, -1)], dxfattribs=attrs)
        cut_tail = model.add_line((0, 0), (0, 7), dxfattribs={**attrs, 'linetype': 'HIDDEN'})
        hidden = model.add_line((3, 0), (3, 7), dxfattribs={**attrs, 'linetype': 'HIDDEN'})
        axis = model.add_line((5, 0), (5, 7), dxfattribs={'linetype': 'CENTERX2'})
        normalize_generated(doc, part_linework=True)
        apply_layers(doc, doc)
        for entity, layer in ((cut_end,CUT_LINE),(arrow,CUT_ARROW),(cut_tail,CUT_DASH),(hidden,'4虚线层'),(axis,TARGET_CENTER)):
            self.assertEqual((entity.dxf.layer, entity.dxf.linetype, entity.dxf.lineweight), (layer,'ByLayer',-1))
        self.assertEqual(doc.layers.get(TARGET_CENTER).dxf.linetype, 'CENTER2')
        self.assertEqual(doc.layers.get('4虚线层').dxf.linetype, 'DASHED2')

    def test_section_layout_accepts_reopen_drift_but_rejects_a_moved_witness(self):
        row = {'role': 'key_width', 'kind': 'horizontal', 'a': [20., 30.], 'b': [32., 30.], 'mm': 12., 'scale': 1.}
        self.assertTrue(same_dimension_layout([row], [{**row, 'a': [20.001, 30.]}]))
        self.assertFalse(same_dimension_layout([row], [{**row, 'a': [20.010, 30.]}]))
        self.assertFalse(same_dimension_layout([row], [{**row, 'role': 'key_depth'}]))

    def test_torus_dimensions_require_the_actual_two_section_circles(self):
        model = ezdxf.new().modelspace()
        projection = {'centers': [[[60., 96.], [84., 96.]], [[60., -56.], [84., -56.]]],
                      'datum': [20.,20.], 'major_mm': 38., 'minor_mm': 3., 'outer_mm': 45.,
                      'axial_paper_axis': 0, 'scale': 2.}
        for center in projection['centers'][0]:
            circle = model.add_circle(center, 6., dxfattribs={'layer':'轮廓实线层'})
        rows = cut_groove_dimensions(model, projection)
        self.assertEqual([row['mm'] for row in rows], [20., 12., 7., 3.])
        self.assertEqual(rows[-1]['kind'], 'radius')
        circle.dxf.radius = 6.5
        with self.assertRaisesRegex(WorkbenchError, '回转切槽'):
            cut_groove_dimensions(model, projection)

    def test_section_readback_detects_changed_visible_edge_with_same_entity_count(self):
        model = ezdxf.new().modelspace()
        rim = model.add_line((2, 10), (2, 18))
        expected = {rim.dxf.handle: projection_curve_signature(rim)}
        verify_section_outlines(model, expected, '0')
        rim.dxf.end = (2, 17)
        with self.assertRaisesRegex(WorkbenchError, '剖视可见轮廓'):
            verify_section_outlines(model, expected, '0')

    def test_rotated_six_hole_pattern_uses_measured_opposing_holes(self):
        transform = (1.,0.,0.,0.,1.,0.,0.,0.,1.,.08,.12,0.,2.)
        view = SimpleNamespace(invoke=lambda _: SimpleNamespace(invoke=lambda _: transform))
        segment = {'radius_m': .005, 'limits_m': [0.,.012]}
        holes = [{'axis': 2, 'center_m': [.035*cos(radians(a)),.035*sin(radians(a)),0.],
                  'segments': [segment]} for a in range(14,360,60)]
        target = {'axis': 2, 'center_m': [0.,0.,0.],
                  'outside': [{**segment, 'face': 1, 'radius_m': .05}]}
        circle = flange_pattern(view, target, holes)
        self.assertEqual(circle['phase_deg_from_view_right'], 14.)
        self.assertEqual(circle['hole_angles_deg'], list(range(14, 360, 60)))
        self.assertAlmostEqual(dist(circle['a'], circle['b']), 140.)
        self.assertIn(circle['a'], [row['center'] for row in circle['holes']])
        self.assertIn(circle['b'], [row['center'] for row in circle['holes']])


    def test_odd_disc_pattern_uses_real_hole_center_and_opposite_pitch_point(self):
        transform = (1.,0.,0.,0.,1.,0.,0.,0.,1.,.08,.12,0.,2.)
        view = SimpleNamespace(invoke=lambda _: SimpleNamespace(invoke=lambda _: transform))
        segment = {'radius_m': .003, 'limits_m': [0., .006]}
        recess = {'radius_m': .006, 'limits_m': [.006, .012]}
        holes = [{'axis': 2, 'center_m': [.032*cos(radians(a)), .032*sin(radians(a)), 0.],
                  'segments': [segment, recess]} for a in range(18, 360, 72)]
        target = {'axis': 2, 'center_m': [0., 0., 0.], 'end_section_pair': True,
                  'outside': [{**segment, 'face': 1, 'radius_m': .045}]}
        circle = flange_pattern(view, target, holes)
        self.assertEqual(circle['quantity'], 5)
        self.assertAlmostEqual(dist(circle['a'], circle['b']), 128.)
        centers = [row['center'] for row in circle['holes']]
        self.assertIn(circle['a'], centers)
        self.assertNotIn(circle['b'], centers)
        self.assertGreater(dist(circle['at'], circle['center']), 90.)


class PdfExportTests(unittest.TestCase):
    def test_visible_section_stroke_requires_printed_full_length(self):
        import pypdfium2 as pdfium

        raw = pdfium.raw
        model = ezdxf.new().modelspace()
        edge = model.add_line((30, 40), (30, 54))
        expected = {edge.dxf.handle: projection_curve_signature(edge)}
        points_per_mm = 72 / 25.4
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'drawing.pdf'
            for width, end, passes in ((.5, 54, True), (.25, 54, False), (.5, 48, False)):
                with self.subTest(width=width, end=end), pdfium.PdfDocument.new() as document:
                    with closing(document.new_page(A4.width*1000*points_per_mm,
                                                   A4.height*1000*points_per_mm)) as page:
                        stroke = raw.FPDFPageObj_CreateNewPath(30*points_per_mm, 40*points_per_mm)
                        self.assertTrue(raw.FPDFPath_LineTo(stroke, 30*points_per_mm, end*points_per_mm))
                        self.assertTrue(raw.FPDFPageObj_SetStrokeWidth(stroke, width*points_per_mm))
                        self.assertTrue(raw.FPDFPath_SetDrawMode(stroke, raw.FPDF_FILLMODE_NONE, True))
                        raw.FPDFPage_InsertObject(page, stroke)
                        self.assertTrue(raw.FPDFPage_GenerateContent(page))
                    document.save(path)
                    if passes:
                        self.assertEqual(verify_pdf(path, A4, section_outlines=expected)['section_lines_checked'], 1)
                    else:
                        with self.assertRaisesRegex(WorkbenchError, '缺少 1 条剖视可见实线'):
                            verify_pdf(path, A4, section_outlines=expected)

    def test_printed_text_overlap_is_detected(self):
        from ctypes import c_ushort

        import pypdfium2 as pdfium

        raw = pdfium.raw
        points_per_metre = 72000 / 25.4
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'drawing.pdf'
            for x in (130, 104):
                with pdfium.PdfDocument.new() as document:
                    with closing(document.new_page(A4.width*points_per_metre, A4.height*points_per_metre)) as page:
                        for value, dx in (('18.5', 100), ('NOTE', x)):
                            text = raw.FPDFPageObj_NewTextObj(document, b'Helvetica', 11)
                            chars = (c_ushort * (len(value)+1))(*map(ord, value), 0)
                            self.assertTrue(raw.FPDFText_SetText(text, chars))
                            raw.FPDFPageObj_Transform(text, 1, 0, 0, 1, dx, 220)
                            raw.FPDFPage_InsertObject(page, text)
                        self.assertTrue(raw.FPDFPage_GenerateContent(page))
                    document.save(path)
                if x == 130:
                    self.assertEqual(verify_pdf(path, A4)['text_objects_checked'], 2)
                else:
                    with self.assertRaisesRegex(WorkbenchError, 'PDF 打印后文字重叠'):
                        verify_pdf(path, A4)

    def test_correct_media_does_not_hide_a_scaled_frame(self):
        import pypdfium2 as pdfium

        raw = pdfium.raw
        points_per_metre = 72000 / 25.4
        l, b, r, t = A4.border
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'drawing.pdf'
            for scale in (1.0, .96):
                with pdfium.PdfDocument.new() as document:
                    with closing(document.new_page(A4.width*points_per_metre, A4.height*points_per_metre)) as page:
                        frame = raw.FPDFPageObj_CreateNewRect(l*points_per_metre, b*points_per_metre,
                                                             (r-l)*scale*points_per_metre, (t-b)*scale*points_per_metre)
                        self.assertTrue(raw.FPDFPath_SetDrawMode(frame, raw.FPDF_FILLMODE_NONE, True))
                        raw.FPDFPage_InsertObject(page, frame)
                        self.assertTrue(raw.FPDFPage_GenerateContent(page))
                    document.save(path)
                if scale == 1.0:
                    self.assertEqual(verify_pdf(path, A4, builtin_frame=True)['plot_scale'], '1:1')
                else:
                    self.assertEqual(verify_pdf(path, A4)['media_box_mm'], [210.0, 297.0])
                    with self.assertRaisesRegex(WorkbenchError, '图框实际位置或尺度'):
                        verify_pdf(path, A4, builtin_frame=True)

    def test_autocad_metadata_repair_preserves_object_offsets(self):
        xml = b'   <rdf:RDF>\n' + b'        <x>data</x>\n'*5 + b'   </rdf:RDF>\n'
        prefix = b'%PDF-1.4\n1 0 obj\n<</Subtype/XML/Type/Metadata>>stream\n'
        suffix = b'endstream\nendobj\n2 0 obj\n<</Type /Catalog>>\nendobj\n'
        original = prefix + xml + suffix
        with TemporaryDirectory() as tmp:
            pdf = Path(tmp) / 'drawing.pdf'
            pdf.write_bytes(original)
            self.assertTrue(normalize_autocad_pdf_metadata(pdf))
            fixed = pdf.read_bytes()
            self.assertEqual(len(original), len(fixed))
            self.assertEqual(original.index(b'2 0 obj'), fixed.index(b'2 0 obj'))
            header, stream = fixed.split(b'>>\nstream\n', 1)
            metadata = stream.split(b'endstream', 1)[0]
            self.assertIn(f'/Length {len(metadata)}'.encode(), header)
            self.assertEqual(metadata.count(b'<x>data</x>'), 5)
            self.assertFalse(normalize_autocad_pdf_metadata(pdf))


class TemplateDrawingTests(unittest.TestCase):
    def test_configured_sheets_exclude_builtin_alternatives(self):
        papers = (A4, A3)
        self.assertEqual(configured_papers(papers, None), papers)
        templates = {'slots': {'a4': {}}}
        self.assertEqual(configured_papers(papers, templates), (A4,))
        with self.assertRaises(SheetDoesNotFit):
            configured_papers(papers, templates, {'paper': 'A3', 'scale': '1:1'})

    def test_custom_title_only_fills_the_scale_cell(self):
        model = ezdxf.new(units=4).modelspace()
        model.add_text('旧件名', dxfattribs={'layer': '图签文字层'})
        model.add_text('审阅图', dxfattribs={'layer': '文字层'})
        model.add_text('未注圆角为 R1.5。', dxfattribs={'layer': '文字层'})
        strip_builtin_sheet(model)
        frame_entities = [model.add_text('比例', dxfattribs={'insert': (150, 27), 'height': 3})]
        for a, b in (((165, 25), (165, 33)), ((190, 25), (190, 33)),
                     ((165, 25), (190, 25)), ((165, 33), (190, 33))):
            frame_entities.append(model.add_line(a, b))
        fields = add_title_fields(model, frame_entities, '2:1')
        self.assertTrue(fields['scale_cell_filled'])
        self.assertEqual([e.plain_text() for e in model.query('TEXT')], ['未注圆角为 R1.5。', '比例', '2:1'])
        verify_title_fields(model, [e.dxf.handle for e in frame_entities], fields)
        with self.assertRaisesRegex(WorkbenchError, '已有与实际图纸比例不一致'):
            add_title_fields(model, list(model), '1:1')
        frame_entities[-1].translate(0, 1, 0)
        with self.assertRaisesRegex(WorkbenchError, '图签格线发生变化'):
            verify_title_fields(model, [e.dxf.handle for e in frame_entities], fields)
        frame_entities[-1].translate(0, -1, 0)
        frame_entities[0].dxf.text = '尺寸比例'
        with self.assertRaisesRegex(WorkbenchError, '预设图签文字'):
            verify_title_fields(model, [e.dxf.handle for e in frame_entities], fields)

    def test_school_frame_fills_only_the_empty_part_name_cell(self):
        model = ezdxf.new(units=4).modelspace()
        imported = [
            model.add_text(label, dxfattribs={'insert': at, 'height': 3})
            for label, at in (('班级', (125, 35)), ('学号', (125, 27)))
        ]
        for a, b in (((64, 24), (124, 24)), ((64, 40), (124, 40)),
                     ((64, 24), (64, 40)), ((124, 24), (124, 40))):
            imported.append(model.add_line(a, b))
        fields = add_title_fields(model, imported, '1:1', part_name='定位套')
        self.assertEqual(fields['part_name'], '定位套')
        verify_title_fields(model, [e.dxf.handle for e in imported], fields)
        self.assertNotIn('part_name_handle',
                         add_title_fields(model, list(model), '1:1', part_name='别的零件'))

    def test_straight_line_in_title_area_is_rejected(self):
        model = ezdxf.new(units=4).modelspace()
        line = model.add_line((65, 10), (65, 45))
        frame = Frame((0, 0, 210, 297), (5, 5, 205, 292), (60, 5, 205, 41), (0, 0), 0)
        with self.assertRaisesRegex(WorkbenchError, '标题栏重叠'):
            verify_artwork([line], frame)


class DxfEvidenceTests(unittest.TestCase):
    def test_nested_rigid_blocks_keep_native_handles_and_feed_model_plan(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'sample.dxf'
            doc = ezdxf.readfile(Path(__file__).with_name("fixtures") / "plate.dxf")
            msp = doc.modelspace()
            geometry = list(msp.query('LWPOLYLINE CIRCLE LINE'))
            base = doc.blocks.new('shape')
            parent = doc.blocks.new('nested')
            for entity in geometry:
                msp.move_to_layout(entity, base)
            inner = parent.add_blockref('shape', (0, 0))
            outer = msp.add_blockref('nested', (0, 0))
            expected_path = [outer.dxf.handle, inner.dxf.handle, geometry[0].dxf.handle]
            doc.saveas(path)
            evidence = dxf_summary(path)
        expanded = [row for row in evidence['evidence'] if 'provenance' in row]
        self.assertEqual(expanded[0]['provenance']['handle_path'], expected_path)
        self.assertEqual(expanded[0]['id'], '@' + '/'.join(expected_path))
        result = plate_plan(evidence)
        self.assertEqual(result['envelope_mm'], [80, 50, 10])
        self.assertEqual(len(result['holes_mm']), 4)
        self.assertEqual(drawing_review(evidence)['contour_review']['closed_loop_count'], 2)

    def test_transform_and_atomic_rejection(self):
        with TemporaryDirectory() as tmp:
            doc = ezdxf.new('R2010', units=4)
            block = doc.blocks.new('geometry')
            block.add_line((0, 0), (10, 0))
            msp = doc.modelspace()
            good = msp.add_blockref('geometry', (10, 20), dxfattribs={'rotation': 90})
            scaled = msp.add_blockref('geometry', (30, 0), dxfattribs={'xscale': 2})
            clipped = msp.add_blockref('geometry', (60, 0))
            XClip(clipped).set_block_clipping_path([(0, -1), (4, 1)])
            path = Path(tmp) / 'blocks.dxf'
            doc.saveas(path)
            summary = dxf_summary(path)
        self.assertEqual(summary['block_expansion']['resolved'], [good.dxf.handle])
        self.assertEqual({row['id'] for row in summary['block_expansion']['blocked']},
                         {scaled.dxf.handle, clipped.dxf.handle})
        row, = [r for r in summary['evidence'] if 'provenance' in r]
        self.assertEqual(row['start'], [10, 20, 0])
        self.assertAlmostEqual(row['end'][0], 10)
        self.assertAlmostEqual(row['end'][1], 30)


class AssemblyEvidenceTests(unittest.TestCase):
    def test_nested_policy_and_identity(self):
        definitions = [
            {'id': 'sub', 'kind': 'assembly', 'configuration': 'Top', 'local_path': 'Sub.SLDASM'},
            {'id': 'bolt16', 'kind': 'part', 'configuration': 'M16', 'local_path': 'Bolt.SLDPRT'},
            {'id': 'bolt20', 'kind': 'part', 'configuration': 'M20', 'local_path': 'Bolt.SLDPRT'},
        ]
        def item(key, parent, definition, name, policy=None, exclude=False, state='resolved'):
            return {'id': key, 'parent_id': parent, 'definition_id': definition, 'name': name,
                    'child_bom_policy': policy, 'effective_bom_excluded': exclude, 'state': state}

        rows = [item('s1', None, 'sub', 'Sub-1', 'show_children'),
                item('s2', None, 'sub', 'Sub-2', 'promote_children'),
                item('b1', 's1', 'bolt16', 'Sub-1/Bolt-1'),
                item('b2', 's2', 'bolt16', 'Sub-2/Bolt-1'),
                item('b3', 's2', 'bolt20', 'Sub-2/Bolt-2'),
                item('b4', 's2', 'bolt20', 'Sub-2/Bolt-3', exclude=True),
                item('b5', 's2', 'bolt20', 'Sub-2/Bolt-4', state='suppressed')]
        members, owners = top_level_bom_members({'instances': rows, 'definitions': definitions})
        self.assertEqual(set(members), {('Sub-1', 'Top', 'sub.sldasm'), ('Sub-2/Bolt-1', 'M16', 'bolt.sldprt'),
                                        ('Sub-2/Bolt-2', 'M20', 'bolt.sldprt')})
        self.assertEqual(owners[('Sub-1/Bolt-1', 'M16', 'bolt.sldprt')], ('Sub-1', 'Top', 'sub.sldasm'))

    def test_native_transform_converts_translation_only(self):
        class Stub:
            def optional(self, key):
                if key == 'Transform2':
                    return self
                return (0, 1, 0, -1, 0, 0, 0, 0, 1, .03, -.04, .002, 1, 0, 0, 0)
        result = position_in_root(Stub())
        self.assertEqual(result['translation_mm'], [30, -40, 2])
        self.assertEqual(result['matrix3x3'], [0, 1, 0, -1, 0, 0, 0, 0, 1])


class GbtDraftingStandardizationTests(unittest.TestCase):
    def test_thread_callout_major_diameter_parser(self):
        from native_shaft_evidence import _parse_thread_major_mm
        self.assertAlmostEqual(_parse_thread_major_mm('M12'), 12.0)
        self.assertAlmostEqual(_parse_thread_major_mm('M24-LE'), 24.0)
        self.assertAlmostEqual(_parse_thread_major_mm('Tr24×5'), 24.0)
        self.assertIsNone(_parse_thread_major_mm(''))

    def test_gbt_scale_ratio_text_and_series(self):
        from sheet_planning import SCALES, ratio_text
        self.assertIn((2, 5), SCALES)
        self.assertIn((1, 3), SCALES)
        self.assertIn((1, 4), SCALES)
        self.assertEqual(ratio_text((2, 5)), '1:2.5')
        self.assertEqual(ratio_text((1, 3)), '1:3')

    def test_plain_round_rod_requires_closed_solid_and_two_flat_ends(self):
        from drawing_layout import plain_round_rod
        from math import pi

        def face(kind, **attrs):
            surface = SimpleNamespace(invoke=lambda key: {
                'IsCylinder': kind == 'cylinder', 'IsPlane': kind == 'plane',
                'CylinderParams': (0., 0., 0., 0., 1., 0., .006),
            }[key])
            return SimpleNamespace(invoke=lambda key: {'GetSurface': surface, **attrs}[key])

        caps = [face('plane', Normal=(0., d, 0.), GetArea=pi*.006**2) for d in (-1, 1)]
        skin = face('cylinder', FaceInSurfaceSense=False)
        limits = [(-.006, .006), (0., .458), (-.006, .006)]
        volume = pi*6**2*458
        rod = plain_round_rod([skin, *caps], limits, volume)
        self.assertEqual((rod['axis'], rod['radius_m']), (1, .006))
        self.assertIsNone(plain_round_rod([skin, *caps], limits, volume*.98))
        self.assertIsNone(plain_round_rod([skin, *caps, face('cylinder')], limits, volume))

    def test_housing_base_holes_keep_blind_depth_separate_from_equal_diameter_through_holes(self):
        from housing_drafting import _section_base_hole_groups

        blind = {'axis_position_m':.2055, 'radius_m':.0041881, 'levels_m':(.006,.028),
                 'has_two_end_edges':True, 'through':False}
        through = {**blind, 'axis_position_m':.1815, 'levels_m':(.006,.026), 'through':True}
        groups = _section_base_hole_groups([through, blind])
        self.assertEqual([(key[1],key[2],len(holes)) for key,holes in groups],
                         [(22.,False,1),(None,True,1)])

    def test_section_label_omits_parentheses_by_default(self):
        from template_exchange import section_label
        self.assertEqual(section_label({'kind': 'diameter_between'}), '%%c<>')
        self.assertEqual(section_label({'kind': 'linear'}), '<>')
        self.assertEqual(section_label({'kind': 'linear', 'reference': True}), '(<>)')
        self.assertEqual(section_label({'kind': 'linear', 'override': 'M24-LE'}), 'M24-LE')

    def test_bom_standard_code_inference_and_widths(self):
        from assembly_drafting import WIDTHS, _infer_std_code
        self.assertAlmostEqual(sum(WIDTHS), 0.180, places=6)
        self.assertEqual(_infer_std_code('螺钉 M8×20', '8_螺钉.SLDPRT'), 'GB/T 70.1-2000')
        self.assertEqual(_infer_std_code('螺钉 M10×22', '12_螺钉.SLDPRT'), 'GB/T 75-2000')
        self.assertEqual(_infer_std_code('销 A4×25', '2_销.SLDPRT'), 'GB/T 119.1-2000')
        self.assertEqual(_infer_std_code('螺母 M12', '7_螺母.SLDPRT'), 'GB/T 6170-2000')
        self.assertEqual(_infer_std_code('键 5×5×16', '19_键.SLDPRT'), 'GB/T 1096-2003')
        self.assertEqual(_infer_std_code('垫圈 12', '6_垫圈.SLDPRT'), 'GB/T 97.1-2002')
        self.assertEqual(_infer_std_code('尾架体', '1_尾架体.SLDPRT'), '—')
