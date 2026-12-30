"""Sprint 17: bounded historical RSS sample, independent retrospective ablation.
No paid keys, no article text or links published, no synthetic missing scores.
Existing GDELT and prospective ledgers are kept separate from this experiment.
"""
import argparse, datetime as dt, hashlib, html, json, math, re, statistics, urllib.parse, urllib.request, xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError
import market_data as market
import sprint12 as archive
import sprint14 as multi
import sprint15 as wide

SCHEMA='signalboard-ablation-v17'
NAMES={'NVDA':'NVIDIA',**multi.SYMBOLS,**wide.SYMBOLS}
PATTERNS={'NVDA':r'\bNVIDIA\b|\bNVDA\b|엔비디아',**multi.PATTERNS,**wide.PATTERNS}
QUERY={**NAMES,'AAPL':'Apple stock','AMD':'AMD stock','MSFT':'Microsoft','NVDA':'NVIDIA','035420':'네이버','035720':'카카오','000660':'SK하이닉스','005930':'삼성전자','KOSPI':'코스피','KOSDAQ':'코스닥','SPX':'S&P 500','IXIC':'Nasdaq Composite'}
NEWS=['rss_sentiment_3d','rss_observed_days','rss_observed_count']
UTC=dt.timezone.utc
D=dt.timedelta
BUDGET=4

def iso(d):return d.isoformat()
def date(d):return dt.date.fromisoformat(d)
def windows(today):
    end=today-D(days=today.weekday())
    return [(iso(end-D(days=7*(i+1))),iso(end-D(days=7*i))) for i in range(52)]
def prior():
    try:p=json.loads(market.fetch(market.BASE+'ablation.json',limit=12_000_000,timeout=30))
    except HTTPError as e:
        if e.code==404:return {'schema':SCHEMA,'windows':{}}
        raise
    if p.get('schema')!=SCHEMA:raise ValueError('Sprint17 cache schema mismatch')
    return p

def parse_rss(blob,k,a,b):
    root=ET.fromstring(blob)
    channel=root.find('channel')
    if channel is None:raise ValueError('invalid RSS channel')
    entries={};seen=set();items=channel.findall('item');lang='Korean' if k in wide.KR else 'English'
    for item in items:
        try:stamp=parsedate_to_datetime(item.findtext('pubDate',''))
        except (ValueError,TypeError,OverflowError):continue
        if stamp.tzinfo is None:continue
        day=iso(stamp.astimezone(UTC).date())
        if not a<=day<b:continue
        title=html.unescape(item.findtext('title','')).strip();src=item.findtext('source','').strip()
        if src and title.endswith(' - '+src):title=title[:-len(src)-3].strip()
        if not title or not re.search(PATTERNS[k],title,re.I) or (lang=='Korean' and not re.search('[가-힣]',title)) or (lang=='English' and re.search('[가-힣]',title)):continue
        link=item.findtext('link','').strip()
        if not link.startswith(('https://','http://')):continue
        # Hash title instead of unstable RSS link to deduplicate syndicated identical titles.
        key=hashlib.sha256(re.sub(r'\s+',' ',title.casefold()).encode()).hexdigest()[:24]
        if key in seen:continue
        seen.add(key);entries.setdefault(day,{})[key]=(lang,title)
    # Fixed cap on observations per day; sample not total volume.
    return {day:dict(sorted(v.items())[:12]) for day,v in entries.items()},len(items)

