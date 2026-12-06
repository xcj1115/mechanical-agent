"""Turned sleeves from vector PDF pages: nominal geometry, vector registration and callout binding."""
from __future__ import annotations

from copy import deepcopy
from math import cos, pi, sin, sqrt
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from connections import WorkbenchError
from pdf_input import pdf_part_plan
from sleeve_drawing import bind_details, bind_main, prepare
from sleeve_reconstruction import expected_volume, section_volume, sleeve_part_plan, slot_volume, thread_callout

DATA = {'source_sha256': '0' * 64, 'requested_unit': 'mm', 'evidence': [{'id': 'pdf-page-1'}], 'page': 1}
SPEC = {'kind': 'turned_sleeve', 'overall_length': 170.0,
        'outer': [{'callout': 'Ø62h5', 'diameter': 62.0, 'from': 0.0, 'to': 170.0}],
        'bore': [{'form': 'taper', 'callout': '1:20', 'left_diameter': 23.8, 'right_diameter': 20.0,
                  'printed_diameter': 20.0, 'printed_end': 'right', 'from': 0.0, 'to': 76.0},
                 {'form': 'cylinder', 'callout': 'Ø30', 'diameter': 30.0, 'from': 76.0, 'to': 130.0},
                 {'form': 'thread', 'callout': 'M24-LH', 'from': 130.0, 'to': 170.0}],
        'chamfers': [{'edge': 'outer_left', 'size': 2.0}, {'edge': 'outer_right', 'size': 2.0}],
        'fillets': [{'station': 76.0, 'radius': 2.0}, {'station': 130.0, 'radius': 2.0}],
        'slots': [{'side': 'top', 'from': 20.0, 'length': 68.0, 'width': 10.0, 'floor': 25.0}],
        'evidence': {'axial_chain': [[0, 170, 170], [0, 20, 20], [20, 88, 68], [0, 76, 76], [130, 170, 40]]}}
CALLOUTS = {'outer': ['Ø62h5'], 'overall': 170, 'axial': [20, 68, 76, 40],
            'bore': [{'form': 'taper', 'callout': '1:20', 'diameter': 'Ø20', 'diameter_end': 'small'},
                     {'form': 'cylinder', 'callout': 'Ø30', 'diameter': 'Ø30', 'diameter_end': None},
                     {'form': 'thread', 'callout': 'M24-LH', 'diameter': None, 'diameter_end': None}]}
DETAILS = {'slot': {'width': '10', 'opposite_to_floor': '56'}, 'thread': 'M24-LH',
           'notes': {'fillet': '未注圆角R2', 'chamfer': '未注倒角C2'}}


def radius_profile(x):
    """Independent piecewise description of the tailstock sleeve section used to check the outline volume."""
    outer = 29 + x if x < 2 else 29 + (170 - x) if x > 168 else 31.
    if x <= 76:
        inner = 11.9 - 1.9 * x / 76
    elif x <= 130:
        inner = 15.
        if x < 78:
            inner = 13 + sqrt(max(0., 4 - (x - 78) ** 2))
        elif x > 128:
            inner = 13 + sqrt(max(0., 4 - (x - 128) ** 2))
    else:
        inner = (24 - 1.0825317547 * 3) / 2
    return outer, inner


