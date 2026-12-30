"""Sprint36 follow-up: independently publish bounded news observations and reuse existing stock panels."""
import argparse, datetime as dt, json, math, re, subprocess, tempfile
from pathlib import Path
import sentiment_news as sn

SCHEMA='signalboard-news-fast-v1'
def load(p):
    try:return json.loads(p.read_text(encoding='utf8'))
    except (OSError,ValueError):return {}

def build_snapshot(live, scores, previous):
    old={(x['ticker'],x['language'],x['id']):x for x in previous.get('articles',[])}
    by={(x['language'],x['id']):x for x in scores['articles']}
    articles=[];seen=set();feeds=[];attempt=live['attempted_at']
    for f in live['feeds']:
        feeds.append({k:f.get(k) for k in ('ticker','language','status','error','batch_id','batches_read','observed_count')})
        for x in f['articles']:
            key=(f['ticker'],x['language'],x['id'])
            if key in seen:continue
            seen.add(key);last=old.get(key,{})
            a={**x,'ticker':key[0],'collected_at':last.get('collected_at') or attempt,'collection_origin':'fast pipeline first observation','published_at':None,'headline':None,'issue':None,'relevance':'indexed sample; not verified','sentiment':by.get(key[1:],{'status':'unavailable'})}
            articles.append(a)
    complete=all(f['status']=='ok' for f in feeds)
    # Keep the last known rows on total or partial source failure; no fake scores.
    if not complete:
        articles.extend(x for k,x in old.items() if k not in seen)
    articles.sort(key=lambda r:r['seen_at'],reverse=True)
    return {'schema':SCHEMA,'source':'GDELT GKG 2.1','attempted_at':attempt,'last_success_at':attempt if complete else previous.get('last_success_at'),'status':'ok' if complete else 'stale' if articles else 'unavailable','feeds':feeds,'articles':articles[:320],'new_observations':sum((x['ticker'],x['language'],x['id']) not in old for x in articles),'new_scored':sum(v['new_scored'] for v in scores['models'].values()),'scope':'Observed news index; no publisher headlines, publication times or unverified issues; no changes to daily forecasts.'}

def fast(out):
    out=Path(out);out.mkdir(parents=True,exist_ok=True)
    prior=load(out/'live.json'); scoreprior=load(out/'sentiment.json'); previous=load(out/'news-live.json')
    # Start from the last published Pages snapshot if the independent branch is empty.
    if not prior:prior=sn.get_prior(sn.bulk.OLD)
    if not scoreprior:scoreprior=sn.get_prior(sn.OLD)
    if any(x.get('status')=='unavailable' for x in scoreprior.get('models',{}).values()):
        prior.pop('scope_id',None)  # bounded retry for titles that could not be scored
    live,titles=sn.collect_with_titles(prior)
    old=sn.reuse(scoreprior)
    new_titles={k:v for k,v in titles.items() if k not in old}
    scores=sn.analyze(live,new_titles,scoreprior)
    snap=build_snapshot(live,scores,previous)
    for name,data in [('live.json',live),('sentiment.json',scores),('news-live.json',snap)]:sn.write_json(out/name,data)
    print(json.dumps({k:v for k,v in snap.items() if k!='articles'},ensure_ascii=False))

