"""Sprint14: separate symbol archives, FinBERT, LightGBM and backtests."""
import argparse, datetime as dt, hashlib, io, json, re, statistics, urllib.parse, zipfile
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from pathlib import Path
import market_data as market
import sprint12 as archive
SCHEMA='signalboard-multi-v1'
SYMBOLS={'AAPL':'Apple','MSFT':'Microsoft','AMD':'AMD'}
PATTERNS={'AAPL':r'\bAAPL\b|\bApple\s+(?:Inc|stock|shares|earnings|iPhone|Mac|CEO|AI)\b|애플','MSFT':r'\bMSFT\b|\bMicrosoft\b|마이크로소프트','AMD':r'\bAMD\b|\bAdvanced Micro Devices\b|어드밴스드 마이크로 디바이시스'}
def matches(t):return [k for k,p in PATTERNS.items() if re.search(p,t,re.I)]
def titles(blob,day,slot):
    import sentiment_news as sn
    stamp=day.replace('-','')+slot+'0000';out={k:{} for k in SYMBOLS}
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        fs=[x for x in z.infolist() if not x.is_dir() and x.filename.endswith('.csv')]
        if len(fs)!=1 or fs[0].file_size>100_000_000:raise ValueError('archive format')
        with z.open(fs[0]) as f:
            for line in f:
                c=line.decode('utf-8',errors='replace').rstrip('\r\n').split('\t')
                if len(c)<27 or c[2]!='1' or c[25].strip() or not re.fullmatch(r'\d{14}',c[1]) or c[1][:8]!=stamp[:8] or c[1]>stamp or not c[4].startswith(('http://','https://')):continue
                for lang in sn.MODELS:
                    t=sn.extract_title(c[26],lang)
                    if not t:continue
                    key=hashlib.sha256(c[4].encode()).hexdigest()[:24]
                    for k in matches(t):out[k][key]=(lang,t)
                    break
    return {k:dict(sorted(v.items())[:35]) for k,v in out.items()}
def prior():
    try:p=json.loads(market.fetch(market.BASE+'multi.json',limit=12_000_000,timeout=30))
    except HTTPError as e:
        if e.code==404:return {'schema':SCHEMA,'stocks':{}}
        raise
    if p.get('schema')!=SCHEMA:raise ValueError('multi cache schema mismatch')
    return p
def price_history(k,s,recent,today):
    p=dict(s.get('prices',{}));error=None
    for r in recent.get('rows',[]):p[r['date']]={x:r[x] for x in ('date','open','high','low','close','volume')}
    missing=[x for x in market.trading_candidates(today,calendar_days=360) if x<(min(p) if p else today.isoformat())]
    for i in range(0,min(93 if len(p)<85 else 62,len(missing)),31):
        sql=market.price_sql(missing[i:i+31]).replace("act_symbol='NVDA'","act_symbol='"+k+"'")
        if "act_symbol='"+k+"'" not in sql:raise ValueError('symbol filter missing')
        url=market.DOLT_V2+'?'+urllib.parse.urlencode({'ref':'master','q':sql,'limit':40,'timeout_ms':60000})
        try:
            raw=market.decode_v2(json.loads(market.fetch(url,timeout=65)))
            for r in market.parse_price(raw,today):p[r['date']]=r
            if not raw:break
        except (OSError,ValueError,KeyError,TypeError) as e:error=type(e).__name__;break
    return {'prices':dict(sorted(p.items())[-260:]),'price_error':error,'days':s.get('days',{}),'ledger':s.get('ledger',{})}
