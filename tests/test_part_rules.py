from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch
import json
import re

from bore_drafting import choose_section, measured_pitch_patterns, section_cut_options
from connections import Profile, WorkbenchError
from part_evidence import part_signals
from part_rules import FAMILIES, classify_part, family_stage, nominal_dimension_audit
from pdf_input import pdf_part_plan
from workflow_steps import ACCEPTANCE_RULES, MODEL_PHASES
from workflows import ROWS, checked_drawing_review, run_task


class PartRuleTests(TestCase):
    def test_hole_wizard_thread_uses_native_designation_and_dimensions(self):
        def wizard(size, diameter, depth, suppressed=False):
            feature = Mock()
            feature.invoke.return_value = 'HoleWzd'
            definition = Mock()
            values = {'FastenerSize': size, 'ThreadDiameter': diameter, 'ThreadDepth': depth,
                      'TapDrillDiameter': .021, 'TapDrillDepth': .045, 'ThreadClass': ''}
            definition.optional.side_effect = lambda name, default=None: values.get(name, default)
            feature.optional.side_effect = {'IsSuppressed': suppressed, 'GetDefinition': definition}.get
            return feature

        doc = Mock()
        doc.invoke.return_value = ()
        with patch('native_sw.features', return_value=[wizard('M24', .024, .04),
                   wizard('Ø12', 0., 0.), wizard('M12', .012, .02, suppressed=True)]):
            signals = part_signals(doc)
        self.assertEqual(signals['hole_wizard_threads'], ['M24'])
        feature, = signals['hole_wizard_thread_features']
        self.assertEqual(feature, {'designation': 'M24', 'thread_diameter_mm': 24., 'thread_depth_mm': 40.,
                                   'tap_drill_diameter_mm': 21., 'tap_drill_depth_mm': 45., 'thread_class': None})
        thread, = [row for row in classify_part({'body_count': 1}, signals) if row['id'] == 'thread']
        self.assertIn('M24', thread['basis'])

    def test_measured_pitch_keeps_hole_center_distinct_from_outer_axis(self):
        from math import cos, pi, sin

        bores = [{'axis': 2, 'center_m': [.03*cos(k*pi/3), .03*sin(k*pi/3), 0.],
                  'segments': [{'radius_m': .012, 'limits_m': [0., .006], 'face': k+1}]}
                 for k in range(6)]
        outside = {'interior': False, 'direction': [0., 0., 1.], 'axis_origin_mm': [0., 1.512, 0.],
                   'diameter_mm': 110.}
        pattern, = measured_pitch_patterns(bores, [outside])
        self.assertEqual((pattern['quantity'], pattern['pitch_mm']), (6, 60.))
        self.assertEqual(pattern['outer_axis_offset_mm'], [0., -1.512])
        self.assertTrue(pattern['offset_from_outer_axis'])
        bores[0]['center_m'][0] += .00001
        self.assertEqual(measured_pitch_patterns(bores, [outside]), [])

    def test_section_prefers_plane_covering_different_bore_profiles(self):
        def bore(x, z, sizes, face):
            return {'axis': 1, 'center_m': (x, 0., z), 'segments': [
                {'radius_m': radius, 'limits_m': ends, 'face': face + i} for i, (radius, ends) in enumerate(sizes)
            ]}

        step = ((.003, (0., .006)), (.006, (.006, .012)))
        off_center = bore(.02, .02, step, 10)
        repeats = bore(.02, -.03, step, 20)
        aligned = bore(0., .032, step, 30)
        center = bore(0., 0., ((.0095, (0., .012)),), 40)
        bores = [off_center, repeats, aligned, center]

        self.assertIs(choose_section(bores), aligned)
        better, other = section_cut_options(aligned, bores)
        self.assertEqual((better['normal_model_axis'], better['bore_faces']), (0, [[30, 31], [40]]))
        self.assertEqual(other['distinct_bore_profiles'], 1)

    def test_choose_section_handles_filleted_stepped_bore_and_rejects_distant_bores(self):
        filleted_sleeve = {'axis': 0, 'center_m': [0., 0., 0.], 'segments': [
            {'radius_m': .015, 'limits_m': [.078, .128], 'face': 1},
            {'radius_m': .0103762, 'limits_m': [.130, .170], 'face': 2},
        ]}
        self.assertIs(choose_section([filleted_sleeve]), filleted_sleeve)
        distant = {'axis': 0, 'center_m': [0., 0., 0.], 'segments': [
            {'radius_m': .015, 'limits_m': [0., .020], 'face': 1},
            {'radius_m': .010, 'limits_m': [.080, .100], 'face': 2},
        ]}
        self.assertIsNone(choose_section([distant]))

    def test_each_family_reaches_both_stage_prompts_and_the_record(self):
        profile = Profile('mock', 'mock', 'http://127.0.0.1:1/v1', 'mock')
        with TemporaryDirectory() as tmp:
            for module in MODEL_PHASES:
                for ident, family in FAMILIES.items():
                    with self.subTest(module=module, family=ident):
                        phases = MODEL_PHASES[module]
                        test_family = {'id': ident, 'basis': 'fixture', 'evidence_ids': ['part']}
                        source = {'format': 'DXF' if module == 'cad_to_sw' else 'SLDPRT',
                                  'source_sha256': 'fixture', 'evidence': [{'id': 'part', 'type': 'LINE'}]}
                        if module == 'sw_to_cad':
                            source['part_families'] = [test_family]
                        checked = set()

                        def gateway(_profile, messages, **_kwargs):
                            system = messages[0]['content']
                            payload = json.loads(messages[1]['content'])
                            phase = next(phase for phase in phases if f'「{phase[1]}」' in system)
                            key, _, _, role = phase
                            action, criteria = family_stage(module, key, [test_family])
                            downstream = module == 'sw_to_cad' or key in ('plan', 'feature_checks', 'review')
                            if 'candidate' in payload:
                                checks = json.loads(re.search(r'检查顺序：(\[.*?\])。', system)[1])
                                if downstream or key == 'classify_views':
                                    self.assertIn(criteria[0], checks)
                                    checked.add(key)
                                return json.dumps({'return_to': None, 'checks': [
                                    {'status': 'pass', 'detail': 'fixture', 'evidence_ids': ['part']} for _ in checks]})
                            if downstream:
                                self.assertIn(action, system)
                                self.assertEqual(payload['part_families'][0]['id'], ident)
                            reply = {'summary': key, ROWS[role][0]: [], 'questions': []}
                            if key == 'classify_views':
                                reply['part_families'] = [test_family]
                            if key == 'review':
                                reply['acceptance'] = {rule: {'status': 'requires_cad_check', 'detail': 'fixture',
                                                              'evidence_ids': []} for rule in ACCEPTANCE_RULES[module]}
                            return json.dumps(reply)

                        with (patch('workflows.read_source', return_value=source),
                              patch('workflows.complete', side_effect=gateway)):
                            _, report = run_task(module, Path('part.' + source['format'].lower()), Path(tmp), '',
                                                 None, {p[0]: profile for p in phases}, Event(), lambda *_: None,
                                                 staged=True)
                        self.assertEqual(report['part_families'][0]['id'], ident)
                        self.assertEqual(len(checked), 6 if module == 'sw_to_cad' else 4)

    def test_missing_bore_blocks_terminal_review_and_partial_cylinder_is_only_a_clue(self):
        groups = [{'axis': 2, 'center_m': [.01, .03, 0.],
                   'segments': [{'face': 3, 'radius_m': .006}]}]
        cylinders = [{'interior': True, 'diameter_mm': 18., 'axis_origin_mm': [0., 0., 0.]}]
        audit = nominal_dimension_audit(groups, cylinders, [('main', 'linear', 12., 1)],
                                        [{'kind': 'diameter', 'value_mm': 12., 'role': 'pitch_circle'}])
        self.assertEqual(audit['missing_bore_diameters'][0]['face'], 3)
        self.assertEqual(audit['unresolved_interior_cylinders'], cylinders)
        reply = {'verdict': 'pass', 'sheet': None, 'hole_group_id': None,
                 'checks': {key: {'status': 'pass', 'detail': 'fixture'}
                            for key in ('size_layout', 'annotations', 'text', 'exchange', 'reconstruction')}}
        with self.assertRaisesRegex(WorkbenchError, '孔径漏标'):
            checked_drawing_review(json.dumps(reply), {'dimension_count': 2, 'nominal_dimension_audit': audit,
                                                       'independent_reading': {'features': [
                                                           {'view': 'A-A', 'feature': '主孔', 'definition': 'Ø12 通孔'}],
                                                           'gaps': []}},
                                   'image', [])

    def test_verified_hole_table_supplies_the_diameter_without_a_duplicate_callout(self):
        groups = [{'axis': 2, 'center_m': [0., 0., 0.], 'segments': [{'face': 2, 'radius_m': .0055}]}]
        audit = nominal_dimension_audit(groups, [], [('main', 'linear', 46., 1)], [],
                                        tabulated_diameters=[11.])
        self.assertEqual(audit['missing_bore_diameters'], [])

    def test_pdf_rectangular_plate_has_the_same_proof_required_as_photo(self):
        source = {'page': 2, 'source_sha256': 'fixture', 'requested_unit': 'mm', 'evidence': [{'id': 'pdf-page-2'}]}
        spec = {'kind': 'rectangular_plate', 'dimensions': [
            {'role': 'width', 'mm': 80, 'view': 'front', 'box': [.3, .1, .4, .15]},
            {'role': 'height', 'mm': 50, 'view': 'front', 'box': [.1, .3, .15, .4]},
            {'role': 'thickness', 'mm': 10, 'view': 'side', 'box': [.7, .2, .8, .25]},
        ], 'holes': []}
        plan = pdf_part_plan(spec, source)
        self.assertEqual((plan['coverage'], plan['page']), ('complete_for_pdf_rectangular_plate', 2))
        spec['dimensions'][2]['view'] = 'front'
        with self.assertRaisesRegex(WorkbenchError, '另一视图'):
            pdf_part_plan(spec, source)

    def test_pdf_ring_requires_an_axial_section_with_a_through_bore(self):
        source = {'page': 1, 'source_sha256': 'fixture', 'requested_unit': 'mm', 'evidence': [{'id': 'pdf-page-1'}]}
        spec = {'kind': 'plain_ring', 'dimensions': [
            {'role': 'outer_diameter', 'mm': 40, 'view': 'A–A', 'box': [.3, .1, .4, .15]},
            {'role': 'inner_diameter', 'mm': 24, 'view': 'A–A', 'box': [.1, .3, .15, .4]},
            {'role': 'thickness', 'mm': 8, 'view': 'A–A', 'box': [.7, .2, .8, .25]},
        ], 'concentric_through': {'view': 'A–A', 'box': [.32, .18, .6, .24]}}
        plan = pdf_part_plan(spec, source)
        self.assertEqual(plan['coverage'], 'complete_for_pdf_plain_ring')
        self.assertEqual(plan['outer_circle_mm'], (0, 0, 20))
        self.assertEqual(plan['holes_mm'], [(0, 0, 12)])
        self.assertTrue(plan['combine_through_holes'])
        self.assertEqual(len(plan['ordered_operations']), 1)
        spec['concentric_through']['view'] = 'end'
        with self.assertRaisesRegex(WorkbenchError, '同一轴剖'):
            pdf_part_plan(spec, source)
