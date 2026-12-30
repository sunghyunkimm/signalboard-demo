"""Sprint 32: DART/SEC point-in-time annual fundamentals and paired risk ablation."""
import argparse,datetime as dt,io,json,math,os,pathlib,re,time,urllib.parse,urllib.request,zipfile,xml.etree.ElementTree as ET,html
import sprint31 as sec
import sprint30 as links
import sprint29 as base
CACHE=pathlib.Path('.fundamental32.json')
KR={'005930.KS':'삼성전자','000660.KS':'SK하이닉스'}
NAMES={**sec.NAMES}
FEATURES=['roe','roa','margin','debt_assets','cash_assets','growth']
DART_TAGS={'revenue':['ifrs-full_Revenue','dart_OperatingRevenue'],'net':['ifrs-full_ProfitLoss'],'assets':['ifrs-full_Assets'],'liabilities':['ifrs-full_Liabilities'],'equity':['ifrs-full_Equity'],'ocf':['ifrs-full_CashFlowsFromUsedInOperatingActivities'],'eps':['ifrs-full_DilutedEarningsLossPerShare','ifrs-full_BasicEarningsLossPerShare']}

def finite(x):return isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x)
def ratio(x,y,scale=100):return scale*x/y if finite(x) and finite(y) and y>0 else None
def number(x):
    try:
        v=float(str(x).replace(',','').strip());return v if math.isfinite(v) else None
    except (ValueError,TypeError):return None

def metrics(row,prior):
    m=row['values'];p=prior['values'] if prior else {};a=m.get('assets');eq=m.get('equity');pa=p.get('assets');pe=p.get('equity');net=m.get('net');rev=m.get('revenue')
    avg=lambda x,y:(x+y)/2 if finite(x) and finite(y) and x>0 and y>0 else None
    growth=ratio(rev,p.get('revenue'));f=dict(roe=ratio(net,avg(eq,pe)),roa=ratio(net,avg(a,pa)),margin=ratio(net,rev),debt_assets=ratio(m.get('liabilities'),a),cash_assets=ratio(m.get('ocf'),a),growth=growth-100 if growth is not None else None)
    if all(finite(f[k]) for k in FEATURES):
        components={'profitability':25 if f['roe']>=10 else 12.5 if f['roe']>0 else 0,'asset_return':25 if f['roa']>=5 else 12.5 if f['roa']>0 else 0,'solvency':25 if f['debt_assets']<=50 else 12.5 if f['debt_assets']<=75 else 0,'cash_flow':25 if f['cash_assets']>=5 else 12.5 if f['cash_assets']>0 else 0};health=sum(components.values())
    else:components={};health=None
    flags=[]
    for k,c in [('roe',lambda x:x<0),('debt_assets',lambda x:x>75),('cash_assets',lambda x:x<0),('growth',lambda x:x<-20)]:
        if finite(f[k]) and c(f[k]):flags.append(k)
    return dict(row,features=f,health=health,health_components=components,flags=flags)

def series(rows):
    rows=sorted(rows,key=lambda x:(x['filed'],x['end']));out=[]
    for r in rows:
        possible=[x for x in rows if x['filed']<r['filed'] and 330<=(dt.date.fromisoformat(r['end'])-dt.date.fromisoformat(x['end'])).days<=400]
        out.append(metrics(r,max(possible,key=lambda x:(x['end'],x['filed'])) if possible else None))
    return out

def sec_series(payload,cik,today):
    gaap=payload.get('facts',{}).get('us-gaap',{});records=sec.records(gaap,'revenue',cik,'annual',today);dates=sorted({r['filed'] for r in records if r['filed']>=str(today.year-7)+'-01-01'});rows=[]
    for filed in dates:
        p=sec.extract(payload,cik,dt.date.fromisoformat(filed))['annual'];m=p['metrics'];anchor=m.get('revenue');
        if not anchor or anchor['filed']!=filed:continue
        v={k:m[k]['value'] for k in ('revenue','net','assets','liabilities','equity') if k in m};
        if 'operating_cash' in m:v['ocf']=m['operating_cash']['value']
        eps=[];shares=[]
        for tag in ('EarningsPerShareDiluted','EarningsPerShareBasic'):
            eps.extend(x for x in gaap.get(tag,{}).get('units',{}).get('USD/shares',[]) if x.get('end')==anchor['end'] and x.get('start')==anchor['start'] and x.get('filed')==filed and x.get('form') in ('10-K','10-K/A') and finite(x.get('val')))
        # Exact fiscal year-end share count only; no arbitrary class or date aggregation.
        for tag in ('CommonStockSharesOutstanding',):
            shares.extend(x for x in gaap.get(tag,{}).get('units',{}).get('shares',[]) if x.get('end')==anchor['end'] and x.get('filed')==filed and not x.get('start') and finite(x.get('val')))
        if eps:v['eps']=eps[0]['val']
        if shares and len({x['val'] for x in shares})==1:v['shares']=shares[0]['val']
        rows.append(dict(end=anchor['end'],filed=filed,values=v,url=anchor['url'],currency='USD',provider='SEC',source_fields={k:m[k]['tag'] for k in m if 'tag' in m}))
    return series(rows)

