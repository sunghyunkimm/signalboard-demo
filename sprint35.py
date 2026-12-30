"""Sprint 35: long-only allocation lab, chronological simulations, no trading."""
import argparse, datetime as dt, html, json, math
from pathlib import Path
import numpy as np
import pandas as pd
from scipy.optimize import minimize
from lightgbm import LGBMClassifier
import sprint34 as stress
import sprint29 as base
import sprint30 as ui

LOOKBACK=104; MIN_WEEKS=156; MAX_WEEKS=261; REBAL=4; COSTS=(0,10,25,50)
STRATEGIES={'hold':'동일비중 단순보유','equal':'동일비중 리밸런싱','minvar':'Markowitz 최소분산','sharpe':'Markowitz 최대 Sharpe','parity':'Risk Parity','ai':'AI 위험조정 Risk Parity'}

def stats(r):
    x=np.asarray(r,dtype=float);mu=x.mean(axis=0)*52;cov=np.atleast_2d(np.cov(x,rowvar=False))*52
    cov=.9*cov+.1*np.diag(np.diag(cov))+np.eye(len(mu))*1e-8
    return mu,cov

def solve(mu,cov,kind,target=None):
    n=len(mu);x=np.full(n,1/n);constraints=[dict(type='eq',fun=lambda w:w.sum()-1)]
    if kind=='frontier':
        a=int(np.argmin(mu));b=int(np.argmax(mu));span=mu[b]-mu[a]
        if span<1e-10:return solve(mu,cov,'minvar')
        x=np.zeros(n);x[b]=(target-mu[a])/span;x[a]=1-x[b]
        constraints.append(dict(type='eq',fun=lambda w:float(w@mu-target)))
    if kind=='sharpe':fun=lambda w:-float(w@mu)/math.sqrt(max(float(w@cov@w),1e-12))
    else:fun=lambda w:float(w@cov@w)
    m=minimize(fun,x,bounds=[(0.,1.)]*n,constraints=constraints,method='SLSQP',options={'maxiter':200,'ftol':1e-11})
    if not m.success or not np.isfinite(m.x).all() or abs(m.x.sum()-1)>1e-5:raise ValueError('allocation optimization failed: '+str(m.message))
    w=np.maximum(m.x,0);w=w/w.sum()
    if kind=='frontier' and abs(w@mu-target)>1e-5:raise ValueError('frontier target not met')
    return w

def parity(cov):
    # Convex risk-budgeting objective: normalized x has equal variance contributions.
    n=len(cov);b=np.full(n,1/n);diag=np.sqrt(np.maximum(np.diag(cov),1e-10));x=b/diag
    def obj(z):return float(.5*z@cov@z-b@np.log(z))
    def jac(z):return cov@z-b/z
    m=minimize(obj,x,jac=jac,method='L-BFGS-B',bounds=[(1e-8,None)]*n,options={'ftol':1e-13,'gtol':1e-8,'maxiter':500})
    if not m.success or not np.isfinite(m.x).all():raise ValueError('risk parity optimization failed')
    w=m.x/m.x.sum();rc=w*(cov@w)/(w@cov@w)
    if np.max(np.abs(rc-b))>.015:raise ValueError('risk contribution convergence failed')
    return w

def adjusted(cov,p):
    # Nonnegative risk scores inflate covariance scale by up to 2x vol; no leverage.
    d=1+np.asarray(p,dtype=float);return cov*np.outer(d,d)

def point(w,mu,cov):
    v=math.sqrt(float(w@cov@w));ret=float(w@mu)
    return dict(weights=w.tolist(),mean=ret,vol=v,sharpe=ret/v if v>0 else None,contribution=(w*(cov@w)/(v*v)).tolist())

def strategies(mu,cov,prob=None):
    n=len(mu);w={'hold':np.full(n,1/n),'equal':np.full(n,1/n),'minvar':solve(mu,cov,'minvar'),'sharpe':solve(mu,cov,'sharpe'),'parity':parity(cov)}
    if prob is not None:w['ai']=parity(adjusted(cov,prob))
    return w