JS=r'''<script id="sb36-followup-script">(()=>{'use strict';
const $=(s,r=document)=>r.querySelector(s),mk=(tag,text,cls)=>{let x=document.createElement(tag);if(text!==undefined)x.textContent=text;if(cls)x.className=cls;return x},path=location.pathname.split('/').pop()||'index.html',main=$('main');if(!main)return;
const raw='https://raw.githubusercontent.com/sunghyunkimm/signalboard-demo/news-live/news-live.json',fmt=x=>{if(!x)return '미확인';let d=new Date(x);return Number.isNaN(+d)?'미확인':d.toLocaleString('ko-KR',{timeZone:'Asia/Seoul'})+' KST'};
let newsData=null,fetching=false,platformData=null; const boxes=[];
async function platform(){if(platformData)return platformData;const r=await fetch('platform.json',{cache:'no-cache',signal:AbortSignal.timeout(15000)});if(!r.ok)throw Error('HTTP '+r.status);const d=await r.json();if(d.schema!=='signalboard-platform-v1'||!Array.isArray(d.assets))throw Error('schema');platformData=d;return d}
function quality(q){return ({ok:'정상',ready:'정상',stale:'갱신 지연',unavailable:'수집 실패',missing:'데이터 부족'})[q]||q||'미확인'}
function riskHome(box){const panel=mk('section',undefined,'panel sb36-fast-news'),body=mk('div');panel.append(mk('h2','종목별 위험 신호'),mk('p','기존 일봉 모델의 발행 기록이며 최신 뉴스로 즉시 재계산하지 않습니다.'),body);body.textContent='공개 위험 분석 데이터 읽는 중…';box.after(panel);platform().then(d=>{body.replaceChildren(mk('p','분석 데이터 생성 '+fmt(d.generated_at)));let all=d.assets.slice().sort((a,b)=>Number(b.prediction?.alert===true)-Number(a.prediction?.alert===true));for(const a of all.slice(0,6)){let p=a.prediction,r=mk('article',undefined,'sb36-news-row');r.append(link('marketwide.html?ticker='+encodeURIComponent(a.ticker),a.name+' ('+a.ticker+')'),mk('p','가격 '+quality(a.quality)+' · 거래일 '+(a.latest_price||'미수집')));r.append(mk('p',p&&Number.isFinite(p.score)&&p.issued_at?(p.alert?'경보':'기준 미만')+' · '+p.model+' · 점수 '+p.score.toFixed(3)+' · 발행 '+fmt(p.issued_at)+' · 기준일 '+p.date:'예측 발행 보류'));body.append(r)}}).catch(()=>body.textContent='위험 데이터 읽기 실패 · 판단 보류')}
function link(url,label){const a=mk('a',label);a.href=url;return a}
function renderNews(b){const d=newsData,t=b.ticker?.();b.rows.replaceChildren();if(!d){b.status.textContent='경량 뉴스 데이터를 아직 읽지 못했습니다. 기존 분석은 유지됩니다.';return}const elapsed=(Date.now()-Date.parse(d.attempted_at))/6e4,delay=!(elapsed>=0&&elapsed<=20);b.status.textContent=(d.status==='ok'?(delay?'갱신 지연':'정상 수집'):d.status==='stale'?'수집 실패 · 마지막 정상 데이터 유지':'수집 실패 · 데이터 없음')+' | 수집 시도 '+fmt(d.attempted_at)+' | 마지막 정상 '+fmt(d.last_success_at)+' | 새 관측 '+d.new_observations+'건 · 신규 분석 '+d.new_scored+'건';let rows=d.articles.filter(a=>!t||a.ticker===t);if(!rows.length){b.rows.append(mk('p','이 종목의 최신 뉴스 표본이 없거나 경량 수집 범위 밖입니다. 판단 보류.'));return}for(const a of rows.slice(0,b.limit||12)){const item=mk('article',undefined,'sb36-news-row'),heading=mk('b',a.headline||'기사 제목 미공개 · '+a.domain);item.append(heading,mk('p',a.ticker+' · '+a.language+' | 발행 '+fmt(a.published_at)+' | 관측 '+fmt(a.seen_at)+' | 첫 경량 수집 '+fmt(a.collected_at)));const s=a.sentiment||{};item.append(mk('p',s.status==='scored'?'제목 감성: '+s.label+' ('+Number(s.score).toFixed(3)+') · 종목 관련성 및 핵심 이슈 미검증, 판단 보류':'감성 및 핵심 이슈 판단 보류'));try{const u=new URL(a.url);if(['https:','http:'].includes(u.protocol)){let l=link(u.href,'원문 보기');l.target='_blank';l.rel='noopener noreferrer';item.append(l)}}catch(e){}b.rows.append(item)}}
async function refreshNews(){if(fetching)return;fetching=true;for(const b of boxes){b.button.disabled=true;b.status.textContent='공개 뉴스 JSON 재조회 중…'}try{const r=await fetch(raw,{cache:'no-store',signal:AbortSignal.timeout(15000)});if(!r.ok)throw Error('HTTP '+r.status);const d=await r.json();if(d.schema!=='signalboard-news-fast-v1'||!Array.isArray(d.articles)||!Number.isFinite(Date.parse(d.attempted_at)))throw Error('schema');newsData=d;for(const b of boxes)renderNews(b)}catch(e){for(const b of boxes){renderNews(b);b.status.textContent='재조회 실패 · '+b.status.textContent}}finally{fetching=false;for(const b of boxes)b.button.disabled=false}}
function newsBox(ticker,limit){const box=mk('section',undefined,'panel sb36-fast-news'),h=mk('h2','최신 뉴스 관측'),status=mk('p','뉴스 데이터 로딩 중…'),button=mk('button','공개 뉴스 JSON 다시 읽기'),rows=mk('div');status.setAttribute('role','status');button.type='button';button.onclick=refreshNews;box.append(h,status,button,mk('p','5분 예약 목표 · 제공처 갱신 및 스케줄 지연 가능. 발행 시각과 관측 시각을 구분하며 일봉 AI 예측 점수와 별개입니다.'),rows);boxes.push({ticker,limit,button,status,rows});return box}
if(path==='index.html'||path==='news.html'){const box=newsBox(null,path==='index.html'?5:20);const h=$('h1',main);if(h)h.after(box);else main.prepend(box);if(path==='index.html'){let l=mk('p');l.append(link('marketwide.html','종목별 위험 신호 및 데이터 상태 확인'));box.append(l);riskHome(box)}}
if(path==='marketwide.html'){const sel=$('#ticker'),control=sel?.closest('section');if(sel&&control){const input=mk('input');input.type='search';input.placeholder='종목명 또는 티커 검색';input.setAttribute('aria-label','종목명 또는 티커 검색');let originals=[...sel.options].map(o=>({o,text:o.textContent,value:o.value}));const aliases={NVDA:'엔비디아 NVIDIA',AAPL:'애플 Apple',MSFT:'마이크로소프트 Microsoft',AMD:'AMD',SPX:'S&P500 S&P 500',IXIC:'나스닥 Nasdaq'};let status=mk('p',''),tabs=mk('div',undefined,'sb36-detail-tabs'),extra=mk('section',undefined,'panel'),active='개요',serial=0;status.setAttribute('role','status');control.insertBefore(input,sel);control.append(status,tabs);control.after(extra);let news=newsBox(()=>sel.value,15);extra.after(news);const buttons=['개요','최신 뉴스','감성·이슈','재무제표','AI 위험 예측','SHAP 근거','백테스트'];function tab(t){active=t;draw()}for(const t of buttons){let b=mk('button',t);b.type='button';b.onclick=()=>tab(t);tabs.append(b)}
function frame(file,t){const i=mk('iframe');i.title=t;i.src=file;i.loading='lazy';i.style.cssText='width:100%;height:760px;border:1px solid #dbe4ec;border-radius:8px';extra.append(i,link(file,'원래 상세 페이지 열기'))}
const companies={NVDA:'NVIDIA',AAPL:'Apple',MSFT:'Microsoft',AMD:'AMD','005930':'삼성전자','000660':'SK하이닉스'};let multi=null,financial=null;
async function page(file){const r=await fetch(file,{cache:'no-cache',signal:AbortSignal.timeout(15000)});if(!r.ok)throw Error('HTTP '+r.status);return new DOMParser().parseFromString(await r.text(),'text/html')}
function panelMatch(e,t){let h=e.querySelector('h2')?.textContent||'';if(t==='개요')return !/뉴스 감성|실제 발행|과거 복원|백테스트/.test(h);if(t==='감성·이슈')return /뉴스 감성/.test(h);if(t==='AI 위험 예측')return /실제 발행 AI 예측|과거 복원/.test(h);if(t==='백테스트')return /백테스트|실제 발행 Baseline|실제 발행 가격/.test(h);return false}
async function draw(){const n=++serial,v=sel.value;for(const b of tabs.children)b.setAttribute('aria-pressed',String(b.textContent===active));status.textContent='선택: '+(sel.selectedOptions[0]?.textContent||v)+' · 일봉 연구 결과 (최신 뉴스와 구분)';extra.replaceChildren();extra.hidden=true;news.hidden=active!=='최신 뉴스'&&active!=='감성·이슈';for(const sec of document.querySelectorAll('section[data-ticker]')){sec.hidden=sec.dataset.ticker!==v;for(const ch of sec.children)ch.hidden=!panelMatch(ch,active)}const local=[...document.querySelectorAll('section[data-ticker]')].find(e=>e.dataset.ticker===v);if(active==='최신 뉴스'){boxes.filter(b=>b.ticker).forEach(renderNews);return}if(active==='감성·이슈')boxes.filter(b=>b.ticker).forEach(renderNews);if(active==='재무제표'){extra.hidden=false;extra.append(mk('h2','재무제표 · 검증된 기존 공시'));if(!companies[v]){extra.append(mk('p','해당 자산의 재무제표 데이터 없음. 판단 보류.'));return}try{financial=financial||await page('fundamentals32.html');if(n!==serial)return;let table=financial.querySelector('table'),row=[...(table?.rows||[])].find(r=>r.cells[0]?.textContent.trim()===companies[v]);if(!row)throw Error('no filing');let t=mk('table');t.append(table.rows[0].cloneNode(true),row.cloneNode(true));extra.append(t,link('fundamentals32.html','재무 데이터 출처 · 상세 보기'))}catch(e){if(n===serial)extra.append(mk('p','재무 자료 미확인 · 판단 보류'))}return}if(active==='SHAP 근거'){extra.hidden=false;extra.append(mk('h2','SHAP 예측 근거'));try{const d=await platform();if(n!==serial)return;const a=d.assets.find(x=>x.ticker===v),local=a?.shap_local;if(local&&a.prediction&&local.date===a.prediction.date&&Array.isArray(local.factors)){extra.append(mk('p','실제 발행 예측 기준일 '+local.date+' · 발행 '+fmt(a.prediction.issued_at)+' · '+a.prediction.model));let t=mk('table'),head=mk('tr');for(const x of ['피처','값','SHAP (logit)'])head.append(mk('th',x));t.append(head);for(const f of local.factors){let row=mk('tr');for(const x of [f.feature,Number.isFinite(f.value)?f.value.toFixed(3):'—',Number.isFinite(f.shap)?f.shap.toFixed(3):'—'])row.append(mk('td',x));t.append(row)}extra.append(t,mk('p','모델 raw logit의 기여도이며 원인·투자 추천이 아닙니다.'))}else extra.append(mk('p','동일 종목·동일 발행일의 검증된 개별 SHAP 자료 부족 · 판단 보류'));extra.append(link('platform.html','원본 통합 리스크 및 검증 근거'));if(v==='NVDA')extra.append(mk('p'),link('explain.html','NVDA 과거 연구 및 SHAP 상세'))}catch(e){if(n===serial)extra.append(mk('p','SHAP 데이터 조회 실패 · 판단 보류'))}return}
if(v==='NVDA'&&active!=='개요'){extra.hidden=false;frame({'감성·이슈':'news.html','AI 위험 예측':'risk.html','백테스트':'backtest.html'}[active],v+' '+active);return}if(['AAPL','MSFT','AMD'].includes(v)){try{multi=multi||await page('multi.html');if(n!==serial)return;let sec=[...multi.querySelectorAll('section[data-ticker]')].find(s=>s.dataset.ticker===v);if(!sec)throw Error('missing');extra.hidden=false;for(const ch of sec.children)if(panelMatch(ch,active)){let clone=ch.cloneNode(true);clone.hidden=false;for(const script of clone.querySelectorAll('script'))script.remove();extra.append(clone)}}catch(e){if(n===serial){extra.hidden=false;extra.append(mk('p','상세 데이터 재조회 실패 · 기존 링크 사용'),link('multi.html?ticker='+encodeURIComponent(v),'기존 종목 상세'))}}}else if(!local||![...local.children].some(ch=>!ch.hidden)){extra.hidden=false;extra.append(mk('p','해당 항목의 검증 결과 없음 · 판단 보류'))}}
input.addEventListener('input',()=>{let q=input.value.trim().toLowerCase(),matches=originals.filter(x=>(x.text+' '+x.value+' '+(aliases[x.value]||'')).toLowerCase().includes(q));for(const x of originals)x.o.hidden=!matches.includes(x);if(matches.length&&!matches.some(x=>x.value===sel.value)){sel.value=matches[0].value;sel.dispatchEvent(new Event('change',{bubbles:true}))}if(!matches.length)status.textContent='검색 결과 없음 · 현재 선택 유지'});sel.addEventListener('change',()=>{history.replaceState(null,'','?ticker='+encodeURIComponent(sel.value));draw()});draw()}}
if(boxes.length){refreshNews();setInterval(()=>{if(!document.hidden)refreshNews()},300000)}
})();</script>'''
STYLE='''<style id="sb36-followup-style">.sb36-fast-news{margin:18px 0;padding:18px;background:#fff;border:1px solid #dbe4ec;border-radius:8px}.sb36-news-row{padding:12px 0;border-bottom:1px solid #dbe4ec;overflow-wrap:anywhere}.sb36-news-row p{margin:4px 0;color:#526679;font-size:13px}.sb36-detail-tabs{display:flex;flex-wrap:wrap;gap:8px;margin:12px 0}.sb36-detail-tabs button[aria-pressed="true"]{background:#176a89;color:white}.sb36-detail-tabs button{cursor:pointer;border:1px solid #dbe4ec;border-radius:6px;padding:8px 12px}.sb36-fast-news button{margin:8px 0}.sb36-fast-news[hidden],main section[hidden],main section[data-ticker]>[hidden]{display:none!important}input[type=search]{margin-right:8px;max-width:100%;padding:8px;border:1px solid #dbe4ec;border-radius:6px}</style>'''
def apply(out):
    for name in ('index.html','marketwide.html','news.html'):
        p=Path(out)/name;s=p.read_text(encoding='utf8')
        # Grant only the exact host needed for public news metadata; preserve all other CSP restrictions.
        s=s.replace("connect-src 'self';","connect-src 'self' https://raw.githubusercontent.com;")
        if name=='index.html':
            s=s.replace(' https://s3.tradingview.com','').replace('frame-src https://*.tradingview.com',"frame-src 'none'").replace(' https://*.tradingview.com','')
        if 'sb36-followup-script' in s:
            s,n=re.subn(r'<script id="sb36-followup-script">.*?</script>',lambda _:JS,s,count=1,flags=re.S);assert n==1
        else:
            at=s.lower().rfind('</body>');at=len(s) if at<0 else at
            s=s[:at]+STYLE+JS+s[at:]
        # Promote the existing 20-asset selector to the stock category entry without adding a new page.
        p.write_text(s,encoding='utf8')
    import sprint36 as ui
    entry=next(x for x in ui.GROUPS[0][1] if x[0]=='marketwide.html')
    ui.GROUPS[0][1].remove(entry);ui.GROUPS[1][1].insert(0,('marketwide.html','종목 검색·상세'));ui.PAGES['marketwide.html']=1
    for p in Path(out).glob('*.html'):
        s=p.read_text(encoding='utf8');s,n=re.subn(r'<header class="sb36-shell"[^>]*>.*?</header>',lambda _:ui.header(p.name),s,count=1,flags=re.S)
        assert n==1,p.name
        ui.validate(s,p.name);p.write_text(s,encoding='utf8')
    print('Existing stock and news pages enhanced; no research JSON changed')

