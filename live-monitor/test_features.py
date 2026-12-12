import json,math,sqlite3,tempfile,time,unittest
from pathlib import Path
from engine import Engine
from engine_legacy import Engine as Legacy
from server import Store
from test_live import samples

class Features(unittest.TestCase):
    def oriented(self):
        rows=samples(70)
        def heading(t):
            if t<28:return 0.
            if t<29.5:return (t-28)*math.pi/1.5
            if t<40:return math.pi
            if t<41.2:return math.pi+(t-40)*math.pi/2/1.2
            return 1.5*math.pi
        for r in rows:
            if r['name']!='motion':continue
            t=(r['time']-1700000000000000000)/1e9;phi=math.pi/2-heading(t);v=r['values']
            v.update(quat_w=math.cos(phi/2),quat_x=0,quat_y=0,quat_z=math.sin(phi/2),gyro_x=0,gyro_y=0,
                     gyro_z=-(heading(t+.001)-heading(t))/.001,mag_x=0,mag_y=30,mag_z=30,mag_accuracy=2)
        return rows
    def test_direction_exit_and_uturn(self):
        result=Engine().feed(self.oriented())
        self.assertTrue(any(r.get('direction_exit') and 40<=r['time_s']<=44 for r in result))
        self.assertFalse(any(r.get('direction_exit') for r in result if 28<=r['time_s']<=31))
        at=lambda t:min(result,key=lambda r:abs(r['time_s']-t))
        self.assertEqual(at(30)['activity_id'],2)
        self.assertEqual(at(44)['activity_id'],1)
    def test_optional_bad_orientation(self):
        rows=self.oriented()
        for r in rows:
            if r['name']=='motion':r['values']['quat_w']=None;r['values']['mag_accuracy']=-1
        out=Engine().feed(rows)
        self.assertEqual(out[-1]['quality'],'ok')
        self.assertFalse(any(r.get('direction_exit') for r in out))
    def test_fast_latency(self):
        rows=samples();old=Legacy().feed(rows);new=Engine().feed(rows)
        for start,label in [(8,1),(18,2),(50,4)]:
            first=lambda out:next(r['time_s'] for r in out if r['time_s']>=start and r['activity_id']==label)
            self.assertLess(first(new),first(old))
    def test_old_database_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'live.db';s=Store(path);p=dict(sessionId='old',deviceId='phone',batchId=1,payload=samples(15))
            s.accept(p);key=s.state()['key']
            with s.db:
                s.db.execute("INSERT OR REPLACE INTO settings VALUES('algorithm',?)",(json.dumps({'engine':1,'landing_hold':3.}),))
                s.db.execute('INSERT INTO results VALUES(?,?,?)',(key,1,'legacy-result-kept'))
                s.db.execute('DELETE FROM results_fast')
            before=s.db.execute('SELECT * FROM batches').fetchall();s.db.close()
            s=Store(path);new=s.state();self.assertEqual(new['latest']['algorithm_version'],2)
            self.assertEqual(before,s.db.execute('SELECT * FROM batches').fetchall())
            self.assertEqual(s.db.execute('SELECT body FROM results').fetchone()[0],'legacy-result-kept')
            old_arrival=s.db.execute('SELECT arrived FROM diagnostics').fetchone()[0]
            completed=s.db.execute('SELECT completed FROM diagnostics').fetchone()[0]
            time.sleep(.01);s.accept(p)
            self.assertGreater(s.db.execute('SELECT arrived FROM diagnostics').fetchone()[0],old_arrival)
            self.assertEqual(s.db.execute('SELECT completed FROM diagnostics').fetchone()[0],completed)
            s.db.close()

if __name__=='__main__':unittest.main()
