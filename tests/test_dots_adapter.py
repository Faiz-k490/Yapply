import asyncio
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import dots_adapter as d


class DotsAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        d.worker.yapply.initialize(self.root)
        self.adapter = d.DotsAdapter(self.root)
        self.adapter.store.enqueue({
            'schema_version': 1, 'slug': 'synthetic-job', 'url': 'https://example.test/apply',
            'fields': [{'label': 'Name', 'kind': 'text', 'value': 'Synthetic Person', 'source': 'fixture'}],
        })

    def tearDown(self):
        self.adapter.close()
        self.temp.cleanup()

    def launch(self):
        with mock.patch.object(d.subprocess, 'Popen') as popen:
            popen.return_value.pid = 123456
            result = self.adapter.start('synthetic-job')
            return result, popen.call_args

    def test_fixed_argv_launch_receipt_contains_no_answers(self):
        result, call = self.launch()
        self.assertEqual(result['state'], 'launched')
        self.assertEqual(call.args[0][0], sys.executable)
        self.assertIn('_run', call.args[0])
        self.assertNotIn('shell', call.kwargs)
        self.assertTrue(call.kwargs['start_new_session'])
        self.assertNotIn('Synthetic Person', json.dumps(result))

    def test_repeat_start_of_live_job_does_not_spawn_again(self):
        first, _ = self.launch()
        with mock.patch.object(d, 'alive', return_value=True), mock.patch.object(d.subprocess, 'Popen') as popen:
            second = self.adapter.start('synthetic-job')
            self.assertEqual(second['run_id'], first['run_id'])
            popen.assert_not_called()
            with self.assertRaisesRegex(d.worker.WorkerError, 'Another application'):
                self.adapter.start('different-job')

    def test_invalid_plan_does_not_spawn(self):
        with mock.patch.object(d.subprocess, 'Popen') as popen:
            with self.assertRaises(d.worker.WorkerError):
                self.adapter.start('unknown-job')
            popen.assert_not_called()

    def test_dead_process_is_not_reported_running(self):
        first, _ = self.launch()
        with mock.patch.object(d, 'alive', return_value=False):
            self.assertEqual(self.adapter.status(first['run_id'])['state'], 'interrupted')

    def test_stale_live_process_is_unknown_and_never_automatically_restarted(self):
        first, _ = self.launch()
        directory = self.adapter.run_dir(first['run_id'])
        d.worker.yapply.write_json(directory / 'heartbeat.json', {'at': time.time() - 60})
        with mock.patch.object(d, 'alive', return_value=True), mock.patch.object(d.subprocess, 'Popen') as popen:
            self.assertEqual(self.adapter.status()['state'], 'unknown')
            self.assertEqual(self.adapter.start('synthetic-job')['state'], 'unknown')
            popen.assert_not_called()

    def test_child_writes_final_receipt_and_status_reads_it(self):
        first, _ = self.launch()
        async def execute(*args, **kwargs):
            await asyncio.sleep(0)
            return {'slug': 'synthetic-job', 'state': 'ready_for_review', 'verified': 1}
        with mock.patch.object(d.worker, 'execute', side_effect=execute):
            asyncio.run(self.adapter.run_child(first['run_id']))
        result = self.adapter.status(first['run_id'])
        self.assertEqual(result['state'], 'ready_for_review')
        self.assertEqual(result['run_id'], first['run_id'])
        self.assertIn('finished_at', result)

    def test_child_failure_preserves_compact_error_without_private_details(self):
        first, _ = self.launch()
        async def execute(*args, **kwargs):
            raise RuntimeError('private browser URL and answer')
        with mock.patch.object(d.worker, 'execute', side_effect=execute):
            asyncio.run(self.adapter.run_child(first['run_id']))
        result = self.adapter.status()
        self.assertEqual(result['state'], 'blocked')
        self.assertEqual(result['error'], 'RuntimeError')
        self.assertNotIn('private browser', json.dumps(result))

    def test_handoff_does_not_leak_answers_or_claim_connection(self):
        handoff = self.adapter.handoff('synthetic-job')
        self.assertFalse(handoff['connection_verified'])
        self.assertFalse(handoff['submits'])
        self.assertNotIn('Synthetic Person', json.dumps(handoff))
        self.assertEqual(handoff['start_argv'][-2:], ['start', 'synthetic-job'])

    def test_run_id_cannot_escape_workspace(self):
        for run_id in ('../../outside', '', None):
            with self.assertRaises(d.worker.WorkerError):
                self.adapter.run_dir(run_id)

    def test_quick_job_returns_result_without_another_model_turn(self):
        states = [{'state': 'running'}, {'state': 'ready_for_review', 'verified': 7}]
        with mock.patch.object(self.adapter, 'status', side_effect=states), mock.patch.object(d.time, 'sleep') as sleep:
            result = self.adapter.wait('test-run', 15)
        self.assertEqual(result['verified'], 7)
        sleep.assert_called_once()

    def test_result_wait_is_bounded_and_does_not_restart(self):
        with mock.patch.object(self.adapter, 'status', return_value={'state': 'running'}), mock.patch.object(d.time, 'sleep') as sleep:
            result = self.adapter.wait('test-run', 0)
        self.assertEqual(result['state'], 'running')
        sleep.assert_not_called()
        with self.assertRaises(d.worker.WorkerError):
            self.adapter.wait('test-run', 31)

    def test_completed_job_returns_immediately(self):
        with mock.patch.object(self.adapter, 'status', return_value={'state': 'blocked'}), mock.patch.object(d.time, 'sleep') as sleep:
            self.assertEqual(self.adapter.wait('test-run')['state'], 'blocked')
        sleep.assert_not_called()


if __name__ == '__main__':
    unittest.main()
