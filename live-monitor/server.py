"""Persistent LAN receiver + causal inference + browser dashboard (Python 3.10+)."""
import argparse, hashlib, json, sqlite3, threading, time
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from engine import Engine

ROOT=Path(__file__).resolve().parent

class Store:
    def __init__(self,path,landing_hold=3.):
        self.db=sqlite3.connect(path,check_same_thread=False);self.db.execute('PRAGMA journal_mode=WAL')
        self.db.executescript('''CREATE TABLE IF NOT EXISTS sessions(key TEXT PRIMARY KEY, session TEXT, device TEXT, meta TEXT, received REAL, queued INTEGER);
        CREATE TABLE IF NOT EXISTS batches(key TEXT,batch INTEGER,body TEXT,PRIMARY KEY(key,batch));
        CREATE TABLE IF NOT EXISTS results(key TEXT,seq INTEGER,body TEXT,PRIMARY KEY(key,seq));''')
        self.db.execute('CREATE TABLE IF NOT EXISTS settings(name TEXT PRIMARY KEY,value TEXT)')
        signature=json.dumps({'engine':1,'landing_hold':landing_hold},sort_keys=True)
        previous=self.db.execute("SELECT value FROM settings WHERE name='algorithm'").fetchone()
        if previous and previous[0]!=signature:raise ValueError('Algorithm settings changed. Use a new --data directory to avoid mixing results.')
        self.db.execute("INSERT OR IGNORE INTO settings VALUES('algorithm',?)",(signature,));self.db.commit()
        self.lock=threading.RLock();self.engines=OrderedDict();self.hold=landing_hold
    def engine(self,key):
        if key not in self.engines:
            e=Engine(self.hold)
            for (body,) in self.db.execute('SELECT body FROM batches WHERE key=? ORDER BY batch',(key,)):
                e.feed(json.loads(body)['payload'])
            self.engines[key]=e
            if len(self.engines)>8:self.engines.popitem(last=False)
        self.engines.move_to_end(key);return self.engines[key]
    def accept(self,p):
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
                return dict(ok=True,session=sid,duplicate=True)
            last=self.db.execute('SELECT MAX(batch) FROM batches WHERE key=?',(key,)).fetchone()[0]
            if last is not None and batch<last:raise ValueError('Out-of-order batch: send oldest pending batch first')
            engine=self.engine(key)
            try:
                results=engine.feed(rows)
                with self.db:
                    self.db.execute('INSERT INTO sessions VALUES(?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET received=excluded.received,queued=excluded.queued',
                                    (key,sid,device,json.dumps(p.get('meta',{})),time.time(),queued))
                    self.db.execute('INSERT INTO batches VALUES(?,?,?)',(key,batch,body))
                    self.db.executemany('INSERT INTO results VALUES(?,?,?)',[(key,r['seq'],json.dumps(r,ensure_ascii=False,allow_nan=False)) for r in results])
            except Exception:
                self.engines.pop(key,None);raise
            return dict(ok=True,session=sid,outputs=len(results))
    def state(self,key=None):
        with self.lock:
            sessions=[dict(key=r[0],name=r[1],received=r[2]) for r in self.db.execute('SELECT key,session,received FROM sessions ORDER BY received DESC LIMIT 100')]
            if not sessions:return dict(sessions=[],history=[],latest=None)
            key=key or sessions[0]['key']
            row=self.db.execute('SELECT received,queued FROM sessions WHERE key=?',(key,)).fetchone()
            if row is None:raise ValueError('Session not found')
            history=[json.loads(r[0]) for r in self.db.execute('SELECT body FROM results WHERE key=? ORDER BY seq DESC LIMIT 1200',(key,))][::-1]
            latest=history[-1] if history else None
            e=self.engines.get(key);sensor_gap=bool(e and (e.last_m is None or e.last_b is None or abs(e.last_m-e.last_b)>1))
            return dict(sessions=sessions,key=key,history=history,latest=latest,age_seconds=max(0,time.time()-row[0]),queued_batches=row[1],sensor_gap=sensor_gap)

class Handler(BaseHTTPRequestHandler):
    def log_message(self,fmt,*args):
        if not self.path.startswith('/api/state'):super().log_message(fmt,*args)
    def reply(self,status,data,kind='application/json; charset=utf-8'):
        body=json.dumps(data,ensure_ascii=False,allow_nan=False).encode() if isinstance(data,dict) else data
        self.send_response(status);self.send_header('Content-Type',kind);self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','no-store');self.end_headers();self.wfile.write(body)
    def do_GET(self):
        u=urlparse(self.path)
        if u.path=='/':return self.reply(200,(ROOT/'dashboard.html').read_bytes(),'text/html; charset=utf-8')
        if u.path=='/health':return self.reply(200,dict(ok=True))
        if u.path=='/api/state':
            try:return self.reply(200,self.server.store.state(parse_qs(u.query).get('session',[None])[0]))
            except ValueError as e:return self.reply(404,dict(error=str(e)))
        return self.reply(404,dict(error='Not found'))
    def do_POST(self):
        if self.path!='/app':return self.reply(404,dict(error='Use /app'))
        try:
            n=int(self.headers.get('Content-Length','0'))
            if n<=0 or n>5*1024*1024:return self.reply(413,dict(error='Invalid body size'))
            self.connection.settimeout(15)
            raw=self.rfile.read(n)
            if len(raw)!=n:raise ValueError('Incomplete body')
            p=json.loads(raw,parse_constant=lambda x:(_ for _ in ()).throw(ValueError('Non-finite number')))
            reply=self.server.store.accept(p)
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
    print(f'노트북 대시보드: http://127.0.0.1:{args.port}\n휴대폰 주소: http://노트북IPv4:{args.port}/app\n1층에서 시작 후 3초 이상 정지하세요. 종료: Ctrl+C',flush=True)
    try:http.serve_forever()
    except KeyboardInterrupt:pass
    finally:http.server_close();http.store.db.close()
