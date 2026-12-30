"""Sprint 21: five-year retrospective expanding-window model comparison."""
import argparse, datetime as dt, html, json, urllib.parse, statistics
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import pandas as pd
from lightgbm import LGBMClassifier
from xgboost import XGBClassifier
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import f1_score, roc_auc_score, accuracy_score, brier_score_loss, precision_score, recall_score
import risk_engine as r
import sprint19 as g

SCHEMA='signalboard-walkforward-v1'
TICKERS=('NVDA','AAPL','MSFT','AMD')
MODELS=('LightGBM','XGBoost','Random Forest')
INITIAL=504; VALID=63; BLOCK=63; MIN_TEST=30
TODAY=g.TODAY
START=(pd.Timestamp(TODAY)-pd.DateOffset(years=5)).date()

def yahoo(symbol):
    url='https://query1.finance.yahoo.com/v8/finance/chart/'+urllib.parse.quote(symbol,safe='')+'?range=5y&interval=1d&includeAdjustedClose=true'
    obj=json.loads(g.fetch(url))['chart']['result'][0]
    dates=[dt.datetime.fromtimestamp(x,dt.timezone.utc).date().isoformat() for x in obj['timestamp']]
    q=obj['indicators']['quote'][0]
    adjusted=obj['indicators'].get('adjclose',[{}])[0].get('adjclose')
    src='https://finance.yahoo.com/quote/'+urllib.parse.quote(symbol,safe='')+'/'
    return dates,q,adjusted,src

def stock(symbol):
    try:
        dates,q,adjusted,url=yahoo(symbol)
        if adjusted is None:raise ValueError('adjusted close unavailable')
        sessions=set(r.schedule(START,TODAY).index.strftime('%Y-%m-%d'))
        rows=[dict(date=d,close=float(c),volume=float(v)) for d,c,v in zip(dates,adjusted,q['volume']) if START.isoformat()<=d<TODAY.isoformat() and d in sessions and r.finite(c) and c>0 and r.finite(v) and v>=0]
        if len(rows)<MIN_TEST:raise ValueError('too few valid prices')
        print('Sprint21 stock',symbol,len(rows),rows[0]['date'],rows[-1]['date'],flush=True)
        return r.rows_from_prices(r.build_prices(rows)),dict(n=len(rows),start=rows[0]['date'],end=rows[-1]['date'],source='Yahoo Finance adjusted close / reported volume',url=url)
    except Exception as e:
        print('Sprint21 stock unavailable',symbol,type(e).__name__,str(e)[:100],flush=True)
        return [],dict(n=0,error=str(e)[:120])

def ymacro(symbol,label):
    dates,q,_,url=yahoo(symbol)
    return list(zip(dates,q['close'])),label,url,'daily'

def treasury(key):
    rows=[]; col='BC_2YEAR' if key=='US2Y' else 'BC_10YEAR'
    for year in range(START.year,TODAY.year+1):
        url=g.TREASURY+'?'+urllib.parse.urlencode({'data':'daily_treasury_yield_curve','field_tdr_date_value':year})
        root=g.ET.fromstring(g.fetch(url))
        for row in root.iter():
            if row.tag.split('}')[-1]!='properties':continue
            f={x.tag.split('}')[-1]:x.text for x in row}
            if f.get('NEW_DATE') and f.get(col):rows.append((f['NEW_DATE'][:10],f[col]))
    return rows,'US Treasury daily par yield curve',g.TREASURY,'daily'

