"""Sprint 22: nested chronological Optuna tuning, soft voting and SHAP research."""
import argparse, datetime as dt, html, json, statistics
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import pandas as pd
import optuna
from sklearn.metrics import f1_score, roc_auc_score
from lightgbm import LGBMClassifier
from xgboost import XGBClassifier
from sklearn.ensemble import RandomForestClassifier
import sprint21 as s

SCHEMA='signalboard-optimization-v1'
TRIALS=6; SEED=42; INNER=63
NAMES=s.MODELS; ALL=tuple('Fixed '+n for n in NAMES)+tuple('Tuned '+n for n in NAMES)+('Ensemble',)
REGIMES=('상승','하락','횡보','미확인')
optuna.logging.set_verbosity(optuna.logging.WARNING)
DEFAULT={
 'LightGBM':dict(n_estimators=100,max_depth=3,learning_rate=.035,min_child_samples=15,reg_lambda=2.),
 'XGBoost':dict(n_estimators=100,max_depth=3,learning_rate=.035,min_child_weight=1.,reg_lambda=1.),
 'Random Forest':dict(n_estimators=100,max_depth=5,min_samples_leaf=12)}

def params(trial,name):
    p={'n_estimators':trial.suggest_categorical('n_estimators',[60,100,140])}
    if name=='Random Forest':
        p['max_depth']=trial.suggest_int('max_depth',3,9);p['min_samples_leaf']=trial.suggest_int('min_samples_leaf',5,24)
    else:
        p['max_depth']=trial.suggest_int('max_depth',2,5);p['learning_rate']=trial.suggest_float('learning_rate',.02,.1,log=True);p['reg_lambda']=trial.suggest_float('reg_lambda',.1,5,log=True)
        if name=='LightGBM':p['min_child_samples']=trial.suggest_int('min_child_samples',10,35)
        else:p['min_child_weight']=trial.suggest_float('min_child_weight',.5,5,log=True)
    return p

def model(name,p):
    if name=='LightGBM':return LGBMClassifier(**dict(s.r.PARAMS,**p,num_leaves=2**p['max_depth']-1))
    if name=='XGBoost':return XGBClassifier(**p,tree_method='hist',n_jobs=2,random_state=SEED,eval_metric='logloss')
    return RandomForestClassifier(**p,n_jobs=2,random_state=SEED)

def inner_splits(outer):
    # Only the outer training block enters the search; purge label horizons.
    n=len(outer)
    for pos in (n-2*INNER,n-INNER):
        if pos<200:continue
        boundary=outer.date.iloc[pos];a=outer.iloc[:pos].copy();a=a[a.target_end<boundary];b=outer.iloc[pos:pos+INNER].copy()
        if pos+INNER<n:b=b[b.target_end<outer.date.iloc[pos+INNER]]
        if len(a)<180 or len(b)<30:continue
        cut=a.rms.quantile(.75);a['label']=(a.rms>=cut).astype(int);b['label']=(b.rms>=cut).astype(int)
        assert a.target_end.max()<b.date.min()
        if a.label.nunique()==2 and b.label.nunique()==2:yield a,b

def tune(name,tr,fields,trials=TRIALS):
    folds=list(inner_splits(tr))
    if not folds:return DEFAULT[name],dict(status='fallback',trials=0,inner_folds=0,score=None,default_score=None,params=DEFAULT[name])
    def objective(trial):
        p=params(trial,name);auc=[]
        for a,b in folds:
            m=model(name,p);m.fit(a[fields],a.label)
            auc.append(roc_auc_score(b.label,m.predict_proba(b[fields])[:,1]))
        return float(statistics.mean(auc))
    study=optuna.create_study(direction='maximize',sampler=optuna.samplers.TPESampler(seed=SEED,n_startup_trials=3))
    study.enqueue_trial(DEFAULT[name]);study.optimize(objective,n_trials=trials,n_jobs=1,show_progress_bar=False)
    return study.best_params,dict(status='ready',trials=len(study.trials),inner_folds=len(folds),score=float(study.best_value),default_score=float(study.trials[0].value),params=study.best_params)

