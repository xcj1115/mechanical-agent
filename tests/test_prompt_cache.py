from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from PIL import Image

import api_wire
import connections
from connections import Profile, normalize_usage
import pdf_sheet_index
import prompt_cache
import shaft_photo


class PromptCacheTests(unittest.TestCase):
    def setUp(self):
        prompt_cache.clear_warmup_cache()

    def tearDown(self):
        prompt_cache.clear_warmup_cache()
        os.environ.pop('MECH_AGENT_PREFIX_CACHE', None)

    def test_should_use_prefix_cache_policy(self):
        local = Profile('p1', 'Local', 'http://127.0.0.1:8000/v1', 'mock')
        remote = Profile('p2', 'Remote', 'https://api.buchuo.cloud/v1', 'glm-5.3-flash')
        self.assertFalse(prompt_cache.should_use_prefix_cache(local))
        self.assertTrue(prompt_cache.should_use_prefix_cache(remote))
        # Monkeypatched function disables prefix cache so legacy mocks stay intact.
        self.assertFalse(prompt_cache.should_use_prefix_cache(remote, complete_fn=lambda *a, **k: '{}'))
        os.environ['MECH_AGENT_PREFIX_CACHE'] = '0'
        self.assertFalse(prompt_cache.should_use_prefix_cache(remote))
        os.environ['MECH_AGENT_PREFIX_CACHE'] = '1'
        self.assertTrue(prompt_cache.should_use_prefix_cache(local))

    def test_anthropic_and_responses_wire_cache_controls(self):
        msgs = [
            {'role': 'system', 'content': 'Shared engineering rules.'},
            {'role': 'user', 'content': [
                {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,AAAA'}},
                {'type': 'text', 'text': 'Stage 1'},
            ]},
            {'role': 'assistant', 'content': '{"ok": true}'},
            {'role': 'user', 'content': 'Stage 2'},
        ]
        # Anthropic cache_control + beta header
        hdrs = api_wire.auth_headers('anthropic', 'sk-ant', prompt_caching=True)
        self.assertEqual(hdrs['anthropic-beta'], 'prompt-caching-2024-07-31')
        ant = api_wire.build_payload(
            'anthropic', 'claude-sonnet-4', msgs, stream=False, effort='default', kind='anthropic',
            max_tokens=1024, openai_params={}, budgets={'anthropic': connections.ANTHROPIC_BUDGET, 'gemini': connections.GEMINI_BUDGET},
            cache_control=True,
        )
        self.assertIsInstance(ant['system'], list)
        self.assertEqual(ant['system'][0]['cache_control'], {'type': 'ephemeral'})
        # First user message marked ephemeral for image+anchor caching
        self.assertEqual(ant['messages'][0]['content'][-1]['cache_control'], {'type': 'ephemeral'})

        # OpenAI Responses prompt_cache_key + image-first
        resp = api_wire.build_payload(
            'openai-responses', 'gpt-5', msgs, stream=False, effort='default', kind='openai',
            max_tokens=1024, openai_params={}, budgets={'anthropic': connections.ANTHROPIC_BUDGET, 'gemini': connections.GEMINI_BUDGET},
            cache_key='mech-agent-test-key',
        )
        self.assertEqual(resp['prompt_cache_key'], 'mech-agent-test-key')
        self.assertEqual(resp['input'][0]['content'][0]['type'], 'input_image')

    def test_usage_normalization_captures_all_provider_cache_fields(self):
        self.assertEqual(
            normalize_usage({'prompt_tokens': 2000, 'completion_tokens': 100, 'prompt_tokens_details': {'cached_tokens': 1850}})['cached'],
            1850,
        )
        self.assertEqual(
            normalize_usage({'input_tokens': 2000, 'output_tokens': 100, 'input_tokens_details': {'cached_tokens': 1700}})['cached'],
            1700,
        )
        self.assertEqual(
            normalize_usage({'prompt_tokens': 2000, 'completion_tokens': 100, 'prompt_cache_hit_tokens': 1920})['cached'],
            1920,
        )
        ant_flat = api_wire.usage_fields({'input_tokens': 100, 'cache_read_input_tokens': 1900, 'output_tokens': 50})
        self.assertEqual(normalize_usage(ant_flat)['cached'], 1900)
        self.assertEqual(normalize_usage(ant_flat)['input'], 2000)

    def test_warmup_deduplicates_across_concurrent_threads(self):
        prof = Profile('p-buchuo', 'GLM', 'https://api.buchuo.cloud/v1', 'glm-5.3-flash')
        calls = []

        def fake_chat(profile, messages, **_kwargs):
            calls.append(messages)
            return {'content': 'OK', 'reasoning': '', 'tool_calls': [], 'usage': {'input': 2000, 'cached': 0}, 'finish': 'stop', 'model': profile.model}

        results = []
        with patch.object(connections, 'chat_completion', side_effect=fake_chat):
            threads = [threading.Thread(target=lambda: results.append(prompt_cache.ensure_prefix_warmed(prof))) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

        self.assertEqual(len(calls), 1)
        self.assertEqual(len(results), 4)
        for prefix in results:
            self.assertEqual([m['role'] for m in prefix], ['user', 'assistant'])
            self.assertEqual(prefix[1]['content'], 'OK')

    def test_prefix_session_append_only_and_visual_json_retry_preservation(self):
        os.environ['MECH_AGENT_PREFIX_CACHE'] = '1'
        prof = Profile('p-buchuo', 'GLM', 'https://api.buchuo.cloud/v1', 'glm-5.3-flash')
        sent_transcripts = []

        replies = iter([
            {'content': 'OK', 'finish': 'stop', 'usage': {'input': 2000, 'cached': 0}, 'model': 'glm-5.3-flash'},
            {'content': '{"bad": 1}', 'finish': 'stop', 'usage': {'input': 3300, 'cached': 3200}, 'model': 'glm-5.3-flash'},
            {'content': '{"od": 24, "id": 13}', 'finish': 'stop', 'usage': {'input': 3400, 'cached': 3328}, 'model': 'glm-5.3-flash'},
        ])

        def fake_chat(profile, messages, **_kwargs):
            sent_transcripts.append(json.loads(json.dumps(messages)))
            return next(replies)

        sess = prompt_cache.PrefixSession(
            module='cad_to_sw',
            source_anchor='{"source":"ring.pdf"}',
            picture_url='data:image/jpeg;base64,FULLPAGE',
            full_page_size=(800, 600),
        )
        # Simulate Turn 1 (intake_review) already committed on sess
        with patch.object(connections, 'chat_completion', side_effect=fake_chat), \
             patch.object(shaft_photo, 'chat_completion', side_effect=fake_chat):
            m1, u1 = sess.build_turn_messages(prof, 'Stage 1 intake')
            # First message of user turn must be image_url!
            self.assertEqual(u1['content'][0]['type'], 'image_url')
            sess.commit_turn(prof, u1, '{"summary":"垫圈"}')

            img = Image.new('RGB', (800, 600), 'white')

            def validator(obj):
                if 'od' not in obj:
                    raise connections.WorkbenchError('缺少 od 字段')
                return obj

            with prompt_cache.session_scope(sess):
                checked, meta = shaft_photo.visual_json(
                    img, 'Extract ring dims', prof, [], threading.Event(), validator, tries=3,
                )

        self.assertEqual(checked, {'od': 24, 'id': 13})
        # sent_transcripts: [0]=warmup, [1]=visual_json attempt 1, [2]=visual_json retry
        self.assertEqual(len(sent_transcripts), 3)
        # Attempt 1 reused the anchored full-page image without resending it!
        self.assertIsInstance(sent_transcripts[1][-1]['content'], str)
        # Attempt 2 is strictly append-only over Attempt 1!
        self.assertEqual(sent_transcripts[2][:len(sent_transcripts[1])], sent_transcripts[1])
        self.assertEqual(sent_transcripts[2][-2]['role'], 'assistant')
        self.assertEqual(sent_transcripts[2][-1]['role'], 'user')

    def test_pdf_sheet_index_local_hash_cache(self):
        prof = Profile('p-vis', 'Vision', 'http://127.0.0.1:9999/v1', 'mock-vision', meta=json.dumps({'vision': True}))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / 'sheet1.pdf'
            pdf.write_bytes(b'%PDF-1.4 fake content')
            save_to = root / '图纸索引.json'
            calls = []

            def fake_read(_path, page):
                return {'page': page, 'page_count': 1}, b'\xff\xd8\xff\xd9'

            def fake_chat(_prof, _msgs, **_kw):
                calls.append(1)
                return {
                    'content': json.dumps({
                        'sheet_type': 'part_drawing', 'item_no': '9', 'drawing_no': 'WJ-09',
                        'title': '垫圈', 'scale': '1:1', 'summary': '平垫圈', 'bom': [], 'assembly_relations': [],
                    }),
                    'finish': 'stop', 'usage': {'input': 1000, 'cached': 0}, 'model': 'mock-vision',
                }

            with patch.object(pdf_sheet_index, 'read_pdf_page', side_effect=fake_read), \
                 patch.object(pdf_sheet_index, 'chat_completion', side_effect=fake_chat):
                first = pdf_sheet_index.index_split_sheets([(pdf, 1)], prof, save_to=save_to, force=False)
                self.assertEqual(len(calls), 1)
                self.assertTrue(first['ok'])

                # Second call with same unchanged file -> 100% local cache hit, 0 API calls!
                second = pdf_sheet_index.index_split_sheets([(pdf, 1)], prof, save_to=save_to, force=False)
                self.assertEqual(len(calls), 1)
                self.assertEqual(second['cache_stats']['local_hits'], 1)
                self.assertTrue(second['sheets'][0]['cached_local'])

                # Force=True bypasses local cache and calls API again
                third = pdf_sheet_index.index_split_sheets([(pdf, 1)], prof, save_to=save_to, force=True)
                self.assertEqual(len(calls), 2)
                self.assertEqual(third['cache_stats']['local_hits'], 0)


if __name__ == '__main__':
    unittest.main()
