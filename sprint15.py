"""Sprint15: separate symbol archives, FinBERT, LightGBM and backtests."""
import argparse, datetime as dt, hashlib, io, json, re, statistics, urllib.parse, zipfile
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from pathlib import Path
import market_data as market
import sprint12 as archive
SCHEMA='signalboard-marketwide-v1'
SYMBOLS={'AMZN':'Amazon','GOOGL':'Alphabet','TSLA':'Tesla','SPY':'SPDR S&P 500 ETF','QQQ':'Invesco QQQ','SOXX':'iShares Semiconductor ETF','005930':'삼성전자','000660':'SK하이닉스','035420':'NAVER','035720':'카카오','069500':'KODEX 200','360750':'TIGER 미국S&P500','KOSPI':'코스피','KOSDAQ':'코스닥','SPX':'S&P 500','IXIC':'Nasdaq Composite'}
KR={'005930','000660','035420','035720','069500','360750','KOSPI','KOSDAQ'}
INDEX={'KOSPI','KOSDAQ','SPX','IXIC'}
ETF={'SPY','QQQ','SOXX','069500','360750'}
PATTERNS={'AMZN':r'\bAMZN\b|\bAmazon\b|아마존','GOOGL':r'\bGOOGL?\b|\bAlphabet\b|\bGoogle\b|구글|알파벳','TSLA':r'\bTSLA\b|\bTesla\b|테슬라','SPY':r'\bSPY\b|SPDR S&P 500 ETF','QQQ':r'\bQQQ\b|Invesco QQQ','SOXX':r'\bSOXX\b|iShares Semiconductor ETF','005930':r'Samsung Electronics|삼성전자','000660':r'SK Hynix|SK하이닉스|에스케이하이닉스','035420':r'\bNAVER\b|네이버','035720':r'\bKakao\b|카카오(?!뱅크|페이|게임즈|모빌리티)','069500':r'KODEX\s?200|코덱스\s?200','360750':r'TIGER\s?미국\s?S&P\s?500|360750','KOSPI':r'\bKOSPI\b|코스피','KOSDAQ':r'\bKOSDAQ\b|코스닥','SPX':r'S&P\s?500|S&amp;P\s?500|스탠더드앤드푸어스\s?500','IXIC':r'Nasdaq Composite|나스닥\s?종합'}
def group(k):return ('국내' if k in KR else '해외')+(' 시장지수' if k in INDEX else ' ETF' if k in ETF else ' 주식')
def source(k):return 'Naver Finance chart' if k in KR else 'Stooq' if k in INDEX else 'DoltHub CC BY-SA 4.0'
def matches(t):return [k for k,p in PATTERNS.items() if re.search(p,t,re.I)]
def titles(blob,day,slot,korean=False):
    import sentiment_news as sn
    stamp=day.replace('-','')+slot+'0000';out={k:{} for k in SYMBOLS}
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        fs=[x for x in z.infolist() if not x.is_dir() and x.filename.endswith('.csv')]
        if len(fs)!=1 or fs[0].file_size>100_000_000:raise ValueError('archive format')
        with z.open(fs[0]) as f:
            for line in f:
                c=line.decode('utf-8',errors='replace').rstrip('\r\n').split('\t')
                if len(c)<27 or c[2]!='1' or (not re.search(r'(?:^|;)\s*srclc:kor(?:;|$)',c[25],re.I) if korean else bool(c[25].strip())) or not re.fullmatch(r'\d{14}',c[1]) or c[1][:8]!=stamp[:8] or c[1]>stamp or not c[4].startswith(('http://','https://')):continue
                for lang in (('Korean',) if korean else ('English',)):
                    t=sn.extract_title(c[26],lang)
                    if not t or (korean and not re.search(r'[가-힣]',t)):continue
                    key=hashlib.sha256(c[4].encode()).hexdigest()[:24]
                    for k in matches(t):out[k][key]=(lang,t)
                    break
    return {k:dict(sorted(v.items())[:35]) for k,v in out.items()}