def threshold(y,p):
    return float(max(np.arange(.10,.901,.025).round(3),key=lambda z:(f1_score(y,p>=z,zero_division=0),z))) if len(set(y))==2 else .5

def market_regime():
    try:
        dates,_,adj,url=s.yahoo('SPY')
        sessions=s.r.schedule(s.START,s.TODAY).index.strftime('%Y-%m-%d');series=pd.Series({d:float(v) for d,v in zip(dates,adj) if d<s.TODAY.isoformat() and s.r.finite(v) and v>0}).reindex(sessions)
        ret=series.pct_change(63,fill_method=None).dropna();reg={d:('상승' if v>=.05 else '하락' if v<=-.05 else '횡보') for d,v in ret.items()}
        if len(reg)<730:raise ValueError('insufficient SPY regime history')
        return reg,dict(n=len(reg),start=ret.index[0],end=ret.index[-1],source='SPY adjusted close, Yahoo Finance',url=url)
    except Exception as e:
        print('Sprint22 SPY unavailable',type(e).__name__,str(e)[:100],flush=True);return {},dict(n=0,source='unavailable')

def mean_auc(scores):
    vals=[v for v in scores if v is not None];return statistics.mean(vals) if vals else None

def stats(y,p,pr,folds,reg=None):
    if len(y)<20:return dict(n=len(y),positive=int(sum(y)),f1=None,accuracy=None,brier=None,mean_fold_auc=None,auc_folds=0,status='insufficient')
    m=s.score(y,p,pr);m.pop('auc');aucs=[]
    for k in np.unique(folds):
        mask=folds==k;yy=y[mask]
        if len(set(yy))==2:aucs.append(float(roc_auc_score(yy,p[mask])))
    m['mean_fold_auc']=mean_auc(aucs);m['auc_folds']=len(aucs);m['status']='ready' if len(set(y))==2 else 'one_class'
    if len(set(y))<2:m['f1']=None
    return m

def permutation_shap(models,tr,te,fields):
    # Interventional Monte Carlo Shapley values, averaged over common training-only reference rows and random feature orders.
    rng=np.random.default_rng(SEED);n=len(fields);B=16;P=16
    bg=tr[fields].iloc[rng.choice(len(tr),size=min(B,len(tr)),replace=False)].to_numpy(dtype=float)
    order=[rng.permutation(n) for _ in range(P)];positions=np.unique(np.linspace(0,len(te)-1,min(12,len(te)),dtype=int));obs=te.iloc[positions]
    labels=list(models)+['Ensemble'];vals={k:[] for k in labels};errors={k:[] for k in labels};base={};pred={}
    for x in obs[fields].to_numpy(dtype=float):
        paths=np.broadcast_to(bg[None,:,None,:],(P,len(bg),n+1,n)).copy()
        for i,perm in enumerate(order):
            for step,j in enumerate(perm):paths[i,:,step+1:,j]=x[j]
        batch=pd.DataFrame(paths.reshape(-1,n),columns=fields)
        probs={k:m.predict_proba(batch)[:,1].reshape(P,len(bg),n+1) for k,m in models.items()}
        probs['Ensemble']=np.mean(list(probs.values()),axis=0)
        for k,p in probs.items():
            diff=np.diff(p,axis=2).mean(axis=1);contrib=np.zeros(n)
            for i,perm in enumerate(order):contrib[perm]+=diff[i]/P
            baseline=float(p[:,:,0].mean());prediction=float(p[:,:,-1].mean());error=abs(baseline+contrib.sum()-prediction)
            assert error<1e-6
            vals[k].append(contrib);errors[k].append(error);base[k]=baseline;pred[k]=prediction
    return dict(method='Monte Carlo interventional permutation SHAP, probability scale',sample_n=len(obs),background_n=len(bg),permutations=P,last_date=obs.date.iloc[-1],start=obs.date.iloc[0],end=obs.date.iloc[-1],models={k:dict(base=base[k],prediction=pred[k],max_additivity_error=float(max(errors[k])),features=sorted([dict(feature=f,mean_abs=float(np.abs(vals[k]).mean(axis=0)[j]),last=float(vals[k][-1][j])) for j,f in enumerate(fields)],key=lambda x:-x['mean_abs'])) for k in labels})

