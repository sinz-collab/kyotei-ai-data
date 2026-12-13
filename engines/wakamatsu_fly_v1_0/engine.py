"""Wakamatsu fly v1.0 release candidate. Direct only; probabilities 0..1."""
import json, math, warnings
from pathlib import Path
import numpy as np
VERSION='wakamatsu_fly_v1.0_rc1'

def num(v):
    try:
        f=float(v); return f if math.isfinite(f) else np.nan
    except (TypeError,ValueError): return np.nan

def features(race, boats, prior_st, exhibition_order=None):
    """DB Japanese keys; prior_st maps boat number to valid same-meeting prior-day ST list.
    Caller must verify every input was available before cutoff; never pass result ST.
    """
    by_boat={int(x['艇番']):x for x in boats}
    if sorted(by_boat)!=list(range(1,7)): raise ValueError('six unique boats required')
    order=list(exhibition_order or range(1,7))
    if len(order)!=6 or sorted(order)!=list(range(1,7)): raise ValueError('invalid exhibition entry')
    course_by_boat={boat:course for course,boat in enumerate(order,1)}
    # Boat 1 remains the fly target; opponents are placed in actual-course
    # order so position-dependent features follow the exhibition entry.
    b=[by_boat[1]]+[by_boat[boat] for boat in order if boat!=1]
    courses=[course_by_boat[int(x['艇番'])] for x in b]
    date=str(race['開催日'])[:10]
    if date<'2026-11-25': raise ValueError('outside new fuel period')
    a=np.array([[num(v.get(c)) for c in ['全国勝率','平均ST','コース1着率','コース3連率','展示タイム','オリジナル直線','オリジナル回り足','オリジナル一周','展示ST']] for v in b]); cs=[]; sd=[]
    for i,v in enumerate(b):
        boat=int(v['艇番']); course=courses[i]
        past=[num(x) for x in prior_st.get(boat,[])]; past=[x for x in past if np.isfinite(x) and x>=0]
        if past and np.isfinite(a[i,1]):a[i,1]=.75*a[i,1]+.25*np.mean(past)
        sd.append(np.std(past,ddof=1) if len(past)>=3 else np.nan)
        a[i,2:4]=np.nan
        try:
            c=v['コース別成績JSON']; c=json.loads(c) if isinstance(c,str) else c; c=c[str(course)]
            if str(c['as_of'])[:10]>=date:raise ValueError('course snapshot not prior')
            a[i,2:4]=[num(c['win_rate']),num(c['top3_rate'])]
            if c['starts']<10 or c['aptitude_score'] is None or c['status']!='available':raise ValueError('insufficient course sample')
            cs.append(sum(c['kimarite'].get(k,0) for k in ['差し','まくり','まくり差し'])/(c['starts']+10))
        except (KeyError,TypeError,ValueError):cs.append(np.nan)
    return matrix_features(race,a,np.array(cs),np.array(sd),np.array(courses))

