import math, json, tempfile, unittest
from pathlib import Path
from engine import Engine
from server import Store

def samples(duration=85):
    rows=[]
    # 0-8 stationary, 8-18 flat walking; stairs with two-second landings, then elevator down.
    def height(t):
        if t<18:return 0
        if t<28:return (t-18)*.35
        if t<30:return 3.5
        if t<40:return 3.5+(t-30)*.35
        if t<50:return 7
        if t<57:return 7-(t-50)
        return 0
    for i in range(duration*100):
        t=i/100;walk=8<=t<45
        v=2.3*math.sin(2*math.pi*1.8*t) if walk else 0
        rows.append(dict(name='motion',time=1700000000000000000+int(i*10000000),values=dict(acc_x=0,acc_y=0,acc_z=v,grav_x=0,grav_y=0,grav_z=9.81)))
        if i%8==0:
            p=1010*(1-height(t)/44330)**(1/.19029495718363465)
            rows.append(dict(name='barometer',time=1700000000000000000+int(i*10000000),values=dict(pressure_hpa=p)))
    return rows

class Tests(unittest.TestCase):
    def test_causal_chunk_invariance_and_states(self):
        rows=samples();full=Engine().feed(rows);e=Engine();chunked=[]
        for i in range(0,len(rows),113):chunked+=e.feed(rows[i:i+113])
        self.assertEqual(full,chunked)
        prefix=Engine().feed([x for x in rows if x['time']<=1700000035000000000])
        self.assertEqual(prefix,full[:len(prefix)])
        def at(t):return min(full,key=lambda x:abs(x['time_s']-t))
        self.assertEqual(at(6)['floor'],1);self.assertEqual(at(15)['activity_id'],1)
        self.assertEqual(at(25)['activity_id'],2);self.assertEqual(at(30)['activity_id'],2)
        self.assertEqual(at(46)['floor'],3);self.assertEqual(at(55)['activity_id'],4)
        self.assertEqual(at(65)['floor'],1);self.assertEqual(at(70)['activity_id'],0)
    def test_idempotency_restart_and_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/'live.db';s=Store(db);rows=samples(15)
            a=dict(sessionId='test',deviceId='phone',batchId=1,payload=rows[:700])
            b=dict(a,batchId=2,payload=rows[700:])
            s.accept(a);s.accept(a);s.accept(b);state=s.state()['history'];s.db.close()
            s=Store(db);self.assertEqual(state,s.state()['history']);s.accept(b)
            self.assertEqual(state,s.state()['history'])
            e=s.engine(s.state()['key']);self.assertEqual(e.seq,state[-1]['seq'])
            with self.assertRaises((ValueError,KeyError)):s.accept(dict(b,batchId=3,payload=[dict(name='motion',time=9,values={})]))
            tail=[x for x in samples(20) if x['time']>rows[-1]['time']]
            s.accept(dict(a,batchId=4,payload=tail))
            self.assertEqual(s.state()['history'],Engine().feed(rows+tail))
            s.db.close()
    def test_initial_handling_then_still(self):
        rows=samples(18)
        for row in rows:
            t=(row['time']-1700000000000000000)/1e9
            if row['name']=='motion':
                row['values']['acc_z']=4*math.sin(9*t) if t<5 else 0
            else:row['values']['pressure_hpa']=1010+(.3*math.sin(t*3) if t<5 else 0)
        out=Engine().feed(rows)
        initialized=next(r for r in out if r['quality']=='ok')
        self.assertGreaterEqual(initialized['time_s'],8)
        self.assertLessEqual(initialized['time_s'],10)
        self.assertEqual(out[-1]['floor'],1)

    def test_gap(self):
        rows=[x for x in samples(25) if not(1700000012000000000<x['time']<1700000015000000000)]
        out=Engine().feed(rows);self.assertTrue(any(x['quality']=='sensor_gap' for x in out))
        self.assertEqual(out[-1]['quality'],'ok')
    def test_calibration_never_moves_to_later_floor(self):
        rows=samples(12)
        for row in rows:
            if row['name']=='barometer':row['values']['pressure_hpa']-=((row['time']-1700000000000000000)/1e9)*.1
        out=Engine().feed(rows);self.assertEqual(out[-1]['quality'],'calibrating')

if __name__=='__main__':unittest.main()
