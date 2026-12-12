import csv,io,json,tempfile,time,threading,unittest,urllib.request,urllib.error,zipfile
from pathlib import Path
from annotations import Conflict,LABELS
from server import Store,make_server
from test_live import samples

class AnnotationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'live.db';self.s=Store(self.path)
        self.rows=samples(20);self.payload=dict(sessionId='../same:name',deviceId='phone',batchId=1,payload=self.rows,queuedBatches=1)
        self.s.accept(self.payload);self.key=self.s.state()['key'];self.a=self.s.annotations;self.d=self.a.get(self.key)
    def tearDown(self):self.s.db.close();self.tmp.cleanup()
    def change(self,op,**kw):
        self.d=self.a.change(dict(key=self.key,revision=self.d['revision'],op=op,**kw));return self.d
    def test_csv_precision_export_and_restart(self):
        stamp=str(self.rows[0]['time']+123456789)
        self.change('add',time=stamp,label='walk',source='manual')
        folder=Path(self.d['folder']);self.assertEqual(folder.parent,self.a.root)
        self.assertEqual(list(csv.reader(io.StringIO((folder/'label.csv').read_text()))),[['time','label'],[stamp,'walk']])
        self.s.accept(self.payload)  # duplicate upload must not duplicate exported data
        archive=self.a.export(self.key)
        with zipfile.ZipFile(archive) as z:
            data=list(csv.DictReader(io.StringIO(z.read(folder.name+'/motion.csv').decode())))
            self.assertEqual(len(data),2000);self.assertEqual(data[0]['time'],str(self.rows[0]['time']))
            self.assertEqual(z.read(folder.name+'/label.csv').decode().splitlines()[0],'time,label')
        (folder/'label.csv').unlink();self.s.db.close();self.s=Store(self.path);self.a=self.s.annotations
        self.d=self.a.get(self.key);self.assertEqual(self.d['events'][0]['time'],stamp);self.assertTrue((folder/'label.csv').exists())
    def test_edit_conflict_undo_and_bounds(self):
        first=int(self.d['first_ns']);self.change('add',time=str(first+10**9),label='idle');eid=self.d['events'][0]['id']
        self.change('add',time=str(first+5*10**9),label='stairs_up')
        with self.assertRaises(Conflict):self.a.change(dict(key=self.key,revision=0,op='delete',id=eid))
        with self.assertRaises(ValueError):self.change('move',id=eid,time=str(first+6*10**9))
        with self.assertRaises(ValueError):self.change('shift',seconds=-2)
        self.change('move',id=eid,time=str(first+2*10**9));self.change('review',reviewed=True)
        self.change('relabel',id=eid,label='walk');self.assertFalse(self.d['reviewed'])
        self.change('undo');self.assertTrue(self.d['reviewed']);self.assertEqual(self.d['events'][0]['label'],'idle')
        self.change('undo');self.assertFalse(self.d['reviewed'])
        self.change('undo');self.assertEqual(self.d['events'][0]['time'],str(first+10**9))
        self.change('shift',seconds=.1);self.assertEqual(self.d['events'][0]['time'],str(first+1100000000))
        self.change('offset',milliseconds=750);self.assertEqual(self.d['phone_offset_ms'],750)
        self.assertEqual(self.d['events'][0]['time'],str(first+1100000000))
    def test_live_clock_not_last_sensor_and_future_receipt(self):
        # Delayed sensor arrival must not change the time of the user's actual press.
        now=time.time_ns();self.change('add',time=str(now),label='elevator_up',source='live',sync={'rtt_ms':12})
        self.assertEqual(self.d['events'][0]['time'],str(now))
        with self.assertRaises(ValueError):self.change('add',time=str(now),label='invalid')
        with self.assertRaises(ValueError):self.change('move',id=self.d['events'][0]['id'],time=str(now))
    def test_pending_export_and_review_extension(self):
        first=int(self.d['first_ns'])
        self.change('add',time=str(first+10**9),label='idle')
        self.change('review',reviewed=True)
        self.assertTrue(self.d['reviewed'])
        tail=[r for r in samples(22) if r['time']>self.rows[-1]['time']]
        self.s.accept(dict(self.payload,batchId=2,payload=tail))
        self.d=self.a.get(self.key);self.assertFalse(self.d['reviewed'])
        self.change('add',time=str(time.time_ns()),label='walk',source='live')
        with self.assertRaises(ValueError):self.a.export(self.key)
        with self.assertRaises(ValueError):self.change('review',reviewed=True)

    def test_old_bounds_backfill_session_isolation_chart(self):
        with self.s.db:self.s.db.execute('DELETE FROM annotation_bounds')
        tail=[r for r in samples(25) if r['time']>self.rows[-1]['time']]
        self.s.accept(dict(self.payload,batchId=2,payload=tail))
        d=self.a.get(self.key);self.assertEqual(d['first_ns'],str(self.rows[0]['time']));self.assertEqual(d['last_ns'],str(tail[-1]['time']))
        chart=self.a.chart(self.key);self.assertTrue(chart['points']);self.assertLessEqual(len(chart['points']),6001)
        self.change('add',time=str(self.rows[0]['time']),label='idle')
        self.s.accept(dict(self.payload,deviceId='second-phone'));keys=[s['key'] for s in self.s.state()['sessions']]
        other=next(k for k in keys if k!=self.key);self.assertEqual(self.a.get(other)['events'],[]);self.assertNotEqual(self.a.folder(other),self.a.folder(self.key))

class AnnotationHTTP(unittest.TestCase):
    def test_routes(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=make_server('127.0.0.1',0,Path(tmp)/'db');th=threading.Thread(target=s.serve_forever,daemon=True);th.start();url='http://127.0.0.1:'+str(s.server_port)
            def req(path,body=None):
                r=urllib.request.Request(url+path,json.dumps(body).encode() if body else None,{'Content-Type':'application/json'})
                return urllib.request.urlopen(r)
            try:
                rows=samples(10)
                with req('/app',dict(sessionId='test',deviceId='phone',batchId=1,payload=rows)) as r:json.load(r)
                with req('/api/state') as r:key=json.load(r)['key']
                with req('/api/clock') as r:
                    clock=json.load(r);self.assertLessEqual(int(clock['received_ns']),int(clock['sent_ns']))
                with req('/api/annotations?session='+key) as r:d=json.load(r)
                payload=dict(key=key,revision=d['revision'],op='add',time=d['first_ns'],label='idle')
                with req('/api/annotations',payload) as r:self.assertEqual(json.load(r)['events'][0]['label'],'idle')
                with self.assertRaises(urllib.error.HTTPError) as e:req('/api/annotations',payload)
                self.assertEqual(e.exception.code,409)
                with req('/api/labels.csv?session='+key) as r:self.assertTrue(r.read().startswith(b'time,label\r\n'))
                with req('/api/export?session='+key) as r:
                    with zipfile.ZipFile(io.BytesIO(r.read())) as z:self.assertEqual(len(z.namelist()),5)
                with req('/api/annotation-chart?session='+key) as r:self.assertTrue(json.load(r)['points'])
                with req('/annotation.js') as r:self.assertIn(b'BigInt',r.read())
            finally:s.shutdown();s.server_close();th.join();s.store.db.close()
if __name__=='__main__':unittest.main()
