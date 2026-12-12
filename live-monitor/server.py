"""Persistent LAN receiver + causal inference + browser dashboard (Python 3.10+)."""
import argparse, hashlib, json, sqlite3, threading, time
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from engine import Engine, VERSION
from annotations import Annotations, Conflict
from experiment import inference_rows

ROOT=Path(__file__).resolve().parent

class Store:
    def __init__(self,path,landing_hold=3.):
        self.db=sqlite3.connect(path,check_same_thread=False);self.db.execute('PRAGMA journal_mode=WAL')
        self.db.executescript('''CREATE TABLE IF NOT EXISTS sessions(key TEXT PRIMARY KEY, session TEXT, device TEXT, meta TEXT, received REAL, queued INTEGER);
        CREATE TABLE IF NOT EXISTS batches(key TEXT,batch INTEGER,body TEXT,PRIMARY KEY(key,batch));
        CREATE TABLE IF NOT EXISTS results(key TEXT,seq INTEGER,body TEXT,PRIMARY KEY(key,seq));''')
        self.db.execute('CREATE TABLE IF NOT EXISTS settings(name TEXT PRIMARY KEY,value TEXT)')
        # Keep v1 raw batches/results/settings intact. Derived v2 results have a separate profile.
        self.profile=json.dumps({'engine':VERSION,'landing_hold':landing_hold},sort_keys=True)
        self.db.execute('CREATE TABLE IF NOT EXISTS results_fast(key TEXT,profile TEXT,seq INTEGER,body TEXT,PRIMARY KEY(key,profile,seq))')
        self.db.execute('CREATE TABLE IF NOT EXISTS diagnostics(key TEXT PRIMARY KEY,arrived REAL,completed REAL,processing_ms REAL,duplicate INTEGER)')
        self.db.commit()
        self.lock=threading.RLock();self.engines=OrderedDict();self.hold=landing_hold
        self.annotations=Annotations(self,path)
    def engine(self,key):
        if key not in self.engines:
            e=Engine(self.hold)
            # Rebuild once on first view/continuation; never mix v1 results with v2 states.
            with self.db:
                self.db.execute('DELETE FROM results_fast WHERE key=? AND profile=?',(key,self.profile))
                for (body,) in self.db.execute('SELECT body FROM batches WHERE key=? ORDER BY batch',(key,)):
                    sensor_rows=inference_rows(json.loads(body)['payload'])
                    result=e.feed(sensor_rows) if sensor_rows else []
                    self.db.executemany('INSERT INTO results_fast VALUES(?,?,?,?)',[(key,self.profile,r['seq'],json.dumps(r,ensure_ascii=False,allow_nan=False)) for r in result])
            self.engines[key]=e
            if len(self.engines)>8:self.engines.popitem(last=False)
        self.engines.move_to_end(key);return self.engines[key]
    def accept(self,p,arrived=None):
        arrived=time.time() if arrived is None else arrived
        started=time.perf_counter()
        if not isinstance(p,dict):raise ValueError('Expected object')
        sid=p.get('sessionId');device=p.get('deviceId');batch=p.get('batchId');rows=p.get('payload')
        if not isinstance(sid,str) or not 1<=len(sid)<=200 or not isinstance(device,str) or not 1<=len(device)<=200:raise ValueError('sessionId/deviceId required')
        if type(batch) is not int or batch<=0 or not isinstance(rows,list) or not 1<=len(rows)<=10000:raise ValueError('Invalid batch')
        queued=p.get('queuedBatches',0)
        if type(queued) is not int or queued<0:raise ValueError('Invalid queuedBatches')
        key=hashlib.sha256((device+'\0'+sid).encode()).hexdigest()[:24]
        body=json.dumps(p,ensure_ascii=False,allow_nan=False,separators=(',',':'))
        with self.lock:
            old=self.db.execute('SELECT body FROM batches WHERE key=? AND batch=?',(key,batch)).fetchone()
            if old:
                oldp=json.loads(old[0])
                if oldp['payload']!=rows:raise ValueError('Batch ID reused with different data')
                with self.db:
                    self.db.execute('INSERT INTO diagnostics VALUES(?,?,NULL,?,1) ON CONFLICT(key) DO UPDATE SET arrived=excluded.arrived,processing_ms=excluded.processing_ms,duplicate=1',(key,arrived,(time.perf_counter()-started)*1000))
                    self.db.execute('UPDATE sessions SET queued=? WHERE key=?',(queued,key))
                return dict(ok=True,session=sid,duplicate=True)
            last=self.db.execute('SELECT MAX(batch) FROM batches WHERE key=?',(key,)).fetchone()[0]
            if last is not None and batch<last:raise ValueError('Out-of-order batch: send oldest pending batch first')
            sensor_rows=inference_rows(rows)
            engine=self.engine(key)
            try:
                results=engine.feed(sensor_rows) if sensor_rows else []
                with self.db:
                    self.db.execute('INSERT INTO sessions VALUES(?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET received=excluded.received,queued=excluded.queued',
                                    (key,sid,device,json.dumps(p.get('meta',{})),time.time(),queued))
                    self.db.execute('INSERT INTO batches VALUES(?,?,?)',(key,batch,body))
                    self.db.executemany('INSERT INTO results_fast VALUES(?,?,?,?)',[(key,self.profile,r['seq'],json.dumps(r,ensure_ascii=False,allow_nan=False)) for r in results])
            except Exception:
                self.engines.pop(key,None);raise
            if sensor_rows:
                if self.db.execute('SELECT 1 FROM annotation_bounds WHERE key=?',(key,)).fetchone():
                    self.annotations.observe(key,sensor_rows)
                else:
                    self.annotations.bounds(key)
            elapsed=(time.perf_counter()-started)*1000
            with self.db:
                self.db.execute('INSERT INTO diagnostics VALUES(?,?,?,?,0) ON CONFLICT(key) DO UPDATE SET arrived=excluded.arrived,completed=excluded.completed,processing_ms=excluded.processing_ms,duplicate=0',(key,arrived,time.time(),elapsed))
            return dict(ok=True,session=sid,outputs=len(results),processing_ms=round(elapsed,2))
    def state(self,key=None):
        with self.lock:
            sessions=[dict(key=r[0],name=r[1],received=r[2]) for r in self.db.execute('SELECT key,session,received FROM sessions ORDER BY received DESC LIMIT 100')]
            if not sessions:return dict(sessions=[],history=[],latest=None)
            key=key or sessions[0]['key']
            row=self.db.execute('SELECT received,queued FROM sessions WHERE key=?',(key,)).fetchone()
            if row is None:raise ValueError('Session not found')
            # Existing recordings can be selected without uploading them again.
            if not self.db.execute('SELECT 1 FROM results_fast WHERE key=? AND profile=? LIMIT 1',(key,self.profile)).fetchone():self.engine(key)
            history=[json.loads(r[0]) for r in self.db.execute('SELECT body FROM results_fast WHERE key=? AND profile=? ORDER BY seq DESC LIMIT 2400',(key,self.profile))][::-1]
            latest=history[-1] if history else None
            e=self.engines.get(key);sensor_gap=bool(e and (e.last_m is None or e.last_b is None or abs(e.last_m-e.last_b)>1))
            diag=self.db.execute('SELECT arrived,completed,processing_ms,duplicate FROM diagnostics WHERE key=?',(key,)).fetchone()
            now=time.time();arrival=diag[0] if diag else row[0]
            return dict(sessions=sessions,key=key,history=history,latest=latest,age_seconds=max(0,now-arrival),
                        progress_age_seconds=max(0,now-(diag[1] if diag and diag[1] is not None else row[0])),queued_batches=row[1],sensor_gap=sensor_gap,
                        processing_ms=round(diag[2],2) if diag else None,last_request_duplicate=bool(diag and diag[3]),algorithm_version=VERSION)

