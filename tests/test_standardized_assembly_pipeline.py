"""Unit tests for model-agnostic standardized assembly schema, GB/T fasteners, datum inspector, and desktop engine actions."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from agent_protocol import STANDARD_AGENT_PROMPT
from assembly_schema import (classify_interferences, compile_assembly_manifest,
                             compile_fastener_spec, compile_orientation, inspect_part_datum)
from connections import WorkbenchError
import desktop_engine


class StandardizedAssemblyPipelineTests(unittest.TestCase):
    def test_gbt_fastener_callout_shorthands(self):
        s3 = compile_fastener_spec({'kind': 'socket_cap_screw', 'callout': 'M8x20'}, 'p3')
        self.assertEqual((s3['d'], s3['L'], s3['dk'], s3['k'], s3['s']), (8.0, 20.0, 13.0, 8.0, 6.0))

        s7 = compile_fastener_spec({'kind': 'slotted_set_screw', 'callout': 'M10×22'}, 'p7')
        self.assertEqual((s7['d'], s7['L'], s7['dog_d'], s7['dog_l']), (10.0, 22.0, 7.0, 5.0))

        s13 = compile_fastener_spec({'kind': 'dowel_pin', 'callout': 'A4x25'}, 'p13')
        self.assertEqual((s13['d'], s13['L']), (4.0, 25.0))

        s16 = compile_fastener_spec({'kind': 'hex_nut', 'callout': 'M12'}, 'p16')
        self.assertEqual((s16['S'], s16['m']), (18.0, 10.8))
        self.assertAlmostEqual(s16['bore_d'], 10.106, places=2)

        s17 = compile_fastener_spec({'kind': 'flat_key', 'callout': '5x5x16'}, 'p17')
        self.assertEqual((s17['b'], s17['h'], s17['L']), (5.0, 5.0, 16.0))

        s18 = compile_fastener_spec({'kind': 'plain_washer', 'callout': '12'}, 'p18')
        self.assertEqual((s18['od'], s18['id'], s18['t']), (24.0, 13.0, 2.5))

    def test_orientations_align_rot_and_lefthand_rejection(self):
        # Identity by default
        self.assertEqual(compile_orientation({}, 'i0'), ([1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]))
        # 180 deg flip around Y via align and via rot_xyz_deg match identically
        a1 = compile_orientation({'align': {'x': '-X', 'y': '+Y'}}, 'i1')
        a2 = compile_orientation({'rot_xyz_deg': [0, 180, 0]}, 'i2')
        self.assertEqual(a1, ([-1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, -1.0]))
        for v1, v2 in zip(a1, a2):
            for c1, c2 in zip(v1, v2):
                self.assertAlmostEqual(c1, c2, places=6)
        # Vertical downward bushing with notch toward +Z: local X -> -Y, local Y -> +Z => local Z -> -X
        self.assertEqual(
            compile_orientation({'align': {'x': '-Y', 'y': '+Z'}}, 'i3'),
            ([0.0, -1.0, 0.0], [0.0, 0.0, 1.0], [-1.0, 0.0, 0.0]),
        )
        # Reject collinear align and left-handed reflection matrix
        with self.assertRaises(WorkbenchError):
            compile_orientation({'align': {'x': '+X', 'y': '-X'}}, 'bad_collinear')
        with self.assertRaises(WorkbenchError):
            compile_orientation({'x_axis': [-1, 0, 0], 'y_axis': [0, 1, 0], 'z_axis': [0, 0, 1]}, 'bad_lefthand')

    def test_manifest_compile_interference_classify_and_desktop_engine_actions(self):
        with TemporaryDirectory(prefix='mech-std-asm-') as tmp:
            root = Path(tmp)
            part_dir = root / '01_housing'
            (part_dir / 'CAD产物').mkdir(parents=True)
            dummy_prt = part_dir / 'CAD产物' / '可编辑零件.SLDPRT'
            dummy_prt.write_bytes(b'dummy-sldprt')
            plan = {
                'kind': 'tailstock_body',
                'coverage': 'complete_for_pdf_tailstock_body',
                'datum': {'source': '左端面 x=0、底面 y=0、轴线 z=0'},
                'envelope_mm': [233.0, 197.5, 150.0],
                'barrel': {'length': 233.0, 'outer_diameter': 95.0, 'bore_diameter': 62.0, 'center_height': 150.0},
                'base': {'length': 200.0, 'width': 150.0, 'thickness': 26.0},
                'clamp_boss': {'x': 32.0, 'z': -40.0, 'outer_radius': 25.0, 'height': 95.0, 'bore_diameter': 24.0, 'bore_depth': 85.0},
                'end_bolts': {'callout': 'M8', 'pcd': 78.0, 'drill_depth': 23.0},
                'top_hole': {'callout': 'M10', 'x': 80.0},
                'expected_volume_mm3': 2577508.93,
            }
            (part_dir / '建模执行记录.json').write_text(json.dumps(plan, ensure_ascii=False), encoding='utf-8')
            (part_dir / '执行报告.json').write_text(json.dumps({'cad_validation': 'verified_scope_only',
                                                                'verification': {'volume_mm3': 2577611.37}}), encoding='utf-8')

            # Inspect datum via desktop_engine action
            card = desktop_engine.request({'action': 'part-plan-inspect', 'file': str(part_dir)})
            self.assertEqual(card['kind'], 'tailstock_body')
            self.assertEqual(card['part_file'], str(dummy_prt.resolve()))
            self.assertEqual(card['interfaces']['barrel']['bore_diameter'], 62.0)

            manifest = {
                'kind': 'assembly_manifest',
                'assembly_name': 'TEST_ASM',
                'parts': [
                    {'item': 1, 'name': '尾架体', 'filename': '1.SLDPRT', 'source': str(dummy_prt)},
                    {'item': 3, 'name': '螺钉 M8x20', 'filename': '3.SLDPRT', 'fastener': {'kind': 'socket_cap_screw', 'callout': 'M8x20'}},
                    {'item': 13, 'name': '销 A4x25', 'filename': '13.SLDPRT', 'fastener': {'kind': 'dowel_pin', 'callout': 'A4x25'}},
                ],
                'instances': [
                    {'item': 1, 'origin_mm': [0, 0, 0]},
                    {'item': 3, 'align': {'x': '-X', 'y': '+Y'}, 'relative_to': {'ref_item': '1', 'offset_mm': [237, 189, 0]}},
                    {'item': 13, 'align': {'x': '+Z', 'y': '+Y'}, 'origin_mm': [32, 210, -40]},
                ],
            }
            res = desktop_engine.request({'action': 'assembly-validate', 'manifest': manifest, 'baseDir': str(root)})
            self.assertTrue(res['valid'])
            self.assertEqual(res['summary']['bom_item_count'], 3)
            self.assertEqual(res['summary']['instance_count'], 3)
            self.assertEqual(res['compiled']['instances'][1]['origin_mm'], [237.0, 189.0, 0.0])
            self.assertEqual(res['compiled']['instances'][1]['x_axis'], [-1.0, 0.0, 0.0])
            self.assertEqual(res['compiled']['instances'][2]['x_axis'], [0.0, 0.0, 1.0])
            # Dry-run 3D envelope preflight computed before touching SolidWorks!
            est = res['summary']['estimated_bounding_box']
            self.assertIsNotNone(est)
            self.assertAlmostEqual(est['envelope_mm'][0], 245.0, places=2)  # 0 .. 237+8 (bolt head k=8)
            self.assertAlmostEqual(est['envelope_mm'][2], 150.0, places=2)  # -75 .. +75

            # Interference classification separates thread overlap (1-1 <-> 3-1) from unexpected collision (1-1 <-> 13-1)
            classified = classify_interferences([
                {'components': ['1-1', '3-1'], 'volume_mm3': 241.7},
                {'components': ['1-1', '13-1'], 'volume_mm3': 18.5},
            ], res['compiled'], placed=[{'instance': '1-1', 'origin_mm': [0, 0, 0]}, {'instance': '13-1', 'origin_mm': [32, 210, -40]}])
            self.assertEqual(classified['expected_thread_count'], 1)
            self.assertEqual(classified['unexpected_count'], 1)
            self.assertEqual(classified['unexpected_interferences'][0]['components'], ['1-1', '13-1'])
            self.assertEqual(classified['unexpected_interferences'][0]['origins_mm']['13-1'], [32, 210, -40])

    def test_standard_agent_prompt_covers_full_protocol(self):
        for token in ('split_pdf_sheets', 'inspect_pdf_sheets', 'run_parallel_part_agents',
                      'run_cad_task', 'inspect_part_plan', 'inspect_all_part_plans',
                      'validate_assembly_manifest', 'build_assembly', 'assembly_manifest',
                      'align', 'unexpected_interferences', '严禁编造尺寸'):
            self.assertIn(token, STANDARD_AGENT_PROMPT)


if __name__ == '__main__':
    unittest.main()