def macro(key):
    codes={'USDKRW':'DEXKOUS','EURUSD':'DEXUSEU','USDJPY':'DEXJPUS','USD_BROAD':'DTWEXBGS','US2Y':'DGS2','US10Y':'DGS10','WTI':'DCOILWTICO','VIX':'VIXCLS'}
    if key in ('USDKRW','EURUSD','USDJPY','USD_BROAD'): gets=[lambda:g.fed(key),lambda:g.fred(codes[key])]
    elif key in ('US2Y','US10Y'):gets=[lambda:g.fred(codes[key]),lambda:treasury(key)]
    elif key=='VIX':gets=[g.cboe,lambda:g.fred(codes[key])]
    elif key=='WTI':gets=[lambda:g.fred(codes[key]),lambda:ymacro('CL=F','Yahoo Finance WTI continuous futures')]
    else:
        symbol={'GOLD':'GC=F','SILVER':'SI=F','BTC':'BTC-USD','ETH':'ETH-USD'}[key]
        gets=[lambda:ymacro(symbol,'Yahoo Finance continuous futures' if key in ('GOLD','SILVER') else 'Yahoo Finance USD spot reference')]
    for get in gets:
        try:
            rows,label,url,_=get();s=g.clean(rows,g.ASSETS[key][3]);
            if len(s)<730 or (TODAY-dt.date.fromisoformat(s.index[-1])).days>30:raise ValueError('insufficient history or stale latest observation')
            print('Sprint21 macro',key,len(s),s.index[0],s.index[-1],flush=True)
            return s,dict(n=len(s),start=s.index[0],end=s.index[-1],source=label,url=url)
        except Exception as e:print('Sprint21 macro unavailable',key,type(e).__name__,str(e)[:100],flush=True)
    return None,dict(n=0,error='No verified long daily history')

def enrich(rows,history):
    d=pd.DataFrame(rows)
    if d.empty:return [],[]
    origin=pd.to_datetime(d.date); lookup=origin-pd.Timedelta(days=10)
    names=[]
    # All observations conservatively lagged 10 calendar days; no backwards fill or future values.
    for key in g.ASSETS:
        s=history.get(key); col='macro_'+key
        names.append(col)
        if s is None:d[col]=np.nan;continue
        frame=pd.DataFrame({'observation':pd.to_datetime(s.index),'value':s.to_numpy()})
        if key not in ('US2Y','US10Y','VIX'):frame['value']=frame.value.pct_change(5,fill_method=None)
        merged=pd.merge_asof(pd.DataFrame({'lookup':lookup}),frame,left_on='lookup',right_on='observation',direction='backward',tolerance=pd.Timedelta(days=15))
        d[col]=merged.value
    d['yield_spread']=d['macro_US10Y']-d['macro_US2Y'];names.append('yield_spread')
    return d.replace([np.inf,-np.inf],np.nan).dropna(subset=names).to_dict('records'),r.PRICE+names

def splits(rows):
    d=pd.DataFrame(rows).sort_values('date').reset_index(drop=True)
    n=len(d)
    for pos in range(INITIAL+VALID,n,BLOCK):
        end=min(pos+BLOCK,n); v=d.date.iloc[pos-VALID]; t=d.date.iloc[pos]
        tr=d[(d.date<v)&(d.target_end<v)].copy()
        va=d[(d.date>=v)&(d.date<t)&(d.target_end<t)].copy()
        te=d.iloc[pos:end].copy()
        if end<n:te=te[te.target_end<d.date.iloc[end]].copy()
        if len(te)<MIN_TEST or len(tr)<INITIAL-10 or len(va)<VALID-10:continue
        cutoff=float(tr.rms.quantile(.75))
        if not cutoff>0:continue
        for p in (tr,va,te):p['label']=(p.rms>=cutoff).astype(int)
        if tr.label.nunique()!=2:continue
        assert tr.target_end.max()<va.date.min() and va.target_end.max()<te.date.min()
        yield tr,va,te,cutoff

def estimator(name):
    if name=='LightGBM':return LGBMClassifier(**dict(r.PARAMS,n_estimators=100))
    if name=='XGBoost':return XGBClassifier(n_estimators=100,max_depth=3,learning_rate=.035,tree_method='hist',n_jobs=2,random_state=42,eval_metric='logloss')
    return RandomForestClassifier(n_estimators=100,max_depth=5,min_samples_leaf=12,n_jobs=2,random_state=42)

def score(y,p,pred):
    return dict(n=len(y),positive=int(sum(y)),f1=float(f1_score(y,pred,zero_division=0)),auc=float(roc_auc_score(y,p)) if len(set(y))==2 else None,accuracy=float(accuracy_score(y,pred)),precision=float(precision_score(y,pred,zero_division=0)),recall=float(recall_score(y,pred,zero_division=0)),brier=float(brier_score_loss(y,p)))

