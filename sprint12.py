"""Sprint 12: bounded GDELT historical sample and LightGBM TreeSHAP.
Retrospective reconstruction is separate from immutable Sprint11 forecasts.
Only metadata hashes, scores, prices, aggregate explanations are published.
"""
import argparse, datetime as dt, hashlib, html, io, json, math, re, statistics, urllib.parse, zipfile
from pathlib import Path
from urllib.error import HTTPError
from zoneinfo import ZoneInfo
import market_data as market

SCHEMA='signalboard-history-v1'
NY=ZoneInfo('America/New_York')
ARCHIVE='https://data.gdeltproject.org/gdeltv2/'
FEATURE_LABELS={'return_1d':'일간 수익률','volatility_10':'10일 변동성','rsi_14':'RSI14','ma_ratio':'20일 이동평균 비율','volume_ratio':'20일 거래량 비율','us10y':'미국 10년물 금리','usdkrw':'원/달러 환율','fed_broad_dollar':'연준 광의 달러지수','gdelt_sentiment_3session':'최근 3거래일 뉴스 감성','gdelt_scored_days':'감성 관측 거래일','gdelt_observed_count':'관측 기사량'}

def dump(path,d):
    tmp=path.with_suffix('.tmp');tmp.write_text(json.dumps(d,ensure_ascii=False,allow_nan=False),encoding='utf-8');tmp.replace(path)
def load(path):return json.loads(path.read_text(encoding='utf-8'))
def prior():
    try:
        a=json.loads(market.fetch(market.BASE+'history.json',limit=6_000_000,timeout=35))
    except HTTPError as e:
        if e.code==404:return {'schema':SCHEMA,'days':{},'prices':{},'macros':{}}
        raise
    if a.get('schema')!=SCHEMA:raise ValueError('historical cache schema mismatch')
    return a

def headlines(blob,day,slot):
    # GKG first observation timestamp; reject future or wrong-day rows. Fixed UTC sample,
    # not a comprehensive news count. Title only in memory; no text or URLs persisted.
    import sentiment_news as sn
    stamp=day.replace('-','')+slot+'0000'; out={}
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        fs=[x for x in z.infolist() if not x.is_dir() and x.filename.endswith('.csv')]
        if len(fs)!=1 or fs[0].file_size>100_000_000:raise ValueError('archive format')
        with z.open(fs[0]) as f:
            for line in f:
                c=line.decode('utf-8',errors='replace').rstrip('\r\n').split('\t')
                if len(c)<27 or c[2]!='1' or c[25].strip() or not re.fullmatch(r'\d{14}',c[1]):continue
                if c[1][:8]!=stamp[:8] or c[1]>stamp or c[1]<stamp[:8]+'000000':continue
                title=sn.extract_title(c[26],'English')
                if not title or not re.search(r'\bnvidia\b|\bNVDA\b',title,re.I):continue
                if not c[4].startswith(('https://','http://')):continue
                key=hashlib.sha256(c[4].encode()).hexdigest()[:24];out[key]=title
    return dict(sorted(out.items())[:35])

def get_prices(h,m,today):
    p=h['prices'];p.update({r['date']:{k:r[k] for k in ('date','open','high','low','close','volume')} for r in m['stocks']['NVDA']['rows']})
    # bounded extension of the exact date-key query already used by Sprint10
    candidates=market.trading_candidates(today,calendar_days=360)
    start=min(p) if p else today.isoformat();missing=[d for d in candidates if d<start]
    for i in range(0,min(62,len(missing)),31):
        batch=missing[i:i+31];url=market.DOLT_V2+'?'+urllib.parse.urlencode({'ref':'master','q':market.price_sql(batch),'limit':40,'timeout_ms':60000})
        try:
            records=market.decode_v2(json.loads(market.fetch(url,timeout=70)))
            for r in market.parse_price(records,today):p[r['date']]=r
            if not records:break
        except (OSError,ValueError,KeyError,TypeError) as e:
            print('archive price blocked:',type(e).__name__,flush=True);break
    h['prices']={d:p[d] for d in sorted(p)[-260:]}

