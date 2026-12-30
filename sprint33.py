"""Sprint 33: scenario cash-flow DCF, peer multiples, growth and integrated risk."""
import argparse, datetime as dt, html, json, math, os, pathlib, statistics, time, urllib.request
import sprint29 as base
import sprint30 as ui
import sprint31 as sec
import sprint32 as f32
CACHE=pathlib.Path('.valuation33.json')
GROUPS={'US semiconductor':['NVDA','AMD'],'KR memory/semiconductor':['005930.KS','000660.KS']}
SCENARIOS={'conservative':(.02,.12,.02),'base':(.06,.10,.025),'optimistic':(.10,.09,.03)}

def finite(x):return f32.finite(x)
def ratio(x,y):return x/y if finite(x) and finite(y) and y>0 else None

def dcf(fcf,g,r,t,n=5):
    if not all(finite(x) for x in (fcf,g,r,t)) or fcf<=0 or r<=t or r<=0 or g<=-1 or t<=-1 or n<1:return None
    flows=[fcf*(1+g)**i for i in range(1,n+1)];pv=sum(x/(1+r)**i for i,x in enumerate(flows,1));terminal=flows[-1]*(1+t)/(r-t)/(1+r)**n
    return dict(pv=pv+terminal,explicit_pv=pv,terminal_pv=terminal,terminal_share=terminal/(pv+terminal),growth=g,discount=r,terminal_growth=t,years=n)

def sec_value(payload,tags,anchor):
    gaap=payload.get('facts',{}).get('us-gaap',{})
    for tag in tags:
        vals=[x['val'] for x in gaap.get(tag,{}).get('units',{}).get('USD',[]) if x.get('end')==anchor['end'] and x.get('filed')==anchor['filed'] and x.get('form') in ('10-K','10-K/A') and x.get('start') and finite(x.get('val')) and 330<=(dt.date.fromisoformat(x['end'])-dt.date.fromisoformat(x['start'])).days<=400]
        if vals and len(set(vals))==1:return vals[0],tag
    return None,None

def dart_value(payload,tags,anchor):
    for tag in tags:
        vals=[f32.number(x.get('thstrm_amount')) for x in payload.get('list',[]) if x.get('account_id')==tag and x.get('currency')=='KRW' and x.get('sj_div')=='CF' and x.get('rcept_no')==anchor['url'].split('rcpNo=')[-1]];vals=[v for v in vals if finite(v)]
        if vals and len(set(vals))==1:return abs(vals[0]),tag
    return None,None

def extras(records):
    old={};now=dt.datetime.now(dt.timezone.utc);key=os.getenv('DART_API_KEY','').strip();codes=None;ans={};blocked=False;kr_blocked=False
    try:old=base.read(CACHE)
    except (OSError,ValueError):pass
    for sym,v in records.items():
        a=v.get('latest');p=old.get(sym,{});kr=sym in f32.KR
        if not a:ans[sym]={'status':'no_filing'};continue
        if kr and not key:ans[sym]={'status':'key_required'};continue
        if p.get('anchor')==a['url'] and p.get('checked_at') and now-dt.datetime.fromisoformat(p['checked_at'])<dt.timedelta(hours=24):ans[sym]=p;continue
        if (blocked and not kr) or (kr_blocked and kr):ans[sym]={'status':'deferred_rate_limit'};continue
        b=dict(status='unavailable',anchor=a['url'],checked_at=now.isoformat())
        try:
            if kr:
                if codes is None:codes=f32.dart_codes(key)
                obj=json.loads(f32.dart_get('fnlttSinglAcntAll.json',key,corp_code=codes[sym],bsns_year=a['end'][:4],reprt_code='11011',fs_div='CFS'))
                if obj.get('status')!='000':raise ValueError('DART status')
                cap,tag=dart_value(obj,['ifrs-full_PurchaseOfPropertyPlantAndEquipment','dart_PurchaseOfPropertyPlantAndEquipment'],a);interest=None;itag=None
            else:
                cik=sec.CIKS[sym];url=f'https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010}.json';req=urllib.request.Request(url,headers={'User-Agent':os.getenv('SEC_USER_AGENT','SignalBoard academic research https://github.com/sunghyunkimm/signalboard-demo'),'Accept':'application/json','Accept-Encoding':'identity'})
                with urllib.request.urlopen(req,timeout=15) as resp:blob=resp.read(18_000_001)
                if len(blob)>18_000_000:raise ValueError('size')
                obj=json.loads(blob);assert int(obj['cik'])==cik
                cap,tag=sec_value(obj,['PaymentsToAcquirePropertyPlantAndEquipment','PaymentsToAcquireProductiveAssets'],a);interest,itag=sec_value(obj,['InterestPaidNet','InterestPaid','InterestPaidNetCashFlow'],a)
            b.update(status='ok' if finite(cap) and cap>=0 else 'capex_missing',capex=cap,capex_tag=tag,interest_paid=interest if finite(interest) and interest>=0 else None,interest_tag=itag)
        except Exception as e:
            c=getattr(e,'code',None)
            if c in (403,429):
                if kr:kr_blocked=True
                else:blocked=True
            b['error']='HTTP '+str(c) if c else type(e).__name__
        ans[sym]=b;time.sleep(.3)
    base.write(CACHE,ans);return ans