def prior():
    try:p=json.loads(market.fetch(market.BASE+'marketwide.json',limit=12_000_000,timeout=30))
    except HTTPError as e:
        if e.code==404:return {'schema':SCHEMA,'stocks':{}}
        raise
    if p.get('schema')!=SCHEMA:raise ValueError('multi cache schema mismatch')
    return p
def price_history(k,s,recent,today):
    import xml.etree.ElementTree as ET
    import csv
    import urllib.request
    p=dict(s.get('prices',{}));error=None
    if k in KR or k in INDEX:
        try:
            if k in KR:
                url='https://fchart.stock.naver.com/sise.nhn?'+urllib.parse.urlencode({'symbol':k,'timeframe':'day','count':260,'requestType':0})
                req=urllib.request.Request(url,headers={'User-Agent':'SignalBoard-capstone/1.0 (academic daily data)'})
                with urllib.request.urlopen(req,timeout=20) as resp:blob=resp.read(2_000_001)
                if len(blob)>2_000_000:raise ValueError('response too large')
                try:xml_text=blob.decode('utf-8-sig')
                except UnicodeDecodeError:xml_text=blob.decode('cp949')
                root=ET.fromstring(xml_text);raw=[]
                for item in root.findall('.//item'):
                    a=item.get('data','').split('|')
                    if len(a)==6 and re.fullmatch(r'\d{8}',a[0]):raw.append(dict(zip(market.PRICE_FIELDS,[a[0][:4]+'-'+a[0][4:6]+'-'+a[0][6:]]+a[1:])))
            else:
                code={'SPX':'^spx','IXIC':'^ndq'}[k];url='https://stooq.com/q/d/l/?'+urllib.parse.urlencode({'s':code,'i':'d','d1':(today-dt.timedelta(days=400)).strftime('%Y%m%d'),'d2':today.strftime('%Y%m%d')})
                reader=csv.DictReader(io.StringIO(market.fetch(url,timeout=20)))
                if not reader.fieldnames or not {'date','open','high','low','close'}.issubset({x.lower() for x in reader.fieldnames if isinstance(x,str)}):raise ValueError('invalid Stooq CSV header')
                raw=[{x.lower():v for x,v in r.items() if isinstance(x,str)} for r in reader if None not in r]
            if k in INDEX:
                for r in raw:
                    try:market.finite(r.get('volume'))
                    except (TypeError,ValueError):r['volume']=0
            for i in range(0,len(raw),90):
                for r in market.parse_price(raw[i:i+90],today):p[r['date']]=r
            if not p:raise ValueError('no valid price rows')
        except (OSError,ValueError,KeyError,TypeError,ET.ParseError) as e:
            error=type(e).__name__
            if k in INDEX and k not in KR:
                try:
                    series={'SPX':'SP500','IXIC':'NASDAQCOM'}[k];url=market.FRED+'?'+urllib.parse.urlencode({'id':series,'cosd':(today-dt.timedelta(days=400)).isoformat(),'coed':today.isoformat()})
                    rows=market.parse_macro(market.fetch(url,timeout=20),series,today)
                    if not rows:raise ValueError('no FRED index closes')
                    p={r['date']:{'date':r['date'],'close':r['value'],'volume':0,'open':None,'high':None,'low':None} for r in rows if r['date']<today.isoformat()};error=None
                    s={**s,'close_only':True}
                except (OSError,KeyError,ValueError,TypeError) as e:error=type(e).__name__
    else:
        for r in recent.get('rows',[]):p[r['date']]={x:r[x] for x in market.PRICE_FIELDS}
        candidates=market.trading_candidates(today,calendar_days=360)
        days=list(dict.fromkeys(candidates[:7]+[x for x in candidates if x<(min(p) if p else today.isoformat())][:93 if len(p)<90 else 31]))
        for i in range(0,len(days),31):
            sql=market.price_sql(days[i:i+31]).replace("act_symbol='NVDA'","act_symbol='"+k+"'")
            try:
                url=market.DOLT_V2+'?'+urllib.parse.urlencode({'ref':'master','q':sql,'limit':40,'timeout_ms':60000})
                raw=market.decode_v2(json.loads(market.fetch(url,timeout=65)))
                for r in market.parse_price(raw,today):p[r['date']]=r
                if not raw and i==0 and not p:raise ValueError('no data')
            except (OSError,ValueError,KeyError,TypeError) as e:error=type(e).__name__;break
    return {'prices':dict(sorted(p.items())[-260:]),'price_error':error,'days':s.get('days',{}),'ledger':s.get('ledger',{}),'source':'FRED index close only (no OHLC)' if s.get('close_only') else source(k)}
