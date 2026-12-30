"""Sprint 26: bounded RSS provenance index, grounded retrieval and daily/weekly research briefs."""
import argparse, datetime as dt, hashlib, html, json, math, re, statistics, urllib.parse, urllib.request, xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError

SCHEMA='signalboard-research-agent-v1'
PAGE='https://sunghyunkimm.github.io/signalboard-demo/'
WORK=Path('research-agent-work.json')
SYMS={'NVDA':('엔비디아','NVIDIA',r'\bNVIDIA\b|\bNVDA\b|엔비디아',['NVDA','NVIDIA','엔비디아']), 'AAPL':('애플','Apple stock',r'\bApple\b|\bAAPL\b|애플',['AAPL','Apple','애플']), 'MSFT':('마이크로소프트','Microsoft',r'\bMicrosoft\b|\bMSFT\b|마이크로소프트',['MSFT','Microsoft','마이크로소프트','마소']), 'AMD':('AMD','AMD stock',r'\bAMD\b|Advanced Micro Devices',['AMD','Advanced Micro Devices']), '005930.KS':('삼성전자','삼성전자',r'삼성전자|\b005930\b',['005930.KS','005930','삼성전자','Samsung']), '000660.KS':('SK하이닉스','SK하이닉스',r'SK\s*하이닉스|하이닉스|\b000660\b',['000660.KS','000660','SK하이닉스','하이닉스','SK Hynix'])}
UTC=dt.timezone.utc

def now():return dt.datetime.now(UTC)
def fetch(url,limit=4_000_000):
    with urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'SignalBoard academic headline research/1.0','Accept':'application/rss+xml, application/json, application/xml, */*'}),timeout=16) as f:
        b=f.read(limit+1)
    if len(b)>limit:raise ValueError('oversize response')
    return b

def load(p):return json.loads(Path(p).read_text(encoding='utf-8'))
def dump(p,d):Path(p).write_text(json.dumps(d,ensure_ascii=False,allow_nan=False),encoding='utf-8')
def domain(url):
    try:
        u=urllib.parse.urlsplit(url);h=(u.hostname or '').lower().removeprefix('www.')
        if u.scheme not in ('https','http') or u.username or u.password or not re.fullmatch(r'[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\.[a-z]{2,63}',h):return None
        if h.endswith(('.local','.internal','.localhost')):return None
        return h
    except ValueError:return None

def normalized(t):return ' '.join(re.findall(r'[a-z0-9가-힣]+',t.casefold()))
def parse(blob,sym,clock,provider):
    root=ET.fromstring(blob);channel=root.find('channel')
    if channel is None:raise ValueError('invalid RSS channel')
    rows={};rejected=0;lang='Korean' if sym.endswith('.KS') else 'English'
    for item in channel.findall('item'):
        try:
            stamp=parsedate_to_datetime(item.findtext('pubDate',''))
            if stamp.tzinfo is None:continue
            stamp=stamp.astimezone(UTC)
            if not clock-dt.timedelta(days=8)<=stamp<=clock:raise ValueError('date')
            raw=' '.join(html.unescape(item.findtext('title','')).split());source=item.find('source');publisher=' '.join((source.text or '').split()) if source is not None else ''
            if publisher and raw.endswith(' - '+publisher):raw=raw[:-len(publisher)-3].strip()
            link=item.findtext('link','').strip();linkhost=domain(link);puburl=source.get('url','') if source is not None else '';pubhost=domain(puburl)
            if not linkhost or len(raw)<8 or not re.search(SYMS[sym][2],raw,re.I):raise ValueError('relevance/link')
            if (lang=='Korean' and len(re.findall('[가-힣]',raw))<3) or (lang=='English' and re.search('[가-힣]',raw)):raise ValueError('language')
            if provider=='Google RSS':
                if linkhost!='news.google.com' or not publisher or not pubhost:raise ValueError('publisher metadata absent')
                mode='RSS 발행처 · 링크 · 날짜 검증 (원문 미검증)'
            else:
                if not pubhost:pubhost=linkhost;puburl=urllib.parse.urlsplit(link).scheme+'://'+linkhost;publisher=publisher or linkhost
                mode='RSS 링크 도메인 · 날짜 검증 (원문 미검증)'
            key=hashlib.sha256((sym+'|'+pubhost+'|'+normalized(raw)).encode()).hexdigest()[:20]
            rows[key]=dict(id=key,symbol=sym,title=raw[:240],publisher=publisher[:100],domain=pubhost,publisher_url=puburl,link=link,published=stamp.isoformat(),language=lang,provider=provider,verification=mode,sentiment=None)
        except (ValueError,TypeError,OverflowError,AttributeError):rejected+=1
    return sorted(rows.values(),key=lambda r:r['published'],reverse=True)[:30],rejected

