import csv
import io
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

from experiment import FEATURE_FIELDS
from server import Store
from test_live import samples


class ExperimentTest(unittest.TestCase):
    def test_round_trip_keeps_inference_and_labels_independent(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / 'live.sqlite3')
            try:
                now = time.time_ns()
                rows = samples(10)
                for sample in rows:
                    sample['time'] += now - 5_000_000_000 - 1700000000000000000
                stamp = str(now)
                features = [
                    dict(name=name, time=now, values=(
                        dict(ap=0, rssi=None, frequency=None) if name == 'wifi'
                        else dict.fromkeys(columns, -25.0)
                    ))
                    for name, columns in FEATURE_FIELDS.items()
                ]
                batch = dict(sessionId='elevator-test', deviceId='phone', batchId=1)
                store.accept(dict(batch, payload=features))
                store.accept(dict(batch, batchId=2, payload=rows + features))
                key = store.state()['key']
                initial = store.state()['history']
                store.accept(dict(batch, batchId=3, payload=[
                    dict(name='wifi', time=now+1, values=dict(ap=1, rssi=-68, frequency=5180))
                ]))
                self.assertEqual(store.state()['history'], initial)
                annotations = store.annotations
                doc = annotations.change(dict(key=key, revision=0, op='add', label='idle',
                                              time=str(rows[0]['time'])))
                for event in ('boarded', 'door_closed', 'exited'):
                    doc = annotations.change(dict(key=key, revision=doc['revision'], op='mark_event',
                                                  event=event, time=stamp))
                self.assertEqual(len(doc['events']), 1)
                moved = str(now+1234567)
                doc = annotations.change(dict(key=key, revision=doc['revision'], op='move_marker',
                                              id=doc['markers'][-1]['id'], time=moved))
                def change(op, **args):
                    return annotations.change(dict(key=key, revision=doc['revision'], op=op, **args))
                with self.assertRaises(ValueError):
                    change('sync_phone', milliseconds=800, rtt_ms=101)
                doc = change('sync_phone', milliseconds=800, rtt_ms=8)
                self.assertTrue(doc['phone_clock_verified'])
                doc = change('floor', floor=2, time=stamp)
                doc = change('mark_event', event='landing', time=moved)
                doc = change('shift', seconds=0.1)
                self.assertEqual(int(doc['markers'][0]['time']), now+100000000)
                doc = change('undo')
                archive = annotations.export(key)
                with zipfile.ZipFile(archive) as z:
                    def read(name):
                        base = next(n for n in z.namelist() if n.endswith('/'+name+'.csv'))
                        return list(csv.reader(io.StringIO(z.read(base).decode())))
                    self.assertEqual(read('event'), [['time','event'], [stamp,'boarded'],
                                     [stamp,'door_closed'], [moved,'exited'], [moved,'landing']])
                    self.assertEqual(read('floor'), [['time','floor'], [stamp,'2']])
                    self.assertEqual(read('label'), [['time','label'], [str(rows[0]['time']),'idle']])
                    self.assertEqual(read('wifi')[-2:], [[stamp,'0','',''],[str(now+1),'1','-68','5180']])
                    self.assertEqual(read('echo')[0], ['time']+FEATURE_FIELDS['echo'])
                    self.assertEqual(read('sound')[0], ['time']+FEATURE_FIELDS['sound'])
                    self.assertEqual(read('motion')[1][0], str(rows[0]['time']))
                store.engines.clear()
                self.assertIsNotNone(store.engine(key).origin)
                invalid = dict(name='wifi', time=now, values=dict(ap=1, rssi=-40, frequency=2400, bssid='private'))
                with self.assertRaises(ValueError):
                    store.accept(dict(batch, batchId=4, payload=[invalid]))
            finally:
                store.db.close()
