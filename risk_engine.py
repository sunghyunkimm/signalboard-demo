"""Sprint 11: public-data LightGBM experiment and prospective forecast ledger.
Private Sprint04 models are deliberately not loaded: VIX/DXY/official-news inputs differ.
No trade instructions. Scores are uncalibrated research outputs.
"""
from __future__ import annotations
import argparse, datetime as dt, hashlib, html, json, math, os, statistics, urllib.request
from pathlib import Path
from urllib.error import HTTPError
import numpy as np
import pandas as pd
import lightgbm as lgb
import pandas_market_calendars as mcal
from sklearn.metrics import f1_score, roc_auc_score, accuracy_score, brier_score_loss

SCHEMA='signalboard-risk-v1'
PRIOR='https://sunghyunkimm.github.io/signalboard-demo/risk.json'
PRICE=['return_1d','volatility_10','rsi_14','ma_ratio','volume_ratio']
BASE=PRICE+['us10y','usdkrw','fed_broad_dollar']
NEWS=['gdelt_sentiment_3session','gdelt_scored_days','gdelt_observed_count']
FEATURES={'price_only':PRICE,'baseline':BASE,'proposed':BASE+NEWS}
PARAMS=dict(objective='binary',n_estimators=160,learning_rate=.035,num_leaves=7,max_depth=3,min_child_samples=15,reg_lambda=2.,random_state=42,deterministic=True,force_col_wise=True,n_jobs=2,verbosity=-1)
MIN_PAIRED=100
CAL=mcal.get_calendar('NASDAQ')

def finite(x):
    return isinstance(x,(int,float,np.integer,np.floating)) and not isinstance(x,bool) and math.isfinite(x)

def schedule(start,end):
    return CAL.schedule(start_date=start,end_date=end)

def build_prices(rows):
    if not rows: return pd.DataFrame(columns=['close','volume']+PRICE+['target_end','rms'])
    raw=pd.DataFrame(rows)[['date','close','volume']].copy()
    raw['date']=pd.to_datetime(raw.date,errors='raise').dt.strftime('%Y-%m-%d')
    if raw.date.duplicated().any() or not np.isfinite(raw[['close','volume']].to_numpy(dtype=float)).all() or (raw.close<=0).any() or (raw.volume<0).any(): raise ValueError('Invalid price series')
    idx=schedule(raw.date.min(),raw.date.max()).index.strftime('%Y-%m-%d')
    if not set(raw.date).issubset(set(idx)): raise ValueError('Non-session price')
    f=raw.set_index('date').sort_index().reindex(idx)
    c=f.close.astype(float); v=f.volume.astype(float); ret=c.pct_change(fill_method=None); delta=c.diff()
    gain=delta.clip(lower=0).rolling(14,min_periods=14).mean(); loss=(-delta.clip(upper=0)).rolling(14,min_periods=14).mean()
    rsi=(100-100/(1+gain/loss)).mask((loss==0)&(gain>0),100).mask((loss==0)&(gain==0),50)
    f['return_1d']=ret; f['volatility_10']=ret.rolling(10,min_periods=10).std(); f['rsi_14']=rsi
    f['ma_ratio']=c/c.rolling(20,min_periods=20).mean()-1
    meanv=v.rolling(20,min_periods=20).mean(); f['volume_ratio']=v/meanv.where(meanv>0)-1
    f['rms']=np.sqrt((ret.shift(-1)**2+ret.shift(-2)**2+ret.shift(-3)**2)/3)
    f['target_end']=pd.Series(f.index,index=f.index).shift(-3)
    return f

def current_origin(f,now):
    if f.empty: return None
    now=pd.Timestamp(now); sessions=schedule((now-pd.Timedelta(days=12)).date(),(now+pd.Timedelta(days=15)).date())
    past=sessions[sessions.market_close<=now]; nxt=sessions[sessions.market_open>now]
    if past.empty or len(nxt)<3:return None
    origin=past.index[-1].strftime('%Y-%m-%d')
    expected=sessions[sessions.index>past.index[-1]].iloc[:3]
    # Refuse to issue if the next session has already opened or latest bar is not the latest completed session.
    if len(expected)!=3 or now>=expected.market_open.iloc[0] or origin!=f.index[-1] or not finite(f.at[origin,'close']):return None
    return origin,expected.index.strftime('%Y-%m-%d').tolist(),expected.market_open.iloc[0].isoformat()