def frontier(mu,cov):
    lo=solve(mu,cov,'minvar');a=float(lo@mu);b=float(mu.max());out=[]
    for t in np.linspace(a,b,18):
        try:out.append(point(solve(mu,cov,'frontier',float(t)),mu,cov))
        except ValueError:continue
    return out

def features(r):
    # Pooled weekly asset data. Each feature at t uses information through t only.
    f=[r,r.rolling(4).mean(),r.rolling(12).mean(),r.rolling(4).std(),r.rolling(12).std(),(1+r).rolling(4).apply(np.prod,raw=True)-1]
    return np.stack([x.to_numpy() for x in f],axis=2)

def predict(r,f,end):
    # Fit through feature t=end-1, last label observed at end; predict next week from end.
    x=f[:end].reshape(-1,f.shape[-1]);y=(r.iloc[1:end+1].to_numpy().reshape(-1)<-.02).astype(int)
    ok=np.isfinite(x).all(axis=1);z=f[end]
    if ok.sum()<100 or len(np.unique(y[ok]))<2 or not np.isfinite(z).all():return None
    model=LGBMClassifier(n_estimators=55,num_leaves=9,min_child_samples=20,learning_rate=.06,verbosity=-1,n_jobs=1,random_state=35)
    model.fit(x[ok],y[ok]);return np.asarray(model.predict_proba(z)[:,1],dtype=float)

def universe(raw):
    fx=stress.series(raw.get('FX',{}));series={}
    for k in stress.SYMS:
        p=stress.series(raw.get(k,{}));p=p if k.endswith('.KS') else stress.align_fx(p,fx)
        if p.empty:continue
        s=np.expm1(stress.returns(p));s=s.replace([np.inf,-np.inf],np.nan)
        if len(s.dropna())>=MIN_WEEKS and (stress.TODAY-s.dropna().index[-1].date()).days<=15:series[k]=s
    # Fixed ordered groups; require consecutive observations with no synthesized prices.
    choices=[list(stress.SYMS),['NVDA','AAPL','MSFT','AMD','SPY','QQQ','TLT','GLD'],['SPY','QQQ','TLT','GLD'],['NVDA','AAPL','MSFT','AMD'],['005930.KS','000660.KS']]
    best=None;used=[]
    for group in choices:
        keys=[k for k in group if k in series]
        if len(keys)<2:continue
        x=pd.concat([series[k].rename(k) for k in keys],axis=1).sort_index().tail(MAX_WEEKS).asfreq('W-FRI')
        block=x.iloc[(np.where(x.isna().any(axis=1))[0][-1]+1 if x.isna().any(axis=1).any() else 0):]
        if len(block)>=MIN_WEEKS and (best is None or len(keys)>len(used)):
            best=block;used=keys
    return best,used,{k:{'source':v.get('source'),'status':v.get('status'),'n':len(v.get('rows',{}))} for k,v in raw.items()}

