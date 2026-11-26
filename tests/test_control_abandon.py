import fcntl
import json
import time
import unittest

import test_execution_control as fixtures
import execution_control as control


class AbandonTests(unittest.TestCase):
    setUp = fixtures.ControlTests.setUp
    tearDown = fixtures.ControlTests.tearDown
    execute = fixtures.ControlTests.execute

    def stale(self):
        command = self.execute()
        with self.c.db:
            self.c.db.execute('UPDATE commands SET heartbeat=? WHERE id=?', (time.time()-301,command))
        return command

    def test_stale_abandon_preserves_receipts_and_pauses(self):
        command = self.stale()
        before = self.q.db.execute('SELECT * FROM batch_items').fetchall()
        self.assertEqual(self.c.abandon(command, 'Offline worker inspected')['state'],'abandoned')
        self.assertTrue(self.c.binding()['paused'])
        self.assertEqual(before,self.q.db.execute('SELECT * FROM batch_items').fetchall())
        event = json.loads(self.c.db.execute('SELECT event FROM control_events ORDER BY id DESC LIMIT 1').fetchone()[0])
        self.assertEqual(event['reason'],'Offline worker inspected')
        with self.assertRaises(control.worker.WorkerError):
            self.c.gate(command,self.thread,'job-0')
        with self.assertRaises(control.worker.WorkerError):
            self.c.abandon(command,'repeat')

    def test_fresh_and_prepared_commands_cannot_be_abandoned(self):
        d = self.c.request('probe','prepared')
        with self.assertRaises(control.worker.WorkerError):self.c.abandon(d['id'],'not started')
        self.c.accept(d['id'],self.thread)
        with self.assertRaises(control.worker.WorkerError):self.c.abandon(d['id'],'still alive')
        self.assertEqual(self.c.get(d['id'])['state'],'running')

    def test_either_execution_lock_blocks_abandonment(self):
        command = self.stale()
        for name in ('batch.lock','worker.lock'):
            with (self.c.base/name).open('a') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                with self.assertRaisesRegex(control.worker.WorkerError,'lock is held'):
                    self.c.abandon(command,'stale but owned')
        self.assertEqual(self.c.get(command)['state'],'outcome_uncertain')

    def test_reason_required(self):
        with self.assertRaises(control.worker.WorkerError):self.c.abandon(self.stale(),' ')