def feature_map(row,names):
    return {k:float(row[k]) if k in row and finite(row[k]) else None for k in names}

def complete(x,names): return all(finite(x.get(k)) for k in names)

def capture(m,f,now,prior):
    gate=current_origin(f,now)
    if gate is None or m['stocks']['NVDA'].get('status') not in ('ok','cached'):return None
    origin,targets,cutoff=gate
    if origin in prior:return prior[origin]
    px=feature_map(f.loc[origin],PRICE)
    if not complete(px,PRICE):return None
    for field,key in [('us10y','DGS10'),('usdkrw','DEXKOUS'),('fed_broad_dollar','DTWEXBGS')]:
        item=m.get('macros',{}).get(key,{})
        obs=[r for r in item.get('rows',[]) if r['date']<=origin and not r.get('reference_only') and finite(r.get('value')) and (pd.Timestamp(origin)-pd.Timestamp(r['date'])).days<=10]
        px[field]=float(obs[-1]['value']) if obs and item.get('checked_at') and item.get('status') in ('ok','cached','stale') and pd.Timestamp(item['checked_at'])<=pd.Timestamp(now) else None
    window=set(f.index[-3:]); news=[r for r in m.get('news_daily',{}).get('NVDA',[]) if r['date'] in window and finite(r.get('mean')) and r.get('scored',0)>0]
    px['gdelt_sentiment_3session']=statistics.mean(r['mean'] for r in news) if news else None
    px['gdelt_scored_days']=len(news) if news else None
    px['gdelt_observed_count']=sum(r.get('count',0) for r in news) if news else None
    return {'date':origin,'captured_at':now.isoformat(),'next_open':cutoff,'targets':targets,'origin_close':float(f.at[origin,'close']),'features':px,'outcome':None,'forecasts':{}}

def mature(snapshots,f):
    for r in snapshots.values():
        if r.get('outcome') is not None:continue
        try:
            p=[float(r['origin_close'])]+[float(f.at[d,'close']) for d in r['targets']]
            if len(p)!=4 or not all(finite(v) and v>0 for v in p):continue
            rms=math.sqrt(sum((b/a-1)**2 for a,b in zip(p,p[1:]))/3)
            r['outcome']={'rms':rms,'target_end':r['targets'][-1]}
        except (KeyError,ValueError,TypeError):continue

def rows_from_prices(f):
    out=[]
    for day,row in f.iterrows():
        x=feature_map(row,PRICE)
        if complete(x,PRICE) and finite(row.rms) and isinstance(row.target_end,str):out.append({'date':day,'target_end':row.target_end,'rms':float(row.rms),**x})
    return out

def paired_rows(ledger):
    out=[]
    for s in ledger.values():
        if s.get('outcome') and complete(s['features'],BASE+NEWS):
            out.append({'date':s['date'],'target_end':s['outcome']['target_end'],'rms':s['outcome']['rms'],**s['features']})
    return sorted(out,key=lambda r:r['date'])

def chronological(rows):
    d=pd.DataFrame(rows).sort_values('date').reset_index(drop=True)
    n=len(d); v=n*60//100; t=n*80//100
    if not (0<v<t<n):raise ValueError('empty temporal split')
    vd=d.date.iloc[v]; td=d.date.iloc[t]
    train=d[(d.date<vd)&(d.target_end<vd)].copy()
    val=d[(d.date>=vd)&(d.date<td)&(d.target_end<td)].copy()
    test=d[d.date>=td].copy()
    if len(train)<30 or len(val)<8 or len(test)<8:raise ValueError('not enough purged observations')
    cutoff=float(train.rms.quantile(.75))
    if not cutoff>0:raise ValueError('zero target cutoff')
    for part in (train,val,test):part['label']=(part.rms>=cutoff).astype(int)
    if train.label.nunique()<2:raise ValueError('training needs both target classes')
    return train,val,test,cutoff

def stats(y,p,threshold):
    y=np.asarray(y,dtype=int); p=np.asarray(p,dtype=float)
    return {'n':len(y),'positive':int(y.sum()),'f1':float(f1_score(y,p>=threshold,zero_division=0)),'auc':float(roc_auc_score(y,p)) if len(set(y))==2 else None,'accuracy':float(accuracy_score(y,p>=threshold)),'brier':float(brier_score_loss(y,p))}

