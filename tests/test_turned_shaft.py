"""Unit tests for turned_shaft_reconstruction and turned_shaft_drawing."""
from __future__ import annotations

from math import isclose, pi
import unittest

from connections import WorkbenchError
from pdf_input import pdf_part_plan
from turned_shaft_drawing import bind_details, bind_main
from turned_shaft_reconstruction import expected_volume, turned_shaft_part_plan

DUMMY_DATA = {
    'source_sha256': '0' * 64,
    'requested_unit': 'mm',
    'page': 1,
    'evidence': [{'id': 'pdf-page-1'}],
}


def _spec(overall, segments, *, grooves=None, chamfers=None, fillets=None, slots=None, cross_holes=None):
    return {
        'kind': 'turned_shaft_pdf',
        'overall_length': overall,
        'segments': segments,
        'grooves': grooves or [],
        'chamfers': chamfers or [],
        'fillets': fillets or [],
        'slots': slots or [],
        'cross_holes': cross_holes or [],
        'evidence': {'axial_chain': [], 'stations_mm': [], 'segment_binding': [], 'scale_px_per_mm': 10.0},
    }


class TurnedShaftReconstructionTests(unittest.TestCase):
    def test_12_handle_taper_thread_chamfers(self):
        # Exam 3 Part 12 (手把): L=63, M10 (0..17, C1 left), 1:20 taper Ø14..Ø16.3 (17..63, C1 right)
        spec = _spec(
            63.0,
            [
                {'form': 'thread', 'callout': 'M10', 'from': 0.0, 'to': 17.0},
                {'form': 'taper', 'callout': '1:20', 'from': 17.0, 'to': 63.0,
                 'left_diameter': 14.0, 'right_diameter': 16.3,
                 'printed_diameter': 14.0, 'printed_end': 'left'},
            ],
            chamfers=[{'end': 'left', 'size': 1.0}, {'end': 'right', 'size': 1.0}],
        )
        plan = pdf_part_plan(spec, DUMMY_DATA)
        self.assertEqual(plan['coverage'], 'complete_for_pdf_turned_shaft')
        self.assertEqual(plan['page'], 1)
        self.assertEqual(len(plan['threads']), 1)
        self.assertAlmostEqual(plan['threads'][0]['minor'], 8.376202, places=4)
        self.assertAlmostEqual(plan['envelope_mm'][0], 63.0)
        self.assertAlmostEqual(plan['envelope_mm'][1], 16.3)
        # Analytical cross-check: M10 cyl (with C1 frustum) + 1:20 frustum (with C1 right frustum)
        v_left_ch = pi * 1.0 * (4.0**2 + 4.0 * 5.0 + 5.0**2) / 3.0
        v_m10 = pi * 16.0 * 5.0**2
        r_at_62 = 7.0 + (45.0 / 46.0) * (8.15 - 7.0)
        v_taper = pi * 45.0 * (7.0**2 + 7.0 * r_at_62 + r_at_62**2) / 3.0
        v_right_ch = pi * 1.0 * (r_at_62**2 + r_at_62 * 7.15 + 7.15**2) / 3.0
        self.assertAlmostEqual(plan['expected_volume_mm3'], v_left_ch + v_m10 + v_taper + v_right_ch, places=4)

    def test_05_center_pointed_cone_and_fillets(self):
        # Exam 3 Part 5 (顶尖): L=140, pointed cone 0..20 (Ø22), cyl 20..60 (Ø22),
        # 1:20 taper 60..139 (Ø23.95..Ø20), cyl 139..140 (Ø18), R0.5 fillets at 60, 139, 140
        spec = _spec(
            140.0,
            [
                {'form': 'taper', 'callout': '', 'from': 0.0, 'to': 20.0,
                 'left_diameter': 0.0, 'right_diameter': 22.0,
                 'printed_diameter': 22.0, 'printed_end': 'right'},
                {'form': 'cylinder', 'callout': 'Ø22', 'from': 20.0, 'to': 60.0, 'diameter': 22.0},
                {'form': 'taper', 'callout': '1:20', 'from': 60.0, 'to': 139.0,
                 'left_diameter': 23.95, 'right_diameter': 20.0,
                 'printed_diameter': 20.0, 'printed_end': 'right'},
                {'form': 'cylinder', 'callout': 'Ø18', 'from': 139.0, 'to': 140.0, 'diameter': 18.0},
            ],
            fillets=[{'station': 60.0, 'radius': 0.5}, {'station': 139.0, 'radius': 0.5},
                     {'station': 140.0, 'radius': 0.5}],
        )
        plan = turned_shaft_part_plan(spec, DUMMY_DATA)
        self.assertEqual(len(plan['fillets']), 3)
        self.assertEqual(sum(1 for row in plan['outline'] if len(row) == 4), 3)
        # Base volume without fillets must be close to filleted volume (within ~50 mm³)
        v_raw = (pi * 20 * 11**2 / 3 + pi * 40 * 11**2
                 + pi * 79 * (11.975**2 + 11.975 * 10 + 10**2) / 3 + pi * 1 * 9**2)
        self.assertLess(abs(plan['expected_volume_mm3'] - v_raw), 60.0)

    def test_19_clamp_screw_cross_hole(self):
        # Exam 3 Part 19 (压紧螺杆): L=105, M10 (0..37), Ø10 (37..83), Ø18 (83..87), Ø12 (87..105),
        # C1 both ends, Ø4 cross hole at x=95
        spec = _spec(
            105.0,
            [
                {'form': 'thread', 'callout': 'M10', 'from': 0.0, 'to': 37.0},
                {'form': 'cylinder', 'callout': 'Ø10', 'from': 37.0, 'to': 83.0, 'diameter': 10.0},
                {'form': 'cylinder', 'callout': 'Ø18', 'from': 83.0, 'to': 87.0, 'diameter': 18.0},
                {'form': 'cylinder', 'callout': 'Ø12', 'from': 87.0, 'to': 105.0, 'diameter': 12.0},
            ],
            chamfers=[{'end': 'left', 'size': 1.0}, {'end': 'right', 'size': 1.0}],
            cross_holes=[{'x': 95.0, 'diameter': 4.0}],
        )
        plan = turned_shaft_part_plan(spec, DUMMY_DATA)
        self.assertEqual(len(plan['cross_holes']), 1)
        v_no_hole = expected_volume(plan, cross_holes=[])
        hole_vol = v_no_hole - plan['expected_volume_mm3']
        # Ø4 hole through Ø12 cylinder: slightly less than pi * 2^2 * 12 = 150.796 mm³
        self.assertTrue(142.0 < hole_vol < 150.8, f'unexpected cross-hole volume {hole_vol}')

    def test_08_leadscrew_grooves_keyway_two_threads(self):
        # Exam 3 Part 8 (螺杆): L=168, M12 (0..16, groove 14..16 Ø8), Ø16h6 (16..36, keyway 18..34 w=5 opp=13),
        # Ø22g6 (36..73, groove 71..73 Ø18), Ø32 (73..77), Ø18 (77..86), M24-LE (86..164), Ø20 (164..168)
        spec = _spec(
            168.0,
            [
                {'form': 'thread', 'callout': 'M12', 'from': 0.0, 'to': 16.0},
                {'form': 'cylinder', 'callout': 'Ø16h6', 'from': 16.0, 'to': 36.0, 'diameter': 16.0},
                {'form': 'cylinder', 'callout': 'Ø22g6', 'from': 36.0, 'to': 73.0, 'diameter': 22.0},
                {'form': 'cylinder', 'callout': 'Ø32', 'from': 73.0, 'to': 77.0, 'diameter': 32.0},
                {'form': 'cylinder', 'callout': 'Ø18', 'from': 77.0, 'to': 86.0, 'diameter': 18.0},
                {'form': 'thread', 'callout': 'M24-LE', 'from': 86.0, 'to': 164.0},
                {'form': 'cylinder', 'callout': 'Ø20', 'from': 164.0, 'to': 168.0, 'diameter': 20.0},
            ],
            grooves=[{'from': 14.0, 'to': 16.0, 'diameter': 8.0}, {'from': 71.0, 'to': 73.0, 'diameter': 18.0}],
            chamfers=[{'end': 'left', 'size': 2.0}],
            fillets=[{'station': 164.0, 'radius': 1.0}, {'station': 168.0, 'radius': 1.0}],
            slots=[{'section': 'A', 'x': 18.0, 'length': 16.0, 'width': 5.0, 'opposite_to_floor': 13.0}],
        )
        plan = turned_shaft_part_plan(spec, DUMMY_DATA)
        self.assertEqual(len(plan['threads']), 2)
        self.assertEqual(plan['threads'][0]['to'], 14.0)
        self.assertEqual(plan['threads'][1]['callout'], 'M24-LE')
        self.assertEqual(len(plan['grooves']), 2)
        self.assertEqual(len(plan['slots']), 1)
        self.assertAlmostEqual(plan['slots'][0]['depth'], 3.0)
        self.assertAlmostEqual(plan['slots'][0]['floor'], 5.0)
        v_no_slot = expected_volume(plan, slots=[])
        slot_vol = v_no_slot - plan['expected_volume_mm3']
        # Keyway 16×5×3 on Ø16 (r=8): rounded ends + curved cylinder top gives ~180–230 mm³
        self.assertTrue(160.0 < slot_vol < 240.0, f'unexpected slot volume {slot_vol}')

    def test_validation_rejects_bad_geometry(self):
        # Cross hole colliding with keyway
        spec = _spec(
            60.0,
            [{'form': 'cylinder', 'callout': 'Ø20', 'from': 0.0, 'to': 60.0, 'diameter': 20.0}],
            slots=[{'section': 'A', 'x': 10.0, 'length': 20.0, 'width': 6.0, 'opposite_to_floor': 16.5}],
            cross_holes=[{'x': 20.0, 'diameter': 4.0}],
        )
        with self.assertRaises(WorkbenchError):
            turned_shaft_part_plan(spec, DUMMY_DATA)

        # Same end has both chamfer and end round
        spec2 = _spec(
            60.0,
            [{'form': 'cylinder', 'callout': 'Ø20', 'from': 0.0, 'to': 60.0, 'diameter': 20.0}],
            chamfers=[{'end': 'right', 'size': 1.0}],
            fillets=[{'station': 60.0, 'radius': 1.0}],
        )
        with self.assertRaises(WorkbenchError):
            turned_shaft_part_plan(spec2, DUMMY_DATA)

        # Taper ratio inconsistent with printed diameters
        spec3 = _spec(
            60.0,
            [{'form': 'taper', 'callout': '1:20', 'from': 0.0, 'to': 60.0,
              'left_diameter': 10.0, 'right_diameter': 20.0}],
        )
        with self.assertRaises(WorkbenchError):
            turned_shaft_part_plan(spec3, DUMMY_DATA)

    def test_bind_main_and_details_roundtrip(self):
        # Synthetic observed 10 px/mm representation of 19_压紧螺杆
        observed = {
            'length_px': 1050.0, 'radius_px': 90.0,
            'stations_px': [0.0, 370.0, 830.0, 870.0, 1050.0],
            'segments': [
                {'from_px': 0.0, 'to_px': 370.0, 'left_px': 50.0, 'right_px': 50.0, 'sloped': False, 'pointed': False},
                {'from_px': 370.0, 'to_px': 830.0, 'left_px': 50.0, 'right_px': 50.0, 'sloped': False, 'pointed': False},
                {'from_px': 830.0, 'to_px': 870.0, 'left_px': 90.0, 'right_px': 90.0, 'sloped': False, 'pointed': False},
                {'from_px': 870.0, 'to_px': 1050.0, 'left_px': 60.0, 'right_px': 60.0, 'sloped': False, 'pointed': False},
            ],
            'grooves': [], 'fillets': [],
            'chamfers': {'left': {'size_px': 10.0, 'shoulder_px': 10.0},
                         'right': {'size_px': 10.0, 'shoulder_px': 1040.0}},
            'slots': [],
            'cross_holes': [{'from_px': 930.0, 'to_px': 970.0, 'center_px': 950.0,
                             'diameter_px': 40.0, 'host_radius_px': 60.0}],
        }
        callouts = {
            'segments': [
                {'form': 'thread', 'callout': 'M10', 'diameter': None, 'diameter_end': None},
                {'form': 'cylinder', 'callout': 'Ø10', 'diameter': None, 'diameter_end': None},
                {'form': 'cylinder', 'callout': 'Ø18', 'diameter': None, 'diameter_end': None},
                {'form': 'cylinder', 'callout': 'Ø12', 'diameter': None, 'diameter_end': None},
            ],
            'grooves': [],
            'cross_holes': ['Ø4'],
            'axial': [37, 83, 4, 8],
            'overall': 105,
        }
        main = bind_main(observed, callouts)
        spec, questions = bind_details(
            observed, main,
            {'slot': {'width': None, 'opposite_to_floor': None}, 'threads': ['M10'],
             'notes': {'fillet': None, 'chamfer': '未注倒角C1'}},
            [],
        )
        self.assertEqual(questions, [])
        plan = turned_shaft_part_plan(spec, DUMMY_DATA)
        self.assertEqual(plan['cross_holes'][0]['x'], 95.0)
        self.assertEqual(plan['cross_holes'][0]['diameter'], 4.0)
        self.assertTrue(isclose(plan['chamfers']['left'], 1.0))
        self.assertTrue(isclose(plan['chamfers']['right'], 1.0))

    def test_bind_main_rejects_collapsed_slot_station_and_solves_with_offset(self):
        # Regression for Exam 3 Part 8 (#8 螺杆): missing small "2" offset + duplicate "16"
        # must NEVER collapse the keyway start station onto the step shoulder at x=16.0.
        scale = 8.827380952380953
        observed = {
            'length_px': 168.0 * scale, 'radius_px': 16.0 * scale,
            'stations_px': [v * scale for v in (0.0, 15.9, 35.82, 72.58, 76.56, 85.51, 164.02, 168.0)],
            'segments': [
                {'from_px': 0.0 * scale, 'to_px': 15.9 * scale, 'left_px': 6.0 * scale, 'right_px': 6.0 * scale, 'sloped': False, 'pointed': False},
                {'from_px': 15.9 * scale, 'to_px': 35.82 * scale, 'left_px': 8.0 * scale, 'right_px': 8.0 * scale, 'sloped': False, 'pointed': False},
                {'from_px': 35.82 * scale, 'to_px': 72.58 * scale, 'left_px': 11.0 * scale, 'right_px': 11.0 * scale, 'sloped': False, 'pointed': False},
                {'from_px': 72.58 * scale, 'to_px': 76.56 * scale, 'left_px': 16.0 * scale, 'right_px': 16.0 * scale, 'sloped': False, 'pointed': False},
                {'from_px': 76.56 * scale, 'to_px': 85.51 * scale, 'left_px': 9.0 * scale, 'right_px': 9.0 * scale, 'sloped': False, 'pointed': False},
                {'from_px': 85.51 * scale, 'to_px': 164.02 * scale, 'left_px': 12.0 * scale, 'right_px': 12.0 * scale, 'sloped': False, 'pointed': False},
                {'from_px': 164.02 * scale, 'to_px': 168.0 * scale, 'left_px': 10.0 * scale, 'right_px': 10.0 * scale, 'sloped': False, 'pointed': False},
            ],
            'grooves': [
                {'host_seg_index': 0, 'host_side': 'left', 'width_px': 2.0 * scale},
                {'host_seg_index': 2, 'host_side': 'left', 'width_px': 2.0 * scale},
            ],
            'fillets': [],
            'chamfers': {'left': {'size_px': 2.0 * scale, 'shoulder_px': 2.0 * scale}},
            'slots': [{'from_px': 17.41 * scale, 'to_px': 33.3 * scale, 'floor_px': 4.93 * scale, 'host_radius_px': 7.94 * scale}],
            'cross_holes': [],
        }
        base_callouts = {
            'segments': [
                {'form': 'thread', 'callout': 'M12', 'diameter': None, 'diameter_end': None},
                {'form': 'cylinder', 'callout': 'Ø16h6', 'diameter': None, 'diameter_end': None},
                {'form': 'cylinder', 'callout': 'Ø22g6', 'diameter': None, 'diameter_end': None},
                {'form': 'cylinder', 'callout': 'Ø32', 'diameter': None, 'diameter_end': None},
                {'form': 'cylinder', 'callout': 'Ø18', 'diameter': None, 'diameter_end': None},
                {'form': 'thread', 'callout': 'M24-LE', 'diameter': None, 'diameter_end': None},
                {'form': 'cylinder', 'callout': 'Ø20', 'diameter': None, 'diameter_end': None},
            ],
            'grooves': ['2x2', '2x2'],
            'cross_holes': [],
            'overall': 168,
        }
        with self.assertRaises(WorkbenchError):
            bind_main(observed, {**base_callouts, 'axial': [16, 20, 4, 82, 16, 16, 73, 4]})

        ok = bind_main(observed, {**base_callouts, 'axial': [16, 20, 4, 82, 16, 2, 73, 4]})
        slot_positions = [ok['positions'][i] for i, (_, kind) in enumerate(ok['stations']) if kind == 'slot']
        self.assertEqual(slot_positions, [18.0, 34.0])


if __name__ == '__main__':
    unittest.main()
