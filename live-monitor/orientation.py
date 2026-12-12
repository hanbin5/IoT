"""Optional phone-axis orientation; quaternion first, gravity+magnetic fallback."""
import math

def unit(a):
    n=math.sqrt(sum(x*x for x in a))
    return [x/n for x in a] if n>1e-8 else None

def cross(a,b):return [a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]]

def extract(v):
    try:
        g=[-float(v['grav_'+c]) for c in 'xyz'];g=unit(g)
        rate=sum(float(v['gyro_'+c])*g[i] for i,c in enumerate('xyz'))
        if not math.isfinite(rate):rate=None
    except (KeyError,ValueError,TypeError):rate=None
    try:
        mag=[float(v['mag_'+c]) for c in 'xyz'];strength=math.sqrt(sum(x*x for x in mag))
        if not math.isfinite(strength) or not 15<strength<100 or float(v.get('mag_accuracy',2))<1:return None,rate
    except (KeyError,ValueError,TypeError):mag=None
    try:
        q=[float(v['quat_'+c]) for c in 'wxyz']
        if not all(math.isfinite(x) for x in q) or not .5<sum(x*x for x in q)<1.5:raise ValueError()
        w,x,y,z=unit(q)
        east=[1-2*(y*y+z*z),2*(x*y-w*z),2*(x*z+w*y)]
        north=[2*(x*y+w*z),1-2*(x*x+z*z),2*(y*z-w*x)]
    except (KeyError,ValueError,TypeError):
        try:
            if mag is None or g is None:return None,rate
            east=unit(cross(mag,g))
            if east is None:return None,rate
            north=cross(g,east)
        except (TypeError,UnboundLocalError):return None,rate
    return [(math.atan2(east[i],north[i]),math.hypot(east[i],north[i])) for i in range(3)],rate

def circular(values):
    if not values:return None,0.
    x=sum(math.cos(a) for a in values)/len(values);y=sum(math.sin(a) for a in values)/len(values)
    return math.atan2(y,x),math.hypot(x,y)

def difference(a,b):return abs(math.degrees(math.atan2(math.sin(a-b),math.cos(a-b))))