def official_macro(key,today,start):
    if key=='DGS10':
        import xml.etree.ElementTree as ET
        out={}
        for year in range(today.year,dt.date.fromisoformat(start).year-1,-1):
            url='https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml?'+urllib.parse.urlencode({'data':'daily_treasury_yield_curve','field_tdr_date_value':year})
            try:root=ET.fromstring(market.fetch(url,limit=4_000_000,timeout=30))
            except (OSError,ValueError,ET.ParseError):continue
            for row in root.iter():
                if row.tag.split('}')[-1]!='properties':continue
                fields={x.tag.split('}')[-1]:x.text for x in row}
                try:
                    day=dt.date.fromisoformat(fields['NEW_DATE'][:10]);v=float(fields['BC_10YEAR'])
                    if start<=day.isoformat()<=today.isoformat() and math.isfinite(v) and v>0:out[day.isoformat()]=v
                except (KeyError,ValueError,TypeError):continue
        return out,'US Treasury daily par 10Y XML (same CMT source as H.15)'
    url={'DEXKOUS':'https://www.federalreserve.gov/Releases/H10/Hist/dat00_ko.htm','DTWEXBGS':'https://www.federalreserve.gov/releases/h10/summary/jrxwtfb_nb.htm'}[key]
    parser=market.ReleaseTable();parser.feed(market.fetch(url,limit=5_000_000,timeout=30));out={}
    for row in parser.rows:
        if len(row)!=2:continue
        try:
            day=dt.datetime.strptime(row[0],'%d-%b-%y').date().isoformat();v=float(row[1].replace(',',''))
            if start<=day<=today.isoformat() and math.isfinite(v) and v>0:out[day]=v
        except (ValueError,TypeError):continue
    return out,url

def get_macros(h,m,today):
    # Revised historical values, not a point-in-time vintage. 10-day lag, separate experiment.
    if h.get('macro_attempt_date')==today.isoformat() and h.get('macro_sources'):return
    start=(today-dt.timedelta(days=400)).isoformat();sources={}
    for key in market.MACROS:
        rows={r['date']:r['value'] for r in m['macros'].get(key,{}).get('rows',[]) if not r.get('reference_only')}
        rows.update(h['macros'].get(key,{}))
        try:
            official,source=official_macro(key,today,start)
            if len(official)<50:raise ValueError('insufficient official historical rows')
            rows.update(official);sources[key]=source;print('official macro',key,len(official),flush=True)
        except Exception as e:
            print('official macro unavailable',key,type(e).__name__,flush=True)
            try:
                url=market.FRED+'?'+urllib.parse.urlencode({'id':key,'cosd':start,'coed':today.isoformat()})
                import csv
                for r in csv.DictReader(io.StringIO(market.fetch(url,timeout=15))):
                    try:
                        day=dt.date.fromisoformat(r.get('observation_date') or r.get('DATE'));v=float(r[key])
                        if day<=today and math.isfinite(v) and v>0:rows[day.isoformat()]=v
                    except (KeyError,TypeError,ValueError):continue
                sources[key]='FRED graph CSV'
            except (OSError,ValueError,TypeError) as err:print('historical FRED',key,type(err).__name__,flush=True);sources[key]='cached only'
        h['macros'][key]=dict(sorted(rows.items())[-400:])
    h['macro_attempt_date']=today.isoformat();h['macro_sources']=sources