def experiment(rows,fields):
    meta=dict(n=len(rows),start=rows[0]['date'] if rows else None,end=rows[-1]['date'] if rows else None,features=fields,folds=[],models={},status='waiting')
    # Require >=3 calendar years as well as enough sequential samples.
    if not rows or (pd.Timestamp(meta['end'])-pd.Timestamp(meta['start'])).days<1090 or len(rows)<INITIAL+VALID+MIN_TEST:
        meta['reason']='3년 이상 실제 공통 관측치 부족';return meta
    accum={name:([],[],[]) for name in MODELS}
    for tr,va,te,cutoff in splits(rows):
        fold=dict(train_start=tr.date.iloc[0],train_end=tr.date.iloc[-1],train_n=len(tr),validation_start=va.date.iloc[0],validation_end=va.date.iloc[-1],validation_n=len(va),test_start=te.date.iloc[0],test_end=te.date.iloc[-1],test_n=len(te),target_cutoff=cutoff,models={})
        for name in MODELS:
            model=estimator(name);model.fit(tr[fields],tr.label)
            vp=model.predict_proba(va[fields])[:,1];p=model.predict_proba(te[fields])[:,1]
            threshold=float(max(np.arange(.10,.901,.025).round(3),key=lambda z:(f1_score(va.label,vp>=z,zero_division=0),z))) if va.label.nunique()==2 else .5
            y=te.label.to_numpy();pred=(p>=threshold).astype(int)
            fold['models'][name]=dict(score(y,p,pred),threshold=threshold)
            a,b,c=accum[name];a.extend(y.tolist());b.extend(p.tolist());c.extend(pred.tolist())
        meta['folds'].append(fold)
    if not meta['folds']:meta['reason']='검증 구간 부족';return meta
    for name,(y,p,pred) in accum.items():
        result=score(y,p,pred);result.pop('auc');aucs=[x['models'][name]['auc'] for x in meta['folds'] if x['models'][name]['auc'] is not None]
        result['mean_fold_auc']=statistics.mean(aucs) if aucs else None;result['auc_folds']=len(aucs)
        result['always_high_f1']=float(f1_score(y,np.ones(len(y)),zero_division=0))
        meta['models'][name]=result
    meta['status']='ready';return meta

