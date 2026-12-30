"""Sprint 34: KRW stress testing, joint block-bootstrap Monte Carlo and tail risk."""
import argparse, datetime as dt, json, math, pathlib, urllib.parse, time, html
from urllib.error import HTTPError
import numpy as np
import pandas as pd
import sprint19 as g
import sprint29 as base
import sprint30 as ui
CACHE=pathlib.Path('.stress34-cache.json')
START=dt.date(2007,1,1)
TODAY=dt.datetime.now(dt.timezone.utc).date()
SYMS={'NVDA':'NVIDIA','AAPL':'Apple','MSFT':'Microsoft','AMD':'AMD','005930.KS':'삼성전자','000660.KS':'SK하이닉스','SPY':'S&P 500 ETF','QQQ':'NASDAQ 100 ETF','TLT':'미국 장기국채 ETF','GLD':'금 ETF'}
PRESETS={'미국 기술주':['NVDA','AAPL','MSFT','AMD'],'국내 반도체':['005930.KS','000660.KS'],'다중 자산':['SPY','QQQ','TLT','GLD']}
EVENTS={'2008 글로벌 금융위기':('2008-09-12','2009-03-09'),'2020 코로나 충격':('2020-02-19','2020-03-23'),'2022 금리 긴축':('2022-01-03','2022-10-14'),'2023 은행 불안':('2023-03-08','2023-03-24')}
# Rate shock in percentage points, FX shock in simple % fraction, SPY USD shock in fraction.
SCENARIOS={'금리 +100bp':(1,0,0),'금리 -100bp':(-1,0,0),'원화 약세 (USD/KRW +10%)':(0,.1,0),'원화 강세 (USD/KRW -10%)':(0,-.1,0),'경기침체 복합 충격':(-1,.1,-.2),'스태그플레이션 복합 충격':(1,.1,-.2)}
N=5000;SEED=342026

def finite(x):return isinstance(x,(int,float,np.integer,np.floating)) and not isinstance(x,bool) and math.isfinite(x)
def clean(rows,positive=True):
    data={}
    for d,v in rows:
        try:
            d=pd.Timestamp(d).date();v=float(v)
            if START<=d<TODAY and math.isfinite(v) and (not positive or v>0):data[d.isoformat()]=v
        except (ValueError,TypeError,OverflowError):pass
    return data

def yahoo(sym,fx=False):
    p1=int(dt.datetime.combine(START,dt.time(),tzinfo=dt.timezone.utc).timestamp());p2=int(dt.datetime.combine(TODAY,dt.time(),tzinfo=dt.timezone.utc).timestamp())
    url='https://query1.finance.yahoo.com/v8/finance/chart/'+urllib.parse.quote(sym,safe='')+'?'+urllib.parse.urlencode(dict(period1=p1,period2=p2,interval='1d',includeAdjustedClose='true'))
    obj=json.loads(g.fetch(url))['chart']['result'][0];q=obj['indicators']['quote'][0];a=q['close'] if fx else obj['indicators'].get('adjclose',[{}])[0].get('adjclose')
    if not a or len(a)!=len(obj['timestamp']):raise ValueError('adjusted series unavailable')
    rows=clean(zip([dt.datetime.fromtimestamp(x,dt.timezone.utc).date() for x in obj['timestamp']],a));return rows,'Yahoo Finance '+('USD/KRW spot' if fx else 'adjusted close'),'https://finance.yahoo.com/quote/'+urllib.parse.quote(sym,safe='')+'/'

def macro(key):
    g.START=START
    code='DEXKOUS' if key=='FX' else 'DGS10';choices=[lambda:g.fred(code)]
    if key=='FX':choices.append(lambda:g.fed('USDKRW'))
    else:
        # Treasury fallback used only for recent macro fit; no fabricated long rate history.
        def treasury_recent():
            import sprint21 as wf
            return wf.treasury('US10Y')
        choices.append(treasury_recent)
    for fn in choices:
        try:
            rows,name,url,_=fn();v=clean(rows,key=='FX')
            if len(v)>=520 and (TODAY-dt.date.fromisoformat(max(v))).days<=15:return v,name,url
        except Exception:pass
    if key=='FX':return yahoo('KRW=X',True)
    raise ValueError('macro history unavailable')