def rss_url(sym,provider):
    if provider=='Yahoo RSS':return 'https://feeds.finance.yahoo.com/rss/2.0/headline?'+urllib.parse.urlencode(dict(s=sym,region='US',lang='en-US'))
    lang,country=('ko','KR') if sym.endswith('.KS') else ('en','US')
    return 'https://news.google.com/rss/search?'+urllib.parse.urlencode(dict(q='"'+SYMS[sym][1]+'" when:7d',hl=lang+'-'+country,gl=country,ceid=country+':'+lang))

def collect(out):
    clock=now();old={}
    try:
        p=json.loads(fetch(PAGE+'research-agent.json',8_000_000));old=p['news'] if p.get('schema')==SCHEMA else {}
    except (OSError,ValueError,KeyError):pass
    articles={r['id']:r for r in old.get('articles',[]) if r.get('symbol') in SYMS and clock-dt.timedelta(days=8)<=dt.datetime.fromisoformat(r['published'])<=clock and domain(r.get('link','')) and domain(r.get('publisher_url',''))}
    last=old.get('attempted_at');states=old.get('states',{});cool=old.get('google_next');historical=load(out/'ablation.json') if (out/'ablation.json').exists() else {}
    if historical.get('rate_limited') and historical.get('next_rss_at'):cool=max(cool or '',historical['next_rss_at'])
    if last and clock-dt.datetime.fromisoformat(last)<dt.timedelta(hours=6):
        dump(WORK,dict(attempted_at=last,google_next=cool,states=states,articles=list(articles.values()),collection='cached'));print('Sprint26 RSS cache reused',flush=True);return
    states={};fresh=0;rejected=0
    for sym in SYMS:
        providers=['Google RSS'] if sym.endswith('.KS') else ['Yahoo RSS','Google RSS']
        for provider in providers:
            if provider=='Google RSS' and cool and clock<dt.datetime.fromisoformat(cool):continue
            try:
                rows,n=parse(fetch(rss_url(sym,provider),2_000_000),sym,clock,provider);rejected+=n
                for r in rows:
                    prev=articles.get(r['id']);r['sentiment']=prev.get('sentiment') if prev else None;articles[r['id']]=r
                states[sym]=dict(status='ok' if rows else 'empty',provider=provider,new=len(rows),rejected=n);fresh+=len(rows)
                if rows:break
            except (OSError,ValueError,ET.ParseError) as e:
                states[sym]=dict(status='unavailable',provider=provider,error='HTTP '+str(e.code) if isinstance(e,HTTPError) else type(e).__name__)
                if provider=='Google RSS' and isinstance(e,HTTPError) and e.code in (403,429):cool=(clock+dt.timedelta(days=1)).isoformat()
        if sym not in states:states[sym]=dict(status='cooldown',provider='Google RSS')
    # Per-symbol bounded most recent observations; no publisher page scraping, no full article text.
    selected=[]
    for sym in SYMS:selected+=sorted([r for r in articles.values() if r['symbol']==sym],key=lambda r:r['published'],reverse=True)[:50]
    import sentiment_news as sn
    failed={}
    for lang in ('English','Korean'):
        todo=[r for r in selected if r['language']==lang and r.get('sentiment') is None]
        if not todo:continue
        try:
            result=sn.infer(lang,[r['title'] for r in todo]);assert len(result)==len(todo)
            for r,p in zip(todo,result):
                score=float(p['score']);assert math.isfinite(score) and -1<=score<=1
                r['sentiment']=dict(score=score,label=p['label'],model=p['model'],revision=p['revision'])
        except Exception as ex:failed[lang]=type(ex).__name__
    data=dict(attempted_at=clock.isoformat(),google_next=cool,states=states,articles=selected,collection='fresh',rejected=rejected,model_failures=failed)
    dump(WORK,data);print('Sprint26 RSS',json.dumps(dict(articles=len(selected),scored=sum(r['sentiment'] is not None for r in selected),fresh=fresh,states=states,model_failures=failed),ensure_ascii=False),flush=True)