def collect(out,work):
    import bulk_news as bulk
    import sentiment_news as sn
    old=prior();x=archive.load(out/'explore.json');now=dt.datetime.now(dt.timezone.utc);today=now.astimezone(archive.NY).date()
    with ThreadPoolExecutor(max_workers=2) as pool:states=dict(zip(SYMBOLS,pool.map(lambda k:price_history(k,old['stocks'].get(k,{}),x['stocks'][k],today),SYMBOLS)))
    dates=sorted(set().union(*(set(v['prices']) for v in states.values())),reverse=True)
    def due(s,d):
        e=s['days'].get(d,{})
        return d in s['prices'] and (not e or (e.get('status')!='ok' and e.get('attempt_date')!=today.isoformat()))
    todo=[d for d in dates if d<today.isoformat() and any(due(s,d) for s in states.values())][:8];pending={};stop=False
    for day in todo:
        active=[k for k,s in states.items() if due(s,day)];grouped={k:{} for k in active};success=0;error=None
        for slot in ('16','18'):
            try:
                blob=bulk.download(archive.ARCHIVE+day.replace('-','')+slot+'0000.gkg.csv.zip',25_000_000);parsed=titles(blob,day,slot);success+=1
                for k in active:grouped[k].update(parsed[k])
            except (OSError,ValueError,TypeError,zipfile.BadZipFile) as e:
                error=type(e).__name__
                if isinstance(e,HTTPError) and e.code==429:stop=True;break
        for k in active:
            if success==2:pending[k,day]=dict(sorted(grouped[k].items())[:50])
            else:states[k]['days'][day]={'status':'retry','attempt_date':today.isoformat(),'batches':success,'error':error}
        if stop:break
    unique={(lang,key):t for group in pending.values() for key,(lang,t) in group.items()};pred={};fail={}
    for lang in sn.MODELS:
        keys=sorted(k for k in unique if k[0]==lang)
        if not keys:continue
        try:
            p=sn.infer(lang,[unique[k] for k in keys])
            if len(p)!=len(keys):raise ValueError('score count')
            pred.update(zip(keys,p))
        except Exception as e:fail[lang]=type(e).__name__
    for (k,day),group in pending.items():
        if any((lang,key) not in pred for key,(lang,_) in group.items()):
            states[k]['days'][day]={'status':'retry','attempt_date':today.isoformat(),'batches':2,'error':'model unavailable'};continue
        scores={key:float(pred[lang,key]['score']) for key,(lang,_) in group.items()}
        states[k]['days'][day]={'status':'ok','batches':2,'scores':scores,'count':len(scores),'language_counts':{lang:sum(v[0]==lang for v in group.values()) for lang in sn.MODELS},'models':{lang:pred[lang,key]['model'] for key,(lang,_) in group.items()},'revisions':{lang:pred[lang,key]['revision'] for key,(lang,_) in group.items()},'collected_at':dt.datetime.now(dt.timezone.utc).isoformat()}
    for s in states.values():s['days']=dict(sorted(s['days'].items())[-300:])
    archive.dump(work,{'schema':SCHEMA,'generated_at':now.isoformat(),'stocks':states,'attempted_days':len(todo),'rate_limited':stop,'model_failures':fail})
    print('Sprint14 collect',json.dumps({k:{'prices':len(s['prices']),'days':sum(e['status']=='ok' for e in s['days'].values()),'scored':sum(e.get('count',0) for e in s['days'].values()),'price_error':s['price_error']} for k,s in states.items()}),flush=True)
def evaluate(out,work):
    import risk_engine as risk
    import sprint13 as bt
    import pandas as pd
    d=archive.load(work);m=archive.load(out/'market.json');h=archive.load(out/'history.json');x=archive.load(out/'explore.json');now=dt.datetime.now(dt.timezone.utc)
    for k,s in d['stocks'].items():
        raw=list(s['prices'].values());session=risk.schedule(min(s['prices']),max(s['prices'])) if raw else None
        valid=set(session[session.market_close<=pd.Timestamp(now)].index.strftime('%Y-%m-%d')) if session is not None else set()
        raw=[r for r in raw if r['date'] in valid];f=risk.build_prices(raw);pf=bt.stock_frame(raw);ledger=s['ledger'];risk.mature(ledger,f)
        seen=set();obs=[]
        for day,e in sorted(s['days'].items()):
            if e.get('status')!='ok':continue
            values=[float(v) for a,v in e.get('scores',{}).items() if a not in seen and risk.finite(v) and abs(v)<=1];seen.update(e.get('scores',{}))
            if values:obs.append({'date':day,'mean':statistics.mean(values),'scored':len(values),'count':len(values)})
        proxy={**m,'stocks':{'NVDA':x['stocks'][k]},'news_daily':{'NVDA':obs}};rec=risk.capture(proxy,f,now,ledger)
        if rec is not None and rec['date'] not in ledger:
            if not all(s['days'].get(day,{}).get('status')=='ok' for day in f.index[-3:]):
                for field in risk.NEWS:rec['features'][field]=None
            rec['ticker']=k;ledger[rec['date']]=rec
        price_rows=risk.rows_from_prices(f);pe,pm=risk.fit_models(price_rows,['price_only'],65);le,lm=risk.fit_models(risk.paired_rows(ledger),['baseline','proposed'],100)
        if rec is not None:risk.issue(rec,pe,pm,now);risk.issue(rec,le,lm,now)
        hist,nr=archive.archive_rows({'days':s['days'],'macros':h['macros']},f)
        s.update({'ledger':dict(sorted(ledger.items())[-500:]),'latest_snapshot':ledger[max(ledger)] if ledger else None,'historical':bt.retrospective(hist,['baseline','proposed'],100,pf),'exploratory':bt.retrospective(price_rows,['price_only'],65,pf),'live_experiment':le,'live':bt.frozen({'ledger':ledger},pf,['baseline','proposed']),'live_price':bt.frozen({'ledger':ledger},pf,['price_only']),'coverage':{'prices':len(raw),'news_ready':nr,'paired_rows':len(hist),'sample_days':sum(e['status']=='ok' for e in s['days'].values()),'scored':sum(e.get('count',0) for e in s['days'].values())}})
        print('Sprint14 model',k,json.dumps({'coverage':s['coverage'],'price':s['exploratory']['experiment']['status'],'historical':s['historical']['experiment']['status'],'live_issued':s['live']['issued'],'price_issued':s['live_price']['issued']},ensure_ascii=False),flush=True)
    d['generated_at']=now.isoformat();d['source']='GDELT GKG fixed UTC title samples; DoltHub CC BY-SA 4.0; Fed/Treasury revised history.';archive.dump(out/'multi.json',d);render(out,d)