def collect(out,work):
    import bulk_news as bulk
    import sentiment_news as sn
    old=prior();x=archive.load(out/'explore.json');now=dt.datetime.now(dt.timezone.utc);today=now.astimezone(archive.NY).date()
    with ThreadPoolExecutor(max_workers=4) as pool:states=dict(zip(SYMBOLS,pool.map(lambda k:price_history(k,old['stocks'].get(k,{}),x['stocks'].get(k,{}),now.astimezone(market.ZoneInfo('Asia/Seoul')).date() if k in KR else today),SYMBOLS)))
    dates=sorted(set(market.trading_candidates(today,calendar_days=360)).union(*(set(v['prices']) for v in states.values())),reverse=True)
    def due(s,d):
        e=s['days'].get(d,{})
        return (d in s['prices'] or not s['prices']) and (not e or (e.get('status')!='ok' and e.get('attempt_date')!=today.isoformat()))
    todo=[d for d in dates if d<today.isoformat() and any(due(s,d) for s in states.values())][:3];pending={};stop=False
    for day in todo:
        active=[k for k,s in states.items() if due(s,day)];grouped={k:{} for k in active};success=0;error=None
        for slot,korean in [('16',False),('18',False),('05',True),('06',True)]:
            try:
                blob=bulk.download(archive.ARCHIVE+day.replace('-','')+slot+'0000'+('.translation' if korean else '')+'.gkg.csv.zip',25_000_000);parsed=titles(blob,day,slot,korean);success+=1
                for k in active:grouped[k].update(parsed[k])
            except (OSError,ValueError,TypeError,zipfile.BadZipFile) as e:
                error=type(e).__name__
                if isinstance(e,HTTPError) and e.code==429:stop=True;break
        for k in active:
            if success>=2:pending[k,day]=(success,dict(sorted(grouped[k].items())[:50]))
            else:states[k]['days'][day]={'status':'retry','attempt_date':today.isoformat(),'batches':success,'error':error}
        if stop:break
    unique={(lang,key):t for _,group in pending.values() for key,(lang,t) in group.items()};pred={};fail={}
    for lang in sn.MODELS:
        keys=sorted(k for k in unique if k[0]==lang)
        if not keys:continue
        try:
            p=sn.infer(lang,[unique[k] for k in keys])
            if len(p)!=len(keys):raise ValueError('score count')
            pred.update(zip(keys,p))
        except Exception as e:fail[lang]=type(e).__name__
    for (k,day),(batches,group) in pending.items():
        if any((lang,key) not in pred for key,(lang,_) in group.items()):
            states[k]['days'][day]={'status':'retry','attempt_date':today.isoformat(),'batches':4,'error':'model unavailable'};continue
        scores={key:float(pred[lang,key]['score']) for key,(lang,_) in group.items()}
        states[k]['days'][day]={'status':'ok' if batches==4 else 'partial','attempt_date':today.isoformat(),'batches':batches,'scores':scores,'count':len(scores),'language_counts':{lang:sum(v[0]==lang for v in group.values()) for lang in sn.MODELS},'models':{lang:pred[lang,key]['model'] for key,(lang,_) in group.items()},'revisions':{lang:pred[lang,key]['revision'] for key,(lang,_) in group.items()},'collected_at':dt.datetime.now(dt.timezone.utc).isoformat()}
    for s in states.values():s['days']=dict(sorted(s['days'].items())[-300:])
    archive.dump(work,{'schema':SCHEMA,'generated_at':now.isoformat(),'stocks':states,'attempted_days':len(todo),'rate_limited':stop,'model_failures':fail})
    print('Sprint15 collect',json.dumps({k:{'prices':len(s['prices']),'days':sum(e['status']=='ok' for e in s['days'].values()),'scored':sum(e.get('count',0) for e in s['days'].values()),'price_error':s['price_error']} for k,s in states.items()}),flush=True)