def dart_get(api,key,**params):
    # Do not log URL, response error message or secret. HTTPS + no redirects outside DART.
    url='https://opendart.fss.or.kr/api/'+api+'?'+urllib.parse.urlencode(dict(crtfc_key=key,**params))
    with urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'SignalBoard academic research'}),timeout=15) as resp:
        if urllib.parse.urlparse(resp.geturl()).hostname!='opendart.fss.or.kr':raise ValueError('redirect')
        data=resp.read(20_000_001)
    if len(data)>20_000_000:raise ValueError('size')
    return data

def dart_codes(key):
    z=zipfile.ZipFile(io.BytesIO(dart_get('corpCode.xml',key)));n=next(x for x in z.infolist() if x.filename.upper().endswith('.XML'));assert n.file_size<35_000_000
    root=ET.fromstring(z.read(n));return {r.findtext('stock_code')+'.KS':r.findtext('corp_code') for r in root.findall('list') if r.findtext('stock_code') and r.findtext('stock_code')+'.KS' in KR}

def dart_parse(payload,year,today):
    rows=payload.get('list',[]) if payload.get('status')=='000' else [];vals={};fields={};receipts=set()
    for k,tags in DART_TAGS.items():
        for tag in tags:
            candidates=[r for r in rows if r.get('account_id')==tag and r.get('currency')=='KRW' and r.get('sj_div') in ({'BS'} if k in ('assets','liabilities','equity') else {'CF'} if k=='ocf' else {'IS','CIS'}) and number(r.get('thstrm_amount')) is not None]
            if not candidates:continue
            if len({number(r['thstrm_amount']) for r in candidates})!=1:break
            r=candidates[0];receipt=r.get('rcept_no','');
            if not re.fullmatch(r'\d{14}',receipt):break
            vals[k]=number(r['thstrm_amount']);fields[k]=tag;receipts.add(receipt);break
    if not vals or len(receipts)!=1:return None
    receipt=next(iter(receipts));filed=receipt[:4]+'-'+receipt[4:6]+'-'+receipt[6:8];end=f'{year}-12-31'
    try:
        if not dt.date.fromisoformat(end)<dt.date.fromisoformat(filed)<=today:return None
    except ValueError:return None
    return dict(end=end,filed=filed,values=vals,url='https://dart.fss.or.kr/dsaf001/main.do?rcpNo='+receipt,currency='KRW',provider='OpenDART CFS',source_fields=fields)

def dart_series(key,corp,today):
    rows=[]
    for year in range(today.year-7,today.year):
        payload=json.loads(dart_get('fnlttSinglAcntAll.json',key,corp_code=corp,bsns_year=year,reprt_code='11011',fs_div='CFS'))
        if payload.get('status') not in ('000','013'):raise ValueError('DART status '+str(payload.get('status'))[:3])
        r=dart_parse(payload,year,today)
        if r:rows.append(r)
        time.sleep(.2)
    if rows:
        # PBR only if a validated ordinary share count and zero preferred shares.
        latest=max(rows,key=lambda x:x['end']);d=json.loads(dart_get('stockTotqySttus.json',key,corp_code=corp,bsns_year=latest['end'][:4],reprt_code='11011'))
        classes=[(x.get('se','').strip(),number(x.get('distb_stock_co'))) for x in d.get('list',[])];common=[v for k,v in classes if k in ('보통주','보통주식')];preferred=[v for k,v in classes if '우선' in k];total=[v for k,v in classes if k in ('합계','총계')]
        if len(common)==1 and finite(common[0]) and common[0]>0 and (preferred and all(v==0 for v in preferred) or len(total)==1 and total[0]==common[0]):latest['values']['shares']=common[0]
    return series(rows)