def fetch_window(k,a,b):
    lang='ko' if k in wide.KR else 'en';country='KR' if lang=='ko' else 'US'
    query='"'+QUERY[k]+'" after:'+iso(date(a)-D(days=1))+' before:'+iso(date(b)+D(days=1))
    u='https://news.google.com/rss/search?'+urllib.parse.urlencode({'q':query,'hl':lang+'-'+country,'gl':country,'ceid':country+':'+lang})
    try:
        req=urllib.request.Request(u,headers={'User-Agent':'SignalBoard-capstone/1.0 (academic news sample)','Accept':'application/rss+xml, application/xml'})
        with urllib.request.urlopen(req,timeout=12) as f:blob=f.read(2_000_001)
        if len(blob)>2_000_000:raise ValueError('oversize RSS')
        groups,n=parse_rss(blob,k,a,b);return {'status':'ok' if groups else 'empty','groups':groups,'returned':n,'error':None}
    except (OSError,ValueError,TypeError,ET.ParseError) as e:
        retry_after=None
        if isinstance(e,HTTPError) and e.code in (403,429):
            value=e.headers.get('Retry-After','') if e.headers else ''
            try:retry_after=(dt.datetime.now(UTC)+D(seconds=int(value))).isoformat() if value.isdigit() else parsedate_to_datetime(value).astimezone(UTC).isoformat()
            except (TypeError,ValueError,OverflowError):pass
        return {'status':'retry','groups':{},'returned':0,'error':'HTTP '+str(e.code) if isinstance(e,HTTPError) else type(e).__name__,'retry_after':retry_after}

def plan(cache,today,budget=BUDGET):
    candidates={}
    for k in NAMES:
        records=cache.get(k,{})
        candidates[k]=[(k,a,b) for a,b in windows(today) if a not in records or (records[a].get('status') in ('retry','empty') and records[a].get('attempt_date','')<iso(today-D(days=7)))]
        # Try unseen windows before old failures to avoid starving history.
        candidates[k].sort(key=lambda x:(x[1] in records,-date(x[1]).toordinal()))
    todo=[]
    # Prioritize proving the method on one US and one KR asset, then rotate the whole universe.
    for k in ('005930','NVDA'):
        n=sum(e.get('status')=='ok' for e in cache.get(k,{}).values())
        if n<26 and candidates[k] and len(todo)<budget:todo.append(candidates[k].pop(0))
    while len(todo)<budget and any(candidates.values()):
        k=min((k for k in candidates if candidates[k]),key=lambda k:(len(cache.get(k,{}))+sum(x[0]==k for x in todo),list(NAMES).index(k)))
        todo.append(candidates[k].pop(0))
    return todo

def collect(out,work):
    import sentiment_news as sn
    old=prior();cache=old.get('windows',{});now=dt.datetime.now(UTC);today=now.date();pending=[];limited=False
    next_at=old.get('next_rss_at')
    if not next_at and old.get('rate_limited') and old.get('collected_at'):next_at=(dt.datetime.fromisoformat(old['collected_at'])+D(days=1)).isoformat()
    cooling=bool(next_at and now<dt.datetime.fromisoformat(next_at));todo=[] if cooling else plan(cache,today)
    if cooling:limited=bool(old.get('rate_limited'));print('Sprint17 RSS cooldown until',next_at,flush=True)
    else:
        next_at=(now+D(hours=6)).isoformat()
        for task in todo:
            r=fetch_window(*task);pending.append((task,r))
            if r['error'] in ('HTTP 429','HTTP 403'):
                limited=True;until=now+D(days=1)
                if r.get('retry_after'):until=max(until,dt.datetime.fromisoformat(r['retry_after']))
                next_at=until.isoformat();break
    unique={}
    for _,r in pending:
        for group in r['groups'].values():
            for key,(lang,title) in group.items():unique[lang,key]=title
    pred={};fail={}
    for lang in sn.MODELS:
        keys=sorted(k for k in unique if k[0]==lang)
        if not keys:continue
        try:
            vals=sn.infer(lang,[unique[k] for k in keys])
            if len(vals)!=len(keys):raise ValueError('model score length')
            for key,val in zip(keys,vals):
                v=float(val['score'])
                if not math.isfinite(v) or abs(v)>1:raise ValueError('invalid sentiment')
                pred[key]={'score':v,'model':val['model'],'revision':val['revision']}
        except Exception as e:fail[lang]=type(e).__name__
    for (k,a,b),r in pending:
        groups=r['groups'];entry={'end':b,'status':r['status'],'attempt_date':iso(today),'returned':r['returned'],'error':r['error'],'days':{}}
        if any(lang in fail or (lang,key) not in pred for g in groups.values() for key,(lang,_) in g.items()):entry.update(status='retry',error='NLP inference unavailable')
        elif r['status']=='ok':
            entry['days']={day:{key:pred[lang,key]['score'] for key,(lang,_) in g.items()} for day,g in groups.items()}
            entry['models']={lang:{x:pred[lang,key][x] for x in ('model','revision')} for g in groups.values() for key,(lang,_) in g.items()}
        cache.setdefault(k,{})[a]=entry
    keep={a for a,_ in windows(today)}
    cache={k:{a:e for a,e in v.items() if a in keep} for k,v in cache.items()}
    archive.dump(work,{'schema':SCHEMA,'windows':cache,'attempted':len(pending),'rate_limited':limited,'next_rss_at':next_at,'model_failures':fail,'collected_at':dt.datetime.now(UTC).isoformat()})
    print('Sprint17 RSS collection',json.dumps({'attempted':len(pending),'status':{s:sum(r['status']==s for _,r in pending) for s in ('ok','empty','retry')},'unique_titles':len(unique),'scored':len(pred),'errors':{str(r['error']):sum(x['error']==r['error'] for _,x in pending) for _,r in pending if r['error']},'model_failures':fail,'rate_limited':limited}),flush=True)