def evaluate(out,work):
    import risk_engine as risk
    import sprint13 as bt
    import pandas as pd
    d=archive.load(work);m=archive.load(out/'market.json');h=archive.load(out/'history.json');x=archive.load(out/'explore.json');now=dt.datetime.now(dt.timezone.utc)
    original=(risk.CAL,risk.PRICE,risk.BASE,risk.FEATURES)
    for k,s in d['stocks'].items():
        risk.CAL=risk.mcal.get_calendar('XKRX' if k in KR else 'NYSE' if k in ETF or k=='SPX' else 'NASDAQ')
        risk.PRICE=[f for f in original[1] if k not in INDEX or f!='volume_ratio'];risk.BASE=risk.PRICE+[f for f in original[2] if f not in original[1]];risk.FEATURES={'price_only':risk.PRICE,'baseline':risk.BASE,'proposed':risk.BASE+risk.NEWS}
        raw=list(s['prices'].values());session=risk.schedule(min(s['prices']),max(s['prices'])) if raw else None
        valid=set(session[session.market_close<=pd.Timestamp(now)].index.strftime('%Y-%m-%d')) if session is not None else set()
        raw=[r for r in raw if r['date'] in valid];f=risk.build_prices(raw);pf=bt.stock_frame([r for r in raw if r.get('open') is not None]);ledger=s['ledger'];risk.mature(ledger,f)
        seen=set();obs=[]
        for day,e in sorted(s['days'].items()):
            if e.get('status')!='ok':continue
            values=[float(v) for a,v in e.get('scores',{}).items() if a not in seen and risk.finite(v) and abs(v)<=1];seen.update(e.get('scores',{}))
            if values:obs.append({'date':day,'mean':statistics.mean(values),'scored':len(values),'count':len(values)})
        proxy={**m,'stocks':{'NVDA':{'status':'ok' if raw and not s.get('price_error') else 'unavailable'}},'news_daily':{'NVDA':obs}};rec=risk.capture(proxy,f,now,ledger)
        if rec is not None and rec['date'] not in ledger:
            if not all(s['days'].get(day,{}).get('status')=='ok' for day in f.index[-3:]):
                for field in risk.NEWS:rec['features'][field]=None
            rec['ticker']=k;ledger[rec['date']]=rec
        price_rows=risk.rows_from_prices(f);pe,pm=risk.fit_models(price_rows,['price_only'],65);le,lm=risk.fit_models(risk.paired_rows(ledger),['baseline','proposed'],100)
        if rec is not None:risk.issue(rec,pe,pm,now);risk.issue(rec,le,lm,now)
        hist,nr=archive.archive_rows({'days':s['days'],'macros':h['macros']},f)
        s.update({'ledger':dict(sorted(ledger.items())[-500:]),'latest_snapshot':ledger[max(ledger)] if ledger else None,'historical':bt.retrospective(hist,['baseline','proposed'],100,pf),'exploratory':bt.retrospective(price_rows,['price_only'],65,pf),'live_experiment':le,'live':bt.frozen({'ledger':ledger},pf,['baseline','proposed']),'live_price':bt.frozen({'ledger':ledger},pf,['price_only']),'coverage':{'prices':len(raw),'news_ready':nr,'paired_rows':len(hist),'sample_days':sum(e['status']=='ok' for e in s['days'].values()),'scored':sum(e.get('count',0) for e in s['days'].values())}})
        print('Sprint15 model',k,json.dumps({'coverage':s['coverage'],'price':s['exploratory']['experiment']['status'],'historical':s['historical']['experiment']['status'],'live_issued':s['live']['issued'],'price_issued':s['live_price']['issued']},ensure_ascii=False),flush=True)
        s['latest_price_date']=raw[-1]['date'] if raw else None
        s['prices']={} if k in KR or k in INDEX else s['prices']
    risk.CAL,risk.PRICE,risk.BASE,risk.FEATURES=original
    d['generated_at']=now.isoformat();d['source']='GDELT GKG fixed UTC title samples; DoltHub CC BY-SA 4.0; Naver Finance / Stooq research retrieval (raw history not republished); Fed/Treasury revised history.';archive.dump(out/'marketwide.json',d);render(out,d)