def experiment(rows,fields,regimes,trials=TRIALS):
    result=dict(status='waiting',n=len(rows),features=fields,start=rows[0]['date'] if rows else None,end=rows[-1]['date'] if rows else None,folds=[],models={},regimes={},shap=None)
    if not rows or len(rows)<s.INITIAL+s.VALID+s.MIN_TEST or (pd.Timestamp(result['end'])-pd.Timestamp(result['start'])).days<1090:
        result['reason']='3년 이상 글로벌 공통 표본 부족';return result
    all_y=[];all_dates=[];all_folds=[];all_regime=[];all_p={k:[] for k in ALL};all_pred={k:[] for k in ALL};last=None
    for i,(tr,va,te,cut) in enumerate(s.splits(rows)):
        y=te.label.to_numpy(dtype=int);all_y.extend(y);all_dates.extend(te.date);all_folds.extend([i]*len(te));all_regime.extend(regimes.get(d,'미확인') for d in te.date)
        fold=dict(train_n=len(tr),train_end=tr.date.iloc[-1],validation_start=va.date.iloc[0],validation_end=va.date.iloc[-1],test_start=te.date.iloc[0],test_end=te.date.iloc[-1],test_n=len(te),target_cutoff=cut,tuning={},models={})
        pv={};pt={};tuned={}
        for name in NAMES:
            fixed=s.estimator(name);fixed.fit(tr[fields],tr.label);key='Fixed '+name;pv[key]=fixed.predict_proba(va[fields])[:,1];pt[key]=fixed.predict_proba(te[fields])[:,1]
            p,meta=tune(name,tr,fields,trials);fold['tuning'][name]=meta
            m=model(name,p);m.fit(tr[fields],tr.label);key='Tuned '+name;pv[key]=m.predict_proba(va[fields])[:,1];pt[key]=m.predict_proba(te[fields])[:,1];tuned[name]=m
        pv['Ensemble']=np.mean([pv['Tuned '+n] for n in NAMES],axis=0);pt['Ensemble']=np.mean([pt['Tuned '+n] for n in NAMES],axis=0)
        for name in ALL:
            th=threshold(va.label,pv[name]);pred=(pt[name]>=th).astype(int);all_p[name].extend(pt[name]);all_pred[name].extend(pred);fold['models'][name]=dict(s.score(y,pt[name],pred),threshold=th)
        result['folds'].append(fold);last=(tuned,tr,te,fields)
    if not result['folds']:result['reason']='시간순 검증 구간 부족';return result
    assert len(all_dates)==len(set(all_dates));y=np.asarray(all_y);fid=np.asarray(all_folds);reg=np.asarray(all_regime)
    for name in ALL:
        p=np.asarray(all_p[name]);pred=np.asarray(all_pred[name]);result['models'][name]=stats(y,p,pred,fid)
        for group in REGIMES:
            mask=reg==group
            result['regimes'].setdefault(group,{})[name]=stats(y[mask],p[mask],pred[mask],fid[mask])
    result['always_high_f1']=float(f1_score(y,np.ones(len(y)),zero_division=0));result['test_n']=len(y);result['first_test']=all_dates[0];result['last_test']=all_dates[-1]
    result['shap']=permutation_shap(*last);result['status']='ready';return result