def corroborate(articles):
    stop={'the','a','and','for','with','to','in','of','is','on','at','by','as','from','stock','shares','said','nvidia','apple','microsoft','amd','삼성전자','하이닉스','관련','대한','주가'}
    def tok(x):return set(normalized(x).split())-stop
    tokens={r['id']:tok(r['title']) for r in articles}
    for a in articles:
        a['related_sources']=[];x=tokens[a['id']]
        for b in articles:
            if a['symbol']!=b['symbol'] or a['domain']==b['domain'] or a['id']==b['id']:continue
            if abs((dt.datetime.fromisoformat(a['published'])-dt.datetime.fromisoformat(b['published'])).total_seconds())>3*86400:continue
            y=tokens[b['id']];overlap=len(x&y)
            if overlap>=3 and overlap/max(1,len(x|y))>=.5:a['related_sources'].append(b['id'])
        a['related_sources']=a['related_sources'][:5]
    return articles

def stats(rows):
    scored=[float(r['sentiment']['score']) for r in rows if r.get('sentiment') is not None]
    return dict(n=len(rows),scored=len(scored),mean=round(statistics.mean(scored),5) if scored else None,positive=sum(r['sentiment']['label']=='positive' for r in rows if r.get('sentiment')),negative=sum(r['sentiment']['label']=='negative' for r in rows if r.get('sentiment')),neutral=sum(r['sentiment']['label']=='neutral' for r in rows if r.get('sentiment')),publishers=len({r['domain'] for r in rows}))

def integrate(out,news):
    sup=load(out/'supervision.json')['analysis'];opt=load(out/'optimization.json');ml=load(out/'mlops.json');reg=load(out/'registry.json')['registry'];stocks={}
    end=(now().date()-dt.timedelta(days=1)).isoformat();start=(dt.date.fromisoformat(end)-dt.timedelta(days=6)).isoformat()
    for sym,(name,_,__,aliases) in SYMS.items():
        a=sup['assets'].get(sym,{}) or {};r=a.get('latest') or {};record=(ml.get('ledger',{}).get(sym) or {});last=record[max(record)]['forecast'] if record else None
        sh=(opt.get('stocks',{}).get(sym,{}).get('shap') or {});ens=sh.get('models',{}).get('Ensemble',{});shap=dict(date=sh.get('last_date'),start=sh.get('start'),end=sh.get('end'),features=ens.get('features',[])[:5],method=sh.get('method')) if ens else None
        rows=[x for x in news['articles'] if x['symbol']==sym];daily=[x for x in rows if x['published'][:10]==end];weekly=[x for x in rows if start<=x['published'][:10]<=end]
        stocks[sym]=dict(name=name,aliases=aliases,price=dict(date=r.get('date'),day=r.get('move1'),five=r.get('move5'),volatility=r.get('vol20'),source=a.get('source'),status=a.get('status'),anomaly=r.get('is_anomaly'),score=r.get('score')),daily=stats(daily),weekly=stats(weekly),news=stats(rows),forecast=dict(origin=last['origin'],score=last['score'],threshold=last['threshold'],alert=last['alert'],model_id=last['model_id']) if last else None,champion=(reg.get(sym) or {}).get('active'),shap=shap,daily_ids=[r['id'] for r in daily[:4]],weekly_ids=[r['id'] for r in weekly[:5]])
    return stocks,dict(daily=dict(start=end,end=end),weekly=dict(start=start,end=end))