class SleeveGeometryTest(unittest.TestCase):
    def test_tailstock_sleeve_outline_and_volume(self):
        plan = sleeve_part_plan(deepcopy(SPEC), DATA)
        outline = plan['outline']
        self.assertTrue(all(a[1] == b[0] for a, b in zip(outline, outline[1:] + outline[:1])))
        self.assertEqual(sum(len(piece) == 3 for piece in outline), 2)
        steps = 200_000
        numeric = pi * sum((lambda o, i: o * o - i * i)(*radius_profile((k + .5) * 170 / steps))
                           for k in range(steps)) * 170 / steps
        self.assertAlmostEqual(section_volume(outline), numeric, delta=.5)  # midpoint rule error near the fillets
        slot = plan['slots'][0]
        self.assertEqual((slot['x'], slot['length'], slot['width'], slot['depth']), (20., 68., 10., 6.))
        # Footprint area times average depth bounds the curved-top keyway volume.
        self.assertTrue(58 * 10 * 5.5 < slot_volume(slot) < 58 * 10 * 6 + pi * 25 * 6)
        self.assertAlmostEqual(expected_volume(plan), section_volume(outline) - slot_volume(slot))
        thread, = plan['threads']
        self.assertEqual((thread['nominal'], thread['pitch'], thread['suffix']), (24., 3., 'LH'))
        self.assertAlmostEqual(thread['minor'], 20.752405, places=6)
        self.assertAlmostEqual(plan['bore'][0]['half_angle_deg'], 1.4321, places=4)
        self.assertEqual(pdf_part_plan(deepcopy(SPEC), DATA)['kind'], 'turned_sleeve')

    def test_rejects_inconsistent_definitions(self):
        cases = []
        taper = deepcopy(SPEC)
        taper['bore'][0]['left_diameter'] = 24.5
        cases.append((taper, '锥度'))
        fillet = deepcopy(SPEC)
        fillet['fillets'][0]['radius'] = 6.
        cases.append((fillet, '圆角'))
        deep = deepcopy(SPEC)
        deep['slots'][0]['floor'] = 14.
        cases.append((deep, '键槽'))
        same = deepcopy(SPEC)
        same['bore'][1]['diameter'] = 20.
        cases.append((same, '合并'))
        thread = deepcopy(SPEC)
        thread['bore'][1], thread['bore'][2] = ({**thread['bore'][2], 'from': 76., 'to': 130.},
                                                {**thread['bore'][1], 'from': 130., 'to': 170.})
        cases.append((thread, '螺纹'))
        for spec, word in cases:
            with self.subTest(word=word), self.assertRaises(WorkbenchError) as caught:
                sleeve_part_plan(spec, DATA)
            self.assertIn(word, str(caught.exception))

    def test_thread_callouts(self):
        self.assertEqual(thread_callout('M24×1.5')['pitch'], 1.5)
        self.assertEqual(thread_callout('M20-6H')['suffix'], '6H')
        with self.assertRaises(WorkbenchError):
            thread_callout('M23')


def sleeve_pdf(path, *, slot_view=True):
    """Write a one-page vector PDF of the tailstock sleeve section at 2.5 pt/mm (A4 landscape)."""
    k, ox, oy = 2.5, 150., 330.
    thick, thin = [], []

    def at(x, y):
        return ox + k * x, oy + k * y

    def line(target, a, b):
        target.append((*at(*a), *at(*b)))

    def arc(target, center, r, a0, a1, n=8):
        points = [(center[0] + r * cos(a0 + (a1 - a0) * i / n), center[1] + r * sin(a0 + (a1 - a0) * i / n))
                  for i in range(n + 1)]
        for p, q in zip(points, points[1:]):
            line(target, p, q)

    minor = (24 - 1.0825317547 * 3) / 2
    for s in (1, -1):
        line(thick, (0, -29 * s), (0, 29 * s)) if s == 1 else None
        line(thick, (170, -29), (170, 29)) if s == 1 else None
        line(thick, (0, 29 * s), (2, 31 * s))
        line(thick, (168, 31 * s), (170, 29 * s))
        if s == 1:
            line(thick, (2, 31), (20, 31))
            line(thick, (88, 31), (168, 31))
            line(thick, (20, 25), (88, 25))
            line(thick, (20, 25), (20, 31))
            line(thick, (88, 25), (88, 31))
            line(thick, (20, 30.6), (88, 30.6))
        else:
            line(thick, (2, -31), (168, -31))
        line(thick, (0, 11.9 * s), (76, 10 * s))
        line(thick, (76, 10 * s), (76, 13 * s))
        arc(thick, (78, 13 * s), 2, pi if s == 1 else -pi, pi / 2 if s == 1 else -pi / 2)
        line(thick, (78, 15 * s), (128, 15 * s))
        arc(thick, (128, 13 * s), 2, pi / 2 if s == 1 else -pi / 2, 0)
        line(thick, (130, 13 * s), (130, minor * s))
        line(thick, (130, minor * s), (170, minor * s))
        line(thin, (130, 12 * s), (170, 12 * s))
    line(thick, (76, -10), (76, 10))
    line(thick, (130, -minor), (130, minor))
    for x in range(-6, 176, 8):
        line(thin, (x, 0), (x + 5, 0))
    for y, (a, b) in ((-42, (0, 170)), (-37, (0, 76)), (-37, (130, 170)), (40, (0, 20)), (40, (20, 88))):
        line(thin, (a + 3, y), (b - 3, y))
    if slot_view:
        for y in (55, 65):
            line(thick, (25, y), (83, y))
        arc(thick, (25, 60), 5, pi / 2, 3 * pi / 2)
        arc(thick, (83, 60), 5, -pi / 2, pi / 2)
    ops = ['1 J 1 j']
    for width, rows in ((1.1, thick), (.25, thin)):
        ops.append(f'{width} w')
        ops += [f'{a:.3f} {b:.3f} m {c:.3f} {d:.3f} l S' for a, b, c, d in rows]
    stream = '\n'.join(ops).encode('ascii')
    objects = [b'<< /Type /Catalog /Pages 2 0 R >>', b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
               b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 842 595] /Contents 4 0 R >>',
               b'<< /Length ' + str(len(stream)).encode() + b' >>\nstream\n' + stream + b'\nendstream']
    out = bytearray(b'%PDF-1.4\n')
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f'{number} 0 obj\n'.encode() + body + b'\nendobj\n'
    xref = len(out)
    out += f'xref\n0 {len(objects) + 1}\n0000000000 65535 f \n'.encode()
    out += b''.join(f'{offset:010d} 00000 n \n'.encode() for offset in offsets)
    out += f'trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode()
    path.write_bytes(bytes(out))


class SleeveDrawingTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.pdf = Path(self.folder.name) / 'sleeve.pdf'
        sleeve_pdf(self.pdf)
        self.prepared = prepare(self.pdf, 1, (1700, 1201))

    def tearDown(self):
        self.folder.cleanup()

    def test_registers_profile_and_binds_callouts(self):
        observed = self.prepared['observed']
        scale = observed['length_px'] / 170
        self.assertEqual([round(u / scale) for u in observed['stations_px']], [0, 76, 130, 170])
        self.assertEqual(len(observed['fillets']), 2)
        self.assertEqual(sorted(observed['chamfers']), ['outer_left', 'outer_right'])
        self.assertEqual([(round(s['from_px'] / scale), round(s['to_px'] / scale)) for s in observed['slots']], [(20, 88)])
        main = bind_main(observed, deepcopy(CALLOUTS))
        spec, questions = bind_details(observed, main, deepcopy(DETAILS), self.prepared['slot_views'])
        self.assertEqual(questions, [])
        plan = sleeve_part_plan(spec, DATA)
        reference = sleeve_part_plan(deepcopy(SPEC), DATA)
        self.assertEqual(plan['outline'], reference['outline'])
        self.assertEqual(plan['slots'], reference['slots'])
        self.assertEqual(spec['evidence']['axial_chain'][1:], [[0., 20., 20.], [20., 88., 68.], [0., 76., 76.], [130., 170., 40.]])

    def test_accepts_unicode_phi_and_taper_variants(self):
        from shaft_reconstruction import diameter_radii
        from sleeve_drawing import numeric
        from sleeve_reconstruction import taper_ratio

        self.assertEqual(numeric('\u03d562h5', '外径'), 62.0)
        self.assertEqual(numeric('Ф30H7', '内孔'), 30.0)
        self.assertEqual(diameter_radii(['\u03d530m6', 'φ40']), [15.0, 20.0])
        self.assertEqual(taper_ratio('锥度 1:20'), 20.0)
        self.assertEqual(taper_ratio('◁1：20'), 20.0)

    def test_unbound_callouts_stop_with_location(self):
        mislabelled = deepcopy(CALLOUTS)
        mislabelled['bore'][0]['diameter_end'] = 'large'  # Only the drawn small end fits Ø20.
        taper = bind_main(self.prepared['observed'], mislabelled)['bore'][0]
        self.assertEqual((taper['left_diameter'], taper['right_diameter'], taper['printed_end']), (23.8, 20., 'right'))
        wrong = deepcopy(CALLOUTS)
        wrong['bore'][1]['diameter'] = 'Ø26'
        with self.assertRaisesRegex(WorkbenchError, '76–130 mm 的内孔所注 Ø26'):
            bind_main(self.prepared['observed'], wrong)
        stray = deepcopy(CALLOUTS)
        stray['axial'].append(10)
        with self.assertRaisesRegex(WorkbenchError, '轴向尺寸 10 无法唯一对应'):
            bind_main(self.prepared['observed'], stray)
        short = deepcopy(CALLOUTS)
        short['axial'].remove(40)
        with self.assertRaisesRegex(WorkbenchError, '缺少轴向定位尺寸'):
            bind_main(self.prepared['observed'], short)
        main = bind_main(self.prepared['observed'], deepcopy(CALLOUTS))
        bare = deepcopy(DETAILS)
        bare['notes'] = {'fillet': None, 'chamfer': '未注倒角C2'}
        with self.assertRaisesRegex(WorkbenchError, '76 mm 的内孔台阶画有圆角'):
            bind_details(self.prepared['observed'], main, bare, self.prepared['slot_views'])

    def test_design_dimensions_and_native_acceptance(self):
        from math import radians
        from native_execution import native_acceptance
        from native_sleeve import check_design_dimensions, design_dimensions

        plan = sleeve_part_plan(deepcopy(SPEC), DATA)
        dims = design_dimensions(plan)
        fake_driving = [{'display_type': 3 if kind == '°' else 1,
                         'system_value': radians(value) if kind == '°' else value / 1000}
                        for _, kind, value in dims]
        rows = check_design_dimensions(plan, {'driving_dimensions': fake_driving})
        self.assertEqual(len(rows), len(dims))
        # Dropping one duplicate R2 fillet/C2 chamfer value must fail multiplicity checking.
        with self.assertRaisesRegex(WorkbenchError, '缺少'):
            check_design_dimensions(plan, {'driving_dimensions': fake_driving[:-1]})
        acceptance = native_acceptance('cad_to_sw', {
            'reopened': {'sketches': [{'name': 'Sleeve Section'}]},
            'native_feature_types': ['Revolution', 'Cut'],
            'constraint_status': 'all_sketches_fully_defined',
            'design_dimensions': rows,
            'cosmetic_threads': [{'callout': 'M24-LH'}],
        }, 'complete_for_pdf_turned_sleeve')
        self.assertEqual(acceptance['verdict'], 'verified_scope_only')

    def test_keyway_needs_its_width_view(self):
        sleeve_pdf(self.pdf, slot_view=False)
        with self.assertRaisesRegex(WorkbenchError, '键槽局部视图'):
            prepare(self.pdf, 1, (1700, 1201))

    def test_crop_image_rejects_out_of_bounds_box_with_workbench_error(self):
        from io import BytesIO
        from PIL import Image
        from sleeve_drawing import crop_image

        buf = BytesIO()
        Image.new('RGB', (100, 100), 'white').save(buf, 'JPEG')
        with self.assertRaisesRegex(WorkbenchError, '裁切区域超出页图范围'):
            crop_image(buf.getvalue(), [-300.0, 10.0, -50.0, 90.0], (100, 100))

    def test_staged_sleeve_workflow_produces_plan_and_questions(self):
        import json
        from threading import Event
        from unittest.mock import patch
        from connections import Profile
        from workflows import run_task

        profile = Profile('v', 'Vision', 'https://example.invalid/v1', 'vision-mock', meta=json.dumps({'vision': True}))
        routes = {key: (profile, 'default') for key in
                  ('intake_review', 'interpret', 'classify_views', 'plan', 'feature_checks', 'review')}
        callouts_with_typo = deepcopy(CALLOUTS)
        callouts_with_typo['bore'][2]['callout'] = 'M24-LE'
        details_misread = deepcopy(DETAILS)
        details_misread['thread'] = 'M24-6H'
        replies = iter([
            json.dumps({'summary': '第1页为回转轴套零件全剖主视图及局部图。', 'findings': [], 'questions': []}),
            json.dumps(callouts_with_typo),
            json.dumps(details_misread),
        ])

        def fake_complete(*_args, **_kwargs):
            return next(replies)

        def fake_chat(*_args, **_kwargs):
            return {'content': next(replies), 'reasoning': '', 'finish': 'stop', 'model': profile.model,
                    'duration': .01, 'ttft': .01, 'usage': {}}

        with tempfile.TemporaryDirectory() as out_dir, (
            patch('workflows.complete', side_effect=fake_complete)
        ), (
            patch('shaft_photo.chat_completion', side_effect=fake_chat)
        ):
            folder, report = run_task('cad_to_sw', self.pdf, Path(out_dir), '', None, routes, Event(),
                                      lambda *_a: None, staged=True, pdf_page=1)
            self.assertEqual(report['state'], 'planning_complete')
            self.assertTrue(report['visual_model_ready'])
            self.assertTrue(any('M24-LE' in q and 'M24-6H' in q for q in report['questions']))
            self.assertTrue(any('GB/T 197' in q for q in report['questions']))
            plan = json.loads((folder / '建模执行记录.json').read_text(encoding='utf-8'))
            self.assertEqual(plan['kind'], 'turned_sleeve')
            self.assertEqual(plan['threads'][0]['callout'], 'M24-LE')


if __name__ == '__main__':
    unittest.main()
