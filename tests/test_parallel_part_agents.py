"""Unit tests for parallel PDF sheet indexing and parallel part sub-agent orchestration."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest

from connections import WorkbenchError
from parallel_part_agents import batch_inspect_parts, run_parallel_part_agents
from pdf_sheet_index import _parse_index_reply


class ParallelPartAgentsTests(unittest.TestCase):
    def test_parse_index_reply_assembly_bom_and_part(self):
        asm = _parse_index_reply(json.dumps({
            'sheet_type': 'assembly_drawing',
            'item_no': None,
            'drawing_no': 'CCWJ',
            'title': '车床尾架',
            'scale': '1:2',
            'summary': '总长 411，中心高 150，底座宽 150。',
            'bom': [
                {'item': '1', 'drawing_or_std': 'WJ-01', 'name': '尾架体', 'material': 'HT150', 'qty': 1, 'is_standard': False},
                {'item': '3', 'drawing_or_std': 'GB/T70-2000 M8x20', 'name': '螺钉', 'material': '', 'qty': 8, 'is_standard': True},
            ],
            'assembly_relations': ['总长 411', '轴套 2 配尾架体 1 Ø62 H8/h7'],
        }, ensure_ascii=False))
        self.assertEqual(asm['sheet_type'], 'assembly_drawing')
        self.assertEqual(len(asm['bom']), 2)
        self.assertEqual(asm['bom'][1]['qty'], 8)
        self.assertTrue(asm['bom'][1]['is_standard'])

        prt = _parse_index_reply('{"sheet_type":"part_drawing","item_no":6,"title":"手柄","summary":"球头手柄"}')
        self.assertEqual(prt['sheet_type'], 'part_drawing')
        self.assertEqual(prt['item_no'], '6')

    def test_parallel_vision_overlap_serial_cad_queue_and_fault_isolation(self):
        with TemporaryDirectory(prefix='mech-par-agents-') as tmp:
            root = Path(tmp)
            pdfs = []
            for name in ('01_partA.pdf', '02_partB.pdf', '03_badPart.pdf', '04_partC.pdf'):
                p = root / name
                p.write_bytes(b'%PDF-1.4\n%%EOF\n')
                pdfs.append(p)

            state = {'v_active': 0, 'v_peak': 0, 'c_active': 0, 'c_peak': 0}
            lock = threading.Lock()
            barrier = threading.Barrier(3, timeout=3.0)

            def fake_task(module, source, sub_root, notes, image, routes, cancel, event, *, staged=True, pdf_page=1):
                with lock:
                    state['v_active'] += 1
                    state['v_peak'] = max(state['v_peak'], state['v_active'])
                try:
                    if 'badPart' in source.name:
                        time.sleep(0.03)
                        raise WorkbenchError('图纸标注中心孔 Ø20 超出削平端面可用直径 Ø19.67。')
                    # Synchronize the 3 healthy sub-agents to prove they truly run concurrently!
                    barrier.wait()
                    time.sleep(0.04)
                finally:
                    with lock:
                        state['v_active'] -= 1
                folder = sub_root / 'plan_run'
                folder.mkdir(parents=True, exist_ok=True)
                plan = {
                    'kind': 'plain_ring',
                    'coverage': 'complete_for_pdf_plain_ring',
                    'depth_mm': 8.0,
                    'outer_circle_mm': [0.0, 0.0, 20.0],
                    'holes_mm': [[0.0, 0.0, 12.0]],
                    'envelope_mm': [40.0, 40.0, 8.0],
                    'expected_volume_mm3': 6433.98,
                    'datum': {'source': '同心双圆'},
                }
                (folder / '建模执行记录.json').write_text(json.dumps(plan), encoding='utf-8')
                return folder, {'visual_model_ready': True, 'questions': []}

            def fake_native(module, source, task_folder, spec, cancel, event, *, pdf_plan=None, live_preview=False):
                with lock:
                    state['c_active'] += 1
                    state['c_peak'] = max(state['c_peak'], state['c_active'])
                try:
                    time.sleep(0.03)
                finally:
                    with lock:
                        state['c_active'] -= 1
                mfolder = task_folder / 'cad_run'
                (mfolder / 'CAD产物').mkdir(parents=True, exist_ok=True)
                (mfolder / 'CAD产物' / '可编辑零件.SLDPRT').write_bytes(b'sldprt')
                (mfolder / '建模执行记录.json').write_text(json.dumps(pdf_plan), encoding='utf-8')
                rep = {'module': 'cad_to_sw', 'source': source.name, 'state': 'cad_complete',
                       'cad_generated': True, 'cad_validation': 'verified_scope_only',
                       'coverage': 'complete_for_pdf_plain_ring',
                       'verification': {'volume_mm3': 6433.98}}
                (mfolder / '执行报告.json').write_text(json.dumps(rep), encoding='utf-8')
                return mfolder, rep

            tasks = [
                {'source': str(pdfs[0]), 'item_no': '1', 'label': '01_partA'},
                {'source': str(pdfs[1]), 'item_no': '2', 'label': '02_partB'},
                {'source': str(pdfs[2]), 'item_no': '6', 'label': '03_badPart'},
                {'source': str(pdfs[3]), 'item_no': '9', 'label': '04_partC'},
            ]
            out_dir = root / 'out'
            summary = run_parallel_part_agents(
                tasks, out_dir, {'interpret': ('dummy', 'low')}, max_workers=4,
                task_runner=fake_task, native_runner=fake_native,
            )
            # 1. Vision sub-agents truly ran in parallel (>= 3 concurrent)!
            self.assertGreaterEqual(state['v_peak'], 3)
            # 2. SolidWorks CAD build queue stayed strictly serialized (peak == 1, zero COM race)!
            self.assertEqual(state['c_peak'], 1)
            # 3. Fault isolation: 3 succeeded + 1 blocked without halting the pool!
            self.assertFalse(summary['ok'])
            self.assertEqual(summary['succeeded'], 3)
            self.assertEqual(summary['failed'], 1)
            self.assertEqual(len(summary['blocked_parts']), 1)
            self.assertIn('Ø20', summary['blocked_parts'][0]['error'])
            # 4. Every succeeded sub-agent carries its .SLDPRT path & datum_card
            ok_rows = [r for r in summary['results'] if r['ok']]
            self.assertEqual(len(ok_rows), 3)
            for row in ok_rows:
                self.assertTrue(Path(row['part_file']).is_file())
                self.assertEqual(row['datum_card']['kind'], 'plain_ring')
            # 5. batch_inspect_parts finds all 3 verified parts in one shot
            batch = batch_inspect_parts(out_dir)
            self.assertEqual(batch['count'], 3)

    def test_transient_vision_error_auto_retries_while_physical_contradiction_stops_immediately(self):
        with TemporaryDirectory(prefix='mech-par-retry-') as tmp:
            root = Path(tmp)
            p_flaky = root / '05_flaky.pdf'
            p_typo = root / '06_typo.pdf'
            p_flaky.write_bytes(b'%PDF-1.4\n%%EOF\n')
            p_typo.write_bytes(b'%PDF-1.4\n%%EOF\n')
            calls = {'flaky': 0, 'typo': 0}

            def fake_task(module, source, sub_root, notes, image, routes, cancel, event, *, staged=True, pdf_page=1):
                if 'flaky' in source.name:
                    calls['flaky'] += 1
                    if calls['flaky'] == 1:
                        raise WorkbenchError('轴向尺寸链闭合冲突，请核对标注。')
                else:
                    calls['typo'] += 1
                    raise WorkbenchError('图纸标注中心孔 Ø20 超出削平端面可用直径 Ø19.67。')
                folder = sub_root / 'plan_ok'
                folder.mkdir(parents=True, exist_ok=True)
                (folder / '建模执行记录.json').write_text(json.dumps({
                    'kind': 'plain_ring', 'coverage': 'complete_for_pdf_plain_ring',
                    'depth_mm': 8.0, 'outer_circle_mm': [0, 0, 20], 'holes_mm': [[0, 0, 12]],
                    'envelope_mm': [40, 40, 8], 'expected_volume_mm3': 6433.98, 'datum': {'source': 'ok'},
                }), encoding='utf-8')
                return folder, {'visual_model_ready': True, 'questions': []}

            def fake_native(module, source, task_folder, spec, cancel, event, *, pdf_plan=None, live_preview=False):
                mfolder = task_folder / 'cad_ok'
                (mfolder / 'CAD产物').mkdir(parents=True, exist_ok=True)
                (mfolder / 'CAD产物' / '可编辑零件.SLDPRT').write_bytes(b'sldprt')
                (mfolder / '建模执行记录.json').write_text(json.dumps(pdf_plan), encoding='utf-8')
                rep = {'module': 'cad_to_sw', 'source': source.name, 'state': 'cad_complete',
                       'cad_generated': True, 'coverage': 'complete_for_pdf_plain_ring',
                       'verification': {'volume_mm3': 6433.98}}
                (mfolder / '执行报告.json').write_text(json.dumps(rep), encoding='utf-8')
                return mfolder, rep

            summary = run_parallel_part_agents(
                [{'source': str(p_flaky), 'label': '05_flaky'}, {'source': str(p_typo), 'label': '06_typo'}],
                root / 'out', {'interpret': ('dummy', 'low')}, max_workers=2, max_vision_retries=1,
                task_runner=fake_task, native_runner=fake_native,
            )
            self.assertEqual(calls['flaky'], 2)  # transient error retried and recovered!
            self.assertEqual(calls['typo'], 1)   # physical drawing contradiction NEVER wasted a retry!
            self.assertEqual(summary['succeeded'], 1)
            self.assertEqual(summary['failed'], 1)

    def test_standard_fastener_inference_and_fast_path_plus_cross_part_bore_resolution(self):
        from assembly_schema import infer_standard_fastener_from_meta
        from plain_ring_drawing import bind_ring

        # 1. All 6 GB/T standard fasteners resolve cleanly; non-standard '垫圈' returns None
        self.assertEqual(infer_standard_fastener_from_meta('螺钉 M8x20', 'GB/T70-2000')['kind'], 'socket_cap_screw')
        self.assertEqual(infer_standard_fastener_from_meta('螺钉 M10x22', 'GB/T75-2000')['kind'], 'slotted_set_screw')
        self.assertEqual(infer_standard_fastener_from_meta('销 A4x25', 'GB/T119-86')['kind'], 'dowel_pin')
        self.assertEqual(infer_standard_fastener_from_meta('螺母 M12', 'GB/T6170-2000')['kind'], 'hex_nut')
        self.assertEqual(infer_standard_fastener_from_meta('键 5x5x16', 'GB/T1096-2000')['kind'], 'flat_key')
        self.assertEqual(infer_standard_fastener_from_meta('垫圈 12', 'GB/T97.1-2000')['kind'], 'plain_washer')
        self.assertIsNone(infer_standard_fastener_from_meta('垫圈', 'WJ-07'))

        # 2. plain_ring_drawing.bind_ring verifies Ø40 / Ø24 / 8 cleanly
        ring = bind_ring(
            {'od_over_t': 5.0, 'id_over_od': 0.6, 'box_norm': [0.4, 0.1, 0.5, 0.5]},
            {'outer_diameter': 40, 'inner_diameter': 24, 'thickness': 8},
        )
        self.assertEqual(ring['kind'], 'plain_ring')

        # 3. Fastener fast-path + cross-part mating shaft Pass 2 resolution
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            p_screw = root / 'p8_screw.pdf'
            p_shaft = root / 'p6_shaft.pdf'
            p_lever = root / 'p7_lever.pdf'
            for p in (p_screw, p_shaft, p_lever):
                p.write_bytes(b'%PDF-1.4\n%%EOF\n')

            vlm_calls = []
            fastener_calls = []

            def fake_fastener_builder(fspec, sub_root, spec, event):
                fastener_calls.append(fspec['kind'])
                folder = sub_root / 'fast_ok'
                (folder / 'CAD产物').mkdir(parents=True, exist_ok=True)
                (folder / 'CAD产物' / '可编辑零件.SLDPRT').write_bytes(b'sldprt')
                return folder, {'cad_generated': True, 'state': 'cad_complete', 'coverage': 'complete_for_standard',
                                'verification': {'volume_mm3': 1234.5}}

            def fake_task(module, source, sub_root, notes, image, routes, cancel, event, *, staged=True, pdf_page=1):
                vlm_calls.append((source.name, notes))
                if 'lever' in source.name and 'Ø12' not in (notes or ''):
                    raise WorkbenchError('图纸标注中心孔 Ø20 超出 SØ26 球头削平端面直径 Ø19.67。')
                folder = sub_root / ('plan_rerun' if notes else 'plan_ok')
                folder.mkdir(parents=True, exist_ok=True)
                if 'shaft' in source.name:
                    plan = {'kind': 'turned_shaft_pdf', 'coverage': 'complete_for_pdf_turned_shaft',
                            'length': 100.0, 'segments': [{'from': 0.0, 'to': 100.0, 'form': 'cylinder', 'diameter': 12.0}],
                            'cross_holes': [{'x': 95.0, 'diameter': 4.0, 'host_diameter': 12.0}],
                            'expected_volume_mm3': 9391.2}
                else:
                    plan = {'kind': 'lever_handle', 'coverage': 'complete_for_pdf_lever_handle',
                            'bore_diameter': 12.0, 'expected_volume_mm3': 15593.5}
                (folder / '建模执行记录.json').write_text(json.dumps(plan), encoding='utf-8')
                return folder, {'visual_model_ready': True, 'questions': []}

            def fake_native(module, source, task_folder, spec, cancel, event, *, pdf_plan=None, live_preview=False):
                mfolder = task_folder / 'cad_ok'
                (mfolder / 'CAD产物').mkdir(parents=True, exist_ok=True)
                (mfolder / 'CAD产物' / '可编辑零件.SLDPRT').write_bytes(b'sldprt')
                (mfolder / '建模执行记录.json').write_text(json.dumps(pdf_plan), encoding='utf-8')
                rep = {'module': 'cad_to_sw', 'source': source.name, 'state': 'cad_complete',
                       'cad_generated': True, 'coverage': pdf_plan['coverage'],
                       'verification': {'volume_mm3': pdf_plan['expected_volume_mm3']}}
                (mfolder / '执行报告.json').write_text(json.dumps(rep), encoding='utf-8')
                return mfolder, rep

            summary = run_parallel_part_agents(
                [
                    {'source': str(p_screw), 'label': '#3 螺钉 M8x20', 'title': '螺钉 M8x20', 'drawing_or_std': 'GB/T70-2000', 'is_standard': True},
                    {'source': str(p_shaft), 'label': '#19 压紧螺杆', 'title': '压紧螺杆', 'is_standard': False},
                    {'source': str(p_lever), 'label': '#6 手柄', 'title': '手柄', 'is_standard': False},
                ],
                root / 'out', {'interpret': ('dummy', 'low')}, max_workers=3, max_vision_retries=1,
                task_runner=fake_task, native_runner=fake_native, fastener_builder=fake_fastener_builder,
            )
            self.assertEqual(fastener_calls, ['socket_cap_screw'])
            self.assertEqual(summary['succeeded'], 3)
            self.assertEqual(summary['failed'], 0)
            self.assertTrue(any(name == 'p7_lever.pdf' and 'Ø12' in note for name, note in vlm_calls))
            self.assertFalse(any(name == 'p8_screw.pdf' for name, _ in vlm_calls))

    def test_lever_notes_ignore_item_number_19_and_fastener_imports_valid(self):
        from lever_handle_drawing import bind_lever
        import parallel_part_agents

        # Verify bind_lever picks Ø12 instead of "#19" from mate_label!
        observed = {
            'hub_height_px': 170.0,
            'hub_diameter_px': 260.0,
            'arm_angle_deg': 20.0,
            'arm_taper_deg': 3.0,
            'drawn_bore_px': 120.0,
        }
        raw = {
            'hub_diameter': 26, 'hub_height': 17, 'bore_diameter': 20, 'pin_diameter': 4,
            'arm_length': 95, 'arm_angle_deg': 20, 'arm_taper_deg': 3, 'tip_radius': 7, 'fillet_note': '未注圆角R1',
        }
        for note in (
            '中心孔按同批配合件（#19 压紧螺杆）接口 Ø12 建模',
            '中心孔按配合接口 Ø12 建模（同批配合件：#19 压紧螺杆）',
        ):
            spec, questions = bind_lever(observed, raw, user_notes=note)
            self.assertEqual(spec['bore_diameter'], 12.0)
            self.assertTrue(questions)

        # Verify _build_standard_fastener_folder imports real SolidWorks helpers (running_app, template, build_standard_fastener)
        from unittest.mock import patch

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / 'screw.pdf'
            src.write_bytes(b'%PDF-1.4\n')
            fspec = {'kind': 'socket_cap_screw', 'standard': 'GB/T 70.1', 'd': 8.0, 'L': 20.0, 'dk': 13.0, 'k': 8.0, 's': 6.0}

            def fake_build(app, seed, spec, prt_path):
                prt_path.write_bytes(b'sldprt')
                return {'volume_mm3': 1520.0, 'body_count': 1}

            with patch('cad_sources.running_app', return_value=object()), \
                 patch('native_sw.template', return_value=root / 'gb_part.prtdot'), \
                 patch('native_assembly.build_standard_fastener', side_effect=fake_build):
                folder, rec = parallel_part_agents._build_standard_fastener_folder(
                    fspec, root / 'sub', {'source': src}, lambda *_: None,
                )
            self.assertTrue(rec['cad_generated'])
            self.assertEqual(rec['coverage'], 'complete_for_standard_socket_cap_screw')
            self.assertTrue((folder / 'CAD产物' / '可编辑零件.SLDPRT').is_file())

    def test_flat_models_folder_and_batch_inspect_includes_standard_fastener_aabb(self):
        from parallel_part_agents import batch_inspect_parts

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            p_screw = root / 'p8_screw.pdf'
            p_ring = root / 'p8_ring.pdf'
            for p in (p_screw, p_ring):
                p.write_bytes(b'%PDF-1.4\n')

            def fake_fastener_builder(fspec, sub_root, spec, event):
                folder = sub_root / '标准件直建'
                (folder / 'CAD产物').mkdir(parents=True, exist_ok=True)
                prt = folder / 'CAD产物' / '可编辑零件.SLDPRT'
                prt.write_bytes(b'sldprt-screw')
                plan_doc = {'kind': f'standard_{fspec["kind"]}', 'coverage': f'complete_for_standard_{fspec["kind"]}',
                            'fastener': fspec, 'expected_volume_mm3': 1234.5}
                (folder / '建模执行记录.json').write_text(json.dumps(plan_doc), encoding='utf-8')
                rep = {'module': 'cad_to_sw', 'source': spec['source'].name, 'state': 'cad_complete',
                       'cad_generated': True, 'coverage': plan_doc['coverage'], 'verification': {'volume_mm3': 1234.5}}
                (folder / '执行报告.json').write_text(json.dumps(rep), encoding='utf-8')
                return folder, rep

            def fake_task(module, source, sub_root, notes, image, routes, cancel, event, *, staged=True, pdf_page=1):
                folder = sub_root / 'plan_ok'
                folder.mkdir(parents=True, exist_ok=True)
                plan = {'kind': 'plain_ring', 'coverage': 'complete_for_pdf_plain_ring',
                        'outer_circle_mm': [0.0, 0.0, 20.0], 'holes_mm': [[0.0, 0.0, 12.0]],
                        'depth_mm': 8.0, 'expected_volume_mm3': 6434.0}
                (folder / '建模执行记录.json').write_text(json.dumps(plan), encoding='utf-8')
                return folder, {'visual_model_ready': True, 'questions': []}

            def fake_native(module, source, task_folder, spec, cancel, event, *, pdf_plan=None, live_preview=False):
                mfolder = task_folder / 'cad_ok'
                (mfolder / 'CAD产物').mkdir(parents=True, exist_ok=True)
                (mfolder / 'CAD产物' / '可编辑零件.SLDPRT').write_bytes(b'sldprt-ring')
                (mfolder / '建模执行记录.json').write_text(json.dumps(pdf_plan), encoding='utf-8')
                rep = {'module': 'cad_to_sw', 'source': source.name, 'state': 'cad_complete',
                       'cad_generated': True, 'coverage': pdf_plan['coverage'], 'verification': {'volume_mm3': 6434.0}}
                (mfolder / '执行报告.json').write_text(json.dumps(rep), encoding='utf-8')
                return mfolder, rep

            out_root = root / 'out'
            summary = run_parallel_part_agents(
                [
                    {'source': str(p_ring), 'item_no': '9', 'label': '#9 垫圈', 'title': '垫圈', 'is_standard': False},
                    {'source': str(p_screw), 'item_no': '3', 'label': '#3 螺钉 M8x20', 'title': '螺钉 M8x20', 'drawing_or_std': 'GB/T70-2000', 'is_standard': True},
                ],
                out_root, {'interpret': ('dummy', 'low')}, max_workers=2,
                task_runner=fake_task, native_runner=fake_native, fastener_builder=fake_fastener_builder,
            )
            models_dir = out_root / '模型'
            self.assertTrue(models_dir.is_dir())
            entries = sorted(models_dir.iterdir(), key=lambda p: p.name)
            # Flat folder: ONLY files, zero subdirectories!
            self.assertEqual(len(entries), 2)
            self.assertTrue(all(p.is_file() and p.suffix.upper() == '.SLDPRT' for p in entries))
            self.assertEqual(summary['models_dir'], str(models_dir))

            # batch_inspect_parts returns both sorted by item_no (3 before 9) with full local_aabb_mm & fastener info!
            batch = batch_inspect_parts(out_root)
            self.assertEqual(batch['count'], 2)
            self.assertEqual([c['item_no'] for c in batch['parts']], ['3', '9'])
            self.assertIn('fastener', batch['parts'][0]['interfaces'])
            self.assertEqual(len(batch['parts'][0]['local_aabb_mm']), 6)
            self.assertEqual(len(batch['parts'][1]['local_aabb_mm']), 6)

    def test_commit_staging_dir_retries_winerror32_and_falls_back_to_copy(self):
        from unittest.mock import patch
        import native_execution

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            staging = root / '.候选'
            committed = root / 'CAD产物'
            staging.mkdir()
            (staging / '可编辑零件.SLDPRT').write_bytes(b'verified-part-bytes')

            # Simulate persistent WinError 32 on Path.replace -> must fall back cleanly to copy2!
            err32 = PermissionError(13, 'sharing violation')
            err32.winerror = 32
            with patch('native_execution.sleep', lambda *_: None), \
                 patch.object(Path, 'replace', side_effect=err32):
                native_execution._commit_staging_dir(staging, committed)

            self.assertTrue((committed / '可编辑零件.SLDPRT').is_file())
            self.assertEqual((committed / '可编辑零件.SLDPRT').read_bytes(), b'verified-part-bytes')

    def test_find_mating_pin_shaft_diameter_scans_out_root_even_if_row_failed(self):
        from parallel_part_agents import _find_mating_pin_shaft_diameter

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            part19 = root / '19_压紧螺杆' / 'run1'
            part19.mkdir(parents=True)
            (part19 / '建模执行记录.json').write_text(json.dumps({
                'kind': 'turned_shaft_pdf',
                'segments': [{'from': 87.0, 'to': 105.0, 'diameter': 12.0}],
                'cross_holes': [{'x': 95.0, 'diameter': 4.0, 'host_diameter': 12.0}],
            }), encoding='utf-8')
            found = _find_mating_pin_shaft_diameter([{'ok': False, 'folder': None}], out_root=root)
            self.assertIsNotNone(found)
            self.assertEqual(found[0], 12.0)

    def test_cad_timeouts_and_stall_diagnostics(self):
        from unittest.mock import MagicMock, patch
        import native_execution

        self.assertEqual(native_execution._cad_timeouts('cad_to_sw', Path('a.pdf'), {'kind': 'tailstock_body'}, None), (240, 115))
        self.assertEqual(native_execution._cad_timeouts('cad_to_sw', Path('a.pdf'), {'kind': 'plain_ring'}, None), (180, 95))
        self.assertEqual(native_execution._cad_timeouts('sw_to_cad', Path('a.sldasm'), None, {'slots': {}}), (300, 140))

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = root / 'CAD步骤.json'
            manifest.write_text(json.dumps({
                'steps': [{'id': 'holes', 'label': '切除端面螺栓孔', 'state': 'running'}]
            }), encoding='utf-8')
            fake_proc = MagicMock()
            fake_proc.poll.return_value = None
            fake_proc.wait.return_value = 0
            # Tick 0: started=0; Tick 1: initial manifest snapshot at t=1 (resets last_progress=1);
            # Tick 2: t=20 with unchanged manifest -> idle_s=19 > stall_timeout=15 -> triggers stall error!
            ticks = iter([0.0, 1.0, 20.0, 40.0])
            with patch('native_execution.subprocess.Popen', return_value=fake_proc), \
                 patch('native_execution.sleep', lambda *_: None), \
                 patch('native_execution.monotonic', side_effect=lambda: next(ticks)), \
                 patch('native_execution.detect_cad_modal_dialogs', return_value=[{'app': 'SolidWorks', 'title': '重建错误', 'hwnd': 1}]), \
                 patch('native_execution._cleanup_aborted_cad') as cleanup_mock:
                with self.assertRaises(WorkbenchError) as ctx:
                    native_execution.launch(
                        root / 'req.json', root / 'resp.json', 180,
                        cad_manifest=manifest, stall_timeout=15,
                    )
            msg = str(ctx.exception)
            self.assertIn('切除端面螺栓孔', msg)
            self.assertIn('重建错误', msg)
            cleanup_mock.assert_called_once()

    def test_parallel_cad_transient_retry_and_preserve_existing_merge(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            p1 = root / 'part1.pdf'
            p2 = root / 'part2.pdf'
            p1.write_bytes(b'%PDF-1.4\n%%EOF\n')
            p2.write_bytes(b'%PDF-1.4\n%%EOF\n')
            out_root = root / 'out'
            cad_calls = {'part1.pdf': 0, 'part2.pdf': 0}

            def fake_task_runner(module, source, sub_root, notes, spec, routes, stop, event, staged=True, pdf_page=1):
                tf = sub_root / 'plan_dir'
                tf.mkdir(parents=True, exist_ok=True)
                (tf / '建模执行记录.json').write_text(json.dumps({
                    'kind': 'plain_ring', 'expected_volume_mm3': 100.0,
                }), encoding='utf-8')
                return tf, {'visual_model_ready': True, 'questions': []}

            def fake_native_runner(module, source, task_folder, spec, stop, event, pdf_plan=None, live_preview=False):
                cad_calls[source.name] += 1
                # part1 fails once with transient timeout, then succeeds on auto-retry!
                if source.name == 'part1.pdf' and cad_calls[source.name] == 1:
                    raise WorkbenchError('CAD 操作超过 180 秒；候选产物未发布。')
                # part2 fails with deterministic geometry error on first batch run (not auto-retried!)
                if source.name == 'part2.pdf' and cad_calls[source.name] == 1:
                    raise WorkbenchError('草图「Base」未完全定义，停止生成模型。')
                mfolder = task_folder / f'run_{cad_calls[source.name]}'
                cad_dir = mfolder / 'CAD产物'
                cad_dir.mkdir(parents=True, exist_ok=True)
                (cad_dir / '可编辑零件.SLDPRT').write_bytes(b'fake-sldprt')
                return mfolder, {
                    'cad_generated': True, 'state': 'cad_complete',
                    'coverage': 'complete_for_pdf_plain_ring',
                    'verification': {'volume_mm3': 100.0}, 'questions': [],
                }

            # Initial batch of 2 parts: part1 auto-recovers on retry #2; part2 stays failed (1 call only!)
            s1 = run_parallel_part_agents(
                [
                    {'source': str(p1), 'item_no': '1', 'label': '#1 尾架体'},
                    {'source': str(p2), 'item_no': '2', 'label': '#2 轴套'},
                ],
                out_root, routes={'plan': ('p', 'default')}, max_workers=2,
                task_runner=fake_task_runner, native_runner=fake_native_runner,
            )
            self.assertEqual(cad_calls['part1.pdf'], 2)
            self.assertEqual(cad_calls['part2.pdf'], 1)
            self.assertEqual(s1['succeeded'], 1)
            self.assertEqual(s1['failed'], 1)

            # Partial retry ONLY for part2 with preserve_existing=True -> merges into full 2/2 summary & 模型/!
            s2 = run_parallel_part_agents(
                [{'source': str(p2), 'item_no': '2', 'label': '#2 轴套'}],
                out_root, routes={'plan': ('p', 'default')}, max_workers=1,
                preserve_existing=True,
                task_runner=fake_task_runner, native_runner=fake_native_runner,
            )
            self.assertTrue(s2['ok'])
            self.assertEqual(s2['total'], 2)
            self.assertEqual(s2['succeeded'], 2)
            self.assertEqual(s2['failed'], 0)
            self.assertEqual(len(list((out_root / '模型').glob('*.SLDPRT'))), 2)

    def test_diagnose_cad_process_reports_permission_mismatch_and_multi_instance(self):
        from unittest.mock import patch
        import cad_sources

        with patch('cad_sources._session_pids_by_exe', return_value=[111, 222]), \
             patch('cad_sources._is_process_elevated', return_value=False), \
             patch('ctypes.windll.kernel32.OpenProcess', return_value=0), \
             patch('ctypes.windll.kernel32.GetLastError', return_value=5):
            diag = cad_sources.diagnose_cad_process('SolidWorks')
        self.assertEqual(diag['reason'], 'permission_mismatch')
        self.assertIn('管理员身份', diag['detail'])

        with patch('cad_sources._session_pids_by_exe', return_value=[111, 222]), \
             patch('cad_sources._is_process_elevated', return_value=False), \
             patch('ctypes.windll.kernel32.OpenProcess', return_value=42), \
             patch('ctypes.windll.kernel32.CloseHandle', return_value=1):
            diag2 = cad_sources.diagnose_cad_process('SolidWorks')
        self.assertEqual(diag2['reason'], 'multi_instance')
        self.assertIn('2 个', diag2['detail'])


if __name__ == '__main__':
    unittest.main()