def simulate(r):
    # Signal through i-1; execute at close i, then hold through i+1. Same dates for every strategy.
    n=r.shape[1];f=features(r);names=list(STRATEGIES);pos={};wealth={k:{c:1. for c in COSTS} for k in names};paths={k:{c:[1.] for c in COSTS} for k in names};turn={k:0. for k in names};fees={k:{c:0. for c in COSTS} for k in names};dates=[r.index[LOOKBACK].date().isoformat()];rebalances=[];ai_n=0;last_target={}
    for i in range(LOOKBACK,len(r)-1):
        reb=(i-LOOKBACK)%REBAL==0
        if reb:
            mu,cov=stats(r.iloc[i-LOOKBACK:i]);p=predict(r,f,i-1);ai_n+=int(p is not None)
            target=strategies(mu,cov,p)
            if 'ai' not in target:target['ai']=target['parity'].copy()
            log=dict(signal_day=r.index[i-1].date().isoformat(),execution_day=r.index[i].date().isoformat(),probability=p.tolist() if p is not None else None,turnover={})
            for k in names:
                w=target[k];last_target[k]=w.tolist()
                if k=='hold' and k in pos:log['turnover'][k]=0.;continue
                tr=1. if k not in pos else float(np.abs(w-pos[k]).sum());turn[k]+=tr;log['turnover'][k]=tr
                for c in COSTS:
                    cost=wealth[k][c]*tr*c/10000;fees[k][c]+=cost;wealth[k][c]-=cost
                pos[k]=w.copy()
            rebalances.append(log)
        a=r.iloc[i+1].to_numpy();dates.append(r.index[i+1].date().isoformat())
        for k in names:
            growth=float(1+pos[k]@a)
            if growth<=0:raise ValueError('invalid portfolio growth')
            pos[k]=pos[k]*(1+a)/growth
            for c in COSTS:wealth[k][c]*=growth;paths[k][c].append(wealth[k][c])
    result={}
    for k in names:
        by={}
        for c in COSTS:
            a=np.asarray(paths[k][c]);ret=a[1:]/a[:-1]-1;vol=float(ret.std(ddof=1)*math.sqrt(52));annual=float(ret.mean()*52);mdd=float(np.min(a/np.maximum.accumulate(a)-1))
            by[str(c)]=dict(cumulative=float(a[-1]-1),cagr=float(a[-1]**(52/len(ret))-1),vol=vol,sharpe=annual/vol if vol>1e-12 else None,mdd=mdd,turnover=turn[k],fees=fees[k][c],path=a.tolist())
        result[k]=by
    return dict(dates=dates,strategies=result,rebalance_count=len(rebalances),ai_rebalances=ai_n,rebalance_log=rebalances,last_weights=last_target)

def existing_signals(out,keys):
    # Frozen published prospective 3-session scores; never insert into retrospective model backtest.
    now=pd.Timestamp.now(tz='UTC');scores={};status='missing';detail={}
    try:
        import sprint23
        book=json.loads((out/'mlops.json').read_text(encoding='utf8'))['ledger'];sprint23.verify(book)
        for k in keys:
            recs=book.get(k,{})
            if not recs:continue
            q=recs[max(recs)]['forecast'];issued=pd.Timestamp(q['issued_at']);end=pd.Timestamp(q['targets'][-1],tz='UTC')+pd.Timedelta(days=1)
            if issued<=now<end and now-issued<=pd.Timedelta(days=7):scores[k]=float(q['score']);detail[k]={'score':scores[k],'origin':q['origin'],'issued_at':q['issued_at'],'target_end':q['targets'][-1]}
        status='partial' if scores else 'no_active_forecasts'
    except Exception:status='unavailable'
    return scores,dict(status=status,matched=len(scores),signals=detail)