def render(out,d):
    import sprint13 as bt
    esc=bt.esc;num=bt.num
    s=bt.page('국내외 시장 탐색 · 뉴스 · AI · 백테스트')+'<p>자동 생성 '+esc(d['generated_at'])+' · 3거래일 고변동성 예측 · 연구용</p><section class="panel"><label for="ticker">분석 종목</label> <select id="ticker">'+'<optgroup label="기존 미국 주식">'+''.join('<option value="'+k+'">'+k+'</option>' for k in ('NVDA','AAPL','MSFT','AMD'))+'</optgroup>'+''.join('<optgroup label="'+g+'">'+''.join('<option value="'+k+'">'+k+' · '+v+'</option>' for k,v in SYMBOLS.items() if group(k)==g)+'</optgroup>' for g in ('국내 주식','해외 주식','국내 ETF','해외 ETF','국내 시장지수','해외 시장지수'))+'</select><p>20개 종목 · 종목별 독립 학습. 해외 주식·ETF는 USD, 국내는 KRW, 지수는 포인트 기준. 종목별 수익률은 해당 현지 통화 기준.</p></section>'
    s+='<section data-ticker="NVDA"><div class="panel"><h2>NVDA · 기존 분석</h2><p><a href="news.html">뉴스 감성</a> · <a href="risk.html">AI 예측</a> · <a href="backtest.html">백테스트</a> · <a href="explain.html">SHAP</a></p></div></section>'
    for k in ('AAPL','MSFT','AMD'):
        s+='<section data-ticker="'+k+'" hidden><div class="panel"><h2>'+k+'</h2><a href="multi.html?ticker='+k+'">기존 종목별 분석 보기</a></div></section>'
    for k,z in d['stocks'].items():
        c=z['coverage'];days=z['days'];ok=[(day,e) for day,e in sorted(days.items(),reverse=True) if e.get('status') in ('ok','partial')];rec=z.get('latest_snapshot') or {};pred=rec.get('forecasts',{})
        s+='<section data-ticker="'+k+'" hidden><div class="panel"><h2>'+k+' · '+SYMBOLS[k]+'</h2><p>'+group(k)+' · '+esc(z['source'])+' · 최근 거래일 '+esc(z.get('latest_price_date') or '미수집')+(' · 지수 가상 비교: 직접 매매 불가, 거래량 피처 제외. 종가 전용 데이터는 시가 백테스트 보류' if k in INDEX else '')+'</p><div class="cards">'+''.join('<div class="card">'+label+'<strong>'+str(c[field])+'</strong></div>' for field,label in [('prices','가격 거래일'),('sample_days','완료 뉴스 표본일'),('scored','분석 기사 관측'),('paired_rows','정식 학습 표본 / 100')])+'</div><p>가격 수집 오류 '+esc(z.get('price_error') or '없음')+'</p></div>'
        s+='<div class="panel"><h2>뉴스 감성 지수</h2><p>고정 GDELT 표본의 제목만 분석 (영문 16·18 UTC, 국문 05·06 UTC). 4/4 완료 표본만 학습에 사용. 0건이면 점수 미표시. 한국어 원문 제목이 있을 때만 KR-FinBERT 사용.</p><div class="tablewrap"><table><thead><tr><th>관측일 (UTC)</th><th>평균 감성 (-1~+1)</th><th>기사</th><th>영문</th><th>국문</th><th>표본</th></tr></thead><tbody>'
        for day,e in ok[:15]:
            vals=list(e.get('scores',{}).values());lc=e.get('language_counts',{});s+='<tr><td>'+day+'</td><td>'+num(statistics.mean(vals) if vals else None)+'</td><td>'+str(len(vals))+'</td><td>'+str(lc.get('English',0))+'</td><td>'+str(lc.get('Korean',0))+'</td><td>'+str(e.get('batches',0))+'/4</td></tr>'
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
    s+='<p class="muted">과거 거시자료는 수정된 값에 10일 지연 적용. 60/20/20 시간분할, 3일 purge, 100 공통 표본; 실운영 성능은 20개 성숙 예측부터 표시. 다음 거래일 시가 진입, 3거래일 종가 청산, 편도 0.10%, 배당·분할·세금 미반영. 뉴스는 전체 언론사 표본이 아니며 제목의 기업명 매칭에 오분류 가능. <a href="marketwide.json">자동 생성 JSON</a> · <a href="https://www.gdeltproject.org/">GDELT</a> · <a href="https://www.dolthub.com/repositories/post-no-preference/stocks">DoltHub (CC BY-SA 4.0)</a></p>'
    s+="<script>const q=document.getElementById('ticker');function show(){document.querySelectorAll('[data-ticker]').forEach(e=>e.hidden=e.dataset.ticker!==q.value)}const t=new URLSearchParams(location.search).get('ticker');if([...q.options].some(o=>o.value===t))q.value=t;q.addEventListener('change',show);show()</script></main></body></html>"
    (out/'marketwide.html').write_text(s,encoding='utf-8')
    for name in ('index.html','news.html','risk.html','explain.html','backtest.html','explore.html','multi.html','marketwide.html'):
        p=out/name;t=p.read_text(encoding='utf-8').replace('</nav>','<a href="marketwide.html">국내외·ETF·지수</a></nav>',1)
        p.write_text(t,encoding='utf-8')
def selftest():
    import sprint13 as bt
    import risk_engine as risk
    assert matches('Samsung Electronics and SK Hynix')==['005930','000660']
    assert matches('코스피와 코스닥')==['KOSPI','KOSDAQ']
    assert matches('Invesco QQQ')==['QQQ']
    assert matches('Nasdaq Composite')==['IXIC']
    assert len(SYMBOLS)==16 and len(KR)==8 and len(ETF)==5 and len(INDEX)==4
    assert '2026-12-25' not in risk.mcal.get_calendar('XKRX').schedule('2026-12-24','2026-12-28').index.strftime('%Y-%m-%d')
    assert risk.fit_models([],['baseline','proposed'],100)[0]['status']=='waiting'
    bt.selftest();print('Sprint15 ticker matching and no-fabrication tests passed')
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('mode',choices=['collect','evaluate','test']);p.add_argument('--out',type=Path,default=Path('site'));p.add_argument('--work',type=Path,default=Path('marketwide-work.json'));a=p.parse_args()
    if a.mode=='collect':collect(a.out,a.work)
    elif a.mode=='evaluate':evaluate(a.out,a.work)
    else:selftest()