def fit_models(rows,names,min_rows):
    if len(rows)<min_rows:return {'status':'waiting','reason':'insufficient matured samples','eligible_rows':len(rows),'required_rows':min_rows},{}
    try: tr,va,te,cutoff=chronological(rows)
    except ValueError as e:return {'status':'waiting','reason':str(e),'eligible_rows':len(rows),'required_rows':min_rows},{}
    if len(names)>1 and (va.label.nunique()<2 or te.label.nunique()<2):return {'status':'waiting','reason':'paired validation/test require both classes','eligible_rows':len(rows),'required_rows':min_rows},{}
    results={}; boosters={}
    for name in names:
        fields=FEATURES[name]; model=lgb.LGBMClassifier(**PARAMS)
        model.fit(tr[fields],tr.label,eval_set=[(va[fields],va.label)],eval_metric='binary_logloss',callbacks=[lgb.early_stopping(20,first_metric_only=True,verbose=False),lgb.log_evaluation(0)])
        vp=model.predict_proba(va[fields])[:,1]
        threshold=float(max(np.arange(.10,.901,.025).round(3),key=lambda z:(f1_score(va.label,vp>=z,zero_division=0),z))) if va.label.nunique()==2 else .5
        p=model.predict_proba(te[fields])[:,1]
        model_id=hashlib.sha256(model.booster_.model_to_string().encode()).hexdigest()[:16]
        results[name]={'features':fields,'threshold':threshold,'threshold_source':'validation F1' if va.label.nunique()==2 else 'fixed 0.5; one-class validation','test':stats(te.label,p,threshold),'trees':int(model.best_iteration_),'model_id':model_id}
        boosters[name]=model
    report={'status':'ready','cutoff':cutoff,'eligible_rows':len(rows),'required_rows':min_rows,'models':results,'split':{k:{'n':len(x),'start':x.date.iloc[0],'end':x.date.iloc[-1],'last_target_end':x.target_end.max(),'positive':int(x.label.sum())} for k,x in [('train',tr),('validation',va),('test',te)]},'purged':len(rows)-len(tr)-len(va)-len(te)}
    if len(names)>1:report['proposed_minus_baseline']={k:results['proposed']['test'][k]-results['baseline']['test'][k] if results['proposed']['test'][k] is not None and results['baseline']['test'][k] is not None else None for k in ('auc','f1','accuracy')}
    return report,boosters

def issue(record,report,models,now):
    if report.get('status')!='ready' or record is None or pd.Timestamp(now)>=pd.Timestamp(record['next_open']):return
    if pd.Timestamp(record['captured_at'])>pd.Timestamp(now):return
    for name,model in models.items():
        if name in record['forecasts'] or not complete(record['features'],FEATURES[name]):continue
        X=pd.DataFrame([record['features']])[FEATURES[name]]
        p=float(model.predict_proba(X)[0,1]); meta=report['models'][name]
        record['forecasts'][name]={'score':p,'threshold':meta['threshold'],'alert':p>=meta['threshold'],'cutoff':report['cutoff'],'model_id':meta['model_id'],'issued_at':now.isoformat(),'training_target_end':report['split']['train']['last_target_end']}

def forward_metrics(ledger):
    # Same originating trading sessions only, frozen forecasts; use each forecast's train-only cutoff.
    pairs=[r for r in ledger.values() if r.get('outcome') and all(k in r.get('forecasts',{}) for k in ('baseline','proposed'))]
    result={'paired_matured':len(pairs),'status':'waiting','models':{}}
    if len(pairs)<20:return result
    for name in ('baseline','proposed'):
        y=[int(r['outcome']['rms']>=r['forecasts'][name]['cutoff']) for r in pairs]; scores=[r['forecasts'][name]['score'] for r in pairs]; pred=[int(r['forecasts'][name]['alert']) for r in pairs]
        result['models'][name]={'n':len(y),'positive':sum(y),'f1':float(f1_score(y,pred,zero_division=0)),'accuracy':float(accuracy_score(y,pred)),'auc':float(roc_auc_score(y,scores)) if len(set(y))==2 else None}
    result['status']='ready';return result