def observations(records):
    covered=set();byday={};seen=set()
    for a,e in sorted(records.items()):
        if e.get('status')!='ok':continue
        for i in range(7):covered.add(iso(date(a)+D(days=i)))
        for day,rs in sorted(e.get('days',{}).items()):
            if not a<=day<e['end']:continue
            for key,v in rs.items():
                if key not in seen and isinstance(v,(float,int)) and math.isfinite(v) and abs(v)<=1:
                    byday.setdefault(day,[]).append(float(v));seen.add(key)
    return covered,byday

def features(day,covered,byday):
    # Only full UTC dates strictly BEFORE the origin day, for both KRX and NY.
    w=[iso(date(day)-D(days=i)) for i in (3,2,1)]
    if not all(x in covered for x in w):return None
    v=[byday[x] for x in w if byday.get(x)]
    if not v:return None
    return dict(zip(NEWS,[statistics.mean(statistics.mean(x) for x in v),len(v),sum(map(len,v))]))

def training_rows(f,records,macros):
    import risk_engine as r
    covered,byday=observations(records);rows=[]
    for row in r.rows_from_prices(f):
        d=row['date'];news=features(d,covered,byday)
        if news is None:continue
        row.update(news)
        end=iso(date(d)-D(days=10));start=iso(date(d)-D(days=25))
        for key,series in [('us10y','DGS10'),('usdkrw','DEXKOUS'),('fed_broad_dollar','DTWEXBGS')]:
            v=[(day,x) for day,x in macros.get(series,{}).items() if start<=day<=end and r.finite(x)];row[key]=max(v)[1] if v else None
        if r.complete(row,r.BASE+NEWS):rows.append(row)
    return rows,covered,byday