def collect():
    try:old=base.read(CACHE)
    except (OSError,ValueError):old={}
    cache={};blocked=False;now=dt.datetime.now(dt.timezone.utc);keys=['FX','RATE']+list(SYMS)
    for key in keys:
        prev=old.get(key,{});stamp=prev.get('checked_at')
        if stamp and now-dt.datetime.fromisoformat(stamp)<dt.timedelta(hours=24):cache[key]=prev;continue
        if blocked and key in SYMS:cache[key]=dict(prev,status='stale' if prev.get('rows') else 'deferred_rate_limit',checked_at=now.isoformat());continue
        try:
            v,name,url=macro(key) if key in ('FX','RATE') else yahoo(key)
            if len(v)<520:raise ValueError('insufficient history')
            if (TODAY-dt.date.fromisoformat(max(v))).days>15:raise ValueError('stale history')
            cache[key]=dict(status='ok',checked_at=now.isoformat(),source=name,url=url,rows=v)
        except Exception as e:
            code=getattr(e,'code',None)
            if key in SYMS and code in (403,429):blocked=True
            cache[key]=dict(prev,status='stale' if prev.get('rows') else 'unavailable',checked_at=now.isoformat(),error='HTTP '+str(code) if code else type(e).__name__)
        time.sleep(.2)
    base.write(CACHE,cache);return cache

def series(row):
    s=pd.Series(row.get('rows',{}),dtype=float);s.index=pd.to_datetime(s.index);return s.sort_index()

def align_fx(price,fx):
    if price.empty or fx.empty:return pd.Series(dtype=float)
    # Same-day official reference or last earlier FX, max 4 calendar days. EOD retrospective, not executable intraday signal.
    m=pd.merge_asof(price.rename('p').rename_axis('date').reset_index(),fx.rename('fx').rename_axis('fxdate').reset_index(),left_on='date',right_on='fxdate',direction='backward',tolerance=pd.Timedelta(days=4));return (m.set_index('date').p*m.set_index('date').fx).dropna()

def weekly(s):
    if s.empty:return s
    # Friday label; accept last observation only from that week, not previous-week fill.
    a=s.resample('W-FRI').last();return a[a.index<pd.Timestamp(TODAY)]

def returns(s):return np.log(weekly(s)).diff().replace([np.inf,-np.inf],np.nan)

def windows(frame,h):
    # Rolling windows must be contiguous and complete; no filling holidays with zero returns.
    if frame.empty:return np.empty((0,len(frame.columns)))
    x=frame.rolling(h,min_periods=h).sum().dropna();return x.to_numpy(dtype=float)

def simulate(frame,h,n=N,seed=SEED):
    data=windows(frame,h)
    if len(data)<104:return None,len(data)
    rng=np.random.default_rng(seed+h);idx=rng.integers(0,len(data),n);a=np.expm1(data[idx]);return a,len(data)

def tail(x,alpha):
    loss=-np.asarray(x,dtype=float);q=float(np.quantile(loss,alpha));k=max(1,int(math.ceil(len(loss)*(1-alpha)-1e-9)));es=float(np.sort(loss)[-k:].mean());return dict(var=q,cvar=es)

def summary(x):
    x=np.asarray(x,dtype=float);return dict(n=len(x),mean=float(x.mean()),median=float(np.median(x)),p_loss=float((x<0).mean()),p05=float(np.quantile(x,.05)),p95=float(np.quantile(x,.95)),var95=tail(x,.95)['var'],cvar95=tail(x,.95)['cvar'],var99=tail(x,.99)['var'],cvar99=tail(x,.99)['cvar'])

def check_var(s):
    # Rolling historical one-week VaR, next-week realized exception, separate from Monte Carlo.
    a=s.to_numpy(dtype=float);n=ex=0
    for i in range(104,len(a)):
        tr=a[i-104:i];test=a[i]
        if not np.isfinite(tr).all() or not np.isfinite(test):continue
        q=np.quantile(-np.expm1(tr),.95);n+=1;ex+=int(-np.expm1(test)>q)
    return dict(n=n,exceptions=ex,rate=ex/n if n else None,target=.05)

def event_path(series_map,symbols,start,end):
    if not symbols or any(k not in series_map or series_map[k].empty for k in symbols):return None
    d=pd.concat([series_map[k].rename(k) for k in symbols],axis=1).sort_index().dropna();d=d.loc[start:end]
    if len(d)<3 or (d.index[0]-pd.Timestamp(start)).days>5 or (pd.Timestamp(end)-d.index[-1]).days>5:return None
    return d/d.iloc[0]