def test():
    live={'attempted_at':'2026-12-31T00:00:00+00:00','feeds':[{'ticker':'NVDA','language':'English','status':'ok','articles':[{'id':'a','language':'English','url':'https://example.com/a','domain':'example.com','seen_at':'2026-12-31T00:00:00+00:00'}]}]}
    scores={'articles':[],'models':{}}
    first=build_snapshot(live,scores,{})
    assert first['new_observations']==1 and first['articles'][0]['published_at'] is None
    live['attempted_at']='2026-12-31T00:05:00+00:00';live['feeds'][0]['status']='unavailable';live['feeds'][0]['articles']=[]
    stale=build_snapshot(live,scores,first);assert stale['status']=='stale' and len(stale['articles'])==1 and stale['last_success_at']==first['last_success_at'] and stale['new_observations']==0
    with tempfile.TemporaryDirectory() as tmp:
        p=Path(tmp)/'test.js';p.write_text(re.search(r'<script[^>]*>(.*)</script>',JS,re.S)[1]);subprocess.run(['node','--check',str(p)],check=True)
    print('Follow-up: missing data, failure retention, no invented dates and JavaScript syntax passed')
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('command',choices=['test','fast','apply']);p.add_argument('--out',default='site');a=p.parse_args();test() if a.command=='test' else fast(a.out) if a.command=='fast' else apply(a.out)
