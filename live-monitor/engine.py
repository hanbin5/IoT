"""Causal IMU/barometer state machine. Standard library only; no future samples."""
import math
import statistics as st
from collections import deque
from orientation import extract, circular, difference

VERSION=2
STEP=.25

LABELS = ['정지', '평지 걷기', '계단 오르기', '계단 내려가기', '엘리베이터']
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
        self.p0=None;self.calibration=[];self.calibrated_at=None;self.activity=0;self.candidate=0;self.held=0.
        self.floor=1;self.floor_candidate=1;self.floor_held=0.;self.bias=0.;self.level_time=0.
        self.orientation=deque();self.axis=None;self.flight_heading=None;self.flight_height=None;self.flight_time=-1e10;self.last_anchor=-1e10;self.anchor_candidate_since=None;self.last_exit=-1e10;
        self.stair_origin_floor=1;self.previous_vertical=None;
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
            parsed.append((ts,name,value,extract(v) if name=='motion' else (None,None)))
        if not parsed:raise ValueError('No IMU/barometer samples')
        parsed.sort(key=lambda x:x[0]);output=[]
        if self.origin is None:self.origin=parsed[0][0]
        # Process incrementally, not one window per HTTP batch: chunking does not change results.
        for ts,name,value,orientation in parsed:
            t=(ts-self.origin)/1e9
            if name=='motion':
                if self.last_m is not None and t<=self.last_m:continue
                dt=.01 if self.last_m is None else t-self.last_m
                if dt>.5:self.gap_until=max(self.gap_until,t+3);self.hp=self.lp=0
                alpha=(1/(2*math.pi*.5))/(1/(2*math.pi*.5)+dt)
                self.hp=alpha*(self.hp+value-self.filter_x);self.filter_x=value
                self.lp+=dt/(1/(2*math.pi*8)+dt)*(self.hp-self.lp)
                self.motion.append((t,self.lp));self.orientation.append((t,*orientation));self.last_m=t
            else:
                if self.last_b is not None and t<=self.last_b:continue
                if self.last_b is not None and t-self.last_b>1:self.gap_until=max(self.gap_until,t+3)
                self.baro.append((t,value));self.last_b=t
            if self.last_m is None or self.last_b is None:continue
            watermark=min(self.last_m,self.last_b)
            while self.next_t<=watermark:
                result=self.step(self.next_t)
                if result:output.append(result)
                self.next_t+=STEP
                for q in (self.motion,self.baro,self.heights,self.orientation):
                    while q and q[0][0]<self.next_t-12:q.popleft()
        return output

    def direction(self,t):
        entries=[x for x in self.orientation if t-.5<=x[0]<=t and x[1] is not None]
        rates=[x[2] for x in self.orientation if t-.5<=x[0]<=t and x[2] is not None]
        if self.axis is None or len(entries)<3:return None,False,None
        angles=[x[1][self.axis][0] for x in entries if x[1][self.axis][1]>.65]
        heading,r=circular(angles)
        # Stable for half a second, not just passing through 90 degrees during a U-turn.
        stable=len(angles)>=3 and entries[-1][0]-entries[0][0]>=.35 and r>.985
        turn_rate=abs(st.median(rates)) if rates else None
        if turn_rate is not None and turn_rate>math.radians(35):stable=False
        return heading,stable,turn_rate

    def step(self,t):
        m=[v for tm,v in self.motion if t-1.5<=tm<=t]
        b=[(tb,p) for tb,p in self.baro if t-1<=tb<=t]
        self.seq+=1
        fresh=bool(m and b) and any(t-.5<=tm<=t for tm,_ in self.motion)
        base=dict(seq=self.seq,time_s=round(t,3),floor=self.floor,relative_floor=self.floor-1,
                  activity=LABELS[self.activity],activity_id=self.activity,quality='calibrating',
                  algorithm_version=VERSION,calibrated_at_s=self.calibrated_at)
        if not fresh or t<self.gap_until:
            self.heights.clear();self.held=self.floor_held=self.level_time=0
            self.flight_heading=None
            return dict(base,quality='calibrating' if self.p0 is None else 'sensor_gap',height_m=None,pressure_delta_hpa=None,vertical_speed=None,reason='센서 대기')
        p=st.median(x[1] for x in b);energy=st.pstdev(m) if len(m)>1 else 0.
        if self.p0 is None:
            bp=[x for x in self.baro if t-3<=x[0]<=t]
            mp=[x for x in self.motion if t-3<=x[0]<=t]
            rates=[abs(x[2]) for x in self.orientation if t-3<=x[0]<=t and x[2] is not None]
            enough=bp and mp and bp[-1][0]-bp[0][0]>=2.85 and mp[-1][0]-mp[0][0]>=2.85
            stable=enough and st.pstdev(x[1] for x in mp)<.35 and abs(slope(bp[::max(1,len(bp)//12)]))<.02 and st.pstdev(x[1] for x in bp)<.045
            if rates and st.pstdev(rates)>.2:stable=False
            if rates and st.median(rates)>.2:stable=False
            if not stable:
                return dict(base,height_m=None,pressure_delta_hpa=None,vertical_speed=None,reason='1층에서 안정된 3초 대기')
            self.p0=st.median(x[1] for x in bp);self.calibrated_at=t
            entries=[x[1] for x in self.orientation if t-1<=x[0]<=t and x[1] is not None]
            if entries:self.axis=max(range(3),key=lambda i:st.median(x[i][1] for x in entries))
        h=44330*(1-(p/self.p0)**.19029495718363465)
        self.heights.append((t,h));window=[x for x in self.heights if t-5<=x[0]<=t]
        fast=[x for x in self.heights if t-2<=x[0]<=t];s=slope(fast);slow=slope(window)
        displacement=(fast[-1][1]-fast[0][1]) if len(fast)>=5 else 0.
        # Fast evidence is provisional. Longer evidence prevents quick direction reversals.
        up=s>.14 and displacement>.40 and slow>.08;down=s<-.14 and displacement<-.40 and slow<-.08
        raw=0 if energy<.6 else 1;reason='수평 이동'
        if up or down:
            raw=(2 if up else 3) if energy>=.6 else 4;reason='짧은 구간 수직 변화'
        if self.activity==2 and raw==3 and (max(x[1] for x in window)-h<1.2 or slow>-.10):raw=1
        if self.activity==3 and raw==2 and (h-min(x[1] for x in window)<1.2 or slow<.10):raw=1
        heading,heading_stable,turn_rate=self.direction(t)
        corrected=h-self.bias;near=round(corrected/SPACING)+1
        target=min(range(near-3,near+4),key=lambda f:abs(floor_height(f)-corrected))
        distance=abs(corrected-floor_height(target));angle=None;exit_hint=False;landing_hint=False
        if self.flight_heading is not None and heading is not None and t-self.flight_time<15:
            angle=difference(heading,self.flight_heading)
            exit_hint=(self.activity in (2,3) and heading_stable and 50<=angle<=120
                       and distance<.65 and abs(s)<.14
                       and ((self.activity==2 and target>self.stair_origin_floor) or (self.activity==3 and target<self.stair_origin_floor))
                       and self.flight_height is not None and abs(corrected-self.flight_height)>.35)
            landing_hint=self.activity in (2,3) and heading_stable and angle>=140 and distance>.8
        if exit_hint:
            raw=0 if energy<.6 else 1;reason='층 높이 + 복도 방향 전환'
            self.last_exit=t
        elif landing_hint:
            raw=self.activity;reason='층 사이 높이 + 계단참 회전'
        elif self.activity in (2,3) and raw in (0,1) and t-self.last_stair<=self.landing_hold:
            raw=self.activity;reason='계단참 유예'
        if (up or down) and raw in (2,3):self.last_stair=t
        # A trusted level exit suppresses pressure after-effects briefly.
        if self.activity in (0,1) and t-self.last_exit<1 and distance<.65:raw=0 if energy<.6 else 1
        changed=False
        required=.5 if exit_hint else .75
        if raw in (2,3) and self.previous_vertical in (2,3) and raw!=self.previous_vertical:required=1.5
        if raw==self.activity:self.candidate=raw;self.held=0.
        else:
            if raw==self.candidate:self.held+=STEP
            else:self.candidate=raw;self.held=STEP
            if self.held>=required:
                if raw in (2,3):
                    self.stair_origin_floor=self.floor;self.previous_vertical=raw
                self.activity=raw;self.held=0.;changed=True
        # Learn the current stair flight's direction only during stable, straight vertical walking.
        straight=self.activity in (2,3) and raw==self.activity and (up or down) and heading_stable and not exit_hint and not landing_hint
        if straight:
            if self.anchor_candidate_since is None:self.anchor_candidate_since=t
            if self.flight_heading is None or difference(heading,self.flight_heading)<30 or difference(heading,self.flight_heading)>140:
                if self.flight_heading is None or difference(heading,self.flight_heading)>130:self.flight_height=corrected
                self.flight_heading=heading;self.flight_time=t;self.last_anchor=t
        else:self.anchor_candidate_since=None
        if target!=self.floor and distance<.65:
            if target==self.floor_candidate:self.floor_held+=STEP
            else:self.floor_candidate=target;self.floor_held=STEP
            if self.floor_held>=.75:self.floor=target;self.floor_held=0.
        else:self.floor_held=0.;self.floor_candidate=self.floor
        stable=raw in (0,1) and self.activity in (0,1) and abs(slow)<.03 and abs(corrected-floor_height(self.floor))<.6
        self.level_time=self.level_time+STEP if stable else 0.
        if self.level_time>=10:self.bias+=max(-.005*STEP,min(.005*STEP,h-floor_height(self.floor)-self.bias))
        confirmed=(self.activity==2 and slow>.10) or (self.activity==3 and slow<-.10) or (self.activity==4 and abs(slow)>.15) or (self.activity<2 and abs(s)<.1)
        return dict(base,activity=LABELS[self.activity],activity_id=self.activity,floor=self.floor,
                    relative_floor=self.floor-1,quality='ok',height_m=round(h,4),
                    pressure_delta_hpa=round(p-self.p0,5),vertical_speed=round(s,4),slow_speed=round(slow,4),acc_std=round(energy,4),
                    reason=reason,provisional=not confirmed,candidate=LABELS[self.candidate],candidate_seconds=round(self.held,2),
                    heading_deg=None if heading is None else round(math.degrees(heading),1),heading_available=heading is not None,
                    heading_stable=heading_stable,turn_deg=None if angle is None else round(angle,1),
                    direction_exit=exit_hint,landing_hint=landing_hint,calibrated_at_s=self.calibrated_at)