def collect(today):
    old={};now=dt.datetime.now(dt.timezone.utc);key=os.getenv('DART_API_KEY','').strip()
    try:old=base.read(CACHE)
    except (OSError,ValueError):pass
    result={};codes=None;sec_blocked=False
    for sym in NAMES:
        prev=old.get(sym,{});stamp=prev.get('checked_at');src='OpenDART' if sym in KR else 'SEC'
        if sym in KR and not key:result[sym]=dict(prev,status='key_required',provider=src);continue
        if stamp and prev.get('status')!='key_required' and now-dt.datetime.fromisoformat(stamp)<dt.timedelta(hours=24):result[sym]=prev;continue
        if sym not in KR and sec_blocked:result[sym]=dict(prev,status='deferred_rate_limit',provider=src,checked_at=now.isoformat());continue
        try:
            if sym in KR:
                if codes is None:codes=dart_codes(key)
                rows=dart_series(key,codes[sym],today)
            else:
                cik=sec.CIKS[sym];url=f'https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010}.json';req=urllib.request.Request(url,headers={'User-Agent':os.getenv('SEC_USER_AGENT','SignalBoard academic research https://github.com/sunghyunkimm/signalboard-demo'),'Accept':'application/json','Accept-Encoding':'identity'})
                with urllib.request.urlopen(req,timeout=15) as resp:blob=resp.read(18_000_001)
                if len(blob)>18_000_000:raise ValueError('size')
                payload=json.loads(blob);assert int(payload['cik'])==cik;rows=sec_series(payload,cik,today)
            result[sym]=dict(status='ok' if rows else 'no_data',provider=src,checked_at=now.isoformat(),rows=rows)
        except Exception as e:
            code=getattr(e,'code',None)
            if sym not in KR and code in (403,429):sec_blocked=True
            result[sym]=dict(prev,status='stale' if prev.get('rows') else 'unavailable',provider=src,checked_at=now.isoformat(),error='HTTP '+str(code) if code else type(e).__name__)
        time.sleep(.3)
    base.write(CACHE,result);return result

def available(rows,date):
    valid=[r for r in rows if r['filed']<date and 0<(dt.date.fromisoformat(date)-dt.date.fromisoformat(r['end'])).days<=550 and all(finite(r['features'].get(k)) for k in FEATURES)]
    return max(valid,key=lambda x:(x['end'],x['filed'])) if valid else None

def price_data(sym):
    import pandas as pd,numpy as np
    import sprint21 as wf
    import risk_engine as r
    dates,q,adj,url=wf.yahoo(sym);today=dt.datetime.now(dt.timezone.utc).date().isoformat();assert adj is not None
    rows=[dict(date=d,close=float(a),volume=float(v),raw_close=float(c)) for d,a,v,c in zip(dates,adj,q['volume'],q['close']) if d<today and finite(a) and a>0 and finite(v) and v>=0 and finite(c) and c>0]
    if not rows:return [],None,None
    if sym in KR:
        # Use local exchange calendar instead of NASDAQ; fail closed if missing.
        import pandas_market_calendars as mcal
        cal=mcal.get_calendar('XKRX');idx=cal.schedule(start_date=rows[0]['date'],end_date=rows[-1]['date']).index.strftime('%Y-%m-%d');raw=pd.DataFrame(rows).set_index('date').sort_index().reindex(idx);c=raw.close;v=raw.volume;ret=c.pct_change(fill_method=None);delta=c.diff();gain=delta.clip(lower=0).rolling(14).mean();loss=(-delta.clip(upper=0)).rolling(14).mean();raw['return_1d']=ret;raw['volatility_10']=ret.rolling(10).std();raw['rsi_14']=(100-100/(1+gain/loss)).mask((loss==0)&(gain>0),100).mask((gain==0)&(loss==0),50);raw['ma_ratio']=c/c.rolling(20).mean()-1;mv=v.rolling(20).mean();raw['volume_ratio']=v/mv.where(mv>0)-1;raw['rms']=np.sqrt(sum(ret.shift(-i)**2 for i in (1,2,3))/3);raw['target_end']=pd.Series(raw.index,index=raw.index).shift(-3);f=raw
    else:
        sessions=set(r.schedule(rows[0]['date'],rows[-1]['date']).index.strftime('%Y-%m-%d'));f=r.build_prices([x for x in rows if x['date'] in sessions])
    last=rows[-1];today_features=None
    if last['date'] in f.index:
        x={k:float(f.loc[last['date'],k]) for k in r.PRICE}
        if all(finite(v) for v in x.values()):today_features=dict(date=last['date'],**x)
    return r.rows_from_prices(f),today_features,dict(date=last['date'],close=last['raw_close'],url=url)