def run(out,work):
    import risk_engine as r
    import pandas as pd
    d=archive.load(work);h=archive.load(out/'history.json');mw=archive.load(Path('marketwide-work.json'));md=archive.load(Path('multi-work.json'));platform=archive.load(out/'platform.json');now=dt.datetime.now(UTC)
    originals=r.CAL,r.PRICE,r.BASE,r.NEWS,r.FEATURES;results={}
    try:
        for k in NAMES:
            r.CAL=r.mcal.get_calendar('XKRX' if k in wide.KR else 'NYSE' if k in wide.ETF or k=='SPX' else 'NASDAQ');r.PRICE=[v for v in originals[1] if k not in wide.INDEX or v!='volume_ratio'];r.BASE=r.PRICE+[v for v in originals[2] if v not in originals[1]];r.NEWS=NEWS;r.FEATURES={'price_only':r.PRICE,'baseline':r.BASE,'proposed':r.BASE+NEWS}
            raw=list((h['prices'] if k=='NVDA' else (md if k in md['stocks'] else mw)['stocks'][k]['prices']).values())
            if raw:
                sessions=r.schedule(min(x['date'] for x in raw),max(x['date'] for x in raw));valid=set(sessions[sessions.market_close<=pd.Timestamp(now)].index.strftime('%Y-%m-%d'));raw=[x for x in raw if x['date'] in valid]
            f=r.build_prices(raw);records=d['windows'].get(k,{});rows,covered,byday=training_rows(f,records,h['macros']);report,_=r.fit_models(rows,['baseline','proposed'],100)
            legacy=next((a for a in platform['assets'] if a['ticker']==k),{})
            results[k]={'name':NAMES[k],'market':'국내' if k in wide.KR else '해외','price_days':len(raw),'windows_ok':sum(e['status']=='ok' for e in records.values()),'windows_empty':sum(e['status']=='empty' for e in records.values()),'windows_retry':sum(e['status']=='retry' for e in records.values()),'news_days':len(byday),'scored':sum(map(len,byday.values())),'first_news':min(byday,default=None),'last_news':max(byday,default=None),'gdelt_paired_rows':legacy.get('paired_rows'),'experiment':report}
            print('Sprint17 ablation',k,json.dumps(results[k],ensure_ascii=False),flush=True)
    finally:r.CAL,r.PRICE,r.BASE,r.NEWS,r.FEATURES=originals
    d.update(generated_at=now.isoformat(),results=results,source='Google News date-filtered RSS (retrospective search sample, no guarantee of complete archive); separate from GDELT fixed samples',method='Prior 3 full UTC calendar days, 100 paired observations, chronological 60/20/20 with purge; revised macro series 10-day lag; no prospective claims')
    archive.dump(out/'ablation.json',d);render(out,d)

def render(out,d):
    from sprint13 import page
    esc=lambda x:html.escape(str(x),quote=True)
    fmt=lambda x:'—' if x is None else f'{x:.3f}'
    results=d['results'];ready=sum(x['experiment']['status']=='ready' for x in results.values())
    s=page('과거 뉴스 · 감성 결합 모델 검증')+'<p>SPRINT 17 · 자동 생성 '+esc(d['generated_at'])+' · 연구용 후향 실험</p><div class="cards">'+''.join('<div class="card">'+label+'<strong>'+str(value)+'</strong></div>' for label,value in [('RSS 분석 기사 관측',sum(x['scored'] for x in results.values())),('성공한 검색 주간',sum(x['windows_ok'] for x in results.values())),('정식 비교 가능 종목',str(ready)+'/20'),('이번 검색 요청',d['attempted'])])+'</div><section class="panel"><h2>동일 기간 Baseline / Proposed</h2><p>가격·거시 지표만 vs 동일 지표 + 뉴스 감성. 이전 3개 UTC 날짜의 뉴스만 사용. 100개 공통 표본, 60/20/20 시간 분할, 분할 경계의 3일 타깃 누출 제거. 검증 F1로 임계값 선택. 테스트에서 두 클래스가 있어야 비교합니다.</p><div class="tablewrap"><table><thead><tr><th>종목</th><th>시장</th><th>뉴스 관측일 / 기사</th><th>검색 주간 성공 / 빈 / 실패</th><th>RSS 결합 / 100</th><th>GDELT 결합</th><th>Baseline F1 / AUC</th><th>Proposed F1 / AUC</th><th>Δ F1 / AUC</th><th>Test n</th></tr></thead><tbody>'
    for k,z in results.items():
        e=z['experiment'];m=e.get('models',{});b=m.get('baseline',{}).get('test',{});p=m.get('proposed',{}).get('test',{});delta=e.get('proposed_minus_baseline',{})
        pair=lambda v:fmt(v.get('f1'))+' / '+fmt(v.get('auc'))
        s+='<tr><td><a href="#'+k+'">'+esc(k+' · '+z['name'])+'</a></td><td>'+z['market']+'</td><td>'+str(z['news_days'])+' / '+str(z['scored'])+'</td><td>'+str(z['windows_ok'])+' / '+str(z['windows_empty'])+' / '+str(z['windows_retry'])+'</td><td>'+str(e['eligible_rows'])+'/100</td><td>'+esc(z['gdelt_paired_rows'])+'</td><td>'+pair(b)+'</td><td>'+pair(p)+'</td><td>'+pair(delta)+'</td><td>'+esc(b.get('n','—'))+'</td></tr>'
    s+='</tbody></table></div><p>검색 수집이 제한되거나 100개 공통 표본을 확보하지 못하면 성능은 —로 유지합니다. GDELT 기존 표본과 RSS는 표본 설계가 달라 섞지 않습니다.</p></section>'
    for k,z in results.items():
        e=z['experiment'];s+='<section class="panel" id="'+k+'"><h2>'+esc(k+' · '+z['name'])+'</h2><p>가격 '+str(z['price_days'])+'일 · RSS 뉴스 '+esc(z['first_news'] or '미확보')+' ~ '+esc(z['last_news'] or '미확보')+' · 공통 학습 표본 '+str(e['eligible_rows'])+'/100 · '+esc(e.get('reason','학습 완료'))+'</p>'
        if e.get('status')=='ready':
            s+='<p>'+esc(' / '.join(k+' '+str(v['n'])+' ('+v['start']+'~'+v['end']+')' for k,v in e['split'].items()))+' · purge '+str(e['purged'])+'</p>'
            for name,m in e['models'].items():
                met=m['test'];s+='<p>'+esc(name)+' · F1 '+fmt(met['f1'])+' · AUC '+fmt(met['auc'])+' · Accuracy '+fmt(met['accuracy'])+' · Brier '+fmt(met['brier'])+' · Model '+esc(m['model_id'])+'</p>'
        s+='</section>'
    s+='<section class="panel"><h2>데이터 한계 및 재현성</h2><p>Google News RSS는 날짜 검색 결과의 제한 표본이며 완전한 과거 아카이브나 공식 API가 아닙니다. 제목은 NLP 추론에만 사용하고 해시·감성값만 보관합니다. 검색 순위/갱신으로 인한 사후 선택 편향, 기사 날짜 오류, 수정 거시자료의 빈티지 한계가 남습니다. 실제 운영 발행 원장과 분리합니다. 뉴스 미수집은 0점이 아닙니다. 검색 제한 '+esc(d['rate_limited'])+' · 다음 RSS 허용 시간 (UTC) '+esc(d.get('next_rss_at','—'))+' · 모델 오류 '+esc(d['model_failures'])+' · <a href="ablation.json">검증 데이터</a> · <a href="platform.html">통합 리스크</a></p></section></main></body></html>'
    (out/'ablation.html').write_text(s,encoding='utf-8')
    for p in out.glob('*.html'):
        if p.name in ('research.html','ablation.html'):continue
        t=p.read_text(encoding='utf-8');t=t.replace('</nav>','<a href="ablation.html">감성 모델 검증</a></nav>',1);p.write_text(t,encoding='utf-8')