def collect(out):
    import bulk_news as bulk
    import sentiment_news as sn
    m=load(out/'market.json');h=prior();now=dt.datetime.now(dt.timezone.utc);today=now.astimezone(NY).date()
    get_prices(h,m,today);get_macros(h,m,today)
    # 8 dates x 2 quarter-hour GKG archive files per run, no rate-limit bypass.
    # 16:00/18:00 UTC both before NY regular close, but target forecast begins next open.
    days=h['days'];dates=sorted(h['prices'],reverse=True)
    eligible=[d for d in dates if d<today.isoformat() and (d not in days or (days[d].get('status')=='retry' and days[d].get('attempt_date')!=today.isoformat()))]
    todo=eligible[:8];pending={};stopped=False
    for day in todo:
        titles={};success=0;error=None
        for slot in ('16','18'):
            try:
                url=ARCHIVE+day.replace('-','')+slot+'0000.gkg.csv.zip'
                titles.update(headlines(bulk.download(url,25_000_000),day,slot));success+=1
            except (OSError,ValueError,TypeError,zipfile.BadZipFile) as e:
                error='HTTP '+str(e.code) if isinstance(e,HTTPError) else type(e).__name__
                if isinstance(e,HTTPError) and e.code==429:stopped=True;break
        if success==2:pending[day]=titles
        else:days[day]={'status':'retry','attempt_date':today.isoformat(),'batches':success,'error':error}
        if stopped:break
    # A single model load for bounded history. Only publish scores, never title text.
    flat=[(d,k,t) for d,rs in pending.items() for k,t in rs.items()]
    predictions=[];failure=None
    if flat:
        try:
            predictions=sn.infer('English',[t for _,_,t in flat])
            if len(predictions)!=len(flat):raise ValueError('score length mismatch')
        except Exception as e:failure=type(e).__name__;predictions=[]
    for day,rs in pending.items():
        if failure and rs:days[day]={'status':'retry','attempt_date':today.isoformat(),'batches':2,'error':failure};continue
        vals={k:float(p['score']) for (d,k,_),p in zip(flat,predictions) if d==day}
        days[day]={'status':'ok','batches':2,'scores':vals,'count':len(vals),'model':sn.MODELS['English'],'revision':next((p['revision'] for (d,_,_),p in zip(flat,predictions) if d==day),None)}
    h['days']={d:days[d] for d in sorted(days)[-300:]};h['generated_at']=now.isoformat();h['source']='GDELT GKG archived 16:00/18:00 UTC files, NVDA title match, English only; DoltHub OHLCV CC BY-SA 4.0; Federal Reserve H10 / US Treasury CMT / FRED revised history.'
    dump(out/'history.json',h);print('Sprint12 archive',json.dumps({'attempted_dates':len(todo),'completed_dates':sum(v['status']=='ok' for v in days.values()),'scored':sum(v.get('count',0) for v in days.values()),'price_rows':len(h['prices']),'macro_rows':{k:len(v) for k,v in h['macros'].items()},'rate_limited':stopped},ensure_ascii=False),flush=True)

def contributions(model,X):
    import numpy as np
    # Native LightGBM TreeSHAP: feature contributions + base = raw logit.
    z=np.asarray(model.booster_.predict(X,pred_contrib=True),dtype=float);raw=np.asarray(model.booster_.predict(X,raw_score=True),dtype=float)
    if z.shape!=(len(X),len(X.columns)+1) or not np.allclose(z.sum(axis=1),raw,atol=1e-7,rtol=1e-7):raise ValueError('SHAP additivity')
    return z,raw

def explain(rows,names,minimum,record=None,expected=None):
    import risk_engine as r
    import numpy as np
    import pandas as pd
    exp,models=r.fit_models(rows,names,minimum); result={'experiment':exp,'models':{}}
    if exp['status']!='ready':return result
    _,_,test,_=r.chronological(rows)
    for name,model in models.items():
        fields=r.FEATURES[name];z,raw=contributions(model,test[fields]);global_rank=sorted([{'feature':k,'mean_abs_shap':float(np.abs(z[:,i]).mean())} for i,k in enumerate(fields)],key=lambda v:-v['mean_abs_shap'])
        detail={'global_test':global_rank,'test_n':len(test),'local':None,'model_id':exp['models'][name]['model_id']}
        f=(record or {}).get('forecasts',{}).get(name,{})
        # Explain only a matching immutable issued model, never a substitute forecast.
        if f and f['model_id']==detail['model_id'] and r.complete(record['features'],fields):
            X=pd.DataFrame([record['features']])[fields];a,b=contributions(model,X);score=float(model.predict_proba(X)[0,1]);
            if abs(score-f['score'])>1e-7:raise ValueError('frozen prediction mismatch')
            detail['local']={'date':record['date'],'score':score,'base_logit':float(a[0,-1]),'raw_logit':float(b[0]),'factors':sorted([{'feature':k,'value':float(X.iloc[0][k]),'shap':float(a[0,i])} for i,k in enumerate(fields)],key=lambda v:-abs(v['shap']))}
        elif record is None:
            # Historical holdout example, explicitly not a current forecast.
            a=z[-1];detail['holdout_example']={'date':str(test.date.iloc[-1]),'base_logit':float(a[-1]),'raw_logit':float(raw[-1]),'factors':sorted([{'feature':k,'value':float(test.iloc[-1][k]),'shap':float(a[i])} for i,k in enumerate(fields)],key=lambda v:-abs(v['shap']))}
        result['models'][name]=detail
    return result