def realized(path,weights):
    p=path.to_numpy(dtype=float)@np.asarray(weights,dtype=float);return dict(start=path.index[0].date().isoformat(),end=path.index[-1].date().isoformat(),n=len(p),return_pct=float(p[-1]-1),mdd=float(np.min(p/np.maximum.accumulate(p)-1)),worst_day=float(np.min(p[1:]/p[:-1]-1)))

def fit_scenarios(ret,spy,fx,rate):
    if any(x.empty for x in (ret,spy,fx,rate)):return dict(status='waiting',reason='Missing macro or benchmark series')
    factors=pd.concat([ret.rename('asset'),returns(spy).rename('market'),returns(fx).rename('fx'),weekly(rate).diff().rename('rate')],axis=1).dropna().tail(156)
    if len(factors)<104:return dict(status='waiting',reason='Fewer than 104 matched weeks',n=len(factors))
    X=np.column_stack([np.ones(len(factors)),factors[['market','fx','rate']].to_numpy()]);y=factors.asset.to_numpy();b,_,rank,_=np.linalg.lstsq(X,y,rcond=None)
    if rank<4:return dict(status='waiting',reason='Singular factor matrix',n=len(factors))
    p=X@b;den=float(((y-y.mean())**2).sum());r2=1-float(((y-p)**2).sum())/den if den>0 else None
    out={}
    for name,(dr,df,dm) in SCENARIOS.items():
        delta=float(b[1]*math.log1p(dm)+b[2]*math.log1p(df)+b[3]*dr);out[name]=math.expm1(delta)
    return dict(status='ready',n=len(factors),start=factors.index[0].date().isoformat(),end=factors.index[-1].date().isoformat(),beta={'market':float(b[1]),'fx':float(b[2]),'rate_pp':float(b[3])},r2=r2,scenarios=out)

def test():
    x=np.array([-.1,-.05,0,.1]);assert tail(x,.75)['cvar']==.1 and tail(x,.75)['var']<=.1
    d=pd.DataFrame({'a':np.full(120,math.log(1.01)),'b':np.full(120,math.log(.99))},index=pd.date_range('2020-01-03',periods=120,freq='W-FRI'));a,n=simulate(d,4,20);assert n==117 and np.allclose(a[:,0],1.01**4-1) and np.allclose(a[:,1],.99**4-1);d.iloc[20]=np.nan;assert len(windows(d,4))==113
    p=pd.DataFrame({'a':[1,.8,1.1],'b':[1,1.0,1.0]},index=pd.date_range('2020-01-01',periods=3));m=realized(p,[.5,.5]);assert abs(m['mdd']+.1)<1e-8 and abs(m['return_pct']-.05)<1e-8
    fx=pd.Series([2,3],index=pd.to_datetime(['2020-01-01','2020-01-03']));price=pd.Series([10],index=pd.to_datetime(['2020-01-02']));assert align_fx(price,fx).iloc[0]==20
    print('Sprint34 tests passed: loss sign/tail, joint bootstrap, missing blocks, drawdown, backward FX')