def render(data,out):
    esc=lambda x:html.escape(str(x),quote=True)
    fmt=lambda x:'—' if x is None else f'{x:.3f}'
    def table(h,rows):return '<div class="scroll"><table><thead><tr>'+''.join('<th>'+esc(x)+'</th>' for x in h)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+esc(x)+'</td>' for x in row)+'</tr>' for row in rows)+'</tbody></table></div>'
    labels={**{'Fixed '+k:'기본 '+k for k in NAMES},**{'Tuned '+k:'최적화 '+k for k in NAMES},'Ensemble':'앙상블 (동일 가중)'}
    page='''<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SignalBoard — 모델 최적화</title><style>*{box-sizing:border-box}body{margin:0;background:#f4f6f9;color:#19283c;font:14px/1.6 system-ui,sans-serif}header{background:white;border-bottom:1px solid #dbe3eb;padding:18px 4vw}header strong{font-size:20px}nav{display:flex;flex-wrap:wrap;gap:18px;margin-top:12px}a{color:#245e9b;text-decoration:none}a:hover{text-decoration:underline}main{max-width:1280px;margin:auto;padding:24px 4vw}h1{font-size:28px;margin:0}h2{font-size:20px;margin:0}h3{font-size:16px;margin:20px 0 8px}p{color:#66778a}.panel{border:1px solid #dbe3eb;background:white;border-radius:8px;padding:18px;margin:16px 0}.scroll{overflow:auto}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}th,td{text-align:left;padding:10px 9px;border-bottom:1px solid #e8edf2;white-space:nowrap}th{background:#f6f8fa;font-size:12px}summary{cursor:pointer;color:#245e9b;margin:12px 0}select{padding:8px;font:inherit;border:1px solid #afbfce;border-radius:5px;background:white}.chart{max-width:650px}.barrow{display:grid;grid-template-columns:minmax(120px,1fr) 2fr 58px;align-items:center;gap:9px;margin:7px 0}.track{height:12px;background:#e7edf3;border-radius:2px}.bar{height:12px;background:#4676a6;border-radius:2px}footer{color:#66778a}@media(max-width:600px){main{padding:16px 12px}.panel{padding:12px}h1{font-size:24px}.barrow{grid-template-columns:110px 1fr 48px}} </style></head><body><header><strong>SignalBoard</strong><nav><a href="./">시장 개요</a><a href="platform.html">다중 자산</a><a href="walkforward.html">Walk-Forward</a><a href="globalrisk.html">글로벌 위험지수</a><a href="optimization.html" aria-current="page">모델 최적화</a></nav></header><main><h1>AI 모델 최적화 · 앙상블</h1><p>Optuna · 시장 국면별 검증 · SHAP | 3거래일 고변동성 분류</p>'''
    page+='<p>생성 UTC '+esc(data['generated_at'])+' · 일 1회 재학습 · 5년 가격 및 글로벌 거시 데이터</p><section class="panel"><label for="symbol">종목 </label><select id="symbol"><option value="all">전체</option>'+''.join('<option>'+x+'</option>' for x in s.TICKERS)+'</select><p>시장 국면은 SPY 수정종가 63거래일 수익률 기준 상승 ≥ +5%, 하락 ≤ −5%, 나머지 횡보. 해당 시점까지의 정보만 사용. SPY 관측 '+esc(data['regime_source']['n'])+'건.</p></section>'
    for sym,ex in data['stocks'].items():
        page+='<section class="panel" data-symbol="'+esc(sym)+'"><h2>'+esc(sym)+'</h2><p>공통 표본 '+esc(ex['n'])+'건 · '+esc(ex['start'] or '—')+' ~ '+esc(ex['end'] or '—')+' · '+esc(len(ex['folds']))+' folds · '+esc(len(ex['features']))+' 피처</p>'
        if ex['status']!='ready':page+='<p>'+esc(ex['reason'])+'</p></section>';continue
        page+='<h3>최적화 전후 · 동일 테스트</h3><p>테스트 '+esc(ex['test_n'])+'건 · 항상 고변동 기준 F1 '+fmt(ex['always_high_f1'])+' · F1 및 정확도는 전체 예측 합산, AUC는 양쪽 클래스 포함 fold 평균.</p>'+table(['모델','F1','평균 ROC-AUC','정확도','Brier ↓','Test n','AUC folds'],[[labels[k],fmt(m['f1']),fmt(m['mean_fold_auc']),fmt(m['accuracy']),fmt(m['brier']),m['n'],m['auc_folds']] for k,m in ex['models'].items()])
        page+='<h3>시장 국면별 모델 성능</h3>'+table(['국면','모델','표본','고변동','F1','평균 ROC-AUC','정확도','AUC folds'],[[reg,labels[k],m['n'],m['positive'],fmt(m['f1']),fmt(m['mean_fold_auc']),fmt(m['accuracy']) if 'accuracy' in m else '—',m['auc_folds']] for reg,models in ex['regimes'].items() for k,m in models.items() if k in ALL[3:]])+'<p>국면별 20건 미만은 평가 보류. 단일 클래스 F1/AUC 보류. 전체 데이터 대신 실제 테스트 표본만 사용합니다.</p>'
        sh=ex['shap'];ens=sh['models']['Ensemble'];mx=max(x['mean_abs'] for x in ens['features']) or 1
        page+='<h3>앙상블 SHAP 중요도</h3><p>마지막 fold의 테스트 '+esc(sh['sample_n'])+'개 관측 · '+esc(sh['start'])+' ~ '+esc(sh['end'])+' · 평균 절대 기여도 (확률 점수 %p) · 학습 데이터 배경 '+esc(sh['background_n'])+'개 × 순열 '+esc(sh['permutations'])+'회</p><div class="chart">'
        for x in ens['features'][:10]:page+='<div class="barrow"><span>'+esc(x['feature'])+'</span><div class="track"><div class="bar" style="width:'+str(x['mean_abs']/mx*100)+'%"></div></div><span>'+fmt(x['mean_abs']*100)+'</span></div>'
        page+='</div><p>마지막 관측 '+esc(sh['last_date'])+' · 배경 평균 점수 '+fmt(ens['base']*100)+'% → 모델 점수 '+fmt(ens['prediction']*100)+'% · 최대 가산성 오차 '+format(ens['max_additivity_error'],'.2e')+'</p><details><summary>모델별 SHAP 기여도 전체</summary>'+table(['모델','피처','평균 |SHAP| (%p)','마지막 기여 (%p)'],[[k,x['feature'],fmt(x['mean_abs']*100),fmt(x['last']*100)] for k,m in sh['models'].items() for x in m['features']])+'</details>'
        page+='<details><summary>Fold별 Optuna 최적 파라미터 및 테스트 결과</summary>'+table(['학습 종료','테스트 시작','테스트 종료','모델','Trials','내부 folds','기본 내부 AUC','최적 내부 AUC','선택 파라미터','테스트 F1'],[[f['train_end'],f['test_start'],f['test_end'],k,m['trials'],m['inner_folds'],fmt(m['default_score']),fmt(m['score']),json.dumps(m['params'],ensure_ascii=False),fmt(f['models']['Tuned '+k]['f1'])] for f in ex['folds'] for k,m in f['tuning'].items()])+'</details></section>'
    page+='<section class="panel"><h2>연구 방법</h2><p>동일 Sprint 21 외부 Walk-Forward 분할. 각 fold의 학습 블록 안에서만 내부 시간순 분할 2개 및 최대 6회 Optuna TPE 탐색(기본 파라미터 포함). 내부 검증 ROC-AUC 평균으로 선택하고 외부 검증 F1으로 분류 기준 결정. 외부 테스트 구간을 최적화에 사용하지 않습니다. 세 최적 모델 확률 점수의 산술 평균 앙상블, 동일 검증 임계값 방식. 점수는 보정된 확률 아님.</p><p>SHAP은 셋 모두의 모델 출력 및 앙상블 평균에 대해 순열별 한계 기여도를 공통 학습 배경으로 평균한 Monte Carlo interventional Shapley 추정치입니다. 마지막 외부 테스트 fold 12개 관측의 탐색적 설명이며 정확 TreeSHAP이나 인과관계, 실시간 예측이 아닙니다. 수정 이력 후향 실험 · 뉴스 5년 이력 미포함 · 무료 CPU 제한으로 탐색 예산 제한.</p></section><footer>교육 연구용 · <a href="optimization.json">집계 JSON</a> · GitHub Pages / Actions 무료 표준 실행 · 원시 장기 이력 비게시</footer></main><script>document.getElementById("symbol").onchange=e=>document.querySelectorAll("[data-symbol]").forEach(x=>x.hidden=e.target.value!=="all"&&x.dataset.symbol!==e.target.value)</script></body></html>'
    (out/'optimization.html').write_text(page,encoding='utf-8')
    for name in ('index.html','platform.html','walkforward.html','globalrisk.html','macroglobal.html','risk.html','ablation.html'):
        p=out/name
        if p.exists():
            txt=p.read_text(encoding='utf-8');link='<a href="optimization.html">모델 최적화</a>'
            if 'href="optimization.html"' not in txt:p.write_text(txt.replace('</nav>',link+'</nav>',1) if '</nav>' in txt else txt.replace('</body>',link+'</body>',1),encoding='utf-8')

