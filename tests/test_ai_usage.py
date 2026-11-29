from __future__ import annotations

import asyncio
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

import admin_store
import ai_usage
import ai_usage_store
import auth
import case_store
import main
import student_api
import student_store
import batch_analysis
from providers.openai_provider import OpenAIAnalysisProvider
from providers.protocol import ProviderError
from test_student_homework import sample_report, PNG, UPLOAD
from test_batch_api import TEMPLATE, result, variants


class AIUsageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(patch.stopall)
        patch.object(case_store, 'DB_PATH', Path(self.temp.name) / 'usage.db').start()
        self.owner = auth.create_account('teacher_meter', 'teacher-test-pass', 'teacher')
        self.token = ai_usage.context.set(None)
        self.addCleanup(ai_usage.context.reset, self.token)
        self.period = admin_store.date_range(None, None)
        patch('asyncio.sleep', new_callable=AsyncMock).start()

    def provider(self, handler):
        return OpenAIAnalysisProvider(api_key='PRIVATE_KEY', endpoint='https://api.deepseek.com/chat/completions',
                                      model='deepseek-flash', transport=httpx.MockTransport(handler))

    def envelope(self, content='{}', usage=None):
        return {'choices': [{'message': {'content': content}, 'finish_reason': 'stop'}],
                'usage': usage if usage is not None else {'prompt_tokens': 1000, 'completion_tokens': 100,
                                                        'total_tokens': 1100, 'prompt_cache_hit_tokens': 200}}

    def scope(self, account_id=None):
        return ai_usage.scope(account_id=account_id or self.owner['id'], account_type='teacher', task_type='teacher_batch', task_id='job-1')

    def rows(self):
        return ai_usage_store.query(self.period, requests=True)['requests']

    async def test_retry_keeps_each_attempt_usage_and_no_content(self):
        responses = iter([httpx.Response(503), httpx.Response(200, json=self.envelope())])
        with self.scope():
            await self.provider(lambda _: next(responses))._request_json([{'role': 'user', 'content': 'PRIVATE_HOMEWORK'}], purpose='homework grading')
        rows = sorted(self.rows(), key=lambda row: row['attempt'])
        self.assertEqual([r['status'] for r in rows], ['failed', 'succeeded'])
        self.assertEqual(rows[0]['call_id'], rows[1]['call_id'])
        self.assertEqual(rows[0]['price_status'], 'missing_usage')
        self.assertIsNone(rows[0]['cost_min_nano'])
        self.assertEqual(rows[1]['cached_tokens'], 200)
        self.assertEqual(rows[1]['total_tokens'], 1100)
        self.assertEqual((rows[1]['cost_min_nano'], rows[1]['cost_max_nano']), (1_204_000, 2_408_000))
        self.assertEqual(rows[1]['account_id'], self.owner['id'])
        self.assertEqual(rows[1]['task_id'], 'job-1')
        with closing(ai_usage._connect()) as conn:
            persisted = '\n'.join(conn.iterdump())
        self.assertNotIn('PRIVATE_HOMEWORK', persisted)
        self.assertNotIn('PRIVATE_KEY', persisted)
        summary = ai_usage_store.query(self.period)['summary']
        self.assertEqual((summary['calls'], summary['retries'], summary['unpriced_calls']), (2, 1, 1))

    async def test_invalid_model_content_still_records_returned_tokens(self):
        with self.scope(), self.assertRaises(ProviderError):
            await self.provider(lambda _: httpx.Response(200, json=self.envelope('not-json')))._request_json([], purpose='batch report')
        row = self.rows()[0]
        self.assertEqual(row['status'], 'failed')
        self.assertEqual(row['total_tokens'], 1100)
        self.assertEqual(row['price_status'], 'estimated')

    async def test_missing_invalid_and_zero_usage_are_distinct(self):
        responses = iter([self.envelope(usage={}), self.envelope(usage={'prompt_tokens': True, 'completion_tokens': -1}),
                          self.envelope(usage={'prompt_tokens': 0, 'completion_tokens': 0})])
        with self.scope():
            provider = self.provider(lambda _: httpx.Response(200, json=next(responses)))
            for _ in range(3):
                await provider._request_json([], purpose='homework template')
        summary = ai_usage_store.query(self.period)['summary']
        self.assertEqual((summary['calls'], summary['missing_tokens'], summary['priced_calls']), (3, 2, 1))
        self.assertEqual(summary['cost_max_nano'], 0)

    async def test_all_missing_usage_stays_unknown_and_cache_miss_can_supply_hit_count(self):
        with self.scope():
            await self.provider(lambda _: httpx.Response(200, json=self.envelope(usage={})))._request_json([], purpose='batch report')
        self.assertIsNone(ai_usage_store.query(self.period)['models'][0]['total_tokens'])
        usage = {'prompt_tokens': 1000, 'completion_tokens': 100, 'prompt_cache_miss_tokens': 800}
        with self.scope():
            await self.provider(lambda _: httpx.Response(200, json=self.envelope(usage=usage)))._request_json([], purpose='batch report')
        self.assertEqual(self.rows()[0]['cached_tokens'], 200)

    async def test_student_background_uses_owner_and_only_retries_missing_images(self):
        student = auth.create_account('student_meter', 'student-test-pass', 'student')
        image_attempts = 0
        def handler(request):
            nonlocal image_attempts
            if request.url.path.endswith('/images/generations'):
                image_attempts += 1
                return httpx.Response(502) if image_attempts == 1 else httpx.Response(200, json={'data': [{'b64_json': PNG}], 'usage': {'generated_images': 1}})
            return httpx.Response(200, json=self.envelope(json.dumps(sample_report())))
        provider = self.provider(handler)
        provider.image_api_key = 'PRIVATE_KEY'
        provider.image_endpoint = 'https://api.tu-zi.com/v1/images/generations'
        provider.volcengine_api_key = ''
        with patch.object(student_api, '_provider', return_value=provider):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://localhost') as client:
                await client.post('/api/auth/login', json={'username': 'student_meter', 'password': 'student-test-pass'})
                response = await client.post('/api/student/homework', json={'meta': {'grade': '六年级'}, 'files': [{'url': UPLOAD}]})
                self.assertEqual(response.status_code, 202, response.text)
                work_id = response.json()['id']
                self.assertEqual((await student_store.get(work_id))['status'], 'illustration_failed')
                response = await client.post(f'/api/student/homework/{work_id}/retry-illustrations')
                self.assertEqual(response.status_code, 202, response.text)
                self.assertEqual((await student_store.get(work_id))['status'], 'ready')
        rows = self.rows()
        self.assertEqual(len(rows), 3)
        self.assertEqual({row['account_id'] for row in rows}, {student['id']})
        self.assertEqual({row['task_id'] for row in rows}, {work_id})
        self.assertEqual({row['task_type'] for row in rows}, {'student_homework'})
        self.assertIsNone(ai_usage.context.get())

    async def test_teacher_template_grading_and_finalization_share_task_owner(self):
        outputs = iter([{'template': TEMPLATE}, {'results': [result('unused')]}])
        job_item_id = None
        def handler(request):
            prompt = json.loads(request.content)['messages'][0]['content']
            if isinstance(prompt, str):
                # Tier and suggestion calls run concurrently; answer by prompt, not order.
                payload = ({'teaching_suggestions': ['复盘计算步骤']} if '教学建议' in prompt else {'questions': variants(TEMPLATE, 'A')})
                return httpx.Response(200, json=self.envelope(json.dumps(payload)))
            payload = next(outputs)
            if 'results' in payload:
                payload['results'][0]['id'] = job_item_id
            return httpx.Response(200, json=self.envelope(json.dumps(payload)))
        with patch.object(batch_analysis, '_provider', return_value=self.provider(handler)):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://localhost') as client:
                await client.post('/api/auth/login', json={'username': 'teacher_meter', 'password': 'teacher-test-pass'})
                created = await client.post('/api/analysis-jobs', json={'meta': {'grade': '六年级', 'class_name': '六年一班'}, 'files': [{'name': 'one.png'}]})
                self.assertEqual(created.status_code, 201, created.text)
                job = created.json()
                job_item_id = job['items'][0]['id']
                graded = await client.post(f"/api/analysis-jobs/{job['id']}/batch", json={'items': [{'id': job_item_id, 'url': UPLOAD}]})
                self.assertEqual(graded.json()['items'][0]['status'], 'valid', graded.text)
                finalized = await client.post(f"/api/analysis-jobs/{job['id']}/finalize")
                self.assertEqual(finalized.json()['status'], 'completed', finalized.text)
                await client.post(f"/api/analysis-jobs/{job['id']}/finalize")
        rows = self.rows()
        self.assertEqual(len(rows), 6)
        self.assertEqual({row['account_id'] for row in rows}, {self.owner['id']})
        self.assertEqual({row['task_id'] for row in rows}, {job['id']})
        self.assertEqual({row['purpose'] for row in rows}, {'homework template', 'homework grading', 'batch tier A',
                                                            'batch tier B', 'batch tier C', 'batch suggestions'})

    async def test_teacher_illustration_is_attributed_to_case_and_owner(self):
        provider = self.provider(lambda _: httpx.Response(200, json={'data': [{'b64_json': PNG}]}))
        provider.image_api_key = 'PRIVATE_KEY'
        provider.image_endpoint = 'https://api.tu-zi.com/v1/images/generations'
        with patch.object(main, '_openai_provider', return_value=provider):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://localhost') as client:
                await client.post('/api/auth/login', json={'username': 'teacher_meter', 'password': 'teacher-test-pass'})
                case = (await client.post('/api/cases/demo')).json()
                response = await client.post(f"/api/cases/{case['id']}/questions/A/0/illustration", json={})
                self.assertEqual(response.status_code, 200, response.text)
        row = self.rows()[0]
        self.assertEqual(row['account_id'], self.owner['id'])
        self.assertEqual(row['task_id'], case['id'])
        self.assertEqual(row['task_type'], 'teacher_illustration')
        self.assertEqual(row['image_count'], 1)

    async def test_image_fallback_records_two_providers(self):
        def handler(request):
            return httpx.Response(502) if request.url.host == 'api.tu-zi.com' else httpx.Response(200, json={
                'data': [{'url': 'https://images.example/result.png'}], 'usage': {'output_tokens': 400, 'total_tokens': 400}})
        provider = self.provider(handler)
        provider.image_api_key = 'PRIVATE_KEY'
        provider.image_endpoint = 'https://api.tu-zi.com/v1/images/generations'
        provider.volcengine_api_key = 'PRIVATE_FALLBACK_KEY'
        with self.scope():
            await provider.generate_image('PRIVATE_PROMPT')
        rows = sorted(self.rows(), key=lambda row: row['attempt'])
        self.assertEqual([r['provider'] for r in rows], ['tuzi', 'volcengine'])
        self.assertEqual(rows[0]['call_id'], rows[1]['call_id'])
        self.assertIsNone(rows[0]['cost_min_nano'])
        self.assertEqual(rows[1]['image_count'], 1)
        self.assertEqual(rows[1]['cost_min_nano'], 220_000_000)

    async def test_cancel_and_startup_recovery_keep_unknown_spend(self):
        entered = asyncio.Event()
        async def handler(request):
            entered.set()
            await asyncio.Event().wait()
        with self.scope():
            task = asyncio.create_task(self.provider(handler)._request_json([], purpose='student homework'))
        await entered.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.rows()[0]['status'], 'cancelled')
        with self.scope():
            record = ai_usage.Attempt(endpoint='https://api.deepseek.com/chat/completions', model='deepseek-flash',
                                      kind='analysis', purpose='homework grading', call_id='crash-call', attempt=1)
            record.begin()
        ai_usage.initialize()
        recovered = next(row for row in self.rows() if row['call_id'] == 'crash-call')
        self.assertEqual(recovered['status'], 'interrupted')
        self.assertIsNone(recovered['cost_min_nano'])

    async def test_parallel_account_context_isolation_and_scope_reset(self):
        second = auth.create_account('teacher_second', 'teacher-test-pass', 'teacher')
        async def run(account):
            with self.scope(account['id']):
                await self.provider(lambda _: httpx.Response(200, json=self.envelope()))._request_json([], purpose='batch report')
        await asyncio.gather(run(self.owner), run(second))
        self.assertIsNone(ai_usage.context.get())
        self.assertEqual({row['account_id'] for row in self.rows()}, {second['id'], self.owner['id']})
        self.assertEqual(ai_usage_store.query(self.period, account_id=second['id'])['summary']['calls'], 1)

    async def test_unknown_channel_is_not_priced_as_official_model(self):
        provider = self.provider(lambda _: httpx.Response(200, json=self.envelope()))
        provider.endpoint = 'https://gateway.example/chat/completions'
        with self.scope():
            await provider._request_json([], purpose='student analysis')
        self.assertEqual(self.rows()[0]['price_status'], 'unpriced')
        self.assertEqual(self.rows()[0]['total_tokens'], 1100)

    async def test_failed_ledger_start_prevents_paid_request(self):
        handler = unittest.mock.Mock(return_value=httpx.Response(200, json=self.envelope()))
        provider = self.provider(handler)
        with self.scope(), patch.object(ai_usage.Attempt, 'begin', side_effect=sqlite3.OperationalError('disk')), self.assertRaises(ProviderError):
            await provider._request_json([], purpose='batch report')
        provider.image_api_key = 'PRIVATE_KEY'
        provider.volcengine_api_key = 'PRIVATE_FALLBACK_KEY'
        with self.scope(), patch.object(ai_usage.Attempt, 'begin', side_effect=sqlite3.OperationalError('disk')) as begin, self.assertRaises(ProviderError):
            await provider.generate_image('PRIVATE_PROMPT')
        self.assertEqual(begin.call_count, 1)
        handler.assert_not_called()

    async def test_admin_api_boundaries_paging_and_date_timezone(self):
        auth.create_account('admin_meter', 'admin-test-pass', 'admin')
        with self.scope():
            await self.provider(lambda _: httpx.Response(200, json=self.envelope()))._request_json([], purpose='batch report')
        with closing(ai_usage._connect()) as conn, conn:
            conn.execute("UPDATE ai_usage SET started_at='2026-11-09T16:00:00+00:00'")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://localhost') as client:
            for path in ('/api/admin/ai-usage', '/api/admin/ai-usage/requests'):
                self.assertEqual((await client.get(path)).status_code, 401)
            await client.post('/api/auth/login', json={'username': 'teacher_meter', 'password': 'teacher-test-pass'})
            self.assertEqual((await client.get('/api/admin/ai-usage')).status_code, 403)
            await client.post('/api/auth/login', json={'username': 'admin_meter', 'password': 'admin-test-pass'})
            response = await client.get('/api/admin/ai-usage', params={'from': '2026-11-10', 'to': '2026-11-10'})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.headers['cache-control'], 'no-store')
            self.assertEqual(response.json()['summary']['calls'], 1)
            self.assertEqual(response.json()['daily'][0]['day'], '2026-11-10')
            response = await client.get('/api/admin/ai-usage', params={'from': '2026-11-09', 'to': '2026-11-09'})
            self.assertEqual(response.json()['summary']['calls'], 0)
            self.assertIsNone(response.json()['summary']['cost_min_nano'])
            response = await client.get('/api/admin/ai-usage/requests', params={'from': '2026-11-10', 'to': '2026-11-10', 'page': 2, 'page_size': 1})
            self.assertEqual(response.json()['requests'], [])
            self.assertEqual(response.json()['total'], 1)
            self.assertEqual((await client.get('/api/admin/ai-usage', params={'from': '2020-01-01', 'to': '2026-11-10'})).status_code, 400)
            self.assertEqual((await client.get('/api/admin/ai-usage', params={'account_id': 'unknown'})).status_code, 404)


if __name__ == '__main__':
    unittest.main()