def valuation(latest,extra):
    if not latest:return dict(status='waiting',reason='No verified filling')
    ocf=latest['values'].get('ocf');cap=extra.get('capex');interest=extra.get('interest_paid')
    if not finite(ocf) or not finite(cap) or cap<0:return dict(status='waiting',reason='Operating cash flow or same-filing capex missing')
    fcf=ocf-cap;us=latest['provider']=='SEC';has_interest=us and finite(interest) and interest>=0
    # US GAAP CFO includes paid interest. Add after-tax interest as approximate unlevered FCF. Otherwise show a cash-flow PV proxy, not EV or equity value.
    tax=.25;cash=fcf+interest*(1-tax) if has_interest else fcf;kind='approximate_enterprise_value' if has_interest else 'operating_cash_flow_pv_proxy'
    if cash<=0:return dict(status='waiting',reason='Nonpositive base cash flow; Gordon growth DCF withheld',fcf=fcf)
    scenarios={name:dcf(cash,g,r,t) for name,(g,r,t) in SCENARIOS.items()};sensitivity=[dict(discount=r,terminal_growth=t,pv=dcf(cash,.06,r,t)['pv']) for r in (.08,.10,.12,.14) for t in (.01,.02,.03)]
    return dict(status='ready',method=kind,currency=latest['currency'],fcf=fcf,base_cash_flow=cash,ocf=ocf,capex=cap,interest_paid=interest,tax_assumption=tax if has_interest else None,source=latest['url'],period=latest['end'],scenarios=scenarios,sensitivity=sensitivity,warning='Illustrative fixed growth/discount assumptions, no market-calibrated WACC, net debt or equity/per-share target. High terminal-value sensitivity.')

def growth(rows):
    by={}
    for x in sorted(rows,key=lambda x:x['filed']):by[x['end']]=x
    history=sorted(by.values(),key=lambda x:x['end']);result=[]
    for i,x in enumerate(history):
        p=history[i-1] if i else None;v=x['values'];y=p['values'] if p else {};gap=(dt.date.fromisoformat(x['end'])-dt.date.fromisoformat(p['end'])).days if p else 0
        def yoy(k):
            a=ratio(v.get(k),y.get(k));return 100*(a-1) if a is not None and 330<=gap<=400 else None
        result.append(dict(end=x['end'],filed=x['filed'],revenue=v.get('revenue'),net=v.get('net'),ocf=v.get('ocf'),revenue_yoy=yoy('revenue'),net_yoy=yoy('net'),ocf_yoy=yoy('ocf'),currency=x['currency'],source=x['url']))
    cagr=None
    if len(history)>=3:
        a,b=history[0],history[-1];years=(dt.date.fromisoformat(b['end'])-dt.date.fromisoformat(a['end'])).days/365.2425;val=ratio(b['values'].get('revenue'),a['values'].get('revenue'))
        if years>=1.8 and val is not None and val>0:cagr=100*(val**(1/years)-1)
    return dict(history=result,revenue_cagr=cagr,periods=len(result))

def peer_comparison(sym,records):
    group=next((k for k,v in GROUPS.items() if sym in v),None);own=records[sym];a=own.get('latest')
    if not group or not a:return dict(status='waiting',reason='No suitable covered peer group or filing',group=group)
    eligible=[]
    for k in GROUPS[group]:
        if k==sym:continue
        p=records.get(k,{});b=p.get('latest');pa=own.get('valuation',{}).get('asof');pb=p.get('valuation',{}).get('asof')
        if b and b['currency']==a['currency'] and pa and pb and abs((dt.date.fromisoformat(a['end'])-dt.date.fromisoformat(b['end'])).days)<=120 and abs((dt.date.fromisoformat(pa)-dt.date.fromisoformat(pb)).days)<=7:eligible.append((k,p))
    comparisons={}
    for m in ('per','pbr'):
        x=own.get('valuation',{}).get(m);valid=[(k,p['valuation'][m]) for k,p in eligible if finite(p.get('valuation',{}).get(m)) and p['valuation'][m]>0]
        med=statistics.median(v for k,v in valid) if valid else None;relative=ratio(x,med) if finite(x) and x>0 else None;comparisons[m]=dict(own=x,peer_median=med,peer_count=len(valid),peer_symbols=[k for k,v in valid],premium_pct=100*(relative-1) if relative is not None else None)
    return dict(status='ready' if any(v['premium_pct'] is not None for v in comparisons.values()) else 'waiting',group=group,metrics=comparisons,warning='Small covered peer sample, latest annual indicative multiples, fiscal dates may differ; not industry-wide benchmark.')