def render(out,d):
    import sprint13 as bt
    esc=bt.esc;num=bt.num
    s=bt.page('종목별 뉴스 · AI 리스크 · 백테스트')+'<p>자동 생성 '+esc(d['generated_at'])+' · 3거래일 고변동성 예측 · 연구용</p><section class="panel"><label for="ticker">분석 종목</label> <select id="ticker">'+''.join('<option value="'+k+'">'+k+' · '+v+'</option>' for k,v in {'NVDA':'NVIDIA',**SYMBOLS}.items())+'</select><p>종목별 독립 학습</p></section>'
    s+='<section data-ticker="NVDA"><div class="panel"><h2>NVDA · 기존 분석</h2><p><a href="news.html">뉴스 감성</a> · <a href="risk.html">AI 예측</a> · <a href="backtest.html">백테스트</a> · <a href="explain.html">SHAP</a></p></div></section>'
    for k,z in d['stocks'].items():
        c=z['coverage'];days=z['days'];ok=[(day,e) for day,e in sorted(days.items(),reverse=True) if e.get('status')=='ok'];rec=z.get('latest_snapshot') or {};pred=rec.get('forecasts',{})
        s+='<section data-ticker="'+k+'" hidden><div class="panel"><h2>'+k+' · '+SYMBOLS[k]+'</h2><div class="cards">'+''.join('<div class="card">'+label+'<strong>'+str(c[field])+'</strong></div>' for field,label in [('prices','가격 거래일'),('sample_days','뉴스 표본일'),('scored','분석 기사 관측'),('paired_rows','정식 학습 표본 / 100')])+'</div><p>가격 수집 오류 '+esc(z.get('price_error') or '없음')+'</p></div>'
        s+='<div class="panel"><h2>뉴스 감성 지수</h2><p>고정 GDELT 표본의 제목만 분석. 0건이면 점수 미표시. 한국어 원문 제목이 있을 때만 KR-FinBERT 사용.</p><div class="tablewrap"><table><thead><tr><th>관측일 (UTC)</th><th>평균 감성 (-1~+1)</th><th>기사</th><th>영문</th><th>국문</th></tr></thead><tbody>'
        for day,e in ok[:15]:
            vals=list(e.get('scores',{}).values());lc=e.get('language_counts',{});s+='<tr><td>'+day+'</td><td>'+num(statistics.mean(vals) if vals else None)+'</td><td>'+str(len(vals))+'</td><td>'+str(lc.get('English',0))+'</td><td>'+str(lc.get('Korean',0))+'</td></tr>'
        s+='</tbody></table></div><p>실패/재시도 날짜 '+str(sum(e.get('status')!='ok' for e in days.values()))+'개</p></div><div class="panel"><h2>실제 발행 AI 예측</h2><p>기준 거래일 '+esc(rec.get('date','미발행'))+' · 대상 '+esc(' / '.join(rec.get('targets',[])))+' · 점수는 보정 확률이 아닙니다.</p><div class="cards">'
        for name,label in [('price_only','가격만 (탐색용)'),('baseline','Baseline'),('proposed','Proposed')]:
            p=pred.get(name);s+='<div class="card">'+label+'<strong>'+(num(p['score']) if p else '보류')+'</strong><p>'+ (('고변동성 경보' if p['alert'] else '기준 미만')+' · 임계값 '+num(p['threshold']) if p else '학습 표본 또는 시간 조건 미충족')+'</p></div>'
        s+='</div><p>실시간 공통 성숙 학습 표본 '+str(z['live_experiment']['eligible_rows'])+'/100 · 과거 복원 연구와 별도</p></div>'
        for key,label in [('historical','과거 복원 연구: Baseline / Proposed'),('exploratory','가격만 탐색 백테스트 (정식 Baseline 아님)')]:
            block=z[key];e=block['experiment'];s+='<div class="panel"><h2>'+label+'</h2><p>표본 '+str(e['eligible_rows'])+' / '+str(e['required_rows'])+' · '+esc(e.get('reason','시간분할 홀드아웃'))+'</p>'
            if e['status']=='ready':s+=bt.show_classifier({n:v['test'] for n,v in e['models'].items()})
            s+=bt.show_bt(block['backtest'])+'</div>'
        for key,label in [('live','실제 발행 Baseline / Proposed'),('live_price','실제 발행 가격 탐색')]:
            b=z[key];s+='<div class="panel"><h2>'+label+'</h2><p>발행 '+str(b['issued'])+'건 · 결과 확정 '+str(b['matured'])+'건</p>'+bt.show_classifier(b['classifier'])+bt.show_bt(b['backtest'])+'</div>'
        s+='</section>'
    s+='<p class="muted">과거 거시자료는 수정된 값에 10일 지연 적용. 60/20/20 시간분할, 3일 purge, 100 공통 표본; 실운영 성능은 20개 성숙 예측부터 표시. 다음 거래일 시가 진입, 3거래일 종가 청산, 편도 0.10%, 배당·분할·세금 미반영. 뉴스는 전체 언론사 표본이 아니며 제목의 기업명 매칭에 오분류 가능. <a href="multi.json">자동 생성 JSON</a> · <a href="https://www.gdeltproject.org/">GDELT</a> · <a href="https://www.dolthub.com/repositories/post-no-preference/stocks">DoltHub (CC BY-SA 4.0)</a></p>'
    s+="<script>const q=document.getElementById('ticker');function show(){document.querySelectorAll('[data-ticker]').forEach(e=>e.hidden=e.dataset.ticker!==q.value)}const t=new URLSearchParams(location.search).get('ticker');if([...q.options].some(o=>o.value===t))q.value=t;q.addEventListener('change',show);show()</script></main></body></html>"
    (out/'multi.html').write_text(s,encoding='utf-8')
    for name in ('index.html','news.html','risk.html','explain.html','backtest.html','explore.html','multi.html'):
        p=out/name;t=p.read_text(encoding='utf-8').replace('</nav>','<a href="multi.html">종목별 AI 분석</a></nav>',1)
        if name=='explore.html':t=t.replace('NVDA만 AI 예측 연구 대상','NVDA·AAPL·MSFT·AMD AI 분석 연구 대상').replace('시세·기술지표 조회용입니다. 뉴스 감성 및 해당 종목별 모델은 미학습 상태입니다.','종목별 뉴스·AI 분석 대상은 별도 페이지에서 확인하세요.').replace("if(selected==='NVDA'){const a=node('a','AI 예측 보기');a.href='risk.html';","if(['NVDA','AAPL','MSFT','AMD'].includes(selected)){const a=node('a','종목별 AI 분석 보기');a.href='multi.html?ticker='+encodeURIComponent(selected);")
        p.write_text(t,encoding='utf-8')
def selftest():
    import sprint13 as bt
    import risk_engine as risk
    assert matches('Apple stock beats estimates')==['AAPL']
    assert matches('Microsoft and AMD expand AI')==['MSFT','AMD']
    assert matches('apple pie prices')==[]
    assert matches('애플과 마이크로소프트 실적')==['AAPL','MSFT']
    assert risk.fit_models([],['baseline','proposed'],100)[0]['status']=='waiting'
    bt.selftest();print('Sprint14 ticker matching and no-fabrication tests passed')
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('mode',choices=['collect','evaluate','test']);p.add_argument('--out',type=Path,default=Path('site'));p.add_argument('--work',type=Path,default=Path('multi-work.json'));a=p.parse_args()
    if a.mode=='collect':collect(a.out,a.work)
    elif a.mode=='evaluate':evaluate(a.out,a.work)
    else:selftest()