def run(out):
    out=Path(out);out.mkdir(parents=True,exist_ok=True);s.g.START=s.START
    try:
        data=json.loads(s.g.fetch(s.g.PAGE+'optimization.json'))
        if data.get('schema')!=SCHEMA or data['generated_at'][:10]!=s.TODAY.isoformat():raise ValueError('expired cache')
        print('Sprint22 daily cache reused',flush=True)
    except Exception:
        with ThreadPoolExecutor(max_workers=4) as pool:
            stocks=dict(zip(s.TICKERS,pool.map(s.stock,s.TICKERS)));macro=dict(zip(s.g.ASSETS,pool.map(s.macro,s.g.ASSETS)))
        regime,regime_source=market_regime();history={k:v[0] for k,v in macro.items()}
        data=dict(schema=SCHEMA,generated_at=dt.datetime.now(dt.timezone.utc).isoformat(),stocks={},regime_source=regime_source,macro={k:v[1] for k,v in macro.items()},trials_per_model_fold=TRIALS)
        for sym,(rows,price) in stocks.items():
            paired,fields=s.enrich(rows,history);ex=experiment(paired,fields,regime);data['stocks'][sym]=dict(ex,price=price)
            print('Sprint22 result',sym,ex['status'],len(ex['folds']),json.dumps({k:[v['f1'],v['mean_fold_auc'],v['n']] for k,v in ex['models'].items()}),flush=True)
    (out/'optimization.json').write_text(json.dumps(data,ensure_ascii=False,allow_nan=False),encoding='utf-8');render(data,out)

