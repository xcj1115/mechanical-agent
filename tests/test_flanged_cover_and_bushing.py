"""Unit tests for P1-B flanged_cover and P1-C notched_bushing reconstruction."""
from __future__ import annotations

from math import pi
import unittest

from connections import WorkbenchError
from flange_cover_reconstruction import expected_volume as cover_volume, flange_cover_part_plan
from notched_bushing_reconstruction import expected_volume as bushing_volume, notched_bushing_part_plan
from pdf_input import pdf_part_plan

DUMMY_DATA = {
    'source_sha256': '0' * 64,
    'requested_unit': 'mm',
    'page': 1,
    'evidence': [{'id': 'pdf-page-1'}],
}


class FlangedCoverAndNotchedBushingTests(unittest.TestCase):
    def test_04_front_cover_exact_volume_and_chamfers(self):
        spec = {
            'kind': 'flanged_cover',
            'overall_length': 15.0,
            'outer': [
                {'form': 'cylinder', 'callout': 'Ø62h6', 'from': 0.0, 'to': 2.0, 'diameter': 62.0},
                {'form': 'cylinder', 'callout': 'Ø95', 'from': 2.0, 'to': 15.0, 'diameter': 95.0},
            ],
            'bore': [
                {'form': 'cylinder', 'callout': 'Ø30', 'from': 0.0, 'to': 2.0, 'diameter': 30.0},
                {'form': 'cylinder', 'callout': 'Ø23', 'from': 2.0, 'to': 15.0, 'diameter': 23.0},
            ],
            'chamfers': [
                {'side': 'outer', 'station': 15.0, 'size': 1.0, 'source': '未注倒角C1'},
                {'side': 'bore', 'station': 2.0, 'size': 1.0, 'source': '未注倒角C1'},
                {'side': 'bore', 'station': 15.0, 'size': 1.0, 'source': '未注倒角C1'},
            ],
            'fillets': [],
            'bolt_circle': {
                'count': 4, 'pcd': 78.0, 'phase_deg': 0.0, 'through_diameter': 9.0,
                'flange_from': 2.0, 'flange_to': 15.0,
                'counterbore': {'diameter': 14.0, 'depth': 9.0, 'from_face': 'right'},
            },
            'evidence': {'scale_px_per_mm': 8.76},
        }
        plan = pdf_part_plan(spec, DUMMY_DATA)
        self.assertEqual(plan['coverage'], 'complete_for_pdf_flanged_cover')
        self.assertEqual(len(plan['bolt_circle']['centers']), 4)
        self.assertEqual(plan['page'], 1)
        # Revolved base without bolt holes minus 4 counterbored holes
        v_revolve = cover_volume(plan, with_through=False, with_counterbore=False)
        v_holes = 4 * pi * (4.5**2 * 4.0 + 7.0**2 * 9.0)
        self.assertAlmostEqual(plan['expected_volume_mm3'], v_revolve - v_holes, places=4)

    def test_10_rear_cover_taper_oblique_fillet_and_counterbores(self):
        spec = {
            'kind': 'flanged_cover',
            'overall_length': 45.0,
            'outer': [
                {'form': 'cylinder', 'callout': 'Ø62h6', 'from': 0.0, 'to': 10.0, 'diameter': 62.0},
                {'form': 'cylinder', 'callout': 'Ø95', 'from': 10.0, 'to': 23.0, 'diameter': 95.0},
                {'form': 'taper', 'callout': 'Ø55/Ø34', 'from': 23.0, 'to': 45.0,
                 'left_diameter': 55.0, 'right_diameter': 34.0},
            ],
            'bore': [
                {'form': 'cylinder', 'callout': 'Ø45', 'from': 0.0, 'to': 15.0, 'diameter': 45.0},
                {'form': 'cylinder', 'callout': 'Ø22H7', 'from': 15.0, 'to': 45.0, 'diameter': 22.0},
            ],
            'chamfers': [
                {'side': 'outer', 'station': 0.0, 'size': 1.0},
                {'side': 'outer', 'station': 23.0, 'size': 1.0},
                {'side': 'outer', 'station': 45.0, 'size': 1.0},
                {'side': 'bore', 'station': 45.0, 'size': 1.0},
            ],
            'fillets': [{'side': 'outer', 'station': 23.0, 'radius': 2.0}],
            'bolt_circle': {
                'count': 4, 'pcd': 78.0, 'phase_deg': 0.0, 'through_diameter': 9.0,
                'flange_from': 10.0, 'flange_to': 23.0,
                'counterbore': {'diameter': 14.0, 'depth': 9.0, 'from_face': 'right'},
            },
            'evidence': {'scale_px_per_mm': 8.78},
        }
        plan = flange_cover_part_plan(spec, DUMMY_DATA)
        self.assertEqual(len(plan['fillets']), 1)
        self.assertEqual(sum(1 for row in plan['outline'] if len(row) == 4), 1)
        self.assertGreater(plan['expected_volume_mm3'], 100_000.0)

    def test_14_and_15_notched_bushings(self):
        spec14 = {
            'kind': 'notched_bushing',
            'overall_length': 44.0,
            'outer_diameter': 24.0,
            'outer_callout': 'Ø24h7',
            'bore': {'form': 'cylinder', 'callout': 'Ø12', 'diameter': 12.0},
            'chamfers': [{'edge': 'outer_left', 'size': 1.0}, {'edge': 'outer_right', 'size': 1.0}],
            'notch': {'cx': 48.0, 'cy': 40.0, 'radius': 31.0},
            'evidence': {'scale_px_per_mm': 10.45},
        }
        p14 = pdf_part_plan(spec14, DUMMY_DATA)
        self.assertEqual(p14['coverage'], 'complete_for_pdf_notched_bushing')
        self.assertEqual(p14['threads'], [])
        v14_raw = bushing_volume(p14, with_notch=False)
        self.assertTrue(100.0 < v14_raw - p14['expected_volume_mm3'] < 400.0)

        spec15 = {
            'kind': 'notched_bushing',
            'overall_length': 31.0,
            'outer_diameter': 24.0,
            'outer_callout': 'Ø24h7',
            'bore': {'form': 'thread', 'callout': 'M10'},
            'chamfers': [{'edge': 'outer_left', 'size': 1.0}, {'edge': 'outer_right', 'size': 1.0}],
            'notch': {'cx': 35.0, 'cy': 40.0, 'radius': 31.0},
            'evidence': {'scale_px_per_mm': 10.45},
        }
        p15 = notched_bushing_part_plan(spec15, DUMMY_DATA)
        self.assertEqual(len(p15['threads']), 1)
        self.assertAlmostEqual(p15['threads'][0]['minor'], 8.376202, places=4)
        self.assertGreater(p15['expected_volume_mm3'], 10_000.0)

    def test_validation_rejects_interfering_bolt_circle_and_deep_notch(self):
        # Bolt counterbore deeper than flange thickness
        bad_cover = {
            'kind': 'flanged_cover', 'overall_length': 15.0,
            'outer': [{'form': 'cylinder', 'callout': 'Ø95', 'from': 0.0, 'to': 15.0, 'diameter': 95.0}],
            'bore': [{'form': 'cylinder', 'callout': 'Ø23', 'from': 0.0, 'to': 15.0, 'diameter': 23.0}],
            'chamfers': [], 'fillets': [],
            'bolt_circle': {'count': 4, 'pcd': 78.0, 'phase_deg': 0.0, 'through_diameter': 9.0,
                            'flange_from': 0.0, 'flange_to': 15.0,
                            'counterbore': {'diameter': 14.0, 'depth': 15.0, 'from_face': 'right'}},
            'evidence': {},
        }
        with self.assertRaises(WorkbenchError):
            flange_cover_part_plan(bad_cover, DUMMY_DATA)

        # Notch cutting all the way into the inner bore
        bad_bushing = {
            'kind': 'notched_bushing', 'overall_length': 44.0,
            'outer_diameter': 24.0, 'outer_callout': 'Ø24h7',
            'bore': {'form': 'cylinder', 'callout': 'Ø12', 'diameter': 12.0},
            'chamfers': [], 'notch': {'cx': 48.0, 'cy': 35.0, 'radius': 31.0}, 'evidence': {},
        }
        with self.assertRaises(WorkbenchError):
            notched_bushing_part_plan(bad_bushing, DUMMY_DATA)


if __name__ == '__main__':
    unittest.main()
