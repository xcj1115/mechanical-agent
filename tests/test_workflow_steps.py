from dataclasses import replace
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch

from connections import Profile, Settings, WorkbenchError, complete, model_details
from workflow_steps import (ACCEPTANCE_RULES, Checkpoints, INPUT, MANIFEST, MODEL_STEPS, MODEL_PLAN, CAD_MANIFEST, TRIAGE,
                            MODEL_PHASES, STAGE_CHECKS)
from workflows import (MAX_CONTEXT_BYTES, ModelReplyError, checked_reply, context_json, drawing_readback,
                       drawing_reply, read_drawing_definition, resolve_routes, review_drawing_candidate, run_task,
                       safe_context, stage_messages, verify_stage)
from cad_sources import fingerprint, read_source
from desktop_engine import run_drawing_with_review, run_job, settings_snapshot
from native_execution import native_acceptance, verify_output_frame


def stage_verdict(module, key, status='pass', target=None):
    return context_json({'return_to': target, 'checks': [
        {'status': status, 'detail': '模拟核验', 'evidence_ids': []} for _ in STAGE_CHECKS[module][key]]})


class WorkflowTests(unittest.TestCase):
    def test_swapped_hole_labels_fail_exchange_readback(self):
        from drafting_exchange import verify_hole_labels, verify_table_order

        positions = [('A', .040, .110), ('B', .080, .110)]
        verify_hole_labels([('A', (40,110)), ('B', (80,110))], positions)
        with self.assertRaisesRegex(WorkbenchError, '孔号'):
            verify_hole_labels([('B', (40,110)), ('A', (80,110))], positions)
        rows = [('孔位', 'X', 'Y'), ('A', '10', '40')]
        cells = [('孔位', (0,6)), ('X', (16,6)), ('Y', (39,6)),
                 ('A', (0,0)), ('40', (16,0)), ('10', (39,0))]
        with self.assertRaisesRegex(WorkbenchError, '表格内容或顺序'):
            verify_table_order(cells, rows)

    def test_cad_review_only_reflows_a_verified_sheet_and_rejects_missing_dimensions(self):
        profile = Profile('mock', 'mock', 'http://127.0.0.1:1/v1', 'mock')
        readback = {'paper': 'A4', 'scale': '1:1', 'dimension_count': 7,
                    'independent_reading': {'features': [{'view': '主视', 'feature': '基体', 'definition': '10 mm'}],
                                            'gaps': []},
                    'sheet_candidates': [{'paper': 'A3', 'main_scale': '1:1', 'fits': True},
                                         {'paper': 'A4', 'main_scale': '1:1', 'fits': True}]}
        checks = {key: {'status': 'pass', 'detail': '已读回'} for key in
                  ('size_layout', 'annotations', 'text', 'exchange', 'reconstruction')}
        result = {'verdict': 'rework', 'checks': {**checks, 'size_layout': {'status': 'fail', 'detail': '图形偏小'}},
                  'sheet': {'paper': 'A3', 'scale': '1:1'}, 'hole_group_id': None}
        with patch('workflows.complete', return_value=context_json(result)):
            self.assertEqual(review_drawing_candidate(profile, 'default', readback, '', 'image', [], {}), result)
            with self.assertRaisesRegex(WorkbenchError, '另一组试排'):
                review_drawing_candidate(profile, 'default', readback, '', 'image', [result['sheet']], {})
        bad = {**result, 'checks': {**result['checks'], 'annotations': {'status': 'fail', 'detail': '漏标'}}}
        with patch('workflows.complete', return_value=context_json(bad)), self.assertRaises(WorkbenchError):
            review_drawing_candidate(profile, 'default', readback, '', 'image', [], {})
        with patch('workflows.complete', return_value=context_json(
                {'verdict': 'pass', 'checks': checks, 'sheet': None, 'hole_group_id': None})):
            with self.assertRaisesRegex(WorkbenchError, '没有任何可编辑尺寸'):
                review_drawing_candidate(profile, 'default', {**readback, 'dimension_count': 0}, '', 'image', [], {})
        holes = {**readback, 'hole_position_repair_options': [{'id': 'hole-group-11'}]}
        request = {'verdict': 'rework', 'checks': {**checks, 'annotations': {'status': 'fail', 'detail': '补孔位'}},
                   'sheet': None, 'hole_group_id': 'hole-group-11'}
        with patch('workflows.complete', return_value=context_json(request)):
            self.assertEqual(review_drawing_candidate(profile, 'default', holes, '', 'image', [], {}), request)
            with self.assertRaisesRegex(WorkbenchError, '未对应本轮'):
                review_drawing_candidate(profile, 'default', readback, '', 'image', [], {})
        reading = {'features': [], 'gaps': ['俯视图四孔组缺定位']}
        holes = {**holes, 'independent_reading': reading}
        request['checks']['reconstruction'] = {'status': 'fail', 'detail': reading['gaps'][0]}
        with patch('workflows.complete', return_value=context_json(request)):
            self.assertEqual(review_drawing_candidate(profile, 'default', holes, '', 'image', [], {}), request)
        passed = {'verdict': 'pass', 'checks': checks, 'sheet': None, 'hole_group_id': None}
        with patch('workflows.complete', return_value=context_json(passed)):
            with self.assertRaisesRegex(ModelReplyError, '独立读图'):
                review_drawing_candidate(profile, 'default', holes, '', 'image', [], {})

    def test_independent_definition_receives_only_final_page(self):
        profile = Profile('mock', 'mock', 'http://127.0.0.1:1/v1', 'mock')
        reading = {'features': [{'view': 'A-A', 'feature': '沉孔', 'definition': 'Ø30、深 2 mm，凸台端起'}],
                   'gaps': ['俯视孔组缺首孔角向定位']}
        with patch('workflows.complete', return_value=context_json(reading)) as request:
            self.assertEqual(read_drawing_definition(profile, 'default', 'final-page', 'Ø30 深 2', checkpoint=lambda: None,
                                                    on_retry=lambda _: None), reading)
        self.assertEqual(request.call_args.args[1][1]['content'], [
            {'type': 'text', 'text': context_json({'printed_text': 'Ø30 深 2'})},
            {'type': 'image_url', 'image_url': {'url': 'final-page'}}])

    def test_configured_frame_rejects_builtin_or_mismatched_preset(self):
        preset = {'name': 'A4.DWG', 'sha256': 'dwg-hash', 'exchange_sha256': 'dxf-hash'}
        selected = {'drawing_plan': {'selected_paper': 'A4'},
                    'pdf': {'plot_scale': '1:1', 'frame_path_bounds_mm': [2, 2, 208, 295]}}
        applied = {**preset, 'applied_to': ['DWG', 'DXF', 'PDF'],
                   'frame_labels_verified': True, 'frame_linework_verified': True}
        templates = {'slots': {'a4': preset}}
        self.assertEqual(verify_output_frame(selected, None)['source'], 'builtin')
        self.assertEqual(verify_output_frame({**selected, 'cad_template': applied}, templates)['name'], 'A4.DWG')
        for frame in (None, {**applied, 'sha256': 'old-hash'}, {**applied, 'applied_to': ['DWG', 'DXF']}):
            with self.subTest(frame=frame), self.assertRaisesRegex(WorkbenchError, '预设图框'):
                verify_output_frame({**selected, 'cad_template': frame}, templates)

    def test_independent_reading_gap_holds_cad_candidate_and_records_pdf(self):
        profile = Profile('mock', 'mock', 'http://127.0.0.1:1/v1', 'mock')
        reading = {'features': [], 'gaps': ['A–A 沉孔缺起算端']}
        decision = {'verdict': 'blocked', 'sheet': None, 'hole_group_id': None, 'checks': {
            key: {'status': 'pass', 'detail': '已复核'} for key in
            ('size_layout', 'annotations', 'text', 'exchange', 'reconstruction')}}
        decision['checks']['reconstruction'] = {'status': 'fail', 'detail': reading['gaps'][0]}
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            candidate = folder / 'native'
            candidate.mkdir()
            (folder / INPUT).write_text('{"evidence":[]}', encoding='utf-8')
            record = {'source_sha256': 'source', 'outputs': [], 'stages': {}}
            exported = {'outputs': [{'file': '候选图/part.pdf', 'sha256': 'paper'}],
                        'verification': {'reference_dimensions_mm': [], 'dwg': {}, 'views': []}}
            readback = {'paper': 'A4', 'scale': '1:1', 'dimension_count': 4}
            page = {'source_sha256': 'paper', 'evidence': [{'text': 'Ø30 深 2'}]}
            with (patch('desktop_engine.run_native', return_value=(candidate, exported)),
                  patch('desktop_engine.drawing_readback', return_value=readback),
                  patch('desktop_engine.read_pdf_page', return_value=(page, b'image')),
                  patch('workflows.complete', side_effect=map(context_json, (reading, decision)))):
                with self.assertRaisesRegex(WorkbenchError, reading['gaps'][0]):
                    run_drawing_with_review(folder / 'part.SLDPRT', folder, record, {'review': (profile, 'default')},
                                            '', Event(), lambda *_: None, None)
            persisted = json.loads((folder / '任务结果.json').read_text(encoding='utf-8'))
            self.assertEqual(persisted['state'], 'blocked')
            attempt, = persisted['drawing_attempts']
            self.assertEqual((attempt['pdf_sha256'], attempt['independent_reading'], attempt['decision']),
                             ('paper', reading, decision))
            self.assertFalse((folder / 'CAD产物').exists())

    def test_pdf_dimension_evidence_is_validated_and_sorted(self):
        from pdf_input import pdf_part_plan

        source = {'source_sha256': 'valid', 'page': 4, 'requested_unit': 'mm', 'evidence': [{'id': 'pdf-page-4'}]}
        dimensions = [
            {'role': 'span', 'mm': 30, 'view': '方形视图', 'box': [.4,.1,.46,.2]},
            {'role': 'diameter_b', 'mm': 30, 'view': '下圆视图', 'box': [.1,.5,.2,.6]},
            {'role': 'diameter_a', 'mm': 30, 'view': '上圆视图', 'box': [.1,.2,.2,.3]},
        ]
        proposed = {'kind': 'orthogonal_cylinder_intersection', 'dimensions': dimensions}
        result = pdf_part_plan(proposed, source)
        self.assertEqual(result['page_evidence_id'], 'pdf-page-4')
        self.assertEqual([item['role'] for item in result['dimensions']], ['diameter_a', 'diameter_b', 'span'])
        self.assertIsNone(pdf_part_plan(None, source))
        for wrong in ({'mm': 50}, {'view': '上圆视图'}, {'box': [.1,.9,.2,.2]}):
            with self.subTest(wrong=wrong), self.assertRaises(WorkbenchError):
                pdf_part_plan({**proposed, 'dimensions': [{**dimensions[0], **wrong}, *dimensions[1:]]}, source)

    def test_pdf_source_must_match_the_reviewed_hash_before_cad_launch(self):
        from native_execution import run_native

        with TemporaryDirectory() as tmp, patch('native_execution.launch') as launch:
            root = Path(tmp)
            source = root / 'edited.pdf'
            source.write_bytes(b'changed')
            with self.assertRaisesRegex(WorkbenchError, '图纸文件已变更'):
                run_native('cad_to_sw', source, root / 'out', None, Event(), lambda *_: None,
                           pdf_plan={'source_sha256': 'old', 'page': 4})
            launch.assert_not_called()
            folder, = (root / 'out').iterdir()
            self.assertFalse((folder / 'CAD产物').exists())

    def test_photo_preflight_and_plate_need_independent_thickness_and_hole_evidence(self):
        from copy import deepcopy
        from PIL import Image
        from pdf_input import photo_part_plan, read_drawing_photo

        with TemporaryDirectory() as tmp:
            image = Path(tmp) / '图纸.jpg'
            with Image.new('RGB', (200, 300), 'white') as source:
                exif = source.getexif()
                exif[274] = 6
                source.save(image, exif=exif)
            data, jpeg = read_drawing_photo(image)
            self.assertEqual(data['image_size_px'], [300, 200])
            self.assertTrue(jpeg.startswith(b'\xff\xd8\xff'))
            self.assertEqual(data['source_sha256'], fingerprint(image))
            invalid = image.with_suffix('.png')
            invalid.write_bytes(image.read_bytes())
            with self.assertRaisesRegex(WorkbenchError, '格式不符'):
                read_drawing_photo(invalid)

        def mark(value, i, view='正面'):
            return {'mm': value, 'view': view, 'box': [i/10, .1, i/10+.04, .15]}

        shape = {'kind': 'rectangular_plate', 'dimensions': [
            {'role': 'width', **mark(80, 1)}, {'role': 'height', **mark(50, 2)},
            {'role': 'thickness', **mark(10, 3, '侧面')}],
            'holes': [{'diameter': mark(8, 4), 'x': mark(10, 5), 'y': mark(15, 6),
                       'through': {'view': '侧面', 'box': [.71,.8,.8,.9]}}]}
        plan = photo_part_plan(shape, data)
        self.assertEqual(plan['envelope_mm'], [80, 50, 10])
        self.assertEqual(plan['holes_mm'], [(10, 15, 4)])
        self.assertEqual(plan['coverage'], 'complete_for_photo_rectangular_plate')
        for bad, error in ((('dimensions', 2, 'view', '正面'), '另一视图'),
                           (('holes', 0, 'through', None), '实际标注'),
                           (('holes', 0, 'x', mark(2, 5)), '外轮廓')):
            field, index, key, value = bad
            broken = deepcopy(shape)
            broken[field][index][key] = value
            with self.subTest(field=field, key=key), self.assertRaisesRegex(WorkbenchError, error):
                photo_part_plan(broken, data)

    def test_model_review_must_cover_all_rules_and_cannot_pass_cad(self):
        for module, rules in ACCEPTANCE_RULES.items():
            with self.subTest(module=module):
                response = {'summary': '待核实', 'issues': [], 'questions': [], 'acceptance': {
                    key: {'status': 'requires_cad_check', 'detail': '核对实测结果', 'evidence_ids': ['f1']}
                    for key in rules}}
                self.assertEqual(checked_reply(context_json(response), 'review', {'f1'}, acceptance_rules=rules), response)
                identity = response['acceptance']['identity']
                for changes in ({'status': 'verified'}, {'evidence_ids': ['unknown']}, {'status': 'not_applicable'}):
                    response['acceptance']['identity'] = {**identity, **changes}
                    with self.assertRaises(WorkbenchError):
                        checked_reply(context_json(response), 'review', {'f1'}, acceptance_rules=rules)
                del response['acceptance']['identity']
                with self.assertRaisesRegex(WorkbenchError, '完整的最终验收清单'):
                    checked_reply(context_json(response), 'review', {'f1'}, acceptance_rules=rules)

    def test_export_pass_is_not_drawing_acceptance_and_partial_model_stays_partial(self):
        result = native_acceptance('sw_to_cad', {'reopen_native': 'PASS', 'dwg': {'status': 'PASS'},
                                   'rule_checks': {'model_reference': 'PASS'},
                                   'source_geometry': {'body_count': 1},
                                   'drawing_plan': {'projection': {'section_candidates': {'status': 'needs_review'}}}},
                                   'geometry_review_only')
        self.assertEqual(result['verdict'], 'review_only')
        checks = {item['id']: item['status'] for item in result['checks']}
        self.assertEqual((checks['identity'], checks['views'], checks['dimensions'], checks['reconstruction']),
                         ('verified', 'missing_evidence', 'missing_evidence', 'not_verified'))
        model = {'reopened': {'sketches': ['Profile']}, 'native_feature_types': ['Extrusion'],
                 'constraint_status': 'all_sketches_fully_defined'}
        self.assertEqual(native_acceptance('cad_to_sw', model, 'partial_base_only')['verdict'], 'partial_scope')
        self.assertEqual(native_acceptance('cad_to_sw', model, 'complete_for_supported_plate')['verdict'], 'verified_scope_only')

    def test_blocking_stops_dependencies(self):
        with TemporaryDirectory() as tmp:
            stop = Event()
            ledger = Checkpoints(Path(tmp), MANIFEST, 'cad_to_sw', 'models', MODEL_STEPS, 'part.dwg', cancel=stop)
            with ledger.step('intake'):
                pass
            with self.assertRaises(WorkbenchError), ledger.step('read'):
                raise WorkbenchError('file has no current reader')
            with self.assertRaises(RuntimeError), ledger.step('classify'):
                self.fail('cannot classify without read')
            self.assertEqual(ledger.rows['read']['state'], 'blocked')
            self.assertEqual(ledger.rows['classify']['state'], 'not_run')
            stop.set()
            cancelled = Checkpoints(Path(tmp), CAD_MANIFEST, 'sw_to_cad', 'local', MODEL_STEPS, 'assembly.SLDASM', cancel=stop)
            with self.assertRaises(WorkbenchError), cancelled.step('intake'):
                self.fail('cancelled before phase entry')
            self.assertEqual(cancelled.rows['intake']['state'], 'cancelled')

    def test_blocked_desktop_job_lists_known_diagnostics(self):
        from cad_sources import fingerprint
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            file = root / 'source.dwg'
            file.write_bytes(b'unreadable mock')
            evidence = {'source_sha256': fingerprint(file), 'format': 'DWG', 'insunits_code': None, 'evidence': []}
            with patch('native_execution.read_source', return_value=evidence):
                result = run_job({'module': 'cad_to_sw', 'mode': 'local', 'sources': [str(file)],
                                  'output': str(root / 'out'), 'cancelFile': str(root / 'stop')})
            result, = result['results']
            self.assertFalse(result['ok'])
            self.assertIn(MANIFEST, result['files'])
            self.assertIn(TRIAGE, result['files'])
            self.assertNotIn(MODEL_PLAN, result['files'])
            self.assertFalse((Path(result['folder']) / 'CAD产物').exists())

    def test_model_drawing_handoff_keeps_finished_stages_on_failure(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'fixture.SLDASM'
            source.touch()
            settings = Settings(root / 'settings.json')
            fallback = Profile('base', '默认网关', 'http://127.0.0.1:1/v1', 'base-model', reasoning='compatible')
            specialist = Profile('special', '专用网关', 'http://127.0.0.1:2/v1', 'draw-model', reasoning='compatible')
            route = {'layout': {'modelId': specialist.id, 'effort': 'high'}}
            settings.commit([fallback, specialist], {'sw_to_cad': route})
            evidence = {'source_sha256': 'local', 'format': 'SLDASM', 'configuration': 'test',
                        'evidence': [{'id': 'f1', 'name': 'Extrusion', 'type': 'Boss'}],
                        'assembly': {'summary': {'occurrence_count': 1}, 'findings': [],
                                     'definitions': [{'id': 'd1', 'kind': 'part', 'local_path': r'C:\private\x.sldprt'}],
                                     'instances': [{'id': 'i1', 'parent_id': None, 'definition_id': 'd1',
                                                    'level': 1, 'state': 'resolved', 'effective_bom_excluded': False}]}}
            calls = []

            def complete(profile, messages, *, timeout, effort):
                context = json.loads(messages[-1]['content'])
                phases = MODEL_PHASES['sw_to_cad']
                index, (key, label, _, role) = next((i, phase) for i, phase in enumerate(phases)
                                                  if f'「{phase[1]}」' in messages[0]['content'])
                self.assertIn(label, messages[0]['content'])
                self.assertEqual(list(context['previous_stages']), [phase[0] for phase in phases[:index]])
                self.assertIn('i1', {item['id'] for item in context['source']['evidence']})
                self.assertNotIn('private', messages[-1]['content'])
                if 0 < len(calls) < 4:
                    self.assertEqual(context['previous_stages'][calls[-1][0]]['result']['summary'], calls[-1][0])
                if 'candidate' in context:
                    calls.append((key, profile.id, effort))
                    return stage_verdict('sw_to_cad', key)
                if key == 'annotation':
                    calls.append((key, profile.id, effort))
                    return '{"unexpected": "schema"}'
                collection, field = ('findings', 'text') if role == 'interpret' else ('steps', 'action')
                return context_json({'summary': key, collection: [{field: '核对装配实例', 'evidence_ids': ['i1']}],
                                     'questions': []})

            with (patch('desktop_engine.user_settings', return_value=settings), patch('desktop_engine.emit'),
                  patch('workflows.read_source', return_value=evidence), patch('workflows.complete', side_effect=complete)):
                job = run_job({'module': 'sw_to_cad', 'mode': 'models', 'sources': [str(source)],
                               'output': str(root / 'out'), 'cancelFile': str(root / 'stop'),
                               'inference': {'modelId': fallback.id, 'effort': 'low'}})
            run, = job['results']
            self.assertEqual(job['status'], 'failed')
            self.assertIn('标注、明细与序号', run['error'])
            self.assertEqual(calls, [('interpret', 'base', 'low'), ('plan', 'base', 'low'),
                                     ('layout', 'special', 'high'), ('annotation', 'base', 'low'),
                                     ('annotation', 'base', 'default')])
            self.assertEqual([stage['role'] for stage in run['stages']], ['interpret', 'plan', 'layout'])
            manifest = json.loads((Path(run['folder']) / MANIFEST).read_text(encoding='utf-8'))
            states = {stage['id']: stage['state'] for stage in manifest['steps']}
            self.assertEqual((states['layout'], states['annotation'], states['exchange']), ('complete', 'blocked', 'not_run'))
            self.assertIn('任务结果.json', run['files'])

    def test_stage_quality_checks_reach_settings_and_model_requests(self):
        expected = {
            'sw_to_cad': ('贯穿范围', '每个视图说明独有作用', '模板残留',
                          '孔位基准或分度圆', '非目标零件', '只凭成图'),
            'cad_to_sw': ('图框、印章', '邻件尺寸', '仅见孔口',
                          '映射到目标件证据', '无关轮廓', '夹带无关几何'),
        }
        fixture = Path(__file__).with_name('fixtures') / 'plate.dxf'
        solidworks_evidence = {'source_sha256': 'fixture', 'format': 'SLDPRT', 'evidence': [
            {'id': 'f1', 'type': 'Boss', 'name': 'Flange'},
        ]}
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            snapshot = settings_snapshot(Settings(root / 'settings.json'))
            profile = Profile('mock', 'mock', 'http://127.0.0.1:1/v1', 'mock')
            for module, checks in expected.items():
                with self.subTest(module=module):
                    settings_phases = snapshot['workflowStages'][module]
                    phases = MODEL_PHASES[module]
                    source = fixture if module == 'cad_to_sw' else root / 'part.SLDPRT'
                    self.assertEqual(len(settings_phases), len(checks))
                    replies = []
                    for key, _, _, role in phases:
                        collection = {'interpret': 'findings', 'plan': 'steps', 'review': 'issues'}[role]
                        result = {'summary': key, collection: [], 'questions': ['待确认目标孔的终止方式']}
                        if key == 'classify_views':
                            result['part_families'] = []
                        if role == 'review' and key == 'review':
                            result['acceptance'] = {
                                rule: {'status': 'missing_evidence', 'detail': '待核对目标零件证据', 'evidence_ids': []}
                                for rule in ACCEPTANCE_RULES[module]
                            }
                        replies.extend((context_json(result), stage_verdict(module, key)))

                    with (patch('workflows.read_source', wraps=read_source) if module == 'cad_to_sw'
                          else patch('workflows.read_source', return_value=solidworks_evidence)):
                        with patch('workflows.complete', side_effect=replies) as request:
                            _, report = run_task(module, source, root, '', None,
                                                 {key: profile for key, _, _, _ in phases}, Event(),
                                                 lambda *_: None, staged=True)

                    self.assertEqual(request.call_count, 2 * len(checks))
                    for i, (stage, check, call) in enumerate(zip(settings_phases, checks, request.call_args_list[::2], strict=True)):
                        messages = call.args[1]
                        prompt = messages[0]['content']
                        self.assertIn(check, stage['description'])
                        self.assertIn(stage['description'], prompt)
                        self.assertIn('证据 ID、差异及后续核验动作', prompt)
                        self.assertIn('无法核实具体条款时写待核实', prompt)
                        self.assertIn('诊断和待办写入任务记录', prompt)
                        verify = request.call_args_list[2*i + 1].args[1]
                        self.assertIn('阶段核验', verify[0]['content'])
                        for rule in stage['checks']:
                            self.assertIn(rule, prompt)
                            self.assertIn(rule, verify[0]['content'])
                        self.assertEqual(json.loads(verify[1]['content'])['candidate']['summary'], stage['id'])
                        if i:
                            previous = json.loads(messages[1]['content'])['previous_stages']
                            self.assertEqual(previous[settings_phases[i-1]['id']]['result']['questions'],
                                             ['待确认目标孔的终止方式'])
                    self.assertEqual(report['acceptance']['verdict'], 'blocked')

    def test_rework_invalidates_downstream_and_missing_evidence_stops(self):
        module = 'sw_to_cad'
        phases = MODEL_PHASES[module]
        evidence = {'source_sha256': 'fixture', 'format': 'SLDPRT', 'evidence': []}
        profile = Profile('mock', 'mock', 'http://127.0.0.1:1/v1', 'mock')
        trace = []

        def complete(_profile, messages, **_kwargs):
            prompt = messages[0]['content']
            key, _, _, role = next(phase for phase in phases if f'「{phase[1]}」' in prompt)
            payload = json.loads(messages[1]['content'])
            if 'candidate' not in payload:
                trace.append(key)
                if key == 'plan' and trace.count('plan') == 2:
                    self.assertEqual(list(payload['previous_stages']), ['interpret'])
                    self.assertEqual(payload['repair_feedback'][0]['detected_in'], 'annotation')
                collection = {'interpret': 'findings', 'plan': 'steps'}[role]
                return context_json({'summary': key, collection: [], 'questions': []})
            if key == 'annotation':
                if trace.count(key) == 1:
                    return stage_verdict(module, key, 'rework', 'plan')
                return stage_verdict(module, key, 'missing_evidence')
            return stage_verdict(module, key)

        with (TemporaryDirectory() as tmp, patch('workflows.read_source', return_value=evidence),
              patch('workflows.complete', side_effect=complete)):
            root = Path(tmp)
            with self.assertRaisesRegex(WorkbenchError, '待补证'):
                run_task(module, root / 'part.SLDPRT', root, '', None, {phase[0]: profile for phase in phases},
                         Event(), lambda *_: None, staged=True)
            folder, = root.iterdir()
            report = json.loads((folder / '任务结果.json').read_text(encoding='utf-8'))
            manifest = json.loads((folder / MANIFEST).read_text(encoding='utf-8'))
        self.assertEqual(trace, ['interpret', 'plan', 'layout', 'annotation', 'plan', 'layout', 'annotation'])
        self.assertEqual(report['state'], 'blocked')
        self.assertEqual([entry['verification']['status'] for entry in report['stage_attempts'] if entry['id'] == 'annotation'],
                         ['rework', 'missing_evidence'])
        states = {step['id']: step['state'] for step in manifest['steps']}
        self.assertEqual((states['plan'], states['annotation'], states['exchange']), ('complete', 'blocked', 'not_run'))

    def test_failed_rework_stops_after_two_retries(self):
        module = 'sw_to_cad'
        evidence = {'source_sha256': 'fixture', 'format': 'SLDPRT', 'evidence': []}
        profile = Profile('mock', 'mock', 'http://127.0.0.1:1/v1', 'mock')
        work = context_json({'summary': '模型取证方案', 'findings': [], 'questions': []})
        review = stage_verdict(module, 'interpret', 'rework', 'interpret')
        with (TemporaryDirectory() as tmp, patch('workflows.read_source', return_value=evidence),
              patch('workflows.complete', side_effect=[work, review] * 3) as complete):
            root = Path(tmp)
            with self.assertRaisesRegex(WorkbenchError, '已达返修次数上限'):
                run_task(module, root / 'part.SLDPRT', root, '', None, {'interpret': profile},
                         Event(), lambda *_: None, staged=True)
            folder, = root.iterdir()
            report = json.loads((folder / '任务结果.json').read_text(encoding='utf-8'))
            self.assertEqual(report['stages'], {})
            self.assertEqual(len(report['stage_attempts']), 3)
            self.assertEqual(complete.call_count, 6)

    def test_drawing_readback_requires_matching_source_and_unchanged_outputs(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'CAD产物').mkdir()
            outputs = []
            for ext in ('dwg', 'dxf', 'pdf', 'SLDDRW'):
                file = root / 'CAD产物' / f'part.{ext}'
                file.write_bytes(ext.encode())
                outputs.append({'file': str(file.relative_to(root)), 'sha256': fingerprint(file)})
            verification = {'paper_mm': [297, 420], 'scale': '1:1', 'isometric_scale': '1:1', 'views': [],
                            'reopen_native': 'PASS', 'dwg': {'status': 'PASS'},
                            'pdf': {'media_box_mm': [297, 420], 'ignored': 'private'},
                            'drawing_plan': {'sheet_candidates': [], 'final_annotated_footprint': {}},
                            'dxf': {'exchange_dimensions': [], 'outline_bounds_mm': [[20, 35, 80, 75]],
                                    'sheet_text_sample': ['审阅图'],
                                    'sheet_notes': {'count': 1, 'items': [
                                        {'text': '审阅图', 'layer': '文字层', 'at_mm': [75, 145]}]}}}
            report = root / '执行报告.json'
            report.write_text(context_json({'module': 'sw_to_cad', 'state': 'drawing_review_only',
                                            'source_sha256': 'source1', 'outputs': outputs, 'verification': verification}),
                              encoding='utf-8')
            readback = drawing_readback([report], 'source1')
            self.assertEqual(readback['id'], 'cad-drawing-readback')
            self.assertEqual(readback['sheet_text_sample'], ['审阅图'])
            self.assertEqual(readback['main_outline_mm'], [60, 40])
            self.assertEqual(readback['sheet_notes']['items'][0]['at_mm'], [75, 145])
            self.assertNotIn('ignored', readback['pdf'])
            self.assertIsNone(drawing_readback([report], 'other-source'))
            file.write_text('manually edited', encoding='utf-8')
            self.assertIsNone(drawing_readback([report], 'source1'))

    def test_route_inheritance_preserves_explicit_effort(self):
        profile = Profile('id', 'model', 'http://127.0.0.1:1/v1', 'model', reasoning='compatible',
                          meta='{"defaultEffort":"medium"}')
        chosen = resolve_routes('cad_to_sw', {'plan': {'modelId': '', 'effort': 'default'}},
                                {'id': profile}, 'id', 'low')
        self.assertEqual(chosen['plan'], (profile, 'medium'))
        self.assertEqual(chosen['review'], (profile, 'low'))
        with self.assertRaisesRegex(WorkbenchError, '基准与特征规划'):
            resolve_routes('cad_to_sw', {'plan': {'modelId': '', 'effort': 'max'}}, {'id': profile}, 'id', 'low')

    def test_gateway_vision_reference_respects_phase_assignments_and_manual_setting(self):
        glm = Profile('glm', 'GLM', 'https://api.buchuo.cloud/v1', 'glm-5.3-flash')
        glm54 = replace(glm, id='glm54', base_url='https://api.buchuo.xyz/v1', model='glm-5.4')
        deepseek = replace(glm, id='ds', model='deepseek-v4.1-flash')
        self.assertTrue(model_details(glm)['vision'])
        self.assertTrue(model_details(glm54)['vision'])
        self.assertTrue(model_details(deepseek)['vision'])
        self.assertFalse(model_details(replace(glm, base_url='https://other.example/v1'))['vision'])
        self.assertFalse(model_details(replace(glm, api='openai-responses'))['vision'])
        self.assertFalse(model_details(replace(glm, model='glm-5.3-flash-text'))['vision'])
        disabled = replace(deepseek, meta='{"vision":false}')
        self.assertFalse(model_details(disabled)['vision'])

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            photo = root / 'plate.jpg'
            photo.touch()
            settings = Settings(root / 'settings.json')
            settings.profiles = [glm, deepseek]
            settings.routes = {'cad_to_sw': {key: glm.id if key == 'intake_review' else deepseek.id
                                             for key, *_ in MODEL_PHASES['cad_to_sw']}}
            job = {'module': 'cad_to_sw', 'mode': 'models', 'sources': [str(photo)], 'output': tmp,
                   'cancelFile': str(root / 'cancel'), 'inference': {'modelId': glm.id}}
            with patch('desktop_engine.user_settings', return_value=settings), patch('desktop_engine.emit'), \
                    patch('desktop_engine.run_task', return_value=(root, {'visual_model_ready': False})) as run:
                run_job(job)
                route = run.call_args.args[5]
                self.assertEqual(route['intake_review'][0], glm)
                self.assertTrue(all(profile == deepseek for key, (profile, _) in route.items() if key != 'intake_review'))
                run.reset_mock()
                settings.profiles = [glm, disabled]
                with self.assertRaisesRegex(WorkbenchError, '「基准与特征规划」deepseek-v4.1-flash'):
                    run_job(job)
                run.assert_not_called()

    def test_gateway_image_stage_includes_output_contract_in_the_image_message(self):
        glm = Profile('glm', 'GLM', 'https://api.buchuo.cloud/v1', 'glm-5.3-flash')
        other = replace(glm, base_url='https://other.example/v1')
        picture = 'data:image/jpeg;base64,example'
        instruction = 'Return one JSON object.'
        payload = '{"source":"photo"}'
        for profile, text in ((glm, f'{instruction}\n\nInput data (JSON):\n{payload}'), (other, payload)):
            self.assertEqual(stage_messages(profile, instruction, payload, picture), [
                {'role': 'system', 'content': instruction},
                {'role': 'user', 'content': [{'type': 'text', 'text': text},
                                            {'type': 'image_url', 'image_url': {'url': picture}}]},
            ])
        self.assertEqual(stage_messages(glm, instruction, payload, None)[1]['content'],
                         f'{instruction}\n\nInput data (JSON):\n{payload}')
        self.assertEqual(stage_messages(other, instruction, payload, None)[1]['content'], payload)

    def test_non_streaming_stage_uses_its_full_timeout(self):
        model = Profile('test', 'test', 'https://example.invalid/v1', 'test')
        with patch('connections.build_opener') as opener:
            opener.return_value.open.side_effect = TimeoutError
            with self.assertRaises(WorkbenchError):
                complete(model, [{'role': 'user', 'content': 'test'}], timeout=150)
            self.assertEqual(opener.return_value.open.call_args.kwargs['timeout'], 150)

    def test_visual_plan_final_review_asks_for_cad_checks_after_model_generation(self):
        module = 'cad_to_sw'
        model = Profile('test', 'test', 'https://example.invalid/v1', 'test')
        with patch('workflows.complete', return_value=stage_verdict(module, 'review')) as run:
            result = verify_stage(module, '重建与交付复核', model, 'default', 50, {'source': {'format': 'PHOTO'}}, {},
                                  STAGE_CHECKS[module]['review'], ['review'], {'drawing-photo'}, picture='fixture')
        self.assertEqual(result['status'], 'pass')
        instruction = run.call_args.args[1][0]['content']
        self.assertIn('本阶段通过后才会生成并重开原生零件', instruction)

    def test_model_context_stays_bounded_and_private_on_the_wire(self):
        private_path = r'C:\PrivateName\Assembly\Top.SLDASM'
        rows = [{'id': 'f1', 'space': 'Model', 'name': private_path, 'type': 'Feature'}]
        rows.extend({'id': f'f{i}', 'space': 'Model', 'name': '轮廓' * 500, 'type': 'Feature'}
                    for i in range(2, 650))
        source = {'source_sha256': 'privateDigest', 'configuration': '配置A', 'format': 'SLDASM',
                  'evidence': rows, 'assembly': {'summary': {'occurrence_count': 82}, 'findings': [],
                                               'dependencies': {private_path: 'privateDigest'},
                                               'definitions': [{'id': 'd1', 'kind': 'part', 'local_path': private_path}]}}
        self.assertLessEqual(len(context_json(safe_context(source)).encode('utf8')), MAX_CONTEXT_BYTES)
        captures = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                context = payload['messages'][-1]['content']
                captures.append(context)
                reply = {'summary': '候选方案', 'steps': [{'action': '复核配置', 'evidence_ids': ['f1']}], 'questions': []}
                wire = json.dumps({'choices': [{'message': {'content': json.dumps(reply)}, 'finish_reason': 'stop'}]}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(wire)))
                self.end_headers()
                self.wfile.write(wire)

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server, TemporaryDirectory() as tmp:
            server_thread = Thread(target=server.serve_forever, daemon=True)
            server_thread.start()
            try:
                profile = Profile('probe', 'mock', f'http://127.0.0.1:{server.server_port}/v1', 'mock')
                root = Path(tmp)
                with patch('workflows.read_source', return_value=source):
                    folder, result = run_task('sw_to_cad', root / 'source.SLDASM', root, '', None,
                                              {'plan': profile}, Event(), lambda *args: None)
                self.assertEqual(result['state'], 'planning_complete')
                stages = json.loads((folder / MANIFEST).read_text(encoding='utf-8'))['steps']
                self.assertEqual({step['id']: step['state'] for step in stages}['plan'], 'complete')
            finally:
                server.shutdown()
                server_thread.join()
        wire, = captures
        self.assertNotIn('PrivateName', wire)
        self.assertNotIn('privateDigest', wire)
        sent = json.loads(wire)['source']
        self.assertTrue(sent['context_truncated'])
        self.assertEqual(sent['assembly_summary']['occurrence_count'], 82)
        self.assertEqual(sent['evidence'][0]['id'], 'f1')

    def test_drawing_gateway_retries_free_text_with_inline_contract_and_validates_evidence(self):
        profile = Profile('mock', 'mock', 'https://api.buchuo.cloud/v1', 'glm-5.3-flash',
                          reasoning='compatible_xhigh')
        replies = ['## 模型理解\n返回的是普通文本',
                   '格式化结果如下：\n```JSON\n{"summary":"已取证","findings":[{"text":"可测","evidence_ids":["f7"]}],"questions":[]}\n```']
        reasons = []
        with patch('workflows.complete', side_effect=replies) as request:
            result, effort, _ = drawing_reply(
                profile, 'high', '只允许指定字段。', '{"source":{"evidence":[{"id":"f7"}]}}', None,
                lambda reply: checked_reply(reply, 'interpret', {'f7'}), lambda: None, reasons.append)
        self.assertEqual(result['findings'][0]['evidence_ids'], ['f7'])
        self.assertEqual(effort, 'low')
        self.assertEqual(len(reasons), 1)
        for call in request.call_args_list:
            message, = call.args[1]
            self.assertEqual(message['role'], 'user')
            self.assertIn('只允许指定字段。', message['content'])
            self.assertIn('"evidence":[{"id":"f7"}]', message['content'])
        self.assertIn('上一次返回未通过', request.call_args.args[1][0]['content'])

    def test_model_collaboration_draws_without_visual_review_option(self):
        profile = Profile('mock', 'mock', 'http://127.0.0.1:1/v1', 'mock')
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = Settings(root / 'settings.json')
            settings.profiles = [profile]
            source = root / 'part.SLDPRT'
            source.write_bytes(b'fixture')
            source_hash = fingerprint(source)
            folder = root / 'out' / 'task'
            native_folder = folder / 'native'
            native_folder.mkdir(parents=True)
            plan = {'stages': {}, 'source_sha256': source_hash, 'state': 'planning_complete',
                    'outputs': [], 'acceptance': {'verdict': 'needs_cad_verification'}, 'questions': []}
            native = {'state': 'drawing_review_only', 'cad_generated': True, 'cad_validation': 'verified_scope_only',
                      'verification': {'dwg': {'status': 'PASS'}}, 'coverage': 'geometry_review_only',
                      'acceptance': {'verdict': 'review_only'}, 'questions': [],
                      'outputs': [{'file': 'CAD产物/part.dwg'}]}
            with (patch('desktop_engine.user_settings', return_value=settings), patch('desktop_engine.emit'),
                  patch('desktop_engine.read_library', return_value={}),
                  patch('desktop_engine.run_task', return_value=(folder, plan)),
                  patch('desktop_engine.run_native', return_value=(native_folder, native)) as draw):
                job = run_job({'module': 'sw_to_cad', 'mode': 'models', 'sources': [str(source)],
                               'output': str(folder.parent), 'cancelFile': str(root / 'stop'),
                               'inference': {'modelId': profile.id}})
            self.assertEqual(job['status'], 'complete')
            self.assertTrue(draw.call_args.kwargs['live_preview'])
            self.assertEqual(draw.call_args.kwargs['expected_source_sha256'], source_hash)
            row, = job['results']
            self.assertEqual(row['state'], 'drawing_review_only')
            self.assertIn('native/CAD产物/part.dwg', row['files'])

    def test_cad_to_sw_verify_stage_retries_bad_json_format(self):
        profile = Profile('glm', 'GLM', 'https://api.buchuo.xyz/v1', 'glm-5.3-flash')
        replies = iter(['{"wrong_key": true}', stage_verdict('cad_to_sw', 'intake_review')])
        retried = []
        with patch('workflows.complete', side_effect=lambda *_a, **_k: next(replies)) as call:
            verdict = verify_stage('cad_to_sw', '图纸预检', profile, 'low', 50, {'source': {'format': 'DXF'}},
                                   {'summary': 'ok'}, STAGE_CHECKS['cad_to_sw']['intake_review'], ['intake_review'],
                                   {'e1'}, on_retry=retried.append)
        self.assertEqual(verdict['status'], 'pass')
        self.assertEqual(call.call_count, 2)
        self.assertEqual(len(retried), 1)
        self.assertIn('return_to 和 checks', retried[0])

    def test_verify_stage_normalizes_target_return_to_on_missing_evidence(self):
        profile = Profile('glm', 'GLM', 'https://api.buchuo.xyz/v1', 'glm-5.3-flash')
        reply = stage_verdict('cad_to_sw', 'intake_review', 'missing_evidence', 'intake_review')
        with patch('workflows.complete', return_value=reply):
            verdict = verify_stage('cad_to_sw', '图纸预检', profile, 'low', 50, {'source': {'format': 'PDF'}},
                                   {'summary': '印章页'}, STAGE_CHECKS['cad_to_sw']['intake_review'],
                                   ['intake_review'], {'pdf-page-57'})
        self.assertEqual(verdict['status'], 'missing_evidence')
        self.assertIsNone(verdict['return_to'])
        bad_pass = stage_verdict('cad_to_sw', 'intake_review', 'pass', 'intake_review')
        with patch('workflows.complete', return_value=bad_pass):
            with self.assertRaisesRegex(ModelReplyError, 'return_to'):
                verify_stage('cad_to_sw', '图纸预检', profile, 'low', 50, {'source': {'format': 'PDF'}},
                             {'summary': '通过'}, STAGE_CHECKS['cad_to_sw']['intake_review'],
                             ['intake_review'], {'pdf-page-57'})

    def test_chat_completion_retries_transient_429(self):
        from io import BytesIO
        from urllib.error import HTTPError
        from connections import chat_completion

        profile = Profile('glm', 'GLM', 'https://api.buchuo.xyz/v1', 'glm-5.4')
        payload = json.dumps({'choices': [{'message': {'content': 'OK'}, 'finish_reason': 'stop'}],
                              'model': 'glm-5.4'}).encode('utf-8')

        class OkResponse:
            headers = {'Content-Type': 'application/json'}
            def __enter__(self): return self
            def __exit__(self, *_a): return False
            def read(self, _n=-1): return payload

        err = HTTPError('https://api.buchuo.xyz/v1/chat/completions', 429, 'Too Many Requests',
                        {'Retry-After': '0'}, BytesIO(b''))
        with patch('connections.build_opener') as opener, patch('connections.time.sleep') as sleeper:
            opener.return_value.open.side_effect = [err, OkResponse()]
            res = chat_completion(profile, [{'role': 'user', 'content': 'hi'}], stream=False, timeout=30)
        self.assertEqual(res['content'], 'OK')
        self.assertEqual(opener.return_value.open.call_count, 2)
        sleeper.assert_called_once()
        err_stream = HTTPError('https://api.buchuo.xyz/v1/chat/completions', 429, 'Too Many Requests',
                               {}, BytesIO(b''))
        with patch('connections.build_opener') as opener, patch('connections.time.sleep') as sleeper:
            opener.return_value.open.side_effect = [err_stream]
            with self.assertRaisesRegex(WorkbenchError, '429'):
                chat_completion(profile, [{'role': 'user', 'content': 'hi'}], stream=True, timeout=30)
        sleeper.assert_not_called()

    def test_complete_streams_high_effort_on_buchuo_and_drawing_reply_falls_back_on_timeout(self):
        import http.client
        from connections import ModelTimeoutError, chat_completion

        ds = Profile('ds', 'DS', 'https://api.buchuo.xyz/v1', 'deepseek-v4.1-flash', reasoning='deepseek')
        with patch('connections.chat_completion', return_value={'content': 'OK', 'finish': 'stop'}) as call:
            self.assertEqual(complete(ds, [{'role': 'user', 'content': 'hi'}], timeout=150, effort='max'), 'OK')
            self.assertTrue(call.call_args.kwargs['stream'])
            self.assertTrue(call.call_args.kwargs['retry_transient'])

        payload = json.dumps({'choices': [{'message': {'content': 'OK'}, 'finish_reason': 'stop'}],
                              'model': 'deepseek-v4.1-flash'}).encode('utf-8')

        class OkResponse:
            headers = {'Content-Type': 'application/json'}
            def __enter__(self): return self
            def __exit__(self, *_a): return False
            def read(self, _n=-1): return payload

        with patch('connections.build_opener') as opener, patch('connections.time.sleep') as sleeper:
            opener.return_value.open.side_effect = [http.client.RemoteDisconnected('closed'), OkResponse()]
            res = chat_completion(ds, [{'role': 'user', 'content': 'hi'}], stream=True, timeout=60, retry_transient=True)
        self.assertEqual(res['content'], 'OK')
        sleeper.assert_called_once()

        retries = []
        valid_reply = context_json({'summary': '完成', 'findings': [], 'questions': []})
        with patch('workflows.complete', side_effect=[ModelTimeoutError('模型响应超时，请重试。'), valid_reply]) as call:
            res, actual, _ = drawing_reply(ds, 'max', '规则', '{}', None,
                                           lambda reply: checked_reply(reply, 'interpret', set()),
                                           lambda: None, retries.append)
        self.assertEqual(res['summary'], '完成')
        self.assertEqual(actual, 'low')
        self.assertEqual(call.call_count, 2)
        self.assertEqual(len(retries), 1)
        self.assertIn('超时', retries[0])

    def test_checked_reply_reports_exact_missing_and_extra_keys(self):
        with self.assertRaisesRegex(ModelReplyError, r'缺少字段.*pdf_geometry.*多出字段.*extra'):
            checked_reply(
                context_json({'summary': 'x', 'steps': [], 'questions': [], 'extra': 1}),
                'plan', set(), '草图与建模方案', pdf_page={'source_sha256': 'a', 'page': 1, 'evidence': [{'id': 'p1'}]},
            )