def test():
    dates=pd.date_range('2020-01-01',periods=650,freq='B').strftime('%Y-%m-%d').tolist();rng=np.random.default_rng(42);f=s.r.PRICE
    rows=[dict(date=dates[i],target_end=dates[i+3],rms=float(rng.uniform(.001,.05)),**{k:float(rng.normal()) for k in f}) for i in range(len(dates)-3)]
    tr,va,te,cut=next(s.splits(rows));models={}
    for a,b in inner_splits(tr):assert a.target_end.max()<b.date.min() and b.target_end.max()<va.date.min()
    for name in NAMES:
        p,m=tune(name,tr,f,2);assert m['trials']==2 and m['score']>=m['default_score'];models[name]=model(name,p);models[name].fit(tr[f],tr.label)
    sh=permutation_shap(models,tr,te.iloc[:3],f);assert max(m['max_additivity_error'] for m in sh['models'].values())<1e-6
    assert np.isclose(sh['models']['Ensemble']['prediction'],np.mean([sh['models'][k]['prediction'] for k in NAMES]));assert stats(np.ones(3),np.ones(3),np.ones(3),np.zeros(3))['status']=='insufficient'
    print('Sprint22 nested tuning, ensemble SHAP additivity, and regime guards passed',flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('mode',choices=['run','test']);p.add_argument('--out',default='site');a=p.parse_args();test() if a.mode=='test' else run(a.out)
