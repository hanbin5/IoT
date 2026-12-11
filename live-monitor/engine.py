"""Causal IMU/barometer state machine. Standard library only; no future samples."""
import math
import statistics as st
from collections import deque

LABELS = ['정지', '평지 걷기', '계단 오르기', '계단 내리기', '엘리베이터']
LEVELS = [0., 3.6255203687, 7.0293451111, 10.5179165387, 14.0204382145, 17.7284547172]
SPACING = st.median(b-a for a,b in zip(LEVELS,LEVELS[1:]))


def slope(points):
    if len(points)<2:return 0.
    # Robust regression on the last few 0.5 s output samples only.
    return st.median((b[1]-a[1])/(b[0]-a[0]) for i,a in enumerate(points) for b in list(points)[i+1:] if b[0]>a[0])


def floor_height(f):
    if 1<=f<=6:return LEVELS[f-1]
    return (f-1)*SPACING if f<1 else LEVELS[-1]+(f-6)*SPACING


class Engine:
    def __init__(self, landing_hold=3.):
        self.origin=None;self.next_t=0.;self.motion=deque();self.baro=deque();self.heights=deque()
        self.last_m=None;self.last_b=None;self.filter_x=0.;self.hp=0.;self.lp=0.
        self.p0=None;self.calibration=[];self.calibration_failed=False;self.activity=0;self.candidate=0;self.held=0.
        self.floor=1;self.floor_candidate=1;self.floor_held=0.;self.bias=0.;self.level_time=0.
        self.last_stair=-1e10;self.landing_hold=landing_hold;self.seq=0;self.gap_until=-1.

    def feed(self, rows):
        # Validate whole request before mutating state. Invalid requests are never ACKed.
        parsed=[]
        for row in rows:
            name=row.get('name');ts=row.get('time');v=row.get('values')
            if name not in ('motion','barometer'):continue
            if type(ts) is not int or ts<=0 or not isinstance(v,dict):raise ValueError('Invalid sensor timestamp/values')
            if name=='motion':
                a=[float(v['acc_'+c]) for c in 'xyz'];g=[float(v['grav_'+c]) for c in 'xyz']
                norm=math.sqrt(sum(x*x for x in g))
                if norm<1e-6:raise ValueError('Invalid gravity vector')
                value=sum(x*y for x,y in zip(a,g))/norm
            else:
                value=float(v['pressure_hpa'])
                if not 100<value<1200:raise ValueError('Invalid pressure')
            if not math.isfinite(value):raise ValueError('Non-finite sensor value')
            parsed.append((ts,name,value))
        if not parsed:raise ValueError('No IMU/barometer samples')
        parsed.sort(key=lambda x:x[0]);output=[]
        if self.origin is None:self.origin=parsed[0][0]
        # Process incrementally, not one window per HTTP batch: chunking does not change results.
        for ts,name,value in parsed:
            t=(ts-self.origin)/1e9
            if name=='motion':
                if self.last_m is not None and t<=self.last_m:continue
                dt=.01 if self.last_m is None else t-self.last_m
                if dt>.5:self.gap_until=max(self.gap_until,t+3);self.hp=self.lp=0
                alpha=(1/(2*math.pi*.5))/(1/(2*math.pi*.5)+dt)
                self.hp=alpha*(self.hp+value-self.filter_x);self.filter_x=value
                self.lp+=dt/(1/(2*math.pi*8)+dt)*(self.hp-self.lp)
                self.motion.append((t,self.lp));self.last_m=t
            else:
                if self.last_b is not None and t<=self.last_b:continue
                if self.last_b is not None and t-self.last_b>1:self.gap_until=max(self.gap_until,t+3)
                self.baro.append((t,value));self.last_b=t
            if self.last_m is None or self.last_b is None:continue
            watermark=min(self.last_m,self.last_b)
            while self.next_t<=watermark:
                result=self.step(self.next_t)
                if result:output.append(result)
                self.next_t+=.5
                for q in (self.motion,self.baro,self.heights):
                    while q and q[0][0]<self.next_t-12:q.popleft()
        return output

    def step(self,t):
        m=[v for tm,v in self.motion if t-3<=tm<=t]
        b=[(tb,p) for tb,p in self.baro if t-1<=tb<=t]
        self.seq+=1
        fresh=bool(m and b) and any(t-.5<=tm<=t for tm,_ in self.motion)
        base=dict(seq=self.seq,time_s=round(t,3),floor=self.floor,relative_floor=self.floor-1,
                  activity=LABELS[self.activity],activity_id=self.activity,quality='calibrating')
        if not fresh or t<self.gap_until:
            self.heights.clear();self.held=self.floor_held=self.level_time=0
            return dict(base,quality='calibrating' if self.p0 is None and t<3 else 'sensor_gap',height_m=None,pressure_delta_hpa=None,vertical_speed=None)
        p=st.median(x[1] for x in b);energy=st.pstdev(m) if len(m)>1 else 0.
        if self.p0 is None:
            if self.calibration_failed:
                return dict(base,quality='calibration_failed',height_m=None,pressure_delta_hpa=None,vertical_speed=None)
            self.calibration.append((t,p,energy))
            if t<3:
                return dict(base,height_m=0.,pressure_delta_hpa=0.,vertical_speed=0.)
            # Never silently re-anchor at a higher floor later in the recording.
            recent=self.calibration
            if len(recent)<6 or recent[0][0]>.5 or abs(slope([(x[0],x[1]) for x in recent]))>.025:
                self.calibration_failed=True
                return dict(base,quality='calibration_failed',height_m=None,pressure_delta_hpa=None,vertical_speed=None)
            self.p0=st.median(x[1] for x in recent)
        h=44330*(1-(p/self.p0)**.19029495718363465)
        self.heights.append((t,h));window=[x for x in self.heights if t-5<=x[0]<=t];s=slope(window)
        early=[x[1] for x in window if x[0]<=t-4]
        late=[x[1] for x in window if x[0]>=t-1]
        displacement=st.median(late)-st.median(early) if early and late else 0.
        raw=0 if energy<.6 else 1
        if energy>=.6 and s>.10 and displacement>.65:raw=2
        elif energy>=.6 and s<-.10 and displacement<-.65:raw=3
        elif energy<.6 and abs(s)>.15 and abs(displacement)>.65:raw=4
        if self.activity==2 and raw==3 and max(x[1] for x in window)-h<1.2:raw=1
        if self.activity==3 and raw==2 and h-min(x[1] for x in window)<1.2:raw=1
        if raw in (2,3):self.last_stair=t
        if self.activity in (2,3) and raw in (0,1) and t-self.last_stair<=self.landing_hold:raw=self.activity
        if raw==self.activity:self.candidate=raw;self.held=0.
        else:
            if raw==self.candidate:self.held+=.5
            else:self.candidate=raw;self.held=.5
            if self.held>=1.5:self.activity=raw;self.held=0.
        # Quantized floor, near-level tolerance + temporal hysteresis.
        corrected=h-self.bias
        near=round(corrected/SPACING)+1
        candidates=range(near-3,near+4)
        target=min(candidates,key=lambda f:abs(floor_height(f)-corrected))
        if target!=self.floor and abs(corrected-floor_height(target))<.8:
            if target==self.floor_candidate:self.floor_held+=.5
            else:self.floor_candidate=target;self.floor_held=.5
            if self.floor_held>=1.5:self.floor=target;self.floor_held=0.
        else:self.floor_held=0.;self.floor_candidate=self.floor
        stable=raw in (0,1) and self.activity in (0,1) and abs(s)<.03 and abs(corrected-floor_height(self.floor))<.6
        self.level_time=self.level_time+.5 if stable else 0.
        if self.level_time>=10:self.bias+=max(-.0025,min(.0025,h-floor_height(self.floor)-self.bias))
        return dict(base,activity=LABELS[self.activity],activity_id=self.activity,floor=self.floor,
                    relative_floor=self.floor-1,quality='ok',height_m=round(h,4),
                    pressure_delta_hpa=round(p-self.p0,5),vertical_speed=round(s,4),acc_std=round(energy,4))