def render(data,out):
    esc=lambda x:html.escape(str(x),quote=True)
    fmt=lambda x:'—' if x is None else f'{x:.3f}'
    def table(headers,rows):return '<div class="scroll"><table><thead><tr>'+''.join('<th>'+esc(x)+'</th>' for x in headers)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+esc(x)+'</td>' for x in row)+'</tr>' for row in rows)+'</tbody></table></div>'
    page='''<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SignalBoard — Walk-Forward 검증</title><style>*{box-sizing:border-box}body{margin:0;background:#f4f6f9;color:#19283c;font:14px/1.6 system-ui,sans-serif}header{background:white;border-bottom:1px solid #dbe3eb;padding:18px 4vw}header strong{font-size:20px}nav{display:flex;flex-wrap:wrap;gap:18px;margin-top:12px}a{color:#245e9b;text-decoration:none}a:hover{text-decoration:underline}main{max-width:1280px;margin:auto;padding:24px 4vw}h1{font-size:28px;margin:0}h2{font-size:20px;margin:0}h3{font-size:16px}p{color:#66778a}.panel{border:1px solid #dbe3eb;background:white;border-radius:8px;padding:18px;margin:16px 0}.scroll{overflow:auto}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}th,td{text-align:left;padding:10px 9px;border-bottom:1px solid #e8edf2;white-space:nowrap}th{background:#f6f8fa;font-size:12px}summary{cursor:pointer;color:#245e9b;margin:12px 0}select{padding:8px;font:inherit;border:1px solid #afbfce;border-radius:5px;background:white}footer{color:#66778a}@media(max-width:600px){main{padding:16px 12px}.panel{padding:12px}h1{font-size:24px}}</style></head><body><header><strong>SignalBoard</strong><nav><a href="./">시장 개요</a><a href="platform.html">다중 자산</a><a href="globalrisk.html">글로벌 위험지수</a><a href="ablation.html">감성 모델 비교</a><a href="walkforward.html" aria-current="page">Walk-Forward</a></nav></header><main><h1>장기 시계열 · Walk-Forward 검증</h1><p>LightGBM / XGBoost / Random Forest · 향후 3거래일 고변동성 분류</p>'''
    page+='<p>실제 생성 UTC '+esc(data['generated_at'])+' · 요청 수집 기간 '+esc(data['requested_start'])+' ~ '+esc(data['requested_end'])+' · UTC 일 1회 재학습</p><section class="panel"><h2>검증 결과</h2><p>동일 종목·피처·날짜·정답으로 알고리즘 비교. F1·정확도는 모든 테스트 예측 합산, ROC-AUC는 양쪽 클래스가 존재하는 fold의 평균입니다.</p><label for="symbol">종목 </label><select id="symbol"><option value="all">전체</option>'+''.join('<option>'+x+'</option>' for x in TICKERS)+'</select></section>'
    for sym,record in data['stocks'].items():
        p=record['price'];page+='<section class="panel" data-symbol="'+esc(sym)+'"><h2>'+esc(sym)+'</h2><p>가격 데이터 '+esc(p['n'])+'건 · '+esc(p.get('start','—'))+' ~ '+esc(p.get('end','—'))+'</p>'
        for variant,ex in record['experiments'].items():
            page+='<h3>'+('가격 + 글로벌 12지표 및 금리차' if variant=='global' else '가격 기술지표만')+'</h3><p>모델 공통 표본 '+esc(ex['n'])+'건 · '+esc(ex['start'] or '—')+' ~ '+esc(ex['end'] or '—')+' · '+esc(len(ex['folds']))+' folds · '+esc(len(ex['features']))+' 피처</p>'
            if ex['status']!='ready':page+='<p>'+esc(ex['reason'])+' · 비교 보류</p>';continue
            page+=table(['모델','F1','평균 ROC-AUC','Accuracy','Precision','Recall','Brier ↓','Test n','AUC folds'],[[name,fmt(m['f1']),fmt(m['mean_fold_auc']),fmt(m['accuracy']),fmt(m['precision']),fmt(m['recall']),fmt(m['brier']),m['n'],m['auc_folds']] for name,m in ex['models'].items()])
            page+='<p>항상 고변동으로 분류한 단순 기준 F1 '+fmt(next(iter(ex['models'].values()))['always_high_f1'])+' · 서로 다른 피처 표본 간 직접 우열 판단 금지.</p><details><summary>Fold별 학습·검증·테스트 구간과 성능</summary>'+table(['학습 기간','검증 기간','테스트 기간','Test n','RMS 기준','모델','F1','ROC-AUC','임계값'],[[f['train_start']+' ~ '+f['train_end'],f['validation_start']+' ~ '+f['validation_end'],f['test_start']+' ~ '+f['test_end'],f['test_n'],f"{f['target_cutoff']*100:.2f}%",name,fmt(m['f1']),fmt(m['auc']),fmt(m['threshold'])] for f in ex['folds'] for name,m in f['models'].items()])+'</details>'
        page+='</section>'
    page+='<section class="panel"><h2>실제 수집 범위</h2>'+table(['글로벌 지표','관측치','시작','종료','출처'],[[k,x['n'],x.get('start','—'),x.get('end','—'),x.get('source','미수집')] for k,x in data['macro'].items()])+'</section><section class="panel"><h2>검증 방법</h2><p>최초 학습 504개 관측, 검증 63개, 테스트 63개씩 확장. 마지막 최소 30개. 경계를 가로지르는 3거래일 타깃은 제외하여 누출 방지. 학습 RMS 75백분위로 각 fold 정답 정의, 검증 F1으로 분류 임계값 선택. 모델 파라미터 고정. 단일 클래스 fold AUC 제외.</p><p>가격은 수정종가·보고 거래량, 기술지표 5개. 글로벌 피처는 10일 지연, 추가 최대 15일 허용, 환율·원자재·가상자산 5관측 수익률, 금리·VIX 수준 및 금리차. 과거 수정 데이터 기반 후향 실험으로 당시 발표본 또는 실거래 성능을 보장하지 않습니다. 5년 뉴스 감성 데이터는 확보하지 못했으므로 Sprint 20 감성 실험과 별도이며 뉴스 결측을 0으로 채우지 않습니다.</p></section><footer>교육 연구용 · <a href="walkforward.json">집계 결과 JSON</a> · GitHub Pages / Actions 무료 공개 배치 · 원시 장기 이력 비게시</footer></main><script>document.getElementById("symbol").onchange=e=>document.querySelectorAll("[data-symbol]").forEach(x=>x.hidden=e.target.value!=="all"&&x.dataset.symbol!==e.target.value)</script></body></html>'
    (out/'walkforward.html').write_text(page,encoding='utf-8')
    for name in ('index.html','platform.html','globalrisk.html','macroglobal.html','risk.html','ablation.html'):
        p=out/name
        if p.exists():
            s=p.read_text(encoding='utf-8')
            if 'href="walkforward.html"' not in s:
                link='<a href="walkforward.html">Walk-Forward 검증</a>'
                s=s.replace('</nav>',link+'</nav>',1) if '</nav>' in s else s.replace('</body>',link+'</body>',1)
                p.write_text(s,encoding='utf-8')