class Handler(BaseHTTPRequestHandler):
    def log_message(self,fmt,*args):
        if not self.path.startswith('/api/state'):super().log_message(fmt,*args)
    def reply(self,status,data,kind='application/json; charset=utf-8'):
        body=json.dumps(data,ensure_ascii=False,allow_nan=False).encode() if isinstance(data,dict) else data
        self.send_response(status);self.send_header('Content-Type',kind);self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','no-store');self.end_headers();self.wfile.write(body)
    def do_GET(self):
        received_ns=time.time_ns()
        u=urlparse(self.path)
        if u.path=='/':return self.reply(200,(ROOT/'dashboard.html').read_bytes(),'text/html; charset=utf-8')
        if u.path=='/sync':return self.reply(200,(ROOT/'sync.html').read_bytes(),'text/html; charset=utf-8')
        if u.path=='/annotation.js':return self.reply(200,(ROOT/'annotation.js').read_bytes(),'text/javascript; charset=utf-8')
        if u.path=='/api/clock':return self.reply(200,dict(received_ns=str(received_ns),sent_ns=str(time.time_ns())))
        if u.path in ('/api/annotations','/api/annotation-chart','/api/labels.csv','/api/export'):
            key=parse_qs(u.query).get('session',[None])[0]
            try:
                a=self.server.store.annotations
                if u.path=='/api/annotations':return self.reply(200,a.get(key))
                if u.path=='/api/annotation-chart':return self.reply(200,a.chart(key))
                if u.path=='/api/labels.csv':
                    from annotations import label_csv
                    return self.reply(200,label_csv(a.get(key)['events']).encode(),'text/csv; charset=utf-8')
                archive=a.export(key)
                with open(archive,'rb') as f:
                    self.send_response(200);self.send_header('Content-Type','application/zip');self.send_header('Content-Disposition','attachment; filename=recording-labelled.zip');self.send_header('Content-Length',str(archive.stat().st_size));self.end_headers()
                    import shutil
                    shutil.copyfileobj(f,self.wfile)
                return
            except (ValueError,TypeError) as e:return self.reply(400,dict(error=str(e)))
            except OSError as e:return self.reply(500,dict(error='파일 저장 실패: '+str(e)))
        if u.path=='/health':return self.reply(200,dict(ok=True))
        if u.path=='/api/state':
            try:return self.reply(200,self.server.store.state(parse_qs(u.query).get('session',[None])[0]))
            except ValueError as e:return self.reply(404,dict(error=str(e)))
        return self.reply(404,dict(error='Not found'))
    def do_POST(self):
        if self.path not in ('/app','/api/annotations'):return self.reply(404,dict(error='Not found'))
        arrived=time.time()
        try:
            n=int(self.headers.get('Content-Length','0'))
            if n<=0 or n>5*1024*1024:return self.reply(413,dict(error='Invalid body size'))
            self.connection.settimeout(15)
            raw=self.rfile.read(n)
            if len(raw)!=n:raise ValueError('Incomplete body')
            p=json.loads(raw,parse_constant=lambda x:(_ for _ in ()).throw(ValueError('Non-finite number')))
            reply=self.server.store.annotations.change(p) if self.path=='/api/annotations' else self.server.store.accept(p,arrived)
        except Conflict as e:return self.reply(409,dict(error=str(e)))
        except (ValueError,KeyError,TypeError,OverflowError) as e:return self.reply(400,dict(error=str(e)))
        except Exception as e:
            print('Storage/inference failure:',repr(e),flush=True)
            return self.reply(500,dict(error='Storage/inference failed; batch not acknowledged'))
        self.reply(200,reply)

def make_server(host,port,path,hold=3.):
    http=ThreadingHTTPServer((host,port),Handler);http.daemon_threads=True;http.store=Store(path,hold);return http

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--host',default='0.0.0.0');p.add_argument('--port',type=int,default=8000)
    p.add_argument('--data',type=Path,default=ROOT/'data');p.add_argument('--landing-hold',type=float,default=3.)
    args=p.parse_args()
    if not 0<=args.landing_hold<=6:p.error('--landing-hold must be between 0 and 6 seconds')
    args.data.mkdir(parents=True,exist_ok=True)
    http=make_server(args.host,args.port,args.data/'live.sqlite3',args.landing_hold)
    print(f'노트북 대시보드: http://127.0.0.1:{args.port}\n휴대폰 주소: http://노트북IPv4:{args.port}/app\n1층에서 시작하세요. 주머니에 넣은 뒤 안정된 3초가 확보되면 자동으로 기준을 설정합니다. 종료: Ctrl+C',flush=True)
    try:http.serve_forever()
    except KeyboardInterrupt:pass
    finally:http.server_close();http.store.db.close()