def experiment(rows,filings,latest):
    import sprint21 as wf,risk_engine as r
    from sklearn.metrics import f1_score
    import numpy as np
    paired=[]
    for x in rows:
        f=available(filings,x['date'])
        if f:paired.append(dict(x,**f['features'],filing=f['filed']))
    meta=dict(status='waiting',rows=len(paired),filings=len({x['filing'] for x in paired}),folds=[],models={})
    if len(paired)<600 or meta['filings']<3:return dict(meta,reason='Insufficient paired rows or independent annual filings')
    accum={k:([],[],[]) for k in ('baseline','proposed')};last_models={};last_cutoff=None
    for tr,va,te,cutoff in wf.splits(paired):
        if tr.filing.nunique()<2:continue
        fold=dict(train_end=tr.date.iloc[-1],test_start=te.date.iloc[0],test_end=te.date.iloc[-1],n=len(te),cutoff=cutoff,models={})
        for name,fields in [('baseline',r.PRICE),('proposed',r.PRICE+FEATURES)]:
            model=wf.estimator('LightGBM');model.fit(tr[fields],tr.label);vp=model.predict_proba(va[fields])[:,1];threshold=float(max(np.arange(.1,.901,.025),key=lambda z:(f1_score(va.label,vp>=z,zero_division=0),z))) if va.label.nunique()==2 else .5;p=model.predict_proba(te[fields])[:,1];pred=(p>=threshold).astype(int);fold['models'][name]=dict(wf.score(te.label,p,pred),threshold=threshold);a,b,c=accum[name];a.extend(te.label.tolist());b.extend(p.tolist());c.extend(pred.tolist());last_models[name]=(model,fields,threshold);last_cutoff=cutoff
        meta['folds'].append(fold)
    if not meta['folds']:return dict(meta,reason='No valid expanding folds')
    for name,(y,p,pred) in accum.items():
        m=wf.score(y,p,pred);aucs=[f['models'][name]['auc'] for f in meta['folds'] if f['models'][name]['auc'] is not None];m['mean_fold_auc']=sum(aucs)/len(aucs) if aucs else None;meta['models'][name]=m
    meta['status']='ready';meta['delta_f1']=meta['models']['proposed']['f1']-meta['models']['baseline']['f1'];meta['forecast']=None
    if latest:
        import pandas as pd
        f=available(filings,latest['date'])
        if f:
            vals=dict(latest,**f['features']);meta['forecast']=dict(date=latest['date'],filing=f['filed'],target_cutoff=last_cutoff,train_end=meta['folds'][-1]['train_end'],models={k:dict(p=float(model.predict_proba(pd.DataFrame([vals])[fields])[:,1][0]),threshold=threshold) for k,(model,fields,threshold) in last_models.items()})
    return meta

def anomaly(sym,latest,all_data):
    from sklearn.ensemble import IsolationForest
    import numpy as np
    if not latest or not all(finite(latest['features'].get(k)) for k in FEATURES):return dict(status='waiting',reason='Incomplete current ratios')
    train=[r for x in all_data.values() for r in x.get('rows',[]) if r['filed']<latest['filed'] and all(finite(r['features'].get(k)) for k in FEATURES)]
    # Use latest known snapshot per year and company; no future filings.
    unique={}
    for k,x in all_data.items():
        for r in x.get('rows',[]):
            if r['filed']<latest['filed'] and all(finite(r['features'].get(f)) for f in FEATURES):
                id=(k,r['end']);old=unique.get(id)
                if old is None or old['filed']<r['filed']:unique[id]=r
    train=list(unique.values())
    if len(train)<20:return dict(status='waiting',n=len(train),reason='At least 20 earlier company-year observations required')
    x=np.asarray([[r['features'][k] for k in FEATURES] for r in train]);z=np.asarray([[latest['features'][k] for k in FEATURES]]);model=IsolationForest(n_estimators=150,contamination=.1,random_state=42,n_jobs=2).fit(x);return dict(status='ready',n=len(train),score=float(model.decision_function(z)[0]),flag=int(model.predict(z)[0])==-1)

