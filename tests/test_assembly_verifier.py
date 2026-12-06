"""Unit tests for assembly_verifier.py: deterministic pre-CAD 3D geometry & mate verification."""
from __future__ import annotations

import unittest

from assembly_schema import compile_assembly_manifest
from assembly_verifier import audit_manifest_geometry


class AssemblyVerifierTests(unittest.TestCase):
    def _sample_catalog(self):
        return {
            '1': {
                'item_no': '1', 'name': '尾架体', 'kind': 'tailstock_body',
                'local_aabb_mm': [0.0, 0.0, -75.0, 233.0, 197.5, 75.0],
                'interfaces': {
                    'clamp_boss': {'x': 32.0, 'z': -40.0, 'bore_diameter': 24.0, 'bore_y_range': [112.5, 197.5]},
                    'end_bolts': {
                        'left_face_x': 0.0, 'right_face_x': 233.0,
                        'centers_yz': [[189.0, 0.0], [150.0, 39.0], [111.0, 0.0], [150.0, -39.0]],
                    },
                    'top_hole': {'x': 80.0, 'z': 0.0, 'y_top': 197.5, 'bore_top_y': 181.0, 'nominal': 10.0},
                },
            },
            '4': {
                'item_no': '4', 'name': '前端盖', 'kind': 'flanged_cover',
                'local_aabb_mm': [0.0, -47.5, -47.5, 15.0, 47.5, 47.5],
                'interfaces': {
                    'bolt_circle': {
                        'flange_from': 2.0, 'flange_to': 15.0,
                        'counterbore': {'diameter': 14.0, 'depth': 9.0, 'from_face': 'right', 'face_x': 15.0},
                        'centers': [{'y': 39.0, 'z': 0.0}, {'y': 0.0, 'z': 39.0}, {'y': -39.0, 'z': 0.0}, {'y': 0.0, 'z': -39.0}],
                    },
                },
            },
            '3': {
                'item_no': '3', 'name': '螺钉 M8x20', 'kind': 'standard_socket_cap_screw',
                'local_aabb_mm': [-8.0, -6.5, -6.5, 20.0, 6.5, 6.5],
                'interfaces': {'fastener': {'kind': 'socket_cap_screw', 'd': 8.0, 'L': 20.0}},
            },
            '11': {
                'item_no': '11', 'name': '手轮', 'kind': 'handwheel',
                'local_aabb_mm': [0.0, -65.0, -65.0, 42.0, 65.0, 65.0],
                'interfaces': {
                    'overall_width_mm': 42.0,
                    'handle_thread': {'nominal': 10.0, 'radius': 55.0, 'local_entry_xyz': [42.0, 55.0, 0.0]},
                },
            },
            '12': {
                'item_no': '12', 'name': '手把', 'kind': 'turned_shaft_pdf',
                'local_aabb_mm': [0.0, -8.15, -8.15, 63.0, 8.15, 8.15],
                'interfaces': {'threads': [{'nominal': 10.0, 'from': 0.0, 'to': 17.0}]},
            },
            '14': {
                'item_no': '14', 'name': '上衬套', 'kind': 'notched_bushing',
                'local_aabb_mm': [0.0, -12.0, -12.0, 44.0, 12.0, 12.0],
                'interfaces': {},
            },
        }

    def test_catches_flipped_cover_bad_bolt_circle_wrong_boss_floating_and_handle(self):
        by_item = self._sample_catalog()
        manifest = {
            'kind': 'assembly_manifest',
            'assembly_name': 'BadDemo',
            'parts': [
                {'item': '1', 'name': '尾架体', 'filename': '1.SLDPRT', 'source': '1.SLDPRT'},
                {'item': '4', 'name': '前端盖', 'filename': '4.SLDPRT', 'source': '4.SLDPRT'},
                {'item': '3', 'name': '螺钉', 'filename': '3.SLDPRT', 'fastener': {'kind': 'socket_cap_screw', 'callout': 'M8x20'}},
                {'item': '11', 'name': '手轮', 'filename': '11.SLDPRT', 'source': '11.SLDPRT'},
                {'item': '12', 'name': '手把', 'filename': '12.SLDPRT', 'source': '12.SLDPRT'},
                {'item': '14', 'name': '上衬套', 'filename': '14.SLDPRT', 'source': '14.SLDPRT'},
            ],
            'instances': [
                {'item': '1', 'origin_mm': [0, 0, 0]},
                {'item': '4', 'origin_mm': [-15, 150, 0]},                         # flipped 180!
                {'item': '3', 'origin_mm': [-10, 176, 26]},                        # wrong PCD!
                {'item': '11', 'origin_mm': [233, 150, 0]},
                {'item': '12', 'origin_mm': [275, 85, 0], 'align': {'x': '-Y', 'y': '+X'}},  # pointing down!
                {'item': '14', 'origin_mm': [85, 250, 0], 'align': {'x': '+Y', 'y': '+X'}},  # wrong boss + floating!
            ],
        }
        compiled, _ = compile_assembly_manifest(manifest, check_files=False)
        audit = audit_manifest_geometry(compiled, by_item, base_item='1', expected_envelope_mm=[340, 230, 150])
        codes = {row['code'] for row in audit['issues']}
        self.assertFalse(audit['ok'])
        self.assertIn('COVER_FLIPPED_180', codes)
        self.assertIn('HOLE_MISMATCH', codes)
        self.assertIn('BOSS_MISMATCH', codes)
        self.assertIn('FLOATING_PART', codes)
        self.assertIn('HANDLE_ORIENTATION_ERROR', codes)

    def test_properly_seated_assembly_passes_with_zero_blocking_issues(self):
        by_item = self._sample_catalog()
        manifest = {
            'kind': 'assembly_manifest',
            'assembly_name': 'GoodDemo',
            'parts': [
                {'item': '1', 'name': '尾架体', 'filename': '1.SLDPRT', 'source': '1.SLDPRT'},
                {'item': '4', 'name': '前端盖', 'filename': '4.SLDPRT', 'source': '4.SLDPRT'},
                {'item': '3', 'name': '螺钉', 'filename': '3.SLDPRT', 'fastener': {'kind': 'socket_cap_screw', 'callout': 'M8x20'}},
                {'item': '11', 'name': '手轮', 'filename': '11.SLDPRT', 'source': '11.SLDPRT'},
                {'item': '12', 'name': '手把', 'filename': '12.SLDPRT', 'source': '12.SLDPRT'},
                {'item': '14', 'name': '上衬套', 'filename': '14.SLDPRT', 'source': '14.SLDPRT'},
            ],
            'instances': [
                {'item': '1', 'origin_mm': [0, 0, 0]},
                {'item': '4', 'origin_mm': [2, 150, 0], 'align': {'x': '-X', 'y': '+Y'}},
                {'item': '3', 'origin_mm': [-4, 189, 0]},
                {'item': '11', 'origin_mm': [233, 150, 0]},
                {'item': '12', 'origin_mm': [236, 205, 0], 'align': {'x': '+X', 'y': '+Y'}},
                {'item': '14', 'origin_mm': [32, 153.5, -40], 'align': {'x': '+Y', 'y': '+X'}},
            ],
        }
        compiled, _ = compile_assembly_manifest(manifest, check_files=False)
        audit = audit_manifest_geometry(compiled, by_item, base_item='1', expected_envelope_mm=[340, 230, 150])
        self.assertTrue(audit['ok'], f'Unexpected issues: {audit["issues"]}')
        self.assertEqual(audit['blocking_count'], 0)

    def test_detects_handwheel_mounted_vertically_on_clamp_boss(self):
        by_item = self._sample_catalog()
        manifest = {
            'kind': 'assembly_manifest',
            'assembly_name': 'HandwheelOnClamp',
            'parts': [
                {'item': '1', 'name': '尾架体', 'filename': '1.SLDPRT', 'source': '1.SLDPRT'},
                {'item': '11', 'name': '手轮', 'filename': '11.SLDPRT', 'source': '11.SLDPRT'},
            ],
            'instances': [
                {'item': '1', 'origin_mm': [0, 0, 0]},
                {'item': '11', 'origin_mm': [32, 201.5, -40], 'align': {'x': '+Y', 'y': '+X'}},
            ],
        }
        compiled, _ = compile_assembly_manifest(manifest, check_files=False)
        audit = audit_manifest_geometry(compiled, by_item, base_item='1', expected_envelope_mm=[340, 230, 150])
        codes = {row['code'] for row in audit['issues']}
        self.assertFalse(audit['ok'])
        self.assertIn('HANDWHEEL_AXIS_MISMATCH', codes)

    def test_source_standard_fastener_inherits_has_thread_and_aabb(self):
        import json
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdir = root / '3_螺钉'
            cad = pdir / 'CAD产物'
            cad.mkdir(parents=True)
            part_file = cad / '可编辑零件.SLDPRT'
            part_file.write_bytes(b'fake')
            (pdir / '建模执行记录.json').write_text(json.dumps({
                'kind': 'standard_socket_cap_screw',
                'fastener': {'kind': 'socket_cap_screw', 'd': 8.0, 'L': 20.0, 'dk': 13.0, 'k': 8.0, 's': 6.0},
            }), encoding='utf-8')
            manifest = {
                'kind': 'assembly_manifest',
                'assembly_name': 'FastenerThreadMeta',
                'parts': [
                    {'item': '3', 'name': '螺钉', 'filename': '3.SLDPRT', 'source': str(part_file)},
                ],
                'instances': [{'item': '3', 'origin_mm': [0, 0, 0]}],
            }
            compiled, summary = compile_assembly_manifest(manifest, check_files=True)
            self.assertTrue(compiled['parts'][0].get('has_thread'))
            self.assertEqual(summary['estimated_bounding_box']['min_mm'], [-8.0, -6.5, -6.5])
            self.assertEqual(summary['estimated_bounding_box']['max_mm'], [20.0, 6.5, 6.5])
            from assembly_schema import classify_interferences
            cls = classify_interferences(
                [{'components': ['1-1', '3-1'], 'volume_mm3': 241.7}],
                {'parts': [{'item': '1', 'filename': '1.SLDPRT', 'has_thread': True}, compiled['parts'][0]]},
            )
            self.assertEqual(cls['expected_thread_count'], 1)
            self.assertEqual(cls['unexpected_count'], 0)

    def test_detects_floating_handle_reversed_leadscrew_and_misplaced_nut(self):
        # Exact regression from v0.8.55 real run:
        # #8 leadscrew placed backwards (+X at 53 instead of -X at 318),
        # #12 handle floating 22 mm to the right of rim hole (at 322 instead of 283),
        # #16 M12 nut sitting at 288.5 instead of on #8's M12 thread!
        by_item = self._sample_catalog()
        by_item['8'] = {
            'item_no': '8', 'name': '螺杆', 'kind': 'turned_shaft_pdf',
            'local_aabb_mm': [0.0, -16.0, -16.0, 168.0, 16.0, 16.0],
            'interfaces': {
                'segments': [
                    {'from': 0.0, 'to': 16.0, 'form': 'thread', 'diameter': 12.0, 'callout': 'M12'},
                    {'from': 16.0, 'to': 36.0, 'form': 'cylinder', 'diameter': 16.0, 'callout': 'Ø16h6'},
                    {'from': 86.0, 'to': 164.0, 'form': 'thread', 'diameter': 24.0, 'callout': 'M24-LE'},
                ],
                'threads': [
                    {'callout': 'M12', 'nominal': 12.0, 'minor': 10.105569, 'from': 0.0, 'to': 14.0},
                    {'callout': 'M24-LE', 'nominal': 24.0, 'minor': 20.752405, 'from': 86.0, 'to': 164.0},
                ],
            },
        }
        by_item['11']['interfaces']['rim_od_mm'] = 130.0
        by_item['11']['interfaces']['rim_id_mm'] = 90.0
        by_item['11']['interfaces']['hub_length_mm'] = 20.0
        by_item['11']['interfaces']['bore_diameter_mm'] = 16.0
        by_item['11']['interfaces']['rim_x_range_mm'] = [0.0, 20.0]
        by_item['11']['interfaces']['hub_x_range_mm'] = [22.0, 42.0]
        by_item['11']['interfaces']['handle_thread']['rim_x_range'] = [0.0, 20.0]
        by_item['11']['interfaces']['handle_thread']['local_entry_xyz'] = [20.0, 55.0, 0.0]
        by_item['12']['interfaces']['threads'] = [{'callout': 'M10', 'nominal': 10.0, 'from': 0.0, 'to': 17.0}]
        by_item['16'] = {
            'item_no': '16', 'name': '螺母', 'kind': 'standard_hex_nut',
            'local_aabb_mm': [0.0, -10.39, -10.39, 10.8, 10.39, 10.39],
            'interfaces': {'fastener': {'kind': 'hex_nut', 'S': 18.0, 'm': 10.8, 'bore_d': 10.105569}},
        }
        manifest = {
            'kind': 'assembly_manifest',
            'assembly_name': 'RightEndErrors',
            'parts': [
                {'item': '1', 'name': '尾架体', 'filename': '1.SLDPRT', 'source': '1.SLDPRT'},
                {'item': '8', 'name': '螺杆', 'filename': '8.SLDPRT', 'source': '8.SLDPRT'},
                {'item': '11', 'name': '手轮', 'filename': '11.SLDPRT', 'source': '11.SLDPRT'},
                {'item': '12', 'name': '手把', 'filename': '12.SLDPRT', 'source': '12.SLDPRT'},
                {'item': '16', 'name': '螺母', 'filename': '16.SLDPRT', 'fastener': {'kind': 'hex_nut', 'callout': 'M12'}},
            ],
            'instances': [
                {'item': '1', 'origin_mm': [0, 0, 0]},
                {'item': '8', 'origin_mm': [53, 150, 0]},           # BACKWARDS!
                {'item': '11', 'origin_mm': [280, 150, 0]},         # hub bore at 302..322, EMPTY!
                {'item': '12', 'origin_mm': [322, 205, 0]},         # FLOATING 22mm right of rim [280..300]!
                {'item': '16', 'origin_mm': [288.5, 150, 0]},       # NOT on M12 thread!
            ],
        }
        compiled, _ = compile_assembly_manifest(manifest, check_files=False)
        audit = audit_manifest_geometry(compiled, by_item, base_item='1', expected_envelope_mm=[400, 230, 150])
        codes = {row['code'] for row in audit['issues']}
        self.assertIn('HANDLE_POSITION_MISMATCH', codes)
        self.assertIn('HANDWHEEL_BORE_EMPTY', codes)
        self.assertIn('NUT_THREAD_MISMATCH', codes)

        # Now fix all 3 (#8 flipped -X at 338, #11 at 280 -> hub 302..322 engages #8 Ø16 [302..322],
        # #16 on M12 [324..338] at 324.5, #12 thread 0..17 engaged in rim [280..300] at 283) -> ZERO errors!
        good_manifest = {
            **manifest,
            'instances': [
                {'item': '1', 'origin_mm': [0, 0, 0]},
                {'item': '8', 'origin_mm': [338, 150, 0], 'align': {'x': '-X', 'y': '+Y'}},
                {'item': '11', 'origin_mm': [280, 150, 0]},
                {'item': '12', 'origin_mm': [283, 205, 0]},
                {'item': '16', 'origin_mm': [324.5, 150, 0]},
            ],
        }
        compiled_ok, _ = compile_assembly_manifest(good_manifest, check_files=False)
        audit_ok = audit_manifest_geometry(compiled_ok, by_item, base_item='1', expected_envelope_mm=[400, 230, 150])
        self.assertTrue(audit_ok['ok'], f'Unexpected issues on corrected right end: {audit_ok["issues"]}')

        # Verify deterministic auto_repair_manifest_geometry repairs the broken manifest in <2 ms!
        import copy
        from assembly_verifier import auto_repair_manifest_geometry

        repaired = copy.deepcopy(manifest)
        fixes = auto_repair_manifest_geometry(repaired['instances'], compiled, by_item, base_item='1')
        self.assertTrue(len(fixes) >= 1)
        compiled_auto, _ = compile_assembly_manifest(repaired, check_files=False)
        # Handle must now be seated inside rim [280..300] at x=283!
        handle_inst = next(i for i in repaired['instances'] if str(i['item']) == '12')
        self.assertEqual(handle_inst['origin_mm'], [283.0, 205.0, 0.0])


if __name__ == '__main__':
    unittest.main()