def fmt(x):return '—' if x is None else f'{x:.2f}'
def report(data,period):
    window=data['periods'][period];dct={r['id']:r for r in data['news']['articles']};lines=[('일간' if period=='daily' else '주간')+' 금융 리서치 보고서',window['start']+' ~ '+window['end']+' (UTC 완료 날짜, 표본 기반)', '생성 UTC: '+data['generated_at'],'']
    for sym,x in data['stocks'].items():
        v=x[period];p=x['price'];q=x['forecast'];sh=x['shap'];lines.extend([sym+' · '+x['name'],f"뉴스 표본 {v['n']}건 · 감성 분석 {v['scored']}건 · 평균 {fmt(v['mean'])} (-1~+1) · 출처 {v['publishers']}개",'최근 가격 변화 '+fmt(p['day' if period=='daily' else 'five'])+'% ('+str(p['date'])+'; '+('1일 관측' if period=='daily' else '5관측 변화, 7일 캘린더 수익률과 다름')+') [가격: 통합 위험 관제]', '실제 발행 위험 점수 '+(fmt(q['score']*100)+'% / '+q['origin']+' / '+('경보' if q['alert'] else '기준 미만') if q else '미확보')+' [MLOps]', 'SHAP: '+(', '.join(f"{z['feature']} {z['mean_abs']*100:.2f}%p" for z in sh['features'][:3])+' (과거 검증 '+str(sh['date'])+')' if sh else '미확보')+' [모델 최적화]'])
        for rid in x[period+'_ids']:
            r=dct[rid];lines.append(f"[N-{rid}] {r['published'][:10]} · {r['publisher']} · {r['title']} · {r['link']}")
        if not x[period+'_ids']:lines.append('해당 기간 검증된 뉴스 표본 부족 — 판단 보류')
        lines.append('')
    lines.extend(['가격 · 이상 탐지: '+PAGE+'supervision.html','모델 발행: '+PAGE+'mlops.html','과거 SHAP: '+PAGE+'optimization.html','뉴스 제목·RSS 메타데이터 검증만 수행. 원문·사실 확인 및 인과관계 검증 아님. 분석 표본은 전체 기사량이 아니며 투자 조언이 아닙니다.'])
    return '\n'.join(lines)

