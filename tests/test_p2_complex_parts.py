"""Unit tests for P2 complex parts: lever_handle, handwheel, and tailstock_body."""
from __future__ import annotations

import unittest

from connections import WorkbenchError
from handwheel_reconstruction import expected_volume as handwheel_volume, handwheel_part_plan
from lever_handle_drawing import bind_lever
from lever_handle_reconstruction import expected_volume as lever_volume, lever_handle_part_plan
from pdf_input import pdf_part_plan
from tailstock_body_reconstruction import expected_volume as body_volume, tailstock_body_part_plan

DUMMY_DATA = {
    'source_sha256': '0' * 64,
    'requested_unit': 'mm',
    'page': 1,
    'evidence': [{'id': 'pdf-page-1'}],
}


class P2ComplexPartsTests(unittest.TestCase):
    def test_06_lever_handle_exact_geometry_and_typo_guard(self):
        spec = {
            'kind': 'lever_handle',
            'hub_diameter': 26.0,
            'hub_height': 17.0,
            'bore_diameter': 12.0,
            'pin_diameter': 4.0,
            'arm_length': 86.0,
            'arm_angle_deg': 20.0,
            'arm_taper_deg': 4.0,
            'tip_radius': 7.5,
            'fillet_radius': 1.0,
            'evidence': {'scale_px_per_mm': 12.0},
        }
        plan = pdf_part_plan(spec, DUMMY_DATA)
        self.assertEqual(plan['coverage'], 'complete_for_pdf_lever_handle')
        self.assertEqual(plan['page'], 1)
        self.assertAlmostEqual(plan['expected_volume_mm3'], lever_volume(plan, with_fillet=True), places=4)
        self.assertAlmostEqual(plan['expected_volume_mm3'], 15593.5441, delta=1.0)

        # Printed Ø20 on SØ26×17 is physically impossible (flat_diameter = 19.672 < 20)
        obs = {
            'hub_height_px': 170.0, 'hub_diameter_px': 260.0, 'drawn_bore_px': 126.6,
            'arm_angle_deg': 20.0, 'arm_taper_deg': 4.0,
        }
        raw = {
            'hub_diameter': 26, 'hub_height': 17, 'bore_diameter': 20, 'pin_diameter': 4,
            'arm_length': 86, 'arm_angle_deg': 20, 'arm_taper_deg': 4, 'tip_radius': 7.5,
            'fillet_note': '未注圆角R1',
        }
        with self.assertRaises(WorkbenchError):
            bind_lever(obs, raw, user_notes='')

        # With explicit user interface confirmation, bind succeeds and records the source typo in questions
        bound, questions = bind_lever(obs, raw, user_notes='中心孔按装配接口 Ø12 建模')
        self.assertEqual(bound['bore_diameter'], 12.0)
        self.assertTrue(questions and any('Ø20' in q for q in questions))

    def test_11_handwheel_exact_geometry_and_validation(self):
        spec = {
            'kind': 'handwheel',
            'overall_width': 42.0,
            'rim_od': 130.0,
            'rim_id': 90.0,
            'hub_diameter': 38.0,
            'hub_length': 20.0,
            'bore_diameter': 16.0,
            'keyway': {'width': 5.0, 'opposite_to_floor': 19.0},
            'spokes': {'count': 3, 'diameter': 12.0, 'back_offset': 3.0},
            'handle_thread': {'callout': 'M10', 'radius': 55.0},
            'fillet_radius': 2.0,
            'evidence': {'scale_px_per_mm': 5.085},
        }
        plan = pdf_part_plan(spec, DUMMY_DATA)
        self.assertEqual(plan['coverage'], 'complete_for_pdf_handwheel')
        self.assertEqual(plan['page'], 1)
        self.assertEqual((plan['overall_width'], plan['rim_od']), (42.0, 130.0))
        self.assertAlmostEqual(plan['expected_volume_mm3'], handwheel_volume(plan), places=4)
        self.assertAlmostEqual(plan['expected_volume_mm3'], 136927.1255, delta=1.0)

        # Invalid spoke count must be rejected
        bad = {**spec, 'spokes': {'count': 1, 'diameter': 12.0, 'back_offset': 6.0}}
        with self.assertRaises(WorkbenchError):
            handwheel_part_plan(bad, DUMMY_DATA)

    def test_01_tailstock_body_exact_volume_and_validation(self):
        spec = {
            'kind': 'tailstock_body',
            'barrel': {'length': 233.0, 'outer_diameter': 95.0, 'bore_diameter': 62.0, 'center_height': 150.0},
            'base': {'length': 200.0, 'width': 150.0, 'thickness': 26.0,
                     'channel_width': 64.0, 'channel_depth': 4.0, 'slot_width': 20.0, 'slot_depth': 6.0},
            'column': {'cavity_length': 150.0, 'web_thickness': 13.0, 'arch_radius': 35.0, 'cavity_fillet': 4.0},
            'clamp_boss': {'x': 32.0, 'z_offset': 40.0, 'outer_radius': 25.0, 'height': 95.0,
                           'bore_diameter': 24.0, 'bore_depth': 85.0},
            'end_bolts': {'callout': 'M8', 'pcd': 78.0, 'drill_depth': 23.0, 'thread_depth': 20.0},
            'top_hole': {'callout': 'M10', 'x': 80.0},
            'base_holes': {
                'through_plain_diameter': 20.0, 'through_plain_span': 80.0,
                'through_thread_callout': 'M10', 'blind_thread_callout': 'M10',
                'blind_edge_offset': 11.0, 'through_step_offset': 24.0,
                'blind_drill_depth': 22.0, 'blind_thread_depth': 19.0,
            },
            'fillet_radius': 1.0,
            'evidence': {'quadrant_counts': [216, 299, 227, 247]},
        }
        plan = pdf_part_plan(spec, DUMMY_DATA)
        self.assertEqual(plan['coverage'], 'complete_for_pdf_tailstock_body')
        self.assertEqual(plan['page'], 1)
        self.assertEqual(plan['envelope_mm'], [233.0, 197.5, 150.0])
        # Matches live SolidWorks 2024 volume (2,577,611.37 mm³) to 0.004%
        self.assertAlmostEqual(plan['expected_volume_mm3'], body_volume(plan), places=4)
        self.assertAlmostEqual(plan['expected_volume_mm3'], 2577508.93, delta=5.0)

        # Invalid barrel bore >= outer_diameter must be rejected
        bad = {**spec, 'barrel': {**spec['barrel'], 'bore_diameter': 92.0}}
        with self.assertRaises(WorkbenchError):
            tailstock_body_part_plan(bad, DUMMY_DATA)

    def test_p3_assembly_bom_19_row_layout_and_balloon_packing(self):
        from assembly_drafting import MAX_BOM_ROWS, balloon_layout, row_height, table_top

        self.assertGreaterEqual(MAX_BOM_ROWS, 19)
        self.assertLessEqual(row_height(19), 0.006)
        self.assertLess(table_top(19), 0.210)
        entries = [(str(i), (0.30 + 0.002 * (i % 5), 0.18 + 0.004 * i), 0.0, None) for i in range(1, 20)]
        placed = balloon_layout(entries, (0.28, 0.17, 0.36, 0.255))
        self.assertEqual(len(placed), 19)


if __name__ == '__main__':
    unittest.main()