def test():
    a=dict(end='2024-12-31',filed='2025-03-01',values=dict(revenue=100,net=10,assets=100,equity=50,liabilities=50,ocf=10));b=dict(end='2025-12-31',filed='2026-03-01',values=dict(revenue=120,net=12,assets=120,equity=60,liabilities=60,ocf=12));rr=series([a,b]);assert abs(rr[1]['features']['roe']-1200/55)<1e-8 and abs(rr[1]['features']['growth']-20)<1e-8 and rr[1]['health']==100;assert available(rr,'2026-03-01') is None and available(rr,'2026-03-02')['end']=='2025-12-31';assert ratio(1,0) is None and ratio(1,-1) is None
    sample={'status':'000','list':[dict(account_id='ifrs-full_Assets',currency='KRW',sj_div='BS',thstrm_amount='1,200',rcept_no='20260301000001')]};assert dart_parse(sample,2025,dt.date(2026,4,1))['values']['assets']==1200;assert dart_parse(sample,2025,dt.date(2026,2,1)) is None
    print('Sprint32 tests passed: annual ratio formulas, missing/negative denominators, filing lag, DART parser')

def build(out):
    today=dt.datetime.now(dt.timezone.utc).date();funds=collect(today);results={}
    for sym in NAMES:
        f=funds.get(sym,{});filings=f.get('rows',[]);latest=max(filings,key=lambda x:(x['end'],x['filed'])) if filings else None;price=None;ex=dict(status='waiting',reason='No filings')
        try:
            if latest:rows,current,price=price_data(sym);ex=experiment(rows,filings,current)
        except Exception as e:ex=dict(status='unavailable',reason=type(e).__name__)
        valuation=dict(per=None,pbr=None,asof=price['date'] if price else None,method='Latest annual EPS and same-end equity/share count, indicative; not TTM; split/class changes may distort; PBR missing if shares unavailable')
        if latest and price:
            v=latest['values'];valuation['per']=ratio(price['close'],v.get('eps'),1);bps=ratio(v.get('equity'),v.get('shares'),1);valuation['pbr']=ratio(price['close'],bps,1)
        try:an=anomaly(sym,latest,funds)
        except Exception as e:an=dict(status='unavailable',reason=type(e).__name__)
        results[sym]=dict(name=NAMES[sym],provider=f.get('provider'),status=f.get('status'),checked_at=f.get('checked_at'),filing_count=len(filings),latest=latest,valuation=valuation,price=price,anomaly=an,ablation=ex)
    data=dict(generated_at=base.now(),dart_key_configured=bool(os.getenv('DART_API_KEY','').strip()),results=results,feature_names=FEATURES,method='Price-only LightGBM vs identical price + annual filing ratios. Strict earlier filing date; no backfill. Retrospective; reported data revisions and splits may affect historical validity. No long-horizon sentiment in this experiment.')
    out=pathlib.Path(out);base.write(out/'fundamentals32.json',data);render(data,out)
    for f in ('index.html','platform.html','research31.html','walkforward.html'):links.link(out/f,'fundamentals32.html','재무 건전성 · Sprint 32 →')
    print('Sprint32',json.dumps({k:dict(status=v['status'],filings=v['filing_count'],ablation=v['ablation']['status'],f1=v['ablation'].get('delta_f1')) for k,v in results.items()},ensure_ascii=False),flush=True)