def archive_rows(h,f):
    import risk_engine as r
    # Each sampled date is fixed. Dedup URL across sampled dates at its first observed date.
    obs={};seen=set()
    for d,entry in sorted(h['days'].items()):
        if entry.get('status')!='ok':continue
        score=entry.get('scores',{});vals=[float(v) for k,v in score.items() if k not in seen and r.finite(v) and abs(v)<=1];seen.update(score)
        obs[d]=vals
    rows=[];news_ready=0
    for row in r.rows_from_prices(f):
        d=row['date'];i=f.index.get_loc(d);window=f.index[max(0,i-2):i+1];vals=[obs[x] for x in window if x in obs and obs[x]]
        if len(window)!=3 or not all(x in obs for x in window) or not vals:continue
        news_ready+=1
        row.update({'gdelt_sentiment_3session':statistics.mean(statistics.mean(v) for v in vals),'gdelt_scored_days':len(vals),'gdelt_observed_count':sum(map(len,vals))})
        end=(dt.date.fromisoformat(d)-dt.timedelta(days=10)).isoformat();start=(dt.date.fromisoformat(d)-dt.timedelta(days=25)).isoformat()
        for name,key in [('us10y','DGS10'),('usdkrw','DEXKOUS'),('fed_broad_dollar','DTWEXBGS')]:
            choices=[(day,v) for day,v in h['macros'].get(key,{}).items() if start<=day<=end and r.finite(v)]
            row[name]=max(choices)[1] if choices else None
        if r.complete(row,r.BASE+r.NEWS):rows.append(row)
    return rows,news_ready

def report(out):
    import risk_engine as r
    h=load(out/'history.json');m=load(out/'market.json');risk=load(out/'risk.json');f=r.build_prices(m['stocks']['NVDA']['rows']);record=risk.get('latest_snapshot')
    price=explain(r.rows_from_prices(f),['price_only'],65,record)
    live=explain(r.paired_rows(risk['ledger']),['baseline','proposed'],r.MIN_PAIRED,record)
    # Historical estimates explicitly not prospective and not mixed into the frozen ledger.
    # Drop non-session rows from provider only if reported; do not calculate on fabricated dates.
    raw=list(h['prices'].values());sessions=set(r.schedule(min(h['prices']),max(h['prices'])).index.strftime('%Y-%m-%d')) if raw else set()
    invalid=sum(x['date'] not in sessions for x in raw);hf=r.build_prices([x for x in raw if x['date'] in sessions]);rows,news_ready=archive_rows(h,hf)
    historical=explain(rows,['baseline','proposed'],100)
    d={'schema':'signalboard-shap-v1','generated_at':dt.datetime.now(dt.timezone.utc).isoformat(),'price_only':price,'prospective':live,'historical':historical,'coverage':{'price_rows':len(raw),'invalid_non_session':invalid,'sample_days':sum(v['status']=='ok' for v in h['days'].values()),'scored_titles':sum(v.get('count',0) for v in h['days'].values()),'failed_days':sum(v['status']=='retry' for v in h['days'].values()),'news_ready':news_ready,'paired_ready':len(rows),'macro_rows':{k:len(v) for k,v in h['macros'].items()},'macro_sources':h.get('macro_sources',{})}}
    dump(out/'explain.json',d);render(out,d);print('Sprint12 report',json.dumps({'coverage':d['coverage'],'historical_status':historical['experiment'],'price_shap':price['models']},ensure_ascii=False),flush=True)

