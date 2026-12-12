"""Replay an exported recording through the same causal engine and/or HTTP receiver."""
import argparse,csv,json,time,urllib.request,urllib.error,datetime
from pathlib import Path
from engine import Engine


def load(folder):
    rows=[]
    for name in ('motion','barometer'):
        with (folder/(name+'.csv')).open(encoding='utf-8-sig',newline='') as f:
            for row in csv.DictReader(f):
                keys=['acc_'+c for c in 'xyz']+['grav_'+c for c in 'xyz']+['gyro_'+c for c in 'xyz']+['mag_'+c for c in 'xyz']+['mag_accuracy']+['quat_'+c for c in 'wxyz'] if name=='motion' else ['pressure_hpa']
                rows.append(dict(name=name,time=int(row['time']),values={k:float(row[k]) for k in keys if row.get(k) not in (None,'')}))
    return sorted(rows,key=lambda x:x['time'])


def run():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('folder',type=Path);p.add_argument('--url',help='http://127.0.0.1:8000/app');p.add_argument('--speed',type=float,default=1);p.add_argument('--out',type=Path)
    args=p.parse_args()
    if not args.url and not args.out:p.error('Provide --url or --out')
    if args.speed<0:p.error('--speed must be >=0 (0=as fast as possible)')
    rows=load(args.folder)
    if not rows:p.error('Empty recording')
    e=Engine();results=[];origin=rows[0]['time'];clock=time.monotonic();sid='replay_'+datetime.datetime.now().strftime('%Y-%m-%d_%H-%M-%S_%f');index=0;batch=0
    while index<len(rows):
        stop=index+1;end=rows[index]['time']+500000000
        while stop<len(rows) and rows[stop]['time']<end:stop+=1
        part=rows[index:stop];index=stop;batch+=1
        if args.url:
            if args.speed:
                deadline=clock+(part[-1]['time']-origin)/1e9/args.speed;time.sleep(max(0,deadline-time.monotonic()))
            payload=dict(sessionId=sid,deviceId='csv-replay',batchId=batch,payload=part,queuedBatches=1,meta=dict(source='replay',original_folder=args.folder.name))
            req=urllib.request.Request(args.url,json.dumps(payload).encode(),{'Content-Type':'application/json'})
            for attempt in range(5):
                try:
                    with urllib.request.urlopen(req,timeout=15) as resp:
                        answer=json.load(resp)
                        if not answer.get('ok'):raise RuntimeError(str(answer))
                    break
                except urllib.error.HTTPError:raise
                except (urllib.error.URLError,TimeoutError):
                    if attempt==4:raise
                    time.sleep(1)
        if args.out:results.extend(e.feed(part))
    if args.out:
        args.out.parent.mkdir(parents=True,exist_ok=True)
        keys=['seq','time_s','quality','activity','activity_id','floor','relative_floor','height_m','pressure_delta_hpa','vertical_speed','slow_speed','acc_std','algorithm_version','calibrated_at_s','reason','provisional','candidate','candidate_seconds','heading_deg','heading_available','heading_stable','turn_deg','direction_exit','landing_hint']
        with args.out.open('w',encoding='utf-8-sig',newline='') as f:
            w=csv.DictWriter(f,keys);w.writeheader();w.writerows(results)
        print('Saved:',args.out,'outputs:',len(results))
    if args.url:print('Replay complete:',sid)

if __name__=='__main__':run()