def read_prior():
    try:
        with urllib.request.urlopen(PRIOR,timeout=20) as response: raw=response.read(5_000_001)
    except HTTPError as e:
        if e.code==404:return {}
        raise
    if len(raw)>5_000_000:raise ValueError('prior ledger too large')
    old=json.loads(raw)
    if old.get('schema')!=SCHEMA:raise ValueError('prior ledger schema mismatch; refusing to overwrite')
    return old.get('ledger',{})

def render_page(risk,out):
    esc=lambda x:html.escape(str(x),quote=True)
    fmt=lambda x,d=3:format(x,f'.{d}f') if finite(x) else '—'
    trial=risk['price_only']; pair=risk['paired_experiment']; forward=risk['forward_evaluation']; rec=risk.get('latest_snapshot') or {}; forecasts=rec.get('forecasts',{})
    def metric_rows(exp,labels):
        if exp.get('status')!='ready':return '<tr><td colspan="5">데이터 누적 중 · 비교 보류</td></tr>'
        return ''.join('<tr><td>'+esc(label)+'</td><td>'+fmt(exp['models'][name]['test']['auc'])+'</td><td>'+fmt(exp['models'][name]['test']['f1'])+'</td><td>'+fmt(exp['models'][name]['test']['accuracy'])+'</td><td>'+esc(exp['models'][name]['test']['n'])+'</td></tr>' for name,label in labels)
    def card(name,label):
        f=forecasts.get(name)
        return '<div class="card"><small>'+esc(label)+'</small><strong>'+ (fmt(f['score']) if f else '보류')+'</strong><p>'+('경보 기준 '+fmt(f['threshold'])+' · '+('고변동성 분류' if f['alert'] else '기준 미만') if f else '성숙한 학습 표본 부족 또는 발행 시간 경과')+'</p></div>'
    cols='<thead><tr><th>모델</th><th>ROC-AUC</th><th>F1</th><th>Accuracy</th><th>Test n</th></tr></thead>'
    def split_text(exp):return ' · '.join(k+' '+str(v['n'])+'건 ('+v['start']+'~'+v['end']+')' for k,v in exp.get('split',{}).items())
    live_rows=''.join('<tr><td>'+esc(s['date'])+'</td><td>'+esc(s['targets'][-1])+'</td><td>'+fmt(s.get('forecasts',{}).get('price_only',{}).get('score'))+'</td><td>'+fmt(s.get('forecasts',{}).get('baseline',{}).get('score'))+'</td><td>'+fmt(s.get('forecasts',{}).get('proposed',{}).get('score'))+'</td><td>'+('대기' if not s.get('outcome') else fmt(s['outcome']['rms']*100,2)+'%')+'</td></tr>' for s in sorted(risk['ledger'].values(),key=lambda z:z['date'],reverse=True)[:12])
    page='''<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SignalBoard — AI 시장 리스크</title><style>*{box-sizing:border-box}body{margin:0;background:#f5f7f8;color:#23303c;font:14px/1.6 system-ui,sans-serif}header{background:#fff;border-bottom:1px solid #dce2e5;padding:17px 24px;display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap}header b{font-size:21px}nav{display:flex;gap:18px;flex-wrap:wrap}a{color:#285779;text-decoration:none}a:hover{text-decoration:underline}main{max-width:1190px;margin:auto;padding:24px}h1{font-size:28px;margin:0}h2{font-size:18px;margin:0 0 12px}p{color:#60717e;margin:6px 0}.panel,.card{background:#fff;border:1px solid #dce3e7;border-radius:9px;padding:18px}.panel{margin:14px 0}.grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin:14px 0}.card strong{display:block;font-size:26px;margin:5px 0;font-variant-numeric:tabular-nums}.card small{color:#526875}.notice{background:#edf2f5;border:1px solid #dce5eb;border-radius:7px;padding:12px;margin:14px 0}.tablewrap{overflow:auto}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}td,th{text-align:right;border-bottom:1px solid #eef1f3;padding:10px 8px;white-space:nowrap}td:first-child,th:first-child{text-align:left}th{font-size:12px;color:#596c78}footer{font-size:12px;color:#60737d}@media(max-width:680px){main{padding:17px 12px}.grid{grid-template-columns:1fr}.card{padding:14px}}</style></head><body><header><b>SignalBoard.</b><nav><a href="./">시장 개요</a><a href="news.html">뉴스 감성</a><a href="risk.html" aria-current="page">AI 리스크 예측</a><a href="research.html">과거 연구 · 모델 성능</a></nav></header><main><h1>AI 시장 리스크 예측</h1><p>NVDA · 다음 3거래일 고변동성 분류 · LightGBM</p>'''
    page+='<div class="notice">자동 생성 '+esc(risk['generated_at'])+' · 발행 기준 '+esc(rec.get('date','미발행'))+' · 다음 3거래일 '+esc(' / '.join(rec.get('targets',[])))+' · 모델 점수는 보정된 확률이 아닙니다.</div>'
    page+='<div class="grid">'+card('price_only','가격만 · 탐색용')+card('baseline','Baseline · 가격 + 거시')+card('proposed','Proposed · Baseline + 뉴스')+'</div>'
    page+='<section class="panel"><h2>감성 피처 유무의 공정한 비교</h2><p>성숙한 동일 관측일 '+esc(pair['eligible_rows'])+' / 최소 '+esc(pair['required_rows'])+'개 · 현재 상태 '+('학습 완료' if pair['status']=='ready' else '비교 보류')+'</p><div class="tablewrap"><table>'+cols+'<tbody>'+metric_rows(pair,[('baseline','Baseline'),('proposed','Proposed')])+'</tbody></table></div><p>'+esc(split_text(pair) or '초기 표본으로 성능 우위를 주장하지 않습니다. 실제 시점별 거시와 감성을 누적한 뒤 동일한 시간 분할·정답·학습 기준으로 비교합니다.')+'</p></section>'
    page+='<section class="panel"><h2>가격만 사용한 탐색용 검증</h2><p>기존 Sprint 04와 같은 3거래일 RMS 타깃, LightGBM 설정 및 학습 구간 Q75 정의. 공개 가격만 사용한 별도 모델이며 정식 Baseline이 아닙니다.</p><div class="tablewrap"><table>'+cols+'<tbody>'+metric_rows(trial,[('price_only','Price-only')])+'</tbody></table></div><p>'+esc(split_text(trial) or trial.get('reason',''))+'</p><p>학습 기준 RMS '+fmt(trial.get('cutoff',0)*100,2)+'% · 경계 3거래일 purge · 검증 구간에서만 F1 임계값 선택 · 데이터가 적어 탐색적 결과입니다.</p></section>'
    page+='<section class="panel"><h2>실제 발행 및 사후 평가</h2><p>시점 동결 스냅샷 '+esc(len(risk['ledger']))+'건 · 성숙한 공통 예측 '+esc(forward['paired_matured'])+'건 (최소 20건 후 실운영 성능 표시)</p><div class="tablewrap"><table><thead><tr><th>기준 거래일</th><th>결과 확정 대상</th><th>Price-only</th><th>Baseline</th><th>Proposed</th><th>실현 RMS</th></tr></thead><tbody>'+live_rows+'</tbody></table></div>'
    if forward['status']=='ready':
        page+='<p>발행 예측의 사후 성능 (공통 거래일): '+esc('; '.join(k+' F1 '+fmt(v['f1'])+' AUC '+fmt(v['auc']) for k,v in forward['models'].items()))+'</p>'
    page+='<p>다음 거래일 개장 전 발행된 예측만 기록하고, 3거래일 종가가 모두 확보된 뒤 실제 결과를 붙입니다. 기존 입력·발행값을 덮어쓰지 않습니다.</p></section><footer>캡스톤 교육 연구용 · 시장 전체의 뉴스가 아닌 GDELT 관측 표본 · VIX/DXY/공식 뉴스로 학습한 기존 비공개 Sprint04 모델을 현재 스키마에 그대로 적용하지 않음 · <a href="risk.json">자동 생성 검증 데이터 JSON</a> · <a href="market.json">가격·거시 원본 스냅샷</a></footer></main></body></html>'
    (out/'risk.html').write_text(page,encoding='utf-8')
    for name in ('index.html','news.html'):
        p=out/name
        if p.exists():
            text=p.read_text(encoding='utf-8')
            if 'href="risk.html"' not in text and '</nav>' in text:p.write_text(text.replace('</nav>','<a href="risk.html">AI 리스크 예측</a></nav>',1),encoding='utf-8')