def join_rows(prices,filings,records):
    import sprint17 as news
    covered,byday=news.observations(records);out=[]
    for x in prices:
        a=f32.available(filings,x['date']);b=news.features(x['date'],covered,byday)
        if a and b:out.append(dict(x,**a['features'],**b,filing=a['filed']))
    return out,covered,byday

def integrated(sym,filings,news_records):
    import sprint17 as news, risk_engine as r
    from sklearn.metrics import f1_score
    import numpy as np,pandas as pd
    covered,byday=news.observations(news_records);meta=dict(status='waiting',news_days=len(byday),paired_rows=0,models={},forecast=None)
    if len(byday)<35 or not filings:return dict(meta,reason='No annual filings or fewer than 35 actual sentiment dates')
    prices,current,_=f32.price_data(sym);paired,covered,byday=join_rows(prices,filings,news_records);meta['paired_rows']=len(paired);meta['filing_snapshots']=len({x['filing'] for x in paired})
    if len(paired)<100 or meta['filing_snapshots']<2:return dict(meta,reason='At least 100 matched dates and 2 distinct filings required')
    try:tr,va,te,cut=r.chronological(paired)
    except ValueError:return dict(meta,reason='Purged chronological split unavailable')
    if tr.filing.nunique()<2 or va.label.nunique()<2 or te.label.nunique()<2:return dict(meta,reason='Training needs 2 filing snapshots; validation/test both classes')
    from lightgbm import LGBMClassifier
    fields={'price':r.PRICE,'price_news':r.PRICE+news.NEWS,'integrated':r.PRICE+news.NEWS+f32.FEATURES};forecasts={}
    for name,columns in fields.items():
        model=LGBMClassifier(**r.PARAMS);model.fit(tr[columns],tr.label);vp=model.predict_proba(va[columns])[:,1];threshold=float(max(np.arange(.1,.901,.025),key=lambda z:(f1_score(va.label,vp>=z,zero_division=0),z)));p=model.predict_proba(te[columns])[:,1];meta['models'][name]=dict(r.stats(te.label,p,threshold),threshold=threshold)
        if current:
            a=f32.available(filings,current['date']);b=news.features(current['date'],covered,byday)
            if a and b:
                latest=dict(current,**a['features'],**b);prob=float(model.predict_proba(pd.DataFrame([latest])[columns])[:,1][0]);forecasts[name]=dict(probability=prob,threshold=threshold)
    meta.update(status='ready',train_n=len(tr),validation_n=len(va),test_n=len(te),train_end=tr.date.iloc[-1],test_start=te.date.iloc[0],test_end=te.date.iloc[-1],target_cutoff=cut,delta_f1=meta['models']['integrated']['f1']-meta['models']['price_news']['f1'])
    if forecasts:meta['forecast']=dict(date=current['date'],models=forecasts,source='Integrated chronological train only')
    return meta

def composite(market,health,mean):
    if not all(finite(x) for x in (market,health,mean)) or not (0<=market<=1 and 0<=health<=100 and -1<=mean<=1):return dict(status='waiting',reason='All 3 validated components required')
    components=dict(market_risk=100*market,financial_risk=100-health,news_risk=50*(1-mean));score=.5*components['market_risk']+.3*components['financial_risk']+.2*components['news_risk'];return dict(status='ready',score=score,components=components,weights={'market':.5,'financial':.3,'news':.2},label='heuristic, not calibrated probability or credit rating')

