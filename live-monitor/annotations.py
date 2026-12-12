"""Human change-point labels. Integer epoch nanoseconds stay strings in JSON."""
import csv, io, json, math, os, re, time, uuid, zipfile
from pathlib import Path
from experiment import EVENT_NAMES, FEATURE_FIELDS

LABELS = ('idle','walk','stairs_up','stairs_down','elevator_up','elevator_down')
MOTION = 'acc_x acc_y acc_z grav_x grav_y grav_z gyro_x gyro_y gyro_z mag_x mag_y mag_z mag_accuracy quat_w quat_x quat_y quat_z'.split()
class Conflict(ValueError): pass

def atomic(path, content):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix(path.suffix+'.tmp')
    try:
        with open(tmp,'w',encoding='utf-8',newline='') as f:
            f.write(content);f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        if tmp.exists():tmp.unlink()

def label_csv(events):
    f=io.StringIO(newline='');w=csv.writer(f);w.writerow(['time','label'])
    for e in events:w.writerow([e['time'],e['label']])
    return f.getvalue()

def event_csv(markers, field='event'):
    f = io.StringIO(newline='')
    writer = csv.writer(f)
    writer.writerow(['time', field])
    writer.writerows((m['time'], m[field]) for m in markers)
    return f.getvalue()