def run(out):
    out=Path(out);out.mkdir(parents=True,exist_ok=True);g.START=START
    try:
        cached=json.loads(g.fetch(g.PAGE+'walkforward.json'))
        if cached.get('schema')==SCHEMA and cached['generated_at'][:10]==TODAY.isoformat():
            print('Sprint21 daily cache reused',flush=True);data=cached
        else:raise ValueError('cache incomplete or expired')
    except Exception:
        with ThreadPoolExecutor(max_workers=4) as pool:
            stk=dict(zip(TICKERS,pool.map(stock,TICKERS)));mac=dict(zip(g.ASSETS,pool.map(macro,g.ASSETS)))
        data=dict(schema=SCHEMA,generated_at=dt.datetime.now(dt.timezone.utc).isoformat(),requested_start=START.isoformat(),requested_end=TODAY.isoformat(),macro={k:v[1] for k,v in mac.items()},stocks={})
        history={k:v[0] for k,v in mac.items()}
        for sym,(rows,price) in stk.items():
            paired,fields=enrich(rows,history)
            ex={'price':experiment(rows,r.PRICE),'global':experiment(paired,fields)}
            data['stocks'][sym]=dict(price=price,experiments=ex)
            print('Sprint21 result',sym,[(k,v['status'],v['n'],len(v['folds']),v['models']) for k,v in ex.items()],flush=True)
    (out/'walkforward.json').write_text(json.dumps(data,ensure_ascii=False,allow_nan=False),encoding='utf-8');render(data,out)

def test():
    dates=pd.date_range('2020-01-01',periods=1100,freq='B').strftime('%Y-%m-%d').tolist();rng=np.random.default_rng(42)
    rows=[dict(date=dates[i],target_end=dates[i+3],rms=float(rng.uniform(.001,.05)),**{k:float(rng.normal()) for k in r.PRICE}) for i in range(len(dates)-3)]
    folds=list(splits(rows));assert len(folds)>=7
    for i,(tr,va,te,cut) in enumerate(folds):
        assert tr.target_end.max()<va.date.min() and va.target_end.max()<te.date.min()
        assert cut==float(tr.rms.quantile(.75))
        if i:assert folds[i-1][2].target_end.max()<te.date.min()
    for name in MODELS:
        tr,va,te,_=folds[0];m=estimator(name);m.fit(tr[r.PRICE],tr.label);assert len(m.predict_proba(te[r.PRICE]))==len(te)
    print('Sprint21 leakage tests and three estimators passed',flush=True)

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('command',choices=['run','test']);parser.add_argument('--out',default='site');args=parser.parse_args()
    test() if args.command=='test' else run(args.out)