def test():
    x=dcf(100,0,.1,0);assert abs(x['pv']-1000)<1e-8 and dcf(100,.02,.02,.02) is None and dcf(-1,.05,.1,.02) is None;assert dcf(100,.06,.08,.02)['pv']>dcf(100,.06,.12,.02)['pv'];assert composite(.5,50,0)['score']==50 and composite(None,50,0)['status']=='waiting';a={'values':{'ocf':120},'provider':'SEC','currency':'USD','url':'https://www.sec.gov/a','end':'2025-12-31'};assert valuation(a,{'capex':20,'interest_paid':4})['base_cash_flow']==103 and valuation(a,{'capex':None})['status']=='waiting';print('Sprint33 tests passed: DCF perpetuity, discount sensitivity, capex gate, composite missing data')

def build(out):
    out=pathlib.Path(out);raw=base.read(out/'fundamentals32.json');records=raw['results'];annual=base.read(f32.CACHE);extra=extras(records)
    try:news_records=base.read(pathlib.Path('ablation-work.json')).get('windows',{})
    except (OSError,ValueError):news_records={}
    current=base.read(out/'rag30.json');stocks=current.get('stocks',[])
    if isinstance(stocks,dict):stocks=[dict(v,symbol=k) for k,v in stocks.items()]
    stocks={x.get('symbol'):x for x in stocks};results={};today=dt.datetime.now(dt.timezone.utc).date()
    for sym,v in records.items():
        try:integ=integrated(sym,annual.get(sym,{}).get('rows',[]),news_records.get(sym,{}))
        except Exception as e:integ=dict(status='unavailable',reason=type(e).__name__,models={})
        a=v.get('latest');mc=integ.get('forecast') or {};prob=(mc.get('models',{}).get('integrated') or {}).get('probability');origin=mc.get('date');model='Integrated'
        if prob is None:
            mc=v.get('ablation',{}).get('forecast') or {};prob=(mc.get('models',{}).get('proposed') or {}).get('p');origin=mc.get('date');model='Sprint32 price+fundamental (fallback)'
        if not origin or not 0<=(today-dt.date.fromisoformat(origin)).days<=7:prob=None
        health=a.get('health') if a and 0<=(today-dt.date.fromisoformat(a['end'])).days<=550 else None;n=stocks.get(sym,{}).get('news') or {};mean=n.get('mean') if finite(n.get('n')) and n['n']>0 else None
        risk=composite(prob,health,mean);risk.update(market_model=model,market_origin=origin,news_snapshot=current.get('source_at'),news_n=n.get('n'),financial_end=a.get('end') if a else None)
        results[sym]=dict(name=v['name'],source_status=v['status'],valuation=valuation(a,extra.get(sym,{})),cashflow_status=extra.get(sym,{}).get('status'),peers=peer_comparison(sym,records),growth=growth(annual.get(sym,{}).get('rows',[])),integrated=integ,risk=risk)
    data=dict(generated_at=base.now(),results=results,methods={'DCF':'5-year scenarios; 2/6/10% growth, 12/10/9% discount, 2/2.5/3% terminal growth; assumptions not market estimates','AI':'Matched price, prior 3 full UTC news days, filings strictly before origin; retrospective RSS search, not a point-in-time news archive. Chronological 60/20/20 purge, fixed LightGBM. No missing-value substitution.','risk':'50% market, 30% finances, 20% news; all components required; probability not calibrated.'});base.write(out/'valuation33.json',data);render(data,out)
    for f in ('index.html','platform.html','research31.html','fundamentals32.html'):ui.link(out/f,'valuation33.html','기업 가치평가 · Sprint 33 →')
    print('Sprint33',json.dumps({k:dict(dcf=v['valuation']['status'],peer=v['peers']['status'],growth=v['growth']['periods'],integrated=v['integrated']['status'],paired=v['integrated'].get('paired_rows'),risk=v['risk']['status']) for k,v in results.items()},ensure_ascii=False),flush=True)