def build(out):
    raw=collect();data={k:series(v) for k,v in raw.items()};fx=data.get('FX',pd.Series(dtype=float));rate=data.get('RATE',pd.Series(dtype=float));spy=data.get('SPY',pd.Series(dtype=float));krw={};ret={};assets={}
    for k in SYMS:
        p=data.get(k,pd.Series(dtype=float));krw[k]=p if k.endswith('.KS') else align_fx(p,fx);ret[k]=returns(krw[k]);r=ret[k].tail(261);recent=not r.dropna().empty and (TODAY-r.dropna().index[-1].date()).days<=15;result=dict(name=SYMS[k],status='ready' if recent and r.notna().sum()>=104 else 'waiting',history_start=krw[k].index[0].date().isoformat() if not krw[k].empty else None,history_end=krw[k].index[-1].date().isoformat() if not krw[k].empty else None,source_status=raw.get(k,{}).get('status'),risk={},historical={},scenario={'status':'waiting'},validation={})
        for label,h in [('1w',1),('4w',4)]:
            if recent:
                sim,n=simulate(r.to_frame(k),h)
                if sim is not None:result['risk'][label]=dict(summary(sim[:,0]),history_blocks=n)
        for event,(a,b) in EVENTS.items():
            path=event_path(krw,[k],a,b);result['historical'][event]=realized(path,[1]) if path is not None else None
        if recent:result['scenario']=fit_scenarios(ret[k],spy,fx,rate);result['validation']=check_var(r)
        assets[k]=result
    eligible=[k for k,v in assets.items() if '4w' in v['risk']];joint=dict(status='waiting',symbols=eligible,paths=[],blocks=0,presets={});portfolios={}
    if len(eligible)>=2:
        frame=pd.concat([ret[k].rename(k) for k in eligible],axis=1).sort_index().tail(261);sim,n=simulate(frame,4);joint['blocks']=n
        if sim is not None:
            joint.update(status='ready',paths=np.round(sim,6).tolist(),n=N)
            for group,members in {'공통 종목 동일비중':eligible,**PRESETS}.items():
                if not all(k in eligible for k in members):joint['presets'][group]=dict(status='waiting',members=members);continue
                w=np.array([1/len(members) if k in members else 0 for k in eligible]);joint['presets'][group]=dict(status='ready',members=members,weights=w.tolist(),risk=summary(sim@w));hist={}
                for event,(a,b) in EVENTS.items():
                    path=event_path(krw,members,a,b);hist[event]=realized(path,[1/len(members)]*len(members)) if path is not None else None
                shocks={}
                for name in SCENARIOS:
                    vals=[assets[k]['scenario'].get('scenarios',{}).get(name) for k in members];shocks[name]=float(np.mean(vals)) if all(finite(v) for v in vals) else None
                portfolios[group]=dict(historical=hist,scenarios=shocks)
    meta={k:dict(status=v.get('status'),source=v.get('source'),url=v.get('url'),n=len(v.get('rows',{})),start=min(v.get('rows',{}),default=None),end=max(v.get('rows',{}),default=None),checked_at=v.get('checked_at'),error=v.get('error')) for k,v in raw.items()}
    data=dict(generated_at=base.now(),currency='KRW',assets=assets,joint=joint,portfolios=portfolios,events=EVENTS,scenario_definitions=SCENARIOS,sources=meta,method='5000 seeded Monte Carlo block resamples of up to 261 recent weekly returns, 1/4-week contiguous blocks. Common portfolio resamples preserve observed dependence; buy-and-hold, no leverage or fees. Loss VaR=quantile(-return), CVaR=mean worst tail. Retrospective adjusted close × backward USD/KRW. No data fill. Scenario regression on weekly SPY USD, USD/KRW and US10Y changes (noncausal, shocks can exceed observed range).')
    out=pathlib.Path(out);base.write(out/'stress34.json',data);(out/'stress34.html').write_text(HTML,encoding='utf8');
    for f in ('index.html','platform.html','portfolio.html','valuation33.html','globalrisk.html'):ui.link(out/f,'stress34.html','시나리오 스트레스 테스트 · Sprint 34 →')
    print('Sprint34',json.dumps(dict(assets={k:{'risk':list(v['risk']),'scenario':v['scenario']['status'],'historical':sum(x is not None for x in v['historical'].values())} for k,v in assets.items()},joint=joint['status'],blocks=joint['blocks'],sources={k:v['status'] for k,v in meta.items()}),ensure_ascii=False),flush=True)

