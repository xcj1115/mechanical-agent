"""Unit tests for staged_assembly.py: 5-stage batched assembly planning, validation, and collision micro-repair."""
from __future__ import annotations

import inspect
import json
from pathlib import Path
import tempfile
import unittest

import connections
from connections import Profile
import staged_assembly as sa


def _write_fake_part(parts_dir: Path, folder_name: str, kind: str, plan_extra: dict) -> Path:
    sub = parts_dir / folder_name
    cad = sub / 'CAD产物'
    cad.mkdir(parents=True, exist_ok=True)
    prt = cad / '可编辑零件.SLDPRT'
    prt.write_bytes(b'FAKE_SLDPRT')
    plan = {'kind': kind, **plan_extra}
    (sub / '建模执行记录.json').write_text(json.dumps(plan, ensure_ascii=False), encoding='utf-8')
    (sub / '执行报告.json').write_text(
        json.dumps({'module': 'cad_to_sw', 'cad_generated': True, 'source': f'{folder_name}.pdf'}, ensure_ascii=False),
        encoding='utf-8',
    )
    return prt


class StagedAssemblyTests(unittest.TestCase):
    def test_normalize_batches_splits_oversized_and_adds_missing(self):
        catalog = [
            {'item_no': str(i), 'name': f'零件{i}', 'is_standard': i >= 7}
            for i in range(1, 10)
        ]
        # Model puts 7 items in one batch and omits items 8 & 9, with base_item="1" missing from Batch 1
        raw = [{'name': '超大批次', 'items': ['2', '3', '4', '5', '6', '7', '1']}]
        batches = sa._normalize_batches(raw, catalog, base_item='1')
        self.assertTrue(all(1 <= len(b['items']) <= sa.MAX_BATCH_SIZE for b in batches))
        self.assertIn('1', batches[0]['items'])
        flat = [ino for b in batches for ino in b['items']]
        self.assertEqual(sorted(flat), [str(i) for i in range(1, 10)])

    def test_full_five_stage_pipeline_and_collision_repair(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            parts_dir = root / '零件目录'
            parts_dir.mkdir()
            _write_fake_part(parts_dir, '1_尾架体', 'tailstock_body', {
                'envelope_mm': [233.0, 197.5, 150.0],
                'barrel': {'length': 233.0, 'outer_diameter': 95.0, 'bore_diameter': 62.0, 'center_height': 150.0},
                'base': {'length': 200.0, 'width': 150.0, 'thickness': 26.0},
                'clamp_boss': {'x': 32.0, 'z': -40.0, 'outer_radius': 25.0, 'height': 95.0, 'bore_diameter': 24.0, 'bore_depth': 85.0},
                'end_bolts': {'callout': 'M8', 'per_end': 4, 'pcd': 78.0, 'drill_depth': 23.0},
                'top_hole': {'callout': 'M10', 'x': 80.0},
            })
            _write_fake_part(parts_dir, '2_轴套', 'turned_sleeve', {
                'length': 120.0, 'outer_radius': 31.0,
                'bore': [{'from': 0.0, 'to': 120.0, 'form': 'cylinder', 'diameter': 28.0}],
            })
            _write_fake_part(parts_dir, '4_前端盖', 'flanged_cover', {
                'length': 15.0,
                'outer': [{'from': 0.0, 'to': 2.0, 'form': 'cylinder', 'diameter': 62.0},
                          {'from': 2.0, 'to': 15.0, 'form': 'cylinder', 'diameter': 95.0}],
                'bore': [{'from': 0.0, 'to': 15.0, 'diameter': 23.0}],
                'bolt_circle': {'count': 4, 'pcd': 78.0, 'radius': 39.0, 'counterbore': {'diameter': 14.0, 'depth': 9.0, 'from_face': 'right', 'face_x': 15.0}},
            })
            _write_fake_part(parts_dir, '5_顶尖', 'turned_shaft_pdf', {
                'length': 90, 'max_diameter': 28,
            })
            _write_fake_part(parts_dir, '8_螺杆', 'turned_shaft_pdf', {
                'length': 140, 'max_diameter': 24,
            })
            _write_fake_part(parts_dir, '3_螺钉_M8x20', 'standard_socket_cap_screw', {
                'fastener': {'kind': 'socket_cap_screw', 'd': 8, 'L': 20, 'dk': 13, 'k': 8, 's': 6},
            })

            profile = Profile(
                id='mock-p', name='Mock', api='openai-chat',
                base_url='http://127.0.0.1:9999/v1', model='deepseek-v4.1-flash',
            )

            prompts_seen: list[str] = []
            turn_replies = [
                # Stage 1: Architecture & 2 batches (each <= 4 items)
                json.dumps({
                    'assembly_name': 'Tailstock_Test',
                    'base_item': '1',
                    'world_frame_note': '以 #1 尾架体为世界原点',
                    'expected_envelope_mm': [240, 140, 120],
                    'batches': [
                        {'name': '主体与轴套', 'items': ['1', '2', '4']},
                        {'name': '传动与螺钉', 'items': ['5', '8', '3']},
                    ],
                }, ensure_ascii=False),
                # Stage 2 Batch 1
                json.dumps({
                    'instances': [
                        {'item': '1', 'origin_mm': [0, 0, 0]},
                        {'item': '2', 'origin_mm': [10, 150, 0]},
                        {'item': '4', 'origin_mm': [2, 150, 0], 'align': {'x': '-X', 'y': '+Y'}},
                    ],
                }, ensure_ascii=False),
                # Stage 2 Batch 2 (exact bolt holes so Stage 3.5 passes; intentional axial collision on #5 to trigger Stage 5 repair)
                json.dumps({
                    'instances': [
                        {'item': '5', 'origin_mm': [10, 150, 0]},
                        {'item': '8', 'origin_mm': [80, 150, 0]},
                        {'item': '3', 'origin_mm': [-4, 189, 0]},
                        {'item': '3', 'origin_mm': [-4, 111, 0]},
                    ],
                }, ensure_ascii=False),
                # Stage 5 Localized collision repair (adjust only instance_index=3 -> item #5)
                json.dumps({
                    'updates': [
                        {'instance_index': 3, 'origin_mm': [-40, 150, 0], 'reason': '沿 -X 移出轴套碰撞'},
                    ],
                }, ensure_ascii=False),
            ]
            call_idx = {'n': 0}

            chat_sig = inspect.signature(connections.chat_completion)

            def fake_chat(prof, messages, **kwargs):
                # Enforce 100% signature compatibility with real connections.chat_completion!
                chat_sig.bind(prof, messages, **kwargs)
                last_user = messages[-1]['content']
                prompts_seen.append(last_user if isinstance(last_user, str) else str(last_user))
                idx = call_idx['n']
                call_idx['n'] += 1
                return {'content': turn_replies[idx], 'usage': {'input': 500, 'cached': 400 if idx > 0 else 0, 'output': 80}}

            build_calls: list[dict] = []

            def fake_build(compiled, out_dir: Path, base_dir=None, event=None):
                build_calls.append(compiled)
                sldasm = out_dir / f'{compiled["assembly_name"]}.SLDASM'
                stp = out_dir / f'{compiled["assembly_name"]}.stp'
                sldasm.write_bytes(b'ASM')
                stp.write_bytes(b'STEP')
                is_first = len(build_calls) == 1
                return {
                    'assembly_name': compiled['assembly_name'],
                    'sldasm': str(sldasm),
                    'stp': str(stp),
                    'stp_bytes': 4,
                    'bom_item_count': len(compiled['parts']),
                    'instance_count': len(compiled['instances']),
                    'reopened_needs_rebuild': False,
                    'reopened_bounding_box': {'envelope_mm': [235, 130, 110]},
                    'interference_summary': {
                        'total_count': 2 if is_first else 1,
                        'expected_thread_count': 1,
                        'unexpected_count': 1 if is_first else 0,
                        'unexpected_interferences': [
                            {'components': ['5-1', '2-1'], 'volume_mm3': 125.5, 'origins_mm': {'5-1': [10, 85, 0], '2-1': [10, 85, 0]}}
                        ] if is_first else [],
                    },
                }

            events: list[tuple[str, str]] = []
            res = sa.run_staged_assembly(
                parts_dir,
                profile,
                effort='high',
                assembly_sheets=[{
                    'summary': '车床尾架总装图',
                    'bom': [{'item': '3', 'name': '螺钉', 'drawing_or_std': 'GB/T 70.1 M8x20', 'qty': 2, 'is_standard': True}],
                    'assembly_relations': ['轴套与尾架体 Ø42 H7/g6'],
                }],
                event=lambda l, d='': events.append((l, d)),
                chat_fn=fake_chat,
                build_fn=fake_build,
            )

            self.assertTrue(res['ok'])
            self.assertEqual(res['batch_count'], 2)
            self.assertEqual(res['instance_count'], 7)
            self.assertTrue(res['repair_attempted'])
            self.assertEqual(len(build_calls), 2)
            # Batch 2 prompt must carry previously placed coordinates + computed world AABB from Batch 1!
            self.assertIn('#1 尾架体', prompts_seen[2])
            self.assertIn('origin_mm=[10, 150, 0]', prompts_seen[2])
            # Datum cards must never fall back to "AABB=未知" for known part kinds
            self.assertNotIn('局部AABB=未知', prompts_seen[0])
            # Final collision count reduced to 0 after Stage 5 repair
            self.assertEqual(res['interference_summary']['unexpected_count'], 0)
            # Updated origin applied to instance 3 (#5 顶尖)
            manifest = json.loads(Path(res['manifest_path']).read_text(encoding='utf-8'))
            self.assertEqual(manifest['instances'][3]['origin_mm'], [-40, 150, 0])
            # Stage checkpoints written to disk
            stage_dir = Path(res['output_dir']) / '阶段记录'
            self.assertTrue((stage_dir / '阶段1_架构与分批.json').is_file())
            self.assertTrue((stage_dir / '阶段5_第1轮_返修.json').is_file())
            self.assertTrue((Path(res['output_dir']) / '分阶段装配汇总.json').is_file())

            # Verify checkpoint resume: delete Batch 2 checkpoint, re-run with resume=True -> reuses Stage 1 + Batch 1!
            for f in stage_dir.glob('阶段2_第2批_*.json'):
                f.unlink()
            resume_calls = {'n': 0}

            def fake_resume_chat(prof, messages, **kwargs):
                chat_sig.bind(prof, messages, **kwargs)
                resume_calls['n'] += 1
                return {
                    'content': json.dumps({
                        'instances': [
                            {'item': '5', 'origin_mm': [-40, 150, 0]},
                            {'item': '8', 'origin_mm': [80, 150, 0]},
                            {'item': '3', 'origin_mm': [-4, 189, 0]},
                        ],
                    }, ensure_ascii=False),
                    'usage': {'input': 500, 'cached': 420, 'output': 60},
                }

            res2 = sa.run_staged_assembly(
                parts_dir,
                profile,
                effort='medium',
                notes='继续',
                resume=True,
                chat_fn=fake_resume_chat,
                build_fn=fake_build,
            )
            self.assertTrue(res2['ok'])
            self.assertEqual(resume_calls['n'], 1, 'resume=True must skip saved Stage 1 and Batch 1 and only call Batch 2')


if __name__ == '__main__':
    unittest.main()
