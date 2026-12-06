import copy
import json
from math import pi
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from connections import WorkbenchError
from native_shaft_evidence import verified_shaft
from shaft_drafting import diameter_spans, interior_diameter_station, technical_requirements
from shaft_photo import read_sections, registered_chain
from shaft_reconstruction import shaft_part_plan


class ShaftTests(unittest.TestCase):
    def setUp(self):
        self.data = {'source_sha256': 'photo', 'requested_unit': 'mm', 'evidence': [{'id': 'drawing-photo'}]}
        self.spec = {'kind': 'stepped_shaft', 'diameters': ['Φ26m6', 'Φ44', 'Φ24'],
                     'chain': [[0, 3, 100], [1, 2, 12], [2, 3, 40], [0, 1, 48]],
                     'grooves': [{'land': 0, 'from': 'right', 'width': 2, 'depth': 1}],
                     'blends': [{'shoulder': 2, 'radius': 2}],
                     'chamfers': [{'end': 'right', 'size': 1, 'angle': 45}],
                     'slots': [{'section': 'A', 'land': 0, 'from': 'left', 'offset': 10, 'length': 22},
                               {'section': 'B', 'land': 2, 'from': 'right', 'offset': 4, 'length': 20}],
                     'sections': [{'section': 'A', 'width': 6, 'opposite_to_floor': 22, 'opening': 'right'},
                                  {'section': 'B', 'width': 8, 'opposite_to_floor': 20.5, 'opening': 'right'}]}

    def test_dimension_chain_and_section_depths(self):
        plan = shaft_part_plan(self.spec, self.data)
        self.assertEqual([land['start'] for land in plan['lands']], [0, 48, 60])
        self.assertEqual([(x['x'], x['depth']) for x in plan['slots']], [(10, 4), (76, 3.5)])
        self.assertIn(((46, 12), (48, 12)), plan['outline'])
        self.assertIn(((60, 14), (62, 12), (62, 14), 1), plan['outline'])
        self.assertEqual(plan['source_sha256'], 'photo')

    def test_native_shaft_uses_translated_axis_and_rejects_an_extra_hole(self):
        # Axis Y through X=25 mm and Z=11 mm. The two lands have radii 5 and 3 mm.
        def face(kind, first, last, radius, area, *, inside=False):
            box = ((.025-radius,.025+radius), (first,last), (.011-radius,.011+radius))
            params = (.025,first,.011,0.,1.,0.,radius) if kind == 4002 else (0.,1.,0.)
            return {'kind': kind, 'params': params, 'inside': inside, 'box': box, 'area': area*pi}
        radius_5, radius_3 = .005, .003
        faces = [face(4002,.004,.010,radius_5,60), face(4002,.010,.023,radius_3,78),
                 face(4001,.004,.004,radius_5,25), face(4001,.010,.010,radius_5,16),
                 face(4001,.023,.023,radius_3,9)]
        limits = ((.020,.030),(.004,.023),(.006,.016))
        body = SimpleNamespace(invoke=lambda _: len(faces))
        model = SimpleNamespace(invoke=lambda *_: (body,))
        info = {'body_count': 1, 'volume_mm3': pi*(6*25+13*9)}
        with (patch('native_shaft_evidence.read_faces', return_value=faces),
              patch('native_shaft_evidence.extremes', return_value=limits)):
            plan, checked = verified_shaft(model, info, 'translated')
            self.assertEqual(plan['frame'], {'axes': (1,0,2), 'signs': (1,-1,1), 'origin_m': (.025,.004,.011)})
            self.assertEqual(plan['slots'], [])
            self.assertEqual(checked['envelope_mm'], [19.,10.,10.])
            faces.append(face(4002,.004,.010,.002,24,inside=True))
            self.assertIsNone(verified_shaft(model, info, 'translated'))

    def test_drawing_diameter_witnesses_clear_the_end_features(self):
        plan = shaft_part_plan(self.spec, self.data)
        left, _, right = plan['lands']
        self.assertEqual(diameter_spans(plan, right), [(62., 99.)])
        self.assertEqual(interior_diameter_station(diameter_spans(plan, left), plan['slots']), 39.)

    def test_drawing_combines_matching_chamfers_and_fillet_in_notes(self):
        self.spec['chamfers'].append({'end': 'left', 'size': 1, 'angle': 45})
        plan = shaft_part_plan(self.spec, self.data)
        details, notes = technical_requirements(plan)
        self.assertEqual(notes, ['两端倒角 1×45°。', '未注圆角为 R2。'])
        self.assertEqual([row['note'] for row in details], [notes[0], notes[0], notes[1]])
        self.assertEqual(details[2]['station_mm'], 60.)

    def test_conflict_and_missing_section_stop_before_cad(self):
        for field, changed in [('chain', self.spec['chain'][:-1] + [[0, 1, 49]]),
                               ('sections', self.spec['sections'][:1]),
                               ('blends', [{'shoulder': 2, 'radius': 20}])]:
            with self.subTest(field=field), self.assertRaises(WorkbenchError):
                shaft_part_plan({**copy.deepcopy(self.spec), field: changed}, self.data)

    def test_raster_associates_printed_values_without_rounding_them(self):
        self.assertEqual(registered_chain([12, 40, 48], 100, [50, 242, 290, 450], 4),
                         [[0, 3, 100], [1, 2, 12], [2, 3, 40], [0, 1, 48]])

    def test_duplicate_or_missing_section_retries_sections_and_normalizes_labels(self):
        a, b = self.spec['sections']
        profiles = [SimpleNamespace(id=str(i), model=f'vision-{i}', base_url='https://example.invalid',
                                    api='openai', secret='mock') for i in range(2)]
        routes = dict(zip(('intake_review', 'classify_views'), [(model, 'default') for model in profiles]))
        replies = [[a, {**b, 'section': 'A–A'}], [a], [{**a, 'section': 'Ａ－Ａ'}, {**b, 'section': 'B—B'}]]
        answers = [{'content': json.dumps({'sections': sections}), 'finish': 'stop'} for sections in replies]
        attempts = []
        with (patch('shaft_photo.image_url', return_value='data:image/jpeg;base64,mock'),
              patch('shaft_photo.model_details', return_value={'vision': True}),
              patch('shaft_photo.reasoning_options', return_value=('off',)),
              patch('shaft_photo.chat_completion', side_effect=answers) as completion):
            (rows, checked), _ = read_sections(None, profiles[1], routes, Event(), self.spec['slots'],
                                                lambda rows: [row['section'] for row in rows], attempts)
        self.assertEqual(rows, [a, b])
        self.assertEqual(checked, ['A', 'B'])
        self.assertEqual(completion.call_count, 3)
        self.assertIn('重复', attempts[0]['detail'])
        self.assertIn('缺少 B', attempts[1]['detail'])
        self.assertEqual(attempts[2]['status'], 'pass')