HTML=r'''<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SignalBoard — 금융 리서치 에이전트</title><style>*{box-sizing:border-box}body{margin:0;background:#f4f6f9;color:#17283c;font:14px/1.6 system-ui,sans-serif}header{background:white;border-bottom:1px solid #dae3ed;padding:18px 4vw}header strong{font-size:20px}nav{display:flex;gap:18px;flex-wrap:wrap;margin:10px 0 0}a{color:#245e9b;text-decoration:none}a:hover{text-decoration:underline}main{max-width:1250px;margin:auto;padding:26px 4vw}h1{font-size:29px;margin:0}h2{font-size:19px;margin:0 0 12px}h3{font-size:16px;margin:15px 0 5px}p,.muted{color:#657689}.panel,.card{background:white;border:1px solid #dbe3eb;border-radius:8px;padding:18px;margin:16px 0}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px}.card{margin:0}.card strong{display:block;font-size:26px}.tools{display:flex;align-items:center;flex-wrap:wrap;gap:10px;margin:10px 0}input,select,button{font:inherit;border:1px solid #afbfce;border-radius:5px;padding:9px;background:white}input{flex:1;min-width:210px}button{cursor:pointer;color:#245e9b}button.primary{background:#245e9b;color:white;border-color:#245e9b}button:hover{border-color:#245e9b}.scroll{overflow:auto}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}th,td{padding:10px;border-bottom:1px solid #e7edf3;text-align:left;white-space:nowrap}th{background:#f6f8fa;font-size:12px}.article{border-top:1px solid #e7edf3;padding:12px 0}.article a{font-weight:650}.article small{display:block;color:#66778a}.pos{color:#08754d}.neg{color:#b63c42}.warn{color:#965b16}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit;background:#f7f9fb;padding:14px;border:1px solid #e2e8f0;border-radius:5px}summary{cursor:pointer;color:#245e9b}@media(max-width:600px){main{padding:18px 12px}.panel{padding:12px}h1{font-size:24px}nav{gap:10px}}</style></head><body><header><strong>SignalBoard</strong><nav><a href="./">시장 개요</a><a href="supervision.html">통합 위험 관제</a><a href="mlops.html">MLOps 운영</a><a href="registry.html">모델 레지스트리</a><a href="research-agent.html" aria-current="page">AI 리서치</a></nav></header><main><h1>AI 금융 리서치</h1><p>기사 검색 · 근거 기반 질의응답 · 종목 비교 · 일간/주간 브리핑</p><div id="summary" class="cards"></div><section class="panel"><h2>리서치 질의응답</h2><form id="ask" class="tools"><label for="symbol">종목</label><select id="symbol"><option value="all">자동 / 전체</option></select><label for="q">질문</label><input id="q" placeholder="엔비디아와 애플 위험 요인 비교해줘" maxlength="200" required><button class="primary">검색 및 답변</button></form><div class="tools" id="examples"><button data-query="엔비디아 최근 뉴스와 위험 요인">엔비디아 리스크</button><button data-query="AAPL MSFT 비교">AAPL · MSFT 비교</button><button data-query="삼성전자 최근 뉴스 감성">삼성전자 뉴스</button><button data-query="NVDA SHAP 주요 요인">NVDA SHAP</button></div><div id="answer" aria-live="polite"><p>질문을 입력하면 검증된 뉴스 색인과 가격·모델 자료에서 관련 근거를 검색합니다.</p></div></section><section class="panel"><h2>종목별 비교</h2><div class="tools"><label for="left">종목 A</label><select id="left"></select><label for="right">종목 B</label><select id="right"></select></div><div id="compare"></div></section><section class="panel"><h2>뉴스 검색 · 출처</h2><div class="tools"><label for="newsSymbol">종목</label><select id="newsSymbol"><option value="all">전체</option></select><label for="keyword">검색어</label><input id="keyword" placeholder="실적, 금리, earnings, AI"><button id="find">검색</button></div><div id="results"></div></section><section class="panel"><h2>자동 리서치 보고서</h2><div class="tools"><button id="daily">일간 보고서</button><button id="weekly">주간 보고서</button><a id="download" href="research-daily.txt" download>텍스트 다운로드</a></div><pre id="report"></pre></section><section class="panel"><h2>검증 방식 및 수집 상태</h2><div id="status"></div><p>RSS 제목·발행처·날짜·링크 형식 및 종목 관련성 검사, 동일 제목·출처 중복 제거, 다른 출처의 유사 제목 후보 표시. 원문 접근 가능 여부, 진실성 및 독립 보도 여부를 증명하지 않습니다. FinBERT / KR-FinBERT의 제목 감성은 투자 판단이나 가격 방향성이 아닙니다.</p><p>브라우저 내 BM25 계열 키워드 검색과 한국어 부분어·영한 금융 용어 확장, 검색 결과로 제한된 템플릿 기반 추출형 응답입니다. 범용 LLM이나 실시간 웹 검색을 호출하지 않습니다. 지원하지 않는 질문 또는 관련 뉴스가 없으면 판단을 보류합니다. SHAP은 과거 모델 검증 설명이며 현재 Champion 또는 기사 인과관계가 아닙니다.</p></section><footer><a href="research-agent.json">근거 데이터 JSON</a> · <a href="optimization.html">과거 모델·SHAP</a> · 교육용</footer></main><script type="application/json" id="data">__DATA__</script><script>
const D=JSON.parse(document.getElementById('data').textContent),A=D.news.articles,S=D.stocks,$=id=>document.getElementById(id);const esc=v=>String(v??'—').replace(/[&<>"']/g,x=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[x]));const fmt=(n,d=2)=>n==null?'—':Number(n).toFixed(d);const perc=n=>n==null?'—':fmt(n*100)+'%';const tokens=t=>String(t).toLowerCase().match(/[a-z0-9]+|[가-힣]+/g)||[];const stop=new Set('최근 뉴스 뉴스와 뉴스랑 기사 감성 분석 위험 리스크 요인 주요 무엇 정리 요약 비교 비교해줘 설명 해줘 요약해줘 알려줘 주가 가격 주식 종목 시장 보고서 오늘 이번 주 와 과 및 은 는 이 가 의 에 를 을 what how why latest news risk compare sentiment stock price shap report and the'.split(' '));const pairs=[['실적','earnings','profit','revenue'],['금리','rates','yield','fed'],['반도체','semiconductor','chip','chips'],['인공지능','ai','artificial intelligence'],['배당','dividend'],['규제','regulation','export'],['관세','tariff','tariffs'],['급등','surge','rally'],['급락','fall','drop','plunge']];
const safeURL=u=>{try{let x=new URL(u);return ['https:','http:'].includes(x.protocol)&&!x.username&&!x.password?x.href:'#'}catch{return '#'}};
function querySymbols(q){let lower=q.toLowerCase();return Object.keys(S).filter(k=>S[k].aliases.some(a=>{let l=a.toLowerCase();return /[가-힣]/.test(l)?lower.includes(l):new RegExp('(^|[^a-z0-9])'+l.replace(/[.*+?^{}()|[\]\\]/g,'\\$&')+'($|[^a-z0-9])','i').test(lower)}))}
function terms(q,syms){let x=q.toLowerCase();for(const k of syms)for(const a of S[k].aliases)x=x.replaceAll(a.toLowerCase(),' ');let t=tokens(x).filter(a=>!stop.has(a)&&a.length>=2);const clean=t.filter(a=>!/^랑$|^하고$|^과$|^와$|^이랑$|^차이$|^의$|^은$|^는$|^를$|^을$|^관련$/.test(a));let expanded=new Set(clean);for(const p of pairs)if(p.some(w=>x.includes(w)))for(const w of p)expanded.add(w);return [...expanded]}
function retrieval(q,syms,limit=8){let term=terms(q,syms),docs=A.filter(r=>!syms.length||syms.includes(r.symbol));let hits=docs.map(r=>({r,t:tokens(r.title+' '+r.publisher)}));const avg=hits.reduce((n,x)=>n+x.t.length,0)/Math.max(1,hits.length)||1;const match=(a,b)=>a===b||(/[가-힣]/.test(a)&&(/[가-힣]/.test(b))&&(a.includes(b)||b.includes(a))&&Math.min(a.length,b.length)>=2);let idf=term.map(a=>Math.log(1+(hits.length-hits.filter(x=>x.t.some(b=>match(a,b))).length+.5)/(hits.filter(x=>x.t.some(b=>match(a,b))).length+.5)));return hits.map(x=>({r:x.r,score:term.reduce((z,a,i)=>{let tf=x.t.filter(b=>match(a,b)).length;return z+(tf? idf[i]*tf*2.2/(tf+1.2*(.25+.75*x.t.length/avg)):0)},0)})).filter(x=>term.length?x.score>0:syms.length||!q.trim()).sort((a,b)=>b.score-a.score||b.r.published.localeCompare(a.r.published)).slice(0,limit).map(x=>x.r)}
function article(r){let c=r.sentiment,related=r.related_sources.map(id=>A.find(x=>x.id===id)).filter(Boolean);return '<div class="article"><a href="'+esc(safeURL(r.link))+'" target="_blank" rel="noopener noreferrer">'+esc(r.title)+'</a><small>[N-'+esc(r.id)+'] '+esc(r.symbol)+' · '+esc(r.publisher)+' ('+esc(r.domain)+') · '+esc(r.published.slice(0,16))+' UTC · '+esc(r.provider)+'</small><small>'+esc(r.verification)+' · '+(c?esc(c.model)+' / '+esc(c.label)+' / '+fmt(c.score,3):'감성 추론 대기')+'</small>'+(related.length?'<small>유사 제목의 다른 발행처 후보: '+related.map(z=>'<a href="'+esc(safeURL(z.link))+'" target="_blank" rel="noopener noreferrer">'+esc(z.publisher)+' [N-'+esc(z.id)+']</a>').join(' · ')+'</small>':'')+'</div>'}
function compare(keys){let h='<div class="scroll"><table><thead><tr><th>지표</th>'+keys.map(k=>'<th>'+esc(k+' · '+S[k].name)+'</th>').join('')+'</tr></thead><tbody>';const rows=[['가격 관측일',k=>S[k].price.date],['1관측 변화 %',k=>fmt(S[k].price.day)],['5관측 변화 %',k=>fmt(S[k].price.five)],['가격 상태',k=>S[k].price.status],['Isolation Forest 백분위',k=>fmt(S[k].price.score)],['일간 감성(표본 수)',k=>fmt(S[k].daily.mean,3)+' ('+S[k].daily.scored+'/'+S[k].daily.n+')'],['주간 감성(표본 수)',k=>fmt(S[k].weekly.mean,3)+' ('+S[k].weekly.scored+'/'+S[k].weekly.n+')'],['실제 발행 위험 점수',k=>S[k].forecast?perc(S[k].forecast.score):'—'],['발행 기준일',k=>S[k].forecast?.origin],['Champion 버전',k=>S[k].champion],['과거 SHAP 기준일',k=>S[k].shap?.date],['과거 SHAP 상위 3개',k=>S[k].shap?.features.slice(0,3).map(x=>x.feature+' '+fmt(x.mean_abs*100)+'%p').join(' / ')]];for(let [label,fn] of rows)h+='<tr><th>'+esc(label)+'</th>'+keys.map(k=>'<td>'+esc(fn(k))+'</td>').join('')+'</tr>';return h+'</tbody></table></div><p>가격·감성·SHAP·경보 관측일이 다를 수 있습니다. <a href="supervision.html">[가격/이상 탐지]</a> · <a href="mlops.html">[실제 발행]</a> · <a href="optimization.html">[과거 SHAP]</a> · <a href="registry.html">[모델 버전]</a></p>'}
function answer(q){let syms=querySymbols(q);if(!syms.length&&$('symbol').value!=='all')syms=[$('symbol').value];let hits=retrieval(q,syms,8);let intent=/비교|compare|위험|risk|주가|가격|shap|감성|sentiment|요인|price|리스크/i.test(q);let h='<h3>검색 근거 기반 답변</h3>';if(!syms.length&&!hits.length){$('answer').innerHTML=h+'<p class="warn">지원 종목 또는 관련 뉴스 근거를 찾지 못했습니다. 다른 검색어로 요청해 주세요. 판단 보류.</p>';return}if(syms.length&&intent){h+=compare(syms);h+='<p>위 자료는 관측값과 과거 모델 설명입니다. 요청된 사건이 가격 변화의 원인이라는 결론은 낼 수 없습니다.</p>'}if(!hits.length){h+='<p class="warn">질문과 직접 일치하는 제목 근거가 없습니다. 특정 사건·원인·전망 판단 보류.</p>'}else{let st=hits.filter(r=>r.sentiment),mean=st.length?st.reduce((sum,r)=>sum+r.sentiment.score,0)/st.length:null;h+='<p>관련 뉴스 '+hits.length+'건, '+new Set(hits.map(x=>x.domain)).size+'개 발행 도메인. 분석 가능 '+st.length+'건의 제목 평균 감성 '+fmt(mean,3)+' (-1~+1). 이는 조회된 표본만의 요약입니다.</p>'+hits.map(article).join('')} $('answer').innerHTML=h}
const opts=Object.keys(S).map(k=>'<option value="'+esc(k)+'">'+esc(k+' · '+S[k].name)+'</option>').join('');for(const id of ['symbol','newsSymbol','left','right'])$(id).innerHTML+=opts;$('right').value='AAPL';const cmp=()=>{$('compare').innerHTML=compare([...new Set([$('left').value,$('right').value])])};$('left').onchange=cmp;$('right').onchange=cmp;cmp();$('ask').onsubmit=e=>{e.preventDefault();answer($('q').value.trim())};document.querySelectorAll('[data-query]').forEach(b=>b.onclick=()=>{$('q').value=b.dataset.query;answer(b.dataset.query)});const browse=()=>{const k=$('newsSymbol').value,q=$('keyword').value;const r=retrieval(q,k==='all'?[]:[k],20);$('results').innerHTML='<p>'+r.length+'개 관련 결과 (최대 20개)</p>'+(r.map(article).join('')||'<p>검색 근거 없음.</p>')};$('find').onclick=browse;$('newsSymbol').onchange=browse;browse();function report(period){$('report').textContent=D.reports[period];$('download').href='research-'+period+'.txt'}$('daily').onclick=()=>report('daily');$('weekly').onclick=()=>report('weekly');report('daily');let scored=A.filter(r=>r.sentiment).length;let metrics=[['검색 뉴스',A.length+'건'],['감성 분석',scored+'건'],['발행 도메인',new Set(A.map(x=>x.domain)).size+'개'],['비교 종목',Object.keys(S).length+'개']];$('summary').innerHTML=metrics.map(([k,v])=>'<div class="card"><span class="muted">'+esc(k)+'</span><strong>'+esc(v)+'</strong></div>').join('');$('status').innerHTML='<p>배치 UTC '+esc(D.generated_at)+' · 뉴스 수집 UTC '+esc(D.news.attempted_at)+' · '+esc(D.news.collection)+'</p>'+Object.entries(D.news.states).map(([k,v])=>'<p>'+esc(k)+' · '+esc(v.status)+' · '+esc(v.provider)+' · '+esc(v.new??v.error??'—')+'</p>').join('');
</script></body></html>'''