def run(out):
    now=dt.datetime.now(dt.timezone.utc); m=json.loads((out/'market.json').read_text(encoding='utf-8'))
    if m.get('schema')!='signalboard-market-v1':raise ValueError('unexpected market schema')
    ledger=read_prior(); f=build_prices(m['stocks']['NVDA']['rows']); mature(ledger,f)
    rec=capture(m,f,now,ledger)
    if rec is not None:ledger.setdefault(rec['date'],rec)
    trial,b1=fit_models(rows_from_prices(f),['price_only'],65)
    pair,b2=fit_models(paired_rows(ledger),['baseline','proposed'],MIN_PAIRED)
    if rec is not None:issue(rec,trial,b1,now);issue(rec,pair,b2,now)
    # Keeping the newest 500 snapshots retains a bounded, public, aggregate-only ledger.
    ledger={k:ledger[k] for k in sorted(ledger)[-500:]}
    last=ledger[max(ledger)] if ledger else None
    risk={'schema':SCHEMA,'generated_at':now.isoformat(),'market_generated_at':m['generated_at'],'ticker':'NVDA','price_only':trial,'paired_experiment':pair,'forward_evaluation':forward_metrics(ledger),'latest_snapshot':last,'ledger':ledger,'model_library':lgb.__version__,'target':'next 3 session close-to-close RMS, high if >= training Q75','scope':'Public-data re-training using Sprint04 method; uncalibrated scores. Retrospective price-only test is exploratory; paired comparison prospective snapshots only.'}
    temp=out/'risk.tmp';temp.write_text(json.dumps(risk,ensure_ascii=False,allow_nan=False),encoding='utf-8');os.replace(temp,out/'risk.json');render_page(risk,out)
    print(json.dumps({'price_only':trial,'paired_experiment':pair,'ledger_count':len(ledger),'latest_snapshot':last,'forward_evaluation':risk['forward_evaluation']},ensure_ascii=False,allow_nan=False),flush=True)