def render(d,out):
    esc=lambda x:html.escape(str(x if x is not None else '—'),quote=True);fmt=lambda x:f'{x:,.3f}' if finite(x) else '—'
    def table(h,rows):return '<div class="scroll"><table><thead><tr>'+''.join('<th>'+esc(x)+'</th>' for x in h)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+esc(x)+'</td>' for x in row)+'</tr>' for row in rows)+'</tbody></table></div>'
    page='''<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SignalBoard | 기업 가치평가</title><style>*{box-sizing:border-box}body{margin:0;background:#f4f6f9;color:#243449;font:14px/1.6 system-ui,sans-serif}header{background:white;padding:18px 5%;display:flex;flex-wrap:wrap;gap:18px;border-bottom:1px solid #dbe3eb}a{color:#245e9b}main{max-width:1180px;margin:auto;padding:24px 18px}section{background:white;border:1px solid #dbe3eb;border-radius:9px;padding:18px;margin:16px 0}h1{font-size:28px}h2{font-size:20px}table{width:100%;border-collapse:collapse;white-space:nowrap}th,td{text-align:left;padding:10px;border-bottom:1px solid #e1e7ef}th{background:#f1f4f8}.scroll{overflow:auto}.muted{font-size:13px;color:#596a80}</style></head><body><header><b>SignalBoard</b><a href="index.html">시장 대시보드</a><a href="fundamentals32.html">재무 건전성</a><a href="research31.html">기업 리서치</a></header><main><h1>기업 가치평가 및 통합 리스크</h1>'''
    page+='<p class="muted">갱신 UTC '+esc(d['generated_at'])+' · 학술 연구용, 투자 조언 및 적정 주가 아님</p><section><h2>기업별 분석 현황</h2>'+table(['기업','공시 상태','DCF','상대가치','매출 CAGR %','통합 AI','공통 표본','종합 위험 점수'],[[v['name'],v['source_status'],v['valuation']['status'],v['peers']['status'],fmt(v['growth']['revenue_cagr']),v['integrated']['status'],v['integrated'].get('paired_rows'),fmt(v['risk'].get('score'))] for v in d['results'].values()])+'</section>'
    for v in d['results'].values():
        x=v['valuation'];peer=v['peers'];ai=v['integrated'];risk=v['risk'];page+='<section><h2>'+esc(v['name'])+'</h2><h3>DCF 가정 및 민감도</h3>'
        if x['status']=='ready':
            page+='<p>'+esc(x['method'])+' · '+esc(x['currency'])+' · '+esc(x['period'])+' · <a href="'+esc(x['source'])+'">공시 원문</a></p>'+table(['가정','성장률','할인율','영구 성장률','현재가치 (원통화)','잔존가치 비중'],[[k,fmt(z['growth']*100)+'%',fmt(z['discount']*100)+'%',fmt(z['terminal_growth']*100)+'%',fmt(z['pv']),fmt(z['terminal_share']*100)+'%'] for k,z in x['scenarios'].items()])+table(['할인율 %','영구 성장률 %','현재가치'],[[fmt(z['discount']*100),fmt(z['terminal_growth']*100),fmt(z['pv'])] for z in x['sensitivity']])+'<p class="muted">'+esc(x['warning'])+'</p>'
        else:page+='<p>보류: '+esc(x.get('reason'))+' · '+esc(v['cashflow_status'])+'</p>'
        page+='<h3>동종 기업 상대가치</h3><p>'+esc(peer.get('group'))+' · '+esc(peer.get('warning') or peer.get('reason'))+'</p>'+table(['지표','기업','다른 비교기업 중앙값','표본 수','상대 차이 %'],[[k,fmt(z['own']),fmt(z['peer_median']),z['peer_count'],fmt(z['premium_pct'])] for k,z in peer.get('metrics',{}).items()])
        page+='<h3>재무 성장 이력</h3>'+table(['연도 종료','공시일','매출','순이익','영업현금흐름','매출 YoY %','순이익 YoY %','OCF YoY %','통화'],[[z['end'],z['filed'],fmt(z['revenue']),fmt(z['net']),fmt(z['ocf']),fmt(z['revenue_yoy']),fmt(z['net_yoy']),fmt(z['ocf_yoy']),z['currency']] for z in v['growth']['history']])
        page+='<h3>통합 AI 성능</h3><p>'+esc(ai['status'])+' · '+esc(ai.get('reason'))+' · 공통 표본 '+esc(ai.get('paired_rows'))+'</p>'+table(['모델','F1','ROC-AUC','Accuracy','Brier'],[[k,fmt(z['f1']),fmt(z['auc']),fmt(z['accuracy']),fmt(z['brier'])] for k,z in ai['models'].items()])
        page+='<h3>기업별 종합 리스크</h3><p>상태 '+esc(risk['status'])+' · 점수 '+fmt(risk.get('score'))+' · 시장 모델 '+esc(risk.get('market_model'))+' · 기준 '+esc(risk.get('market_origin'))+'</p>'+table(['위험 구성','점수'],[[k,fmt(z)] for k,z in risk.get('components',{}).items()])+'</section>'
    page+='<section><h2>방법 및 한계</h2>'+''.join('<p>'+esc(k)+': '+esc(v)+'</p>' for k,v in d['methods'].items())+'<a href="valuation33.json">분석 결과 JSON</a></section></main></body></html>';(out/'valuation33.html').write_text(page,encoding='utf8')

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('command',choices=['test','build']);p.add_argument('--out',default='site');a=p.parse_args();test() if a.command=='test' else build(a.out)