class Annotations:
    def __init__(self,store,path):
        self.s=store;self.db=store.db;self.root=Path(path).resolve().parent/'recordings';self.disk_versions={}
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS annotation_bounds(key TEXT PRIMARY KEY, first_ns INTEGER,last_ns INTEGER);
        CREATE TABLE IF NOT EXISTS annotations(key TEXT PRIMARY KEY, revision INTEGER, body TEXT);
        CREATE TABLE IF NOT EXISTS annotation_undo(key TEXT, revision INTEGER, body TEXT, PRIMARY KEY(key,revision));
        ''');self.db.commit()
    def observe(self,key,rows):
        ts=[r['time'] for r in rows if isinstance(r,dict) and r.get('name') in ('motion','barometer') and type(r.get('time')) is int and 0<r['time']<9223372036854775807]
        if ts:
            with self.db:self.db.execute('INSERT INTO annotation_bounds VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET first_ns=MIN(first_ns,excluded.first_ns),last_ns=MAX(last_ns,excluded.last_ns)',(key,min(ts),max(ts)))
    def session(self,key):
        r=self.db.execute('SELECT session,device,meta FROM sessions WHERE key=?',(key,)).fetchone()
        if not r:raise ValueError('측정을 먼저 선택하세요.')
        return r
    def bounds(self,key):
        self.session(key)
        r=self.db.execute('SELECT first_ns,last_ns FROM annotation_bounds WHERE key=?',(key,)).fetchone()
        if not r:
            for (body,) in self.db.execute('SELECT body FROM batches WHERE key=? ORDER BY batch',(key,)).fetchall():self.observe(key,json.loads(body)['payload'])
            r=self.db.execute('SELECT first_ns,last_ns FROM annotation_bounds WHERE key=?',(key,)).fetchone()
        if not r:raise ValueError('센서 시간 정보가 없습니다.')
        return r
    def folder(self,key):
        name=re.sub(r'[^\w.\-+]+','_',self.session(key)[0],flags=re.UNICODE).strip('._')[:90] or 'session'
        return self.root/(name+'_'+key[:8])
    def load(self,key):
        self.session(key)
        r=self.db.execute('SELECT revision,body FROM annotations WHERE key=?',(key,)).fetchone()
        if not r:return 0,dict(events=[],markers=[],phone_offset_ms=0,reviewed=False)
        doc=json.loads(r[1]);doc.setdefault('markers',[]);bounds=self.db.execute('SELECT last_ns FROM annotation_bounds WHERE key=?',(key,)).fetchone()
        if doc.get('reviewed') and bounds and bounds[0]>int(doc.get('reviewed_until_ns','0')):doc['reviewed']=False
        return r[0],doc
    def persist_files(self,key,rev,doc):
        folder=self.folder(key)
        atomic(folder/'label.csv',label_csv(doc['events']))
        for field in ('event', 'floor'):
            path = folder / (field + '.csv')
            rows = [m for m in doc.get('markers', []) if field in m]
            if rows or path.exists():
                atomic(path, event_csv(rows, field))
        meta=dict(doc,revision=rev,session_key=key,time_unit='unix_epoch_nanoseconds',
                  semantics='each label holds until next change; before first is unlabelled; last ends at final sensor sample',
                  clock_note='phone_offset_ms = phone minus server, applied at live entry only',
                  sensor_files='use dashboard export to snapshot all received sensor rows')
        atomic(folder/'annotation_meta.json',json.dumps(meta,ensure_ascii=False,indent=2))
        self.disk_versions[key]=(rev,doc.get('reviewed',False))
    def get(self,key):
        with self.s.lock:
            first,last=self.bounds(key);rev,doc=self.load(key)
            # Recover derivative files after an interrupted write or server restart.
            if rev and self.disk_versions.get(key)!=(rev,doc.get('reviewed',False)):self.persist_files(key,rev,doc)
            return dict(key=key,revision=rev,**doc,first_ns=str(first),last_ns=str(last),duration_s=(last-first)/1e9,
                        folder=str(self.folder(key)),phone_clock_verified=bool(doc.get('phone_sync')))
    def change(self,p):
        key=p.get('key');op=p.get('op')
        with self.s.lock:
            first,last=self.bounds(key);rev,old=self.load(key)
            if type(p.get('revision')) is not int or p['revision']!=rev:raise Conflict('라벨이 다른 화면에서 변경되었습니다. 새로 불러온 뒤 다시 수정하세요.')
            doc=json.loads(json.dumps(old));ev=doc['events'];markers=doc['markers'];now=time.time_ns()
            def ns(value):
                if not isinstance(value,str) or not re.fullmatch(r'[0-9]{1,19}',value):raise ValueError('time은 나노초 정수 문자열이어야 합니다.')
                n=int(value)
                if not first<=n<9223372036854775807:raise ValueError('첫 센서 시각 이후를 지정하세요.')
                return n
            def number(value,limit):
                if isinstance(value,bool):raise ValueError('숫자를 입력하세요.')
                v=float(value)
                if not math.isfinite(v) or abs(v)>limit:raise ValueError('시간 보정 범위를 확인하세요.')
                return v
            if op=='add':
                if p.get('label') not in LABELS:raise ValueError('알 수 없는 라벨입니다.')
                stamp=ns(p.get('time'));source=p.get('source','manual')
                if source not in ('live','manual'):raise ValueError('Invalid source')
                if source=='manual' and stamp>last:raise ValueError('수신된 측정 범위 안에서 경계를 지정하세요.')
                if source=='live' and abs(stamp-(now+round(doc['phone_offset_ms']*1e6)))>120*10**9:raise ValueError('현재 시각과 맞지 않습니다. 시간 동기화를 다시 확인하세요.')
                if len(ev)>=10000:raise ValueError('라벨 개수 제한을 초과했습니다.')
                sync=p.get('sync',{})
                if not isinstance(sync,dict):raise ValueError('Invalid sync')
                # Only bounded numerical clock diagnostics, never arbitrary client metadata.
                sync={k:number(sync[k],86400000) for k in ('rtt_ms','browser_offset_ms','age_ms') if k in sync}
                ev.append(dict(id=uuid.uuid4().hex,time=str(stamp),label=p['label'],source=source,phone_offset_ms=doc["phone_offset_ms"],created_server_ns=str(now),sync=sync))
            elif op in ('mark_event','floor'):
                if op=='floor':
                    if type(p.get('floor')) is not int or not -99 <= p['floor'] <= 199:
                        raise ValueError('층 번호를 확인하세요.')
                elif p.get('event') not in EVENT_NAMES:raise ValueError('알 수 없는 순간 이벤트입니다.')
                stamp=ns(p.get('time'))
                if abs(stamp-(now+round(doc['phone_offset_ms']*1e6)))>120*10**9:
                    raise ValueError('현재 시각과 맞지 않습니다. 시간 동기화를 다시 확인하세요.')
                if len(markers)>=10000:raise ValueError('순간 이벤트 개수 제한을 초과했습니다.')
                field = 'floor' if op=='floor' else 'event'
                markers.append({'id':uuid.uuid4().hex,'time':str(stamp),field:p[field],
                                'phone_offset_ms':doc['phone_offset_ms']})
                markers.sort(key=lambda m:int(m['time']))
            elif op in ('move_marker','delete_marker'):
                marker=next((m for m in markers if m['id']==p.get('id')),None)
                if marker is None:raise ValueError('선택한 이벤트가 없습니다.')
                if op=='delete_marker':markers.remove(marker)
                else:
                    stamp=ns(p.get('time'))
                    if stamp>last:raise ValueError('수신된 측정 범위 안에서 지정하세요.')
                    marker['time']=str(stamp)
                    markers.sort(key=lambda m:int(m['time']))
            elif op in ('move','delete','relabel'):
                e=next((e for e in ev if e['id']==p.get('id')),None)
                if e is None:raise ValueError('선택한 경계가 없습니다.')
                if op=='delete':ev.remove(e)
                elif op=='relabel':
                    if p.get('label') not in LABELS:raise ValueError('알 수 없는 라벨입니다.')
                    e['label']=p['label']
                else:
                    stamp=ns(p.get('time'))
                    if stamp>last:raise ValueError('수신된 측정 범위 안에서 경계를 지정하세요.')
                    ordered=sorted(ev,key=lambda x:int(x['time']));i=ordered.index(e)
                    if i and stamp<=int(ordered[i-1]['time']) or i+1<len(ordered) and stamp>=int(ordered[i+1]['time']):raise ValueError('다른 경계를 넘어 이동할 수 없습니다.')
                    e['time']=str(stamp);e['edited']=True
            elif op=='shift':
                delta=round(number(p.get('seconds'),86400)*1e9)
                if any(not first<=int(e['time'])+delta<=last for e in ev+markers):raise ValueError('일괄 이동 후 경계가 측정 범위를 벗어납니다.')
                for e in ev+markers:e['time']=str(int(e['time'])+delta);e['edited']=True
            elif op in ('offset','sync_phone'):
                doc['phone_offset_ms']=number(p.get('milliseconds'),86400000)
                doc.pop('phone_sync',None)
                if op=='sync_phone':
                    rtt=number(p.get('rtt_ms'),100)
                    if rtt<0:raise ValueError('Invalid RTT')
                    doc['phone_sync']=dict(rtt_ms=rtt,server_ns=str(now))
            elif op=='review':
                if p.get('reviewed') and any(int(e['time'])>last for e in ev+markers):raise ValueError('센서 도착 대기 중인 경계가 있습니다. 수신 완료 후 범위를 확인하세요.')
                doc['reviewed']=bool(p.get('reviewed'));doc['reviewed_until_ns']=str(last)
            elif op=='undo':
                row=self.db.execute('SELECT body,revision FROM annotation_undo WHERE key=? ORDER BY revision DESC LIMIT 1',(key,)).fetchone()
                if not row:raise ValueError('되돌릴 변경이 없습니다.')
                doc=json.loads(row[0]);doc.setdefault('markers',[]);ev=doc['events']
            else:raise ValueError('알 수 없는 작업입니다.')
            ev.sort(key=lambda e:int(e['time']))
            if len({e['time'] for e in ev})!=len(ev):raise ValueError('동일 시각에 두 경계를 둘 수 없습니다.')
            if op not in ('review','undo'):doc['reviewed']=False
            with self.db:
                if op=='undo':self.db.execute('DELETE FROM annotation_undo WHERE key=? AND revision=?',(key,row[1]))
                else:self.db.execute('INSERT INTO annotation_undo VALUES(?,?,?)',(key,rev+1,json.dumps(old,ensure_ascii=False)))
                self.db.execute('INSERT INTO annotations VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET revision=excluded.revision,body=excluded.body',(key,rev+1,json.dumps(doc,ensure_ascii=False)))
            self.persist_files(key,rev+1,doc)
            return self.get(key)
    def chart(self,key):
        with self.s.lock:
            first,last=self.bounds(key)
            # Reuse causal output; raw timestamp origin equals engine's first recognized sample.
            e=self.s.engine(key);origin=e.origin or first
            count=self.db.execute('SELECT COUNT(*) FROM results_fast WHERE key=? AND profile=?',(key,self.s.profile)).fetchone()[0]
            stride=max(1,math.ceil(count/6000));points=[]
            for i,(body,) in enumerate(self.db.execute('SELECT body FROM results_fast WHERE key=? AND profile=? ORDER BY seq',(key,self.s.profile))):
                if i%stride==0 or i==count-1:
                    r=json.loads(body);points.append(dict(t=r['time_s']+(origin-first)/1e9,h=r.get('height_m'),p=r.get('pressure_delta_hpa'),a=r.get('activity_id'),e=r.get('acc_std')))
            return dict(points=points,duration_s=(last-first)/1e9)
    def export(self,key):
        with self.s.lock:
            first,last=self.bounds(key);rev,doc=self.load(key);self.persist_files(key,rev,doc)
            if any(int(e['time'])>last for e in doc['events']+doc['markers']):raise ValueError('마지막 센서보다 뒤의 라벨이 있습니다. 재전송 완료를 기다리거나 그래프에서 경계를 수정/삭제하세요.')
            folder=self.folder(key);sid,device,meta=self.session(key)
            fields={'motion':MOTION,'barometer':['pressure_hpa','rel_alt_m'],**FEATURE_FIELDS}
            paths={name:folder/(name+'.csv.tmp') for name in fields};files={};counts={n:0 for n in fields}
            try:
                for n in fields:files[n]=open(paths[n],'w',newline='',encoding='utf-8')
                writers={n:csv.writer(files[n]) for n in fields}
                for n in fields:writers[n].writerow(['time']+fields[n])
                for (body,) in self.db.execute('SELECT body FROM batches WHERE key=? ORDER BY batch',(key,)):
                    for r in json.loads(body)['payload']:
                        n=r.get('name')
                        if n not in fields:continue
                        writers[n].writerow([str(r['time'])]+[r['values'].get(k,'') for k in fields[n]]);counts[n]+=1
                for f in files.values():f.close()
                for n in fields:
                    if n not in FEATURE_FIELDS or counts[n]:os.replace(paths[n],folder/(n+'.csv'))
            finally:
                for f in files.values():f.close()
                for p in paths.values():
                    if p.exists():p.unlink()
            m=json.loads(meta);m.update(sessionId=sid,deviceId=device,exported_server_ns=str(time.time_ns()),first_sensor_ns=str(first),last_sensor_ns=str(last),received_rows=counts)
            atomic(folder/'meta.json',json.dumps(m,ensure_ascii=False,indent=2))
            # Use a file-backed ZIP, avoiding copies of large recordings in RAM.
            archive=Path(str(folder)+'.zip');temp=archive.with_suffix('.zip.tmp')
            with zipfile.ZipFile(temp,'w',zipfile.ZIP_DEFLATED) as z:
                names = ['motion.csv','barometer.csv','label.csv','meta.json','annotation_meta.json']
                for field in ('event','floor'):
                    if any(field in m for m in doc['markers']):names.append(field+'.csv')
                names.extend(n+'.csv' for n in FEATURE_FIELDS if counts[n])
                for name in names:z.write(folder/name,folder.name+'/'+name)
            os.replace(temp,archive)
            return archive