def selftest():
    import unittest
    class Tests(unittest.TestCase):
        def test_calendar_and_no_late_issue(self):
            sched=schedule('2026-12-01','2026-12-28'); d=sched.index.strftime('%Y-%m-%d')
            raw=[{'date':x,'close':100+i,'volume':1000+i} for i,x in enumerate(d)]
            f=build_prices(raw)
            self.assertEqual(current_origin(f,dt.datetime(2026,12,29,12,tzinfo=dt.timezone.utc))[0],'2026-12-28')
            self.assertIsNone(current_origin(f,dt.datetime(2026,12,29,16,tzinfo=dt.timezone.utc)))
        def test_purge(self):
            d=pd.bdate_range('2025-01-01',periods=105).strftime('%Y-%m-%d'); rows=[{'date':d[i],'target_end':d[i+3],'rms':.01+(i%7)*.005} for i in range(100)]
            tr,va,te,q=chronological(rows);self.assertLess(tr.target_end.max(),va.date.min());self.assertLess(va.target_end.max(),te.date.min());self.assertGreater(q,0)
        def test_maturity(self):
            ledger={'a':{'origin_close':100,'targets':['b','c','d'],'outcome':None,'features':{},'forecasts':{}}};f=pd.DataFrame({'close':[101,102,103]},index=['b','c','d']);mature(ledger,f.iloc[:2]);self.assertIsNone(ledger['a']['outcome']);mature(ledger,f);self.assertGreater(ledger['a']['outcome']['rms'],0)
        def test_no_fabricated_paired(self):
            exp,_=fit_models([],['baseline','proposed'],MIN_PAIRED);self.assertEqual(exp['status'],'waiting');self.assertEqual(forward_metrics({})['paired_matured'],0)
        def test_pair_fit_and_shared_target(self):
            d=pd.bdate_range('2025-01-01',periods=123).strftime('%Y-%m-%d');rows=[{'date':d[i],'target_end':d[i+3],'rms':.01+(i%8)*.004,**{k:float((i+j)%11) for j,k in enumerate(BASE+NEWS)}} for i in range(120)];exp,models=fit_models(rows,['baseline','proposed'],100);self.assertEqual(exp['status'],'ready');self.assertEqual(exp['models']['baseline']['test']['n'],exp['models']['proposed']['test']['n']);self.assertIn('proposed_minus_baseline',exp);self.assertEqual(set(models),{'baseline','proposed'})
    if not unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(Tests)).wasSuccessful():raise SystemExit(1)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--out',type=Path,default=Path('site'));p.add_argument('--self-test',action='store_true');a=p.parse_args();selftest() if a.self_test else run(a.out)