def run(out):
    out=Path(out);raw=base.read(stress.CACHE);r,keys,sources=universe(raw);data=dict(schema='signalboard-allocation-v1',generated_at=base.now(),currency='KRW',status='waiting',sources=sources,keys=keys,lookback=LOOKBACK,rebalance_weeks=REBAL,cost_bps=list(COSTS),method='Adjusted close in KRW; 104-week rolling mean and shrunk covariance; 4-week trading cycle, one-week decision lag; long-only, fully invested, risk-free rate 0. Cost per gross traded notional, no taxes. Research simulation, fixed current universe, survivorship bias. Historical AI pooled LightGBM predicts next weekly loss >2%; live Sprint23 prospective scores separately overlaid; no backfilled issuance.')
    if r is not None:
        mu,cov=stats(r.tail(LOOKBACK));p=predict(r,features(r),len(r)-1);w=strategies(mu,cov,p);scores,ledger=existing_signals(out,keys)
        if scores and p is not None:
            q=np.array([scores.get(k,p[i]) for i,k in enumerate(keys)]);w['live']=parity(adjusted(cov,q));ledger['fallback']='Unmatched assets use weekly experimental model; mixed forecast horizons. Not a performance comparison.'
        data.update(status='ready',start=r.index[0].date().isoformat(),end=r.index[-1].date().isoformat(),weeks=len(r),frontier=frontier(mu,cov),allocations={k:point(v,mu,cov) for k,v in w.items()},historical_ai={k:float(p[i]) for i,k in enumerate(keys)} if p is not None else {},existing_ai=ledger,backtest=simulate(r))
    base.write(out/'allocation35.json',data);(out/'allocation35.html').write_text(HTML,encoding='utf8')
    for name in ('index.html','platform.html','portfolio.html','stress34.html','globalrisk.html'):ui.link(out/name,'allocation35.html','AI 포트폴리오 최적화 · Sprint 35 →')
    print('Sprint35',json.dumps({k:data.get(k) for k in ('status','weeks','keys','existing_ai')},ensure_ascii=False),flush=True)

def test():
    cov=np.diag([.04,.16]);w=parity(cov);assert np.allclose(w,[2/3,1/3],atol=1e-4);mu=np.array([.07,.15]);assert np.allclose(solve(mu,cov,'minvar'),[.8,.2],atol=1e-4);assert len(frontier(mu,cov))>=16
    rng=np.random.default_rng(35);r=pd.DataFrame(rng.normal(.002,.035,(160,3)),index=pd.date_range('2020-01-03',periods=160,freq='W-FRI'),columns=list('ABC'));a=simulate(r)
    assert a['ai_rebalances']>0 and a['rebalance_count']>0
    for v in a['strategies'].values():assert v['0']['cumulative']>=v['50']['cumulative']-1e-10 and len(v['10']['path'])==len(a['dates'])
    assert all(x['signal_day']<x['execution_day'] for x in a['rebalance_log']);assert abs(a['strategies']['hold']['10']['turnover']-1)<1e-10
    print('Sprint35 tests passed: minimum variance, equal risk, frontier, chronology, initial cost and cost monotonicity',flush=True)