def run(out):
    news=load(WORK);news['articles']=corroborate(news['articles']);stocks,periods=integrate(out,news);data=dict(schema=SCHEMA,generated_at=now().isoformat(),news=news,stocks=stocks,periods=periods);data['reports']={p:report(data,p) for p in ('daily','weekly')};dump(out/'research-agent.json',data)
    (out/'research-agent.html').write_text(HTML.replace('__DATA__',json.dumps(data,ensure_ascii=False,allow_nan=False).replace('<','\\u003c')),encoding='utf-8')
    for p,r in data['reports'].items():(out/('research-'+p+'.txt')).write_text(r,encoding='utf-8')
    for name in ('index.html','platform.html','supervision.html','mlops.html','registry.html','optimization.html','news.html'):
        f=out/name
        if f.exists():
            txt=f.read_text(encoding='utf-8');link='<a href="research-agent.html">AI 리서치</a>'
            if 'href="research-agent.html"' not in txt:f.write_text(txt.replace('</nav>',link+'</nav>',1) if '</nav>' in txt else txt.replace('</body>',link+'</body>',1),encoding='utf-8')
    print('Sprint26 summary',json.dumps(dict(articles=len(news['articles']),scored=sum(r['sentiment'] is not None for r in news['articles']),publishers=len({r['domain'] for r in news['articles']}),related=sum(bool(r['related_sources']) for r in news['articles']),stocks={k:dict(daily=v['daily'],weekly=v['weekly'],shap=bool(v['shap'])) for k,v in stocks.items()},periods=periods),ensure_ascii=False),flush=True)