def test():
    xml=b'<rss><channel><item><title>NVIDIA results - Wire</title><source>Wire</source><link>https://example.com/a</link><pubDate>Mon, 07 Dec 2026 14:00:00 GMT</pubDate></item><item><title>NVIDIA future</title><link>https://example.com/b</link><pubDate>Mon, 14 Dec 2026 14:00:00 GMT</pubDate></item></channel></rss>'
    g,n=parse_rss(xml,'NVDA','2026-12-07','2026-12-14');assert n==2 and list(g)==['2026-12-07'] and len(g['2026-12-07'])==1
    rec={'2026-12-07':{'status':'ok','end':'2026-12-14','days':{'2026-12-07':{'x':.5},'2026-12-09':{'x':.5,'y':-.5},'2026-12-10':{'z':1}}}}
    c,v=observations(rec);assert features('2026-12-10',c,v)==dict(zip(NEWS,[0.,2,2]));assert features('2026-12-09',c,v) is None
    assert len(plan({},date('2026-12-30')))==BUDGET and len(set(plan({},date('2026-12-30'))))==BUDGET
    print('Sprint17 RSS date, dedupe, lag and scheduler tests passed')

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('mode',choices=['collect','run','test']);p.add_argument('--out',type=Path,default=Path('site'));p.add_argument('--work',type=Path,default=Path('ablation-work.json'));a=p.parse_args()
    if a.mode=='collect':collect(a.out,a.work)
    elif a.mode=='run':run(a.out,a.work)
    else:test()