def render(out,d):
    escape=lambda x:html.escape(str(x),quote=True)
    num=lambda x:'—' if x is None else f'{x:.3f}'
    c=d['coverage'];page='''<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SignalBoard — SHAP 분석</title><style>*{box-sizing:border-box}body{margin:0;background:#f5f7f8;color:#24323c;font:14px/1.65 system-ui,sans-serif}header{background:white;border-bottom:1px solid #dce3e7;padding:16px 24px;display:flex;gap:24px;flex-wrap:wrap}header b{font-size:20px}nav{display:flex;gap:18px;flex-wrap:wrap}a{color:#285779;text-decoration:none}main{max-width:1120px;margin:auto;padding:22px}h1{margin:0;font-size:28px}h2{font-size:19px;margin-top:0}p{color:#586a77}.panel{background:white;border:1px solid #dce3e7;border-radius:9px;padding:18px;margin:14px 0}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:10px}.card{border:1px solid #dce3e7;padding:12px;border-radius:7px}.card strong{display:block;font-size:25px}.muted{color:#60727e}.tablewrap{overflow:auto}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}td,th{border-bottom:1px solid #edf0f2;padding:8px;text-align:right;white-space:nowrap}td:first-child,th:first-child{text-align:left}.track{height:9px;background:#edf1f4;border-radius:3px;min-width:100px}.bar{height:100%;border-radius:3px;background:#3b779e}.pos{background:#b9554b}.neg{background:#398775}@media(max-width:640px){main{padding:14px}header{padding:14px}}</style><header><b>SignalBoard.</b><nav><a href="./">시장 개요</a><a href="news.html">뉴스 감성</a><a href="risk.html">AI 리스크 예측</a><a href="explain.html">SHAP 분석</a><a href="research.html">과거 연구</a></nav></header><main><h1>예측 근거 및 과거 뉴스 실험</h1><p>NVDA · LightGBM TreeSHAP · Sprint 12</p>'''
    page+='<p>자동 생성 '+escape(d['generated_at'])+'</p><section class="panel"><h2>과거 데이터 확보 현황</h2><div class="cards">'+''.join('<div class="card"><span>'+label+'</span><strong>'+str(c[k])+'</strong></div>' for k,label in [('price_rows','가격 관측일'),('sample_days','뉴스 아카이브 완료일'),('scored_titles','FinBERT 분석 기사'),('news_ready','뉴스 피처 결합일'),('paired_ready','가격·거시·감성 결합일'),('failed_days','재시도 대상일')])+'</div><p>고정 2개 GDELT 시점의 영문 뉴스 표본, 기사 제목만 분석. 전체 언론사·전체 뉴스가 아닙니다. 재시도 또는 미관측은 0점으로 대체하지 않습니다. 거시 관측값 수: '+escape(c['macro_rows'])+' · '+escape(c.get('macro_sources',{}))+' · 비거래일 가격 제외 '+str(c['invalid_non_session'])+'건.</p></section>'
    for key,label in [('historical','과거 자료 재학습 · Baseline vs Proposed'),('prospective','실제 운영 시점 모델'),('price_only','가격만 사용한 탐색 모델')]:
        block=d[key];e=block['experiment'];page+='<section class="panel"><h2>'+label+'</h2><p>유효 표본 '+str(e['eligible_rows'])+' / 최소 '+str(e['required_rows'])+' · '+('학습 완료' if e['status']=='ready' else '비교 보류: '+escape(e.get('reason','')))+'</p>'
        if key=='historical':page+='<p>후향적 복원 실험: 공식 과거 거시 시계열 최신 수정값에 10일 지연 적용. 공표 당시 빈티지가 아니므로 실운영 검증이나 엄격한 백테스트가 아닙니다. 실시간 발행 원장에 합치지 않습니다.</p>'
        for name,v in block['models'].items():
            met=e['models'][name]['test'];page+='<h3>'+escape(name)+'</h3><p>F1 '+num(met['f1'])+' · ROC-AUC '+num(met['auc'])+' · Accuracy '+num(met['accuracy'])+' · Test n '+str(met['n'])+' · 모델 '+v['model_id']+'</p><h4>테스트 구간 전역 중요도 (평균 |SHAP|)</h4>'
            factors=v['global_test'];mx=max((x['mean_abs_shap'] for x in factors),default=0) or 1
            page+='<div class="tablewrap"><table><thead><tr><th>피처</th><th>평균 |SHAP|</th><th>상대 크기</th></tr></thead><tbody>'+''.join('<tr><td>'+escape(FEATURE_LABELS.get(x['feature'],x['feature']))+'</td><td>'+num(x['mean_abs_shap'])+'</td><td><div class="track"><div class="bar" style="width:'+str(round(x['mean_abs_shap']/mx*100,2))+'%"></div></div></td></tr>' for x in factors)+'</tbody></table></div>'
            loc=v.get('local') or v.get('holdout_example')
            if loc:
                page+='<h4>'+('실제 발행 예측의 근거' if v.get('local') else '과거 테스트 마지막 사례 (현재 예측 아님)')+' · '+escape(loc['date'])+'</h4><p>기준 logit '+num(loc['base_logit'])+' → 모델 logit '+num(loc['raw_logit'])+' · 양수는 고변동성 점수를 높이고 음수는 낮춥니다.</p><div class="tablewrap"><table><thead><tr><th>주요 리스크 요인</th><th>피처 값</th><th>SHAP (logit)</th></tr></thead><tbody>'+''.join('<tr><td>'+escape(FEATURE_LABELS.get(x['feature'],x['feature']))+'</td><td>'+num(x['value'])+'</td><td style="color:'+('#b9554b' if x['shap']>0 else '#398775')+'">'+f"{x['shap']:+.3f}"+'</td></tr>' for x in loc['factors'])+'</tbody></table></div>'
            else:page+='<p>동일 모델 ID의 발행 예측이 없어 개별 근거는 보류합니다.</p>'
        page+='</section>'
    page+='<p class="muted">SHAP 합 + 기준값 = 모델 raw logit 검증. 인과적 설명이나 투자 추천이 아닙니다. <a href="explain.json">분석 JSON</a> · <a href="history.json">아카이브 집계 JSON</a> · <a href="https://www.gdeltproject.org/">GDELT</a> · <a href="https://fred.stlouisfed.org/">FRED</a> · <a href="https://www.dolthub.com/repositories/post-no-preference/stocks">DoltHub 가격</a> (CC BY-SA 4.0)</p></main></html>'
    (out/'explain.html').write_text(page,encoding='utf-8')
    for name in ('index.html','news.html','risk.html'):
        path=out/name;v=path.read_text(encoding='utf-8');path.write_text(v.replace('</nav>','<a href="explain.html">SHAP 분석</a></nav>',1),encoding='utf-8')

def selftest():
    import numpy as np,pandas as pd,lightgbm as lgb
    X=pd.DataFrame({'a':np.arange(80),'b':np.sin(np.arange(80))});model=lgb.LGBMClassifier(n_estimators=8,verbosity=-1,n_jobs=2,min_child_samples=4).fit(X,(X.a%7<3).astype(int));z,raw=contributions(model,X.iloc[:7]);assert z.shape==(7,3)
    assert np.allclose(z.sum(1),raw);print('Sprint12 TreeSHAP additivity test passed (synthetic test only)')

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--out',type=Path,default=Path('site'));p.add_argument('mode',choices=['collect','report','test']);a=p.parse_args();{'collect':lambda:collect(a.out),'report':lambda:report(a.out),'test':selftest}[a.mode]()