def render(data,out):
    esc=lambda x:html.escape(str(x if x is not None else '—'),quote=True);fmt=lambda x:f'{x:.3f}' if finite(x) else '—'
    def table(headers,rows):return '<div class="scroll"><table><thead><tr>'+''.join('<th>'+esc(x)+'</th>' for x in headers)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+esc(x)+'</td>' for x in row)+'</tr>' for row in rows)+'</tbody></table></div>'
    page='''<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SignalBoard | 재무 건전성</title><style>*{box-sizing:border-box}body{margin:0;background:#f4f6f9;color:#19283c;font:14px/1.6 system-ui,sans-serif}header{background:#fff;padding:18px 5%;display:flex;gap:20px;flex-wrap:wrap;border-bottom:1px solid #dbe3eb}a{color:#245e9b}main{max-width:1180px;margin:auto;padding:24px 18px}section{background:white;border:1px solid #dbe3eb;border-radius:9px;padding:18px;margin:16px 0}h1{font-size:28px}h2{font-size:19px}table{width:100%;border-collapse:collapse;white-space:nowrap}th,td{text-align:left;padding:10px;border-bottom:1px solid #e1e7ef}th{background:#f1f4f8}.scroll{overflow:auto}.muted{color:#596a80;font-size:13px}</style></head><body><header><b>SignalBoard</b><a href="index.html">시장 대시보드</a><a href="research31.html">기업 리서치</a><a href="walkforward.html">Walk-Forward</a></header><main><h1>펀더멘털 · 재무 건전성</h1>'''
    page+='<p class="muted">갱신 UTC '+esc(data['generated_at'])+' · OpenDART '+('키 설정됨' if data['dart_key_configured'] else '인증키 필요 (GitHub Actions Secret DART_API_KEY)')+'</p><section><h2>재무비율 및 건전성</h2>'
    page+=table(['기업','소스 상태','회계기간 종료','공시일','ROE %','ROA %','PER 배','PBR 배','건전성 /100','이상 탐지','규칙 경보'],[[v['name'],v['status'],(v['latest'] or {}).get('end'),(v['latest'] or {}).get('filed'),fmt((v['latest'] or {}).get('features',{}).get('roe')),fmt((v['latest'] or {}).get('features',{}).get('roa')),fmt(v['valuation']['per']),fmt(v['valuation']['pbr']),fmt((v['latest'] or {}).get('health')),v['anomaly'].get('flag',v['anomaly']['status']),', '.join((v['latest'] or {}).get('flags',[])) or '—'] for v in data['results'].values()])
    page+='<p class="muted">ROE·ROA: 전기 및 당기 평균 자본/자산. PER/PBR: 최근 연간 공시와 최신 관측 주가의 참고값이며 TTM 아님. 주식 분할·주식 종류·주식 수 미확인 시 차이가 생기거나 보류됩니다. 건전성 점수는 4개 규칙의 학술용 합산이며 신용등급 또는 부도 확률이 아닙니다.</p></section><section><h2>펀더멘털 Ablation · 향후 3거래일 변동성</h2>'+table(['기업','상태','공통 표본','F1 Baseline','F1 Proposed','Δ F1','평균 AUC Baseline','평균 AUC Proposed'],[[v['name'],v['ablation']['status'],v['ablation'].get('rows'),fmt(v['ablation'].get('models',{}).get('baseline',{}).get('f1')),fmt(v['ablation'].get('models',{}).get('proposed',{}).get('f1')),fmt(v['ablation'].get('delta_f1')),fmt(v['ablation'].get('models',{}).get('baseline',{}).get('mean_fold_auc')),fmt(v['ablation'].get('models',{}).get('proposed',{}).get('mean_fold_auc'))] for v in data['results'].values()])
    page+='<p class="muted">동일 종목·공통 날짜·LightGBM·동일 타깃. Baseline 기술지표 vs Proposed 기술지표 + 연간 재무비율. 공시일 이전에는 사용하지 않고 fold 경계의 미래 라벨을 제거합니다. 충분한 공시·관측이 없으면 보류합니다.</p></section>'
    for v in data['results'].values():
        page+='<section><h2>'+esc(v['name'])+'</h2><p>공시 스냅샷 '+esc(v['filing_count'])+'건 · 수집 '+esc(v['checked_at'])+' · 이상 탐지 학습 '+esc(v['anomaly'].get('n'))+'건</p>';l=v['latest'];e=v['ablation'];p=v['price'];
        if l:page+='<p><a href="'+esc(l['url'])+'" rel="noopener noreferrer">공시 원문</a> · '+esc(l['currency'])+' · 주가 기준 '+esc((p or {}).get('date'))+'</p>'+table(['항목','수치'],[[k,fmt(x)] for k,x in l['features'].items()])+table(['건전성 구성','점수'],[[k,x] for k,x in l['health_components'].items()])
        if e.get('forecast'):page+='<p>최신 예측 '+esc(e['forecast']['date'])+' · 공시 '+esc(e['forecast']['filing'])+' · 학습 종료 '+esc(e['forecast']['train_end'])+'</p>'+table(['모델','고변동 확률','임계값'],[[k,fmt(x['p']),fmt(x['threshold'])] for k,x in e['forecast']['models'].items()])
        elif e.get('reason'):page+='<p>'+esc(e['reason'])+'</p>'
        page+='</section>'
    page+='<p class="muted">'+esc(data['method'])+'</p><a href="fundamentals32.json">검증 데이터 JSON</a></main></body></html>';(out/'fundamentals32.html').write_text(page,encoding='utf-8')

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('command',choices=['test','build']);p.add_argument('--out',default='site');a=p.parse_args();test() if a.command=='test' else build(a.out)