def test():
    stamp=dt.datetime(2026,1,3,12,tzinfo=UTC);xml=b'<rss><channel><item><title>NVIDIA reports earnings gains - News</title><link>https://news.google.com/rss/articles/abc</link><pubDate>Sat, 03 Jan 2026 10:00:00 GMT</pubDate><source url="https://news.example.com">News</source></item><item><title>unrelated company</title><link>https://news.google.com/rss/articles/xyz</link><pubDate>Sat, 03 Jan 2026 10:00:00 GMT</pubDate><source url="https://example.com">Other</source></item></channel></rss>';a,n=parse(xml,'NVDA',stamp,'Google RSS');assert len(a)==1 and n==1 and a[0]['sentiment'] is None and not domain('javascript:alert(1)') and not domain('https://a@evil.com') and stats(a)['mean'] is None
    b=dict(a[0],id='other',domain='other.example.com');assert corroborate([a[0],b])[0]['related_sources']==['other'];assert corroborate([a[0]])[0]['related_sources']==[]
    print('Sprint26 headline relevance, provenance URL, no-score fabrication and independent-domain similarity checks passed',flush=True)
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('mode',choices=['test','collect','run']);p.add_argument('--out',default='site');a=p.parse_args();out=Path(a.out);test() if a.mode=='test' else collect(out) if a.mode=='collect' else run(out)