HTML=r'''<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SignalBoard | 시장 스트레스 테스트</title><style>*{box-sizing:border-box}body{margin:0;background:#f4f6f9;color:#243449;font:14px/1.6 system-ui,sans-serif}header{background:white;padding:18px 5%;display:flex;flex-wrap:wrap;gap:18px;border-bottom:1px solid #dbe3eb}a{color:#245e9b}main{max-width:1180px;margin:auto;padding:24px 18px}section{background:white;border:1px solid #dbe3eb;border-radius:9px;padding:18px;margin:16px 0}h1{font-size:28px}h2{font-size:20px}table{width:100%;border-collapse:collapse;white-space:nowrap}th,td{text-align:left;padding:10px;border-bottom:1px solid #e1e7ef}th{background:#f1f4f8}.scroll{overflow:auto}.muted{font-size:13px;color:#596a80}input,select,button{font:inherit;border:1px solid #becbd7;border-radius:5px;padding:8px}input{width:85px}button{background:#245e9b;color:white;cursor:pointer}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:8px}.field{display:flex;justify-content:space-between;align-items:center;gap:8px}svg{width:100%;height:230px}</style></head><body><header><b>SignalBoard</b><a href="index.html">시장 대시보드</a><a href="portfolio.html">포트폴리오</a><a href="valuation33.html">기업 가치평가</a></header><main><h1>시장 스트레스 테스트</h1><p id="stamp" class="muted">로딩 중</p><section><h2>기업·자산별 Monte Carlo 위험</h2><label>보유기간 <select id="h"><option value="1w">1주</option><option value="4w" selected>4주</option></select></label><div class="scroll"><table id="assets"></table></div><p class="muted">원화 기준 보유수익률의 음수=손실. VaR는 손실 분위수, CVaR는 최악 구간 평균 손실입니다. 손실 한도가 아닙니다.</p></section><section><h2>포트폴리오 위험분포 · 4주</h2><select id="preset" aria-label="포트폴리오"><option value="">사용자 비중</option></select><div id="weights" class="grid"></div><button id="calc">위험 계산</button><p id="pstatus" role="status"></p><div class="scroll"><table id="prisk"></table></div><svg id="hist" role="img" aria-label="포트폴리오 수익률 분포" viewBox="0 0 760 230"></svg><p class="muted">동일한 5,000개 공동 시나리오로 비중 합 100%인 롱온리 가상 포트폴리오를 계산합니다. 실제 투자 권유가 아닙니다.</p></section><section><h2>금리 · 환율 · 경기침체 시나리오</h2><div class="scroll"><table id="shocks"></table></div><p class="muted">US10Y 변화(bp), USD/KRW 변화(%), SPY USD 변화(%)의 선형 로그 민감도. 미래 충격의 인과 추정이나 확률이 아닌 가정입니다.</p></section><section><h2>과거 금융위기 실측</h2><select id="event" aria-label="위기"></select><div class="scroll"><table id="events"></table></div><p class="muted">실제 수정종가 및 환율 기준 매수 후 보유 수익률과 최대낙폭. 지정 구간의 시작·종료를 확보하지 못하면 보류합니다. 현재 상장종목의 후향 분석에는 생존편향이 있습니다.</p></section><section><h2>데이터 확보 상태 및 검증</h2><div class="scroll"><table id="sources"></table></div><p id="method" class="muted"></p><a href="stress34.json">분석 결과 JSON</a></section></main><script>const $=x=>document.getElementById(x),el=(t,v)=>{let e=document.createElement(t);e.textContent=v??'—';return e},pct=x=>Number.isFinite(x)?(x*100).toFixed(2)+'%':'—';function row(t,vs,h=false){let r=el('tr','');vs.forEach(v=>r.append(el(h?'th':'td',v)));t.append(r)}function quant(a,p){let x=(a.length-1)*p,i=Math.floor(x);return a[i]+(a[Math.min(i+1,a.length-1)]-a[i])*(x-i)}function risk(vals){let loss=vals.map(x=>-x).sort((a,b)=>a-b),n=vals.length;let tail=p=>loss.slice(n-Math.max(1,Math.ceil(n*(1-p)-1e-9))).reduce((a,b)=>a+b,0)/Math.max(1,Math.ceil(n*(1-p)-1e-9));return [vals.reduce((a,b)=>a+b,0)/n,vals.filter(x=>x<0).length/n,quant(loss,.95),tail(.95),quant(loss,.99),tail(.99)]}function hist(vals){let svg=$('hist');svg.replaceChildren();if(!vals.length)return;let min=Math.min(...vals),max=Math.max(...vals);if(max<=min)max=min+.001;let n=32,c=Array(n).fill(0);for(let v of vals)c[Math.min(n-1,Math.floor((v-min)/(max-min)*n))]++;let peak=Math.max(...c),ns='http://www.w3.org/2000/svg';for(let i=0;i<n;i++){let r=document.createElementNS(ns,'rect');r.setAttribute('x',40+i*21);r.setAttribute('y',190-c[i]/peak*165);r.setAttribute('width',19);r.setAttribute('height',c[i]/peak*165);r.setAttribute('fill','#5084b0');svg.append(r)}for(let [x,v] of [[40,min],[375,(min+max)/2],[710,max]]){let t=document.createElementNS(ns,'text');t.setAttribute('x',x);t.setAttribute('y',215);t.setAttribute('fill','#53677d');t.setAttribute('text-anchor','middle');t.textContent=pct(v);svg.append(t)}}fetch('stress34.json',{cache:'no-store'}).then(r=>{if(!r.ok)throw Error(r.status);return r.json()}).then(d=>{$('stamp').textContent='갱신 '+new Date(d.generated_at).toLocaleString('ko-KR',{timeZone:'Asia/Seoul'})+' KST · KRW · 연구용';function drawAssets(){let t=$('assets'),h=$('h').value;t.replaceChildren();row(t,['자산','상태','표본','VaR 95','CVaR 95','VaR 99','CVaR 99','손실확률','1주 VaR 실측 초과율'],true);for(let v of Object.values(d.assets)){let a=v.risk[h]||{};row(t,[v.name,v.status,a.history_blocks,pct(a.var95),pct(a.cvar95),pct(a.var99),pct(a.cvar99),pct(a.p_loss),pct(v.validation?.rate)])}}$('h').onchange=drawAssets;drawAssets();let j=d.joint,fields=[];for(let k of j.symbols){let l=el('label',d.assets[k].name);l.className='field';let x=document.createElement('input');x.type='number';x.min=0;x.max=100;x.step=.01;x.value=(100/j.symbols.length).toFixed(6);l.append(x);$('weights').append(l);fields.push(x)}for(let [k,v] of Object.entries(j.presets)){if(v.status==='ready'){let o=el('option',k);o.value=k;$('preset').append(o)}}function calc(){let w=fields.map(x=>Number(x.value)),sum=w.reduce((a,b)=>a+b,0);$('prisk').replaceChildren();$('hist').replaceChildren();if(j.status!=='ready'||Math.abs(sum-100)>.01||w.some(x=>!Number.isFinite(x)||x<0||x>100)){$('pstatus').textContent='공동 관측치 부족 또는 비중 합계 100% 필요 · 현재 '+sum.toFixed(2)+'%';return}let vals=j.paths.map(x=>x.reduce((a,v,i)=>a+v*w[i]/sum,0));row($('prisk'),['평균수익률','손실확률','VaR95','CVaR95','VaR99','CVaR99'],true);row($('prisk'),risk(vals).map(pct));$('pstatus').textContent=j.paths.length+'개 무작위 경로 · '+j.blocks+'개 역사적 공동 블록';hist(vals)}$('calc').onclick=calc;$('preset').onchange=()=>{let v=j.presets[$('preset').value];if(v){v.weights.forEach((w,i)=>fields[i].value=(100*w).toFixed(6));calc()}};calc();let defs=Object.keys(d.scenario_definitions);row($('shocks'),['기업/포트폴리오','R²',...defs],true);for(let v of Object.values(d.assets))row($('shocks'),[v.name,v.scenario?.r2?.toFixed(3),...defs.map(k=>pct(v.scenario?.scenarios?.[k]))]);for(let [k,v] of Object.entries(d.portfolios))row($('shocks'),[k,'—',...defs.map(x=>pct(v.scenarios[x]))]);for(let k of Object.keys(d.events)){let o=el('option',k);o.value=k;$('event').append(o)}function ev(){let t=$('events'),k=$('event').value;t.replaceChildren();row(t,['기업/포트폴리오','시작','종료','관측수','누적수익률','MDD'],true);for(let [label,v] of [...Object.values(d.assets).map(x=>[x.name,x]),...Object.entries(d.portfolios)]){let x=v.historical[k];row(t,[label,x?.start,x?.end,x?.n,pct(x?.return_pct),pct(x?.mdd)])}}$('event').onchange=ev;ev();row($('sources'),['데이터','상태','관측수','시작','종료','제공처'],true);for(let [k,v] of Object.entries(d.sources))row($('sources'),[k,v.status,v.n,v.start,v.end,v.source]);$('method').textContent=d.method}).catch(e=>$('stamp').textContent='로딩 실패: '+e.message)</script></body></html>'''
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('command',choices=['test','build']);p.add_argument('--out',default='site');a=p.parse_args();test() if a.command=='test' else build(a.out)