def matrix_features(race,a,cs,sd,courses=None):
    with warnings.catch_warnings():
        warnings.simplefilter('ignore',RuntimeWarning)
        a=np.asarray(a,dtype=float); courses=np.asarray(courses if courses is not None else range(1,7),dtype=int)
        row_index=np.arange(len(a)); d=a[1:]-a[0]; own=a[0]; other=a[1:]; outer=a[(courses>=5)&(row_index>0)]
        mx=np.nanmax; mn=np.nanmin; avg=np.nanmean
        base=[own[2],own[3],mx(other[:,0])-own[0],own[1]-mn(other[:,1]),own[4]-mn(other[:,4]),own[5]-mn(other[:,5]),mx(outer[:,0])-own[0],own[1]-mn(outer[:,1]),own[4]-mn(outer[:,4]),own[5]-mn(outer[:,5])]
        s=np.clip(-d[:,1]/.04,-2,2); v=np.clip(d[:,0]/1.5,-2,2); ex=np.clip(-d[:,4]/.1,-2,2); straight=np.clip(-d[:,5]/.1,-2,2); turn=np.clip(-d[:,6]/.1,-2,2); lap=np.clip(-d[:,7]/.3,-2,2)
        breakthrough=avg([ex,straight],axis=0); sustain=avg([v,turn,lap],axis=0); threat=avg([s,breakthrough,sustain],axis=0); agree=avg(np.array([s,breakthrough,sustain])>0,axis=0)
        course3plus=courses[1:]>=3; outer_attack=courses[1:]>=4
        compound=[mx(threat),mx(threat[outer_attack]),threat[0],mx(threat*agree)]
        mech=avg([-d[:,4]/.1,-d[:,5]/.1],axis=0); kim=[cs[1]*max(mech[0],0),mx(cs[1:][course3plus]*np.maximum(mech[course3plus],0))]
        stability=[sd[0],sd[0]-mn(sd[1:])]; gap=a[:,8]-a[:,1]; exgap=[gap[0],mx(gap[0]-gap[1:])]
        phase=race.get('上げ下げ'); down=float(phase=='下げ潮'); rate=np.nan; stage='不明'
        def mins(x):h,m=map(int,x.split(':'));return h*60+m
        try:
            t0,t1,t=map(mins,[race['直前潮汐時刻'],race['直後潮汐時刻'],race['締切時刻']]); dur=(t1-t0)%1440; elapsed=(t-t0)%1440
            direction='下げ潮' if race['直前潮汐']=='満潮' else '上げ潮'
            if 0<=elapsed<=dur and 120<=dur<=900 and race['直前潮汐']!=race['直後潮汐'] and direction==phase:
                frac=elapsed/dur; stage=direction+['前半','中盤','後半'][min(2,int(frac*3))];rate=(float(race['直後潮位cm'])-float(race['直前潮位cm']))/(dur/60)*np.pi/2*np.sin(np.pi*frac)
        except (KeyError,ValueError,TypeError,ZeroDivisionError):pass
        g=[own[2],own[3],mx(other[:,0])-own[0],own[1]-mn(other[:,1]),own[4]-mn(other[:,4]),own[5]-mn(other[:,5]),own[6]-mn(other[:,6]),own[7]-mn(other[:,7])]
        tide=[down,np.nan_to_num(rate)/20,down*g[6],down*g[5],down*g[4]]
        w=num(race.get('風速m_s')); code=num(race.get('風向コード')); angle=code*np.pi/8; wind=[w*np.cos(angle),w*np.sin(angle),w]; factor=np.clip((w-1)/4,0,1) if np.isfinite(w) else 0
        direct=np.array([float(code in [2,4,6]),float(code in [10,12,14]),float(code in [8,16])])*w
        turnmed=np.nanmedian(-d[:,6]); lapmed=np.nanmedian(-d[:,7]); attack=mx(avg(np.column_stack([-d[:,1]/.04,-d[:,5]/.1,d[:,0]/1.5]),axis=1)); out=avg(a[(courses>=4)&(row_index>0),3]);
        res=[own[3],own[2],turnmed,lapmed,own[1],attack,out]; tres=[down,down*turnmed,down*lapmed]; wres=list(direct*factor)+list(direct*factor*turnmed); link=[attack,out,mx(a[(courses>=4)&(row_index>0),0]),avg(-d[outer_attack,6])]
        return dict(head=base+compound+kim+stability+exgap,tide=tide,wind=wind,complete=res+tres+wres+link,factor=float(factor),phase=phase,stage=stage,rate=float(rate))

def linear(m,x):
    if len(x)!=len(m['coef']):raise ValueError('feature length mismatch')
    v=np.asarray(x,float); v=np.where(np.isfinite(v),v,m['median']);return float(np.dot(m['coef'],(v-m['mean'])/m['scale'])+m['intercept'])
def sigmoid(x):return 1/(1+math.exp(-max(-700,min(700,x))))
def logit(p):p=min(1-1e-12,max(1e-12,p));return math.log(p/(1-p))
def correction(p,m,x,cap):return float(np.clip(sigmoid(logit(p)+linear(m,x))-p,-cap,cap))
def predict_features(f,m):
    p=sigmoid(linear(m['head'],f['head'])); t=correction(p,m['tide'],f['tide'],.02) if f['phase'] in ('上げ潮','下げ潮') else 0.; h=p+t
    w=correction(h,m['wind'],f['wind'],.05)*f['factor'] if all(np.isfinite(f['wind'])) else 0.; h=min(1,max(0,h+w)); q=sigmoid(linear(m['complete'],f['complete'])); c=h*q
    return dict(version=VERSION,status='ok',head_fly_probability=h,complete_fly_probability=c,complete_given_head=q,boat1_top3_probability=1-c,boat1_second_or_third_probability=h-c,boat1_win_probability=1-h,tide_delta=t,wind_delta=w,tide_phase=f['phase'],tide_stage=f['stage'],tide_rate_cm_h=f['rate'] if np.isfinite(f['rate']) else None)

def predict(race,boats,prior_st,*,stage,exhibition_order,model_path=None):
    # No substitution of actual post-race entry. Unvalidated stages must retain legacy outputs.
    if stage!='direct':return dict(version=VERSION,status='fallback',reason='morning_not_validated')
    if not isinstance(exhibition_order,(list,tuple)) or len(exhibition_order)!=6 or sorted(exhibition_order)!=[1,2,3,4,5,6]:return dict(version=VERSION,status='fallback',reason='unknown_or_invalid_exhibition_entry')
    if any(not np.isfinite(num(b.get('展示タイム'))) for b in boats):return dict(version=VERSION,status='fallback',reason='missing_exhibition')
    m=json.loads(Path(model_path or Path(__file__).with_name('model.json')).read_text())
    if str(race.get('開催日',''))[:10]<=m['trained_through']:return dict(version=VERSION,status='fallback',reason='date_not_after_training')
    if race.get('上げ下げ') not in ('上げ潮','下げ潮') or not np.isfinite(num(race.get('風向コード'))) or not np.isfinite(num(race.get('風速m_s'))):return dict(version=VERSION,status='fallback',reason='unknown_water_conditions')
    return predict_features(features(race,boats,prior_st,exhibition_order),m)