HTML=r'''<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SignalBoard | 포트폴리오 최적화</title><style>*{box-sizing:border-box}body{margin:0;background:#f4f6f9;color:#25374a;font:14px/1.6 system-ui,sans-serif}header{background:#fff;border-bottom:1px solid #dce4ec;padding:18px 5%;display:flex;gap:18px;flex-wrap:wrap}a{color:#245e9b}main{max-width:1180px;margin:auto;padding:24px 18px}h1{font-size:28px}h2{font-size:20px}section{background:white;border:1px solid #dbe3eb;border-radius:8px;padding:18px;margin:16px 0}.muted{color:#576779;font-size:13px}table{width:100%;border-collapse:collapse;white-space:nowrap}th,td{padding:10px;border-bottom:1px solid #e1e7ef;text-align:left}th{background:#eef3f7}.scroll{overflow:auto}select{font:inherit;padding:7px;border:1px solid #bac9d7;border-radius:5px}svg{width:100%;height:auto;min-height:230px}.legend{display:flex;gap:14px;flex-wrap:wrap}.sw{display:inline-block;width:12px;height:12px;margin-right:5px}.empty{border-left:3px solid #b58b44;padding:10px;background:#faf5e9}</style></head><body><header><b>SignalBoard</b><a href="index.html">시장 대시보드</a><a href="portfolio.html">포트폴리오</a><a href="stress34.html">스트레스 테스트</a></header><main><h1>AI 포트폴리오 최적화</h1><p id="stamp">데이터 확인 중</p><div id="empty" class="empty" hidden>공동 관측치가 156주 미만이거나 가격·환율이 누락되어 계산을 보류했습니다.</div><div id="content" hidden><section><h2>효율적 투자선 · Markowitz</h2><svg id="frontier" viewBox="0 0 820 330" role="img" aria-label="연율 변동성 대비 과거 평균 수익률"></svg><p class="muted">최근 104주 평균 및 공분산으로 추정한 제약 최적화 결과. 미래 수익률 예측이나 추천이 아닙니다.</p></section><section><h2>현재 모델별 가상 자산 배분</h2><div class="scroll"><table id="alloc"></table></div><h3>위험 기여도</h3><div class="scroll"><table id="contrib"></table></div></section><section><h2>거래비용 반영 백테스트</h2><label>매수·매도 거래금액 기준 비용 <select id="cost"><option value="0">0 bp</option><option value="10" selected>10 bp (0.10%)</option><option value="25">25 bp (0.25%)</option><option value="50">50 bp (0.50%)</option></select></label><div class="legend" id="legend"></div><svg id="back" viewBox="0 0 820 330" role="img" aria-label="순자산 누적수익률"></svg><div class="scroll"><table id="performance"></table></div><p id="period" class="muted"></p></section><section><h2>AI 위험 예측 연동</h2><p id="ledger"></p><div class="scroll"><table id="signal"></table></div><p class="muted">실험 모델은 다음 주 수익률 -2% 미만 확률을 학습하고 실제 원장은 별도 3거래일 위험 점수입니다. 실측 원장 점수는 현재 가상 배분에만 적용하고 과거 성과에는 사용하지 않습니다. 서로 다른 예측 기간을 혼합하므로 하나의 검증된 확률로 해석할 수 없습니다.</p></section></div><section><h2>수집 상태 및 실험 기준</h2><div class="scroll"><table id="source"></table></div><p class="muted" id="method"></p></section></main><script>
const $=id=>document.getElementById(id),pct=x=>Number.isFinite(x)?(x*100).toFixed(2)+'%':'—',num=x=>Number.isFinite(x)?x.toFixed(2):'—',labels={hold:'동일비중 보유',equal:'동일비중 재조정',minvar:'최소분산',sharpe:'최대 Sharpe',parity:'Risk Parity',ai:'AI Risk Parity',live:'실시간 원장 결합 (가상)'},colors=['#6b7280','#6386a8','#135c99','#ce8738','#498d78','#964d8d','#a52e38'];function row(t,x,h=false){let tr=document.createElement('tr');x.forEach(v=>{let c=document.createElement(h?'th':'td');c.textContent=v??'—';tr.append(c)});t.append(tr)}const NS='http://www.w3.org/2000/svg';function shape(s,tag,a,txt){let e=document.createElementNS(NS,tag);Object.entries(a).forEach(([k,v])=>e.setAttribute(k,v));if(txt!==undefined)e.textContent=txt;s.append(e);return e}function axis(svg,xx,yy,xf,yf){svg.replaceChildren();let l=78,r=790,t=24,b=280;let xmin=Math.min(...xx),xmax=Math.max(...xx),ymin=Math.min(...yy),ymax=Math.max(...yy);if(xmax===xmin)xmax=xmin+1;if(ymax===ymin)ymax=ymin+.01;const x=v=>l+(v-xmin)/(xmax-xmin)*(r-l),y=v=>b-(v-ymin)/(ymax-ymin)*(b-t);for(let i=0;i<=4;i++){let vx=xmin+(xmax-xmin)*i/4,vy=ymin+(ymax-ymin)*i/4;shape(svg,'line',{x1:l,x2:r,y1:y(vy),y2:y(vy),stroke:'#dce5ed'});shape(svg,'text',{x:8,y:y(vy)+4,fill:'#576779','font-size':12},yf(vy));shape(svg,'text',{x:x(vx),y:303,fill:'#576779','font-size':11,'text-anchor':'middle'},xf(vx))}return [x,y]}function line(svg,pts,x,y,color){shape(svg,'polyline',{points:pts.map(p=>x(p[0])+','+y(p[1])).join(' '),fill:'none',stroke:color,'stroke-width':2.5})}fetch('allocation35.json',{cache:'no-store'}).then(r=>{if(!r.ok)throw Error(r.status);return r.json()}).then(d=>{$('stamp').textContent='갱신 '+new Date(d.generated_at).toLocaleString('ko-KR',{timeZone:'Asia/Seoul'})+' KST · KRW · '+d.status;$('method').textContent=d.method;row($('source'),['자산','수집 상태','관측수','출처'],true);for(let [k,v] of Object.entries(d.sources))row($('source'),[k,v.status,v.n,v.source]);if(d.status!=='ready'){$('empty').hidden=false;return}$('content').hidden=false;let ks=d.keys,w=Object.entries(d.allocations);row($('alloc'),['전략',...ks,'과거 평균수익률','연율 변동성','Sharpe'],true);row($('contrib'),['전략',...ks],true);w.forEach(([k,v])=>{row($('alloc'),[labels[k],...v.weights.map(pct),pct(v.mean),pct(v.vol),num(v.sharpe)]);row($('contrib'),[labels[k],...v.contribution.map(pct)])});let f=d.frontier;let [x,y]=axis($('frontier'),[...f.map(v=>v.vol),...w.map(v=>v[1].vol)],[...f.map(v=>v.mean),...w.map(v=>v[1].mean)],pct,pct);line($('frontier'),f.map(v=>[v.vol,v.mean]),x,y,'#245e9b');w.forEach(([k,v],i)=>{shape($('frontier'),'circle',{cx:x(v.vol),cy:y(v.mean),r:5,fill:colors[i]});shape($('frontier'),'text',{x:x(v.vol)+6,y:y(v.mean)-5,fill:colors[i],'font-size':10},labels[k])});let b=d.backtest,entries=Object.entries(b.strategies);function draw(){let c=$('cost').value,perf=$('performance');perf.replaceChildren();row(perf,['전략','누적수익률','CAGR','MDD','Sharpe','연율 변동성','누적 거래금액/자산','누적 비용/초기자산'],true);let paths=entries.map(([k,v])=>v[c].path.map((n,i)=>[i,n-1]));let [xx,yy]=axis($('back'),paths[0].map(p=>p[0]),paths.flatMap(p=>p.map(q=>q[1])),n=>b.dates[Math.round(n)]||'',pct);$('legend').replaceChildren();entries.forEach(([k,v],i)=>{let a=v[c];line($('back'),paths[i],xx,yy,colors[i]);let s=document.createElement('span'),dot=document.createElement('i');dot.className='sw';dot.style.background=colors[i];s.append(dot,labels[k]);$('legend').append(s);row(perf,[labels[k],pct(a.cumulative),pct(a.cagr),pct(a.mdd),num(a.sharpe),pct(a.vol),num(a.turnover)+'x',pct(a.fees)])})}$('cost').onchange=draw;draw();$('period').textContent=b.dates[0]+' ~ '+b.dates.at(-1)+' · '+b.rebalance_count+'회 재조정 · AI 예측 '+b.ai_rebalances+'회 · 결정일과 체결일 1주 분리';$('ledger').textContent='원장 상태 '+d.existing_ai.status+' · 유효 신호 '+d.existing_ai.matched+'개';row($('signal'),['자산','실험 LightGBM 주간 손실 확률','기존 발행 위험 점수','기준일','목표 종료일'],true);ks.forEach(k=>{let s=d.existing_ai.signals[k];row($('signal'),[k,pct(d.historical_ai[k]),pct(s?.score),s?.origin,s?.target_end])})}).catch(e=>{$('stamp').textContent='로딩 오류: '+e.message})</script></body></html>'''

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('command',choices=['test','build']);p.add_argument('--out',default='site');a=p.parse_args();test() if a.command=='test' else run(a.out)
