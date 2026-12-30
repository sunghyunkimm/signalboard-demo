"""Sprint 31: deterministic multi-step research, SEC XBRL, bilingual quality tests."""
import argparse, datetime as dt, json, math, os, pathlib, re, subprocess, time
from urllib.request import Request,urlopen
from urllib.error import HTTPError
import sprint29 as base
import sprint30
CIKS={'NVDA':1045810,'AAPL':320193,'MSFT':789019,'AMD':2488}
NAMES={'NVDA':'NVIDIA','AAPL':'Apple','MSFT':'Microsoft','AMD':'AMD','005930.KS':'삼성전자','000660.KS':'SK하이닉스'}
TAGS={'revenue':['RevenueFromContractWithCustomerExcludingAssessedTax','SalesRevenueNet','Revenues'],'net':['NetIncomeLoss','ProfitLoss'],'operating':['OperatingIncomeLoss'],'assets':['Assets'],'liabilities':['Liabilities'],'equity':['StockholdersEquity'],'cash':['CashAndCashEquivalentsAtCarryingValue'],'operating_cash':['NetCashProvidedByUsedInOperatingActivities']}
POINT={'assets','liabilities','equity','cash'}
CACHE=pathlib.Path('.fundamentals31.json')

def day(s):return dt.date.fromisoformat(s)
def read(p):return json.loads(pathlib.Path(p).read_text(encoding='utf8'))
def write(p,x):base.write(p,x)
def filing_url(cik,acc):
    if not re.fullmatch(r'\d{10}-\d{2}-\d{6}',acc):return None
    return f'https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace("-","")}/{acc}-index.htm'

def records(facts,key,cik,period,asof):
    out=[]; form='10-K' if period=='annual' else '10-Q'
    for tag in TAGS[key]:
        for r in facts.get(tag,{}).get('units',{}).get('USD',[]):
            try:
                end=day(r['end']); filed=day(r['filed']); v=r['val']; url=filing_url(cik,r['accn'])
                if not url or not isinstance(v,(int,float)) or isinstance(v,bool) or not math.isfinite(v) or filed>asof or end>filed or r['form'] not in (form,form+'/A'):continue
                if key in POINT:
                    if r.get('start'):continue
                else:
                    start=day(r['start']); duration=(end-start).days+1
                    if not (330<=duration<=400 if period=='annual' else 70<=duration<=110):continue
                out.append(dict(value=v,unit='USD',tag=tag,start=r.get('start'),end=r['end'],filed=r['filed'],form=r['form'],accession=r['accn'],url=url))
            except (KeyError,TypeError,ValueError,OverflowError):continue
    return sorted(out,key=lambda x:(x['end'],x['filed'],-TAGS[key].index(x['tag'])),reverse=True)

def extract(data,cik,asof):
    facts=data.get('facts',{}).get('us-gaap',{}); result={}
    for period in ('annual','quarter'):
        revenue=records(facts,'revenue',cik,period,asof); anchor=revenue[0] if revenue else None; metrics={}
        if anchor:
            for key in TAGS:
                same=[r for r in records(facts,key,cik,period,asof) if r['end']==anchor['end'] and (key in POINT or r['start']==anchor['start'])]
                if not same:continue
                metrics[key]=same[0]
            prior=[r for r in revenue[1:] if r['tag']==anchor['tag'] and 330<=(day(anchor['end'])-day(r['end'])).days<=400 and r['value']>0]
            if prior:
                old=prior[0];metrics['growth']=dict(value=100*(anchor['value']/old['value']-1),unit='%',end=anchor['end'],start=anchor['start'],filed=max(anchor['filed'],old['filed']),url=anchor['url'],inputs=[anchor,old],formula='(현재 매출 / 전년 동기 매출 - 1) × 100')
            for key,a,b in [('margin','net','revenue'),('op_margin','operating','revenue'),('leverage','liabilities','equity')]:
                x=metrics.get(a);y=metrics.get(b)
                if x and y and y['value']>0:
                    metrics[key]=dict(value=100*x['value']/y['value'],unit='%',end=anchor['end'],start=anchor['start'],filed=max(x['filed'],y['filed']),url=x['url'],inputs=[x,y],formula=f'{a} / {b} × 100')
        result[period]=dict(end=anchor['end'] if anchor else None,start=anchor['start'] if anchor else None,metrics=metrics)
    return result

def collect():
    now=dt.datetime.now(dt.timezone.utc); old={}
    try:old=read(CACHE)
    except (OSError,ValueError):pass
    results={}; blocked=False
    for sym,cik in CIKS.items():
        prev=old.get(sym,{}); checked=prev.get('checked_at'); pause=prev.get('retry_at')
        if (pause and now<dt.datetime.fromisoformat(pause)) or (checked and now-dt.datetime.fromisoformat(checked)<dt.timedelta(hours=12)):
            results[sym]=prev;continue
        endpoint=f'https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010}.json'
        if blocked:
            results[sym]=dict(prev,status='deferred_after_rate_limit',source=endpoint,checked_at=now.isoformat(),retry_at=(now+dt.timedelta(hours=24)).isoformat());continue
        try:
            req=Request(endpoint,headers={'User-Agent':os.getenv('SEC_USER_AGENT','SignalBoard academic research https://github.com/sunghyunkimm/signalboard-demo'),'Accept':'application/json','Accept-Encoding':'identity'})
            with urlopen(req,timeout=15) as resp:
                if resp.geturl()!=endpoint:raise ValueError('unexpected redirect')
                blob=resp.read(18_000_001)
            if len(blob)>18_000_000:raise ValueError('oversize response')
            payload=json.loads(blob);assert int(payload['cik'])==cik
            periods=extract(payload,cik,now.date());assert any(p['metrics'] for p in periods.values())
            results[sym]=dict(status='ok',checked_at=now.isoformat(),data_at=now.isoformat(),source=endpoint,name=NAMES[sym],periods=periods)
        except Exception as e:
            code=e.code if isinstance(e,HTTPError) else None;blocked=code in (403,429)
            results[sym]=dict(prev,status='stale' if prev.get('periods') else 'unavailable',error='HTTP '+str(code) if code else type(e).__name__,source=endpoint,checked_at=now.isoformat(),retry_at=(now+dt.timedelta(hours=24)).isoformat() if blocked else None)
        time.sleep(.35)
    write(CACHE,results);return results

def test():
    a='0000320193-25-000001'; sample={'facts':{'us-gaap':{}}}
    def add(tag,value,start,end,filed,form='10-K'):
        r=dict(val=value,end=end,filed=filed,form=form,accn=a)
        if start:r['start']=start
        sample['facts']['us-gaap'].setdefault(tag,{'units':{'USD':[]}})['units']['USD'].append(r)
    add(TAGS['revenue'][0],120,'2024-10-01','2025-09-30','2025-11-01');add(TAGS['revenue'][0],100,'2023-10-01','2024-09-30','2024-11-01');add('NetIncomeLoss',24,'2024-10-01','2025-09-30','2025-11-01');add('Assets',200,None,'2025-09-30','2025-11-01');add('Assets',999,None,'2026-09-30','2026-11-01');add(TAGS['revenue'][0],40,'2025-10-01','2025-12-31','2026-02-01','10-Q');add(TAGS['revenue'][0],99,'2025-01-01','2025-09-30','2025-11-01','10-Q')
    r=extract(sample,320193,day('2026-03-01'));m=r['annual']['metrics'];assert m['revenue']['value']==120 and abs(m['growth']['value']-20)<1e-8 and m['margin']['value']==20 and m['assets']['value']==200 and r['quarter']['metrics']['revenue']['value']==40
    assert filing_url(320193,'invalid') is None and not records({},'assets',320193,'annual',day('2026-03-01'))
    print('Sprint31 SEC fixture tests passed: period isolation, YoY, margin, look-ahead exclusion, filing links')

def build(out):
    out=pathlib.Path(out);funds=collect();d=read(out/'rag30.json');stocks=d.get('stocks',[])
    if isinstance(stocks,dict):stocks=[dict(v,symbol=k) for k,v in stocks.items()]
    data=dict(generated_at=base.now(),market_at=d.get('source_at'),fundamentals=funds,stocks=stocks,verified_news=[x for x in d.get('live',[]) if x.get('accepted')],names=NAMES,scope='US SEC 4 companies; KR market data only, no DART statements; no forecasts or buy/sell advice')
    p=out/'research31.json';write(p,data);js=out/'research31.js';js.write_text(ENGINE,encoding='utf8');subprocess.run(['node','--check',str(js)],check=True);subprocess.run(['node',str(js),'--test'],check=True);quality=json.loads(subprocess.check_output(['node',str(js),'--eval',str(p)],text=True));data['quality']=quality;write(p,data);(out/'research31.html').write_text(HTML,encoding='utf8')
    for f in ('index.html','research-agent.html','rag30.html','rag29.html'):sprint30.link(out/f,'research31.html','복합 금융 리서치 · Sprint 31 →')
    print('Sprint31',json.dumps(dict(filings={k:v['status'] for k,v in funds.items()},quality=quality['summary']),ensure_ascii=False),flush=True)

ENGINE=r'''const ALIASES={NVDA:/\bnvda\b|nvidia|엔비디아/i,AAPL:/\baapl\b|\bapple\b|애플/i,MSFT:/\bmsft\b|microsoft|마이크로소프트/i,AMD:/\bamd\b|에이엠디/i,'005930.KS':/005930|삼성전자|samsung/i,'000660.KS':/000660|sk\s*하이닉스|sk\s*hynix/i};
const METRICS={revenue:/매출|revenue|sales/i,net:/순이익|net income|net profit/i,operating:/영업이익|operating income/i,assets:/자산|assets/i,liabilities:/총부채|부채|liabilities/i,equity:/자본|equity/i,cash:/현금|cash/i,operating_cash:/영업현금흐름|operating cash flow/i,growth:/성장률|증가율|yoy|growth/i,margin:/순이익률|net margin/i,op_margin:/영업이익률|operating margin/i,leverage:/부채비율|leverage|liabilities.to.equity/i,risk:/위험|리스크|risk/i,sentiment:/감성|sentiment/i,price:/주가|수익률|price|return/i,news:/뉴스|news/i};
const LABEL={revenue:'매출',net:'순이익',operating:'영업이익',assets:'총자산',liabilities:'총부채',equity:'자본',cash:'현금 및 현금성자산',operating_cash:'영업활동 현금흐름',growth:'전년 동기 매출 성장률',margin:'순이익률',op_margin:'영업이익률',leverage:'총부채/자본',risk:'모델 위험 점수',sentiment:'뉴스 평균 감성',price:'일간 주가 변동',news:'검증된 뉴스 답변'};
function plan(q){let symbols=Object.keys(ALIASES).filter(k=>ALIASES[k].test(q));let metrics=Object.keys(METRICS).filter(k=>METRICS[k].test(q));if(metrics.includes('margin')&&!/순이익(?!률)|net income|net profit/i.test(q))metrics=metrics.filter(k=>k!=='net');if(metrics.includes('op_margin')&&!/영업이익(?!률)|operating income/i.test(q))metrics=metrics.filter(k=>k!=='operating');if(metrics.includes('leverage')&&!/부채(?!비율)|liabilities/i.test(q))metrics=metrics.filter(k=>k!=='liabilities');if(metrics.includes('operating_cash')&&!/현금(?!흐름)|cash(?! flow)/i.test(q.replace(/영업현금흐름|operating cash flow/gi,'')))metrics=metrics.filter(k=>k!=='cash');if(!metrics.length&&/실적|재무제표|earnings|financial statements/i.test(q))metrics=['revenue','net','growth','margin'];let period=/분기|quarter|10-q/i.test(q)?'quarter':'annual';let unsupported=/목표주가|매수|매도|추천|미래|예측|target price|buy|sell|forecast|future|\b20\d{2}\b/i.test(q);return {symbols,metrics,period,unsupported,tasks:symbols.flatMap(symbol=>metrics.map(metric=>({symbol,metric,period})))};}
function solve(q,d){const p=plan(q),rows=[];if(p.unsupported||!p.tasks.length)return {plan:p,rows,verdict:'abstain',reason:'지원 범위 밖 또는 구체적 기업·지표 부족'};for(const t of p.tasks){let f=d.fundamentals[t.symbol],s=d.stocks.find(x=>x.symbol===t.symbol),m=f?.periods?.[t.period]?.metrics?.[t.metric];let row={...t,status:'missing',label:LABEL[t.metric],value:null,sources:[]};if(m&&Number.isFinite(m.value)&&m.url){Object.assign(row,{status:f.status==='ok'?'verified':'stale',value:m.value,unit:m.unit,end:m.end,filed:m.filed,formula:m.formula,sources:[...new Set((m.inputs||[m]).map(x=>x.url))],tag:m.tag});}else if(['risk','price','sentiment'].includes(t.metric)){let v=t.metric==='risk'?s?.forecast?.score:t.metric==='price'?s?.price?.day:s?.news?.mean;if(Number.isFinite(v))Object.assign(row,{status:'snapshot',value:v,unit:'원본 단위',end:s?.price?.date||d.market_at, sources:['rag30.html'],note:'모델/수집 스냅샷, 실제 결과나 공시 아님'});}else if(t.metric==='news'){let x=d.verified_news.find(x=>x.symbol===t.symbol&&x.answer&&x.citations?.length);if(x)Object.assign(row,{status:'body_nli_candidate',value:x.answer,unit:'',end:x.citations[0].published,sources:x.citations.map(c=>c.url),note:'Sprint30에서 승인된 관련 기업 뉴스 답변; 임의 세부 뉴스 질문에 대한 검증은 아님'});}rows.push(row);}let ok=rows.filter(r=>r.status!=='missing');return {plan:p,rows,verdict:!ok.length?'abstain':ok.length===rows.length?'answered':'partial',reason:'기업 × 지표로 분해; 공시·모델 근거별 결합. 서로 다른 기간은 직접 순위를 매기지 않음'};}
const CASES=[['엔비디아와 AMD 매출 및 순이익 비교',['NVDA','AMD'],['revenue','net'],'annual'],['애플 분기 매출 성장률',['AAPL'],['revenue','growth'],'quarter'],['마이크로소프트 자산 부채 자본',['MSFT'],['assets','liabilities','equity'],'annual'],['NVDA AMD 순이익률과 위험',['NVDA','AMD'],['margin','risk'],'annual'],['삼성전자와 SK하이닉스 주가 감성',['005930.KS','000660.KS'],['sentiment','price'],'annual'],['MSFT operating income and revenue',['MSFT'],['revenue','operating'],'annual'],['AAPL quarter net margin',['AAPL'],['margin'],'quarter'],['AMD 부채비율',['AMD'],['leverage'],'annual'],['마이크로소프트 영업이익률',['MSFT'],['op_margin'],'annual'],['엔비디아 영업현금흐름',['NVDA'],['operating_cash'],'annual'],['삼성전자 재무제표',['005930.KS'],['revenue','net','growth','margin'],'annual'],['SK하이닉스 뉴스',['000660.KS'],['news'],'annual'],['Apple assets and cash',['AAPL'],['assets','cash'],'annual'],['AMD 실적',['AMD'],['revenue','net','growth','margin'],'annual'],['MSFT 미래 목표주가',[],[],null],['펭귄 식성',[],[],null],['2020 애플 매출',[],[],null],['NVDA 매수 추천',[],[],null]];
function eq(a,b){return JSON.stringify([...a].sort())===JSON.stringify([...b].sort());}
function quality(d){let details=CASES.map(([q,s,m,p])=>{let r=solve(q,d),negative=!p,correct=negative?r.verdict==='abstain':eq(s,r.plan.symbols)&&eq(m,r.plan.metrics)&&p===r.plan.period;let provided=r.rows.filter(x=>x.status!=='missing');return {q,negative,correct,expected:{symbols:s,metrics:m,period:p},plan:r.plan,verdict:r.verdict,required:r.rows.length,provided:provided.length,cited:provided.filter(x=>x.sources.length>0).length};});let pos=details.filter(x=>!x.negative),neg=details.filter(x=>x.negative),n=pos.reduce((a,x)=>a+x.required,0),n2=pos.reduce((a,x)=>a+x.provided,0),cit=pos.reduce((a,x)=>a+x.cited,0);return {summary:{cases:details.length,planning_accuracy:pos.filter(x=>x.correct).length/pos.length,negative_abstention:neg.filter(x=>x.correct).length/neg.length,subtask_coverage:n?n2/n:null,citation_presence:n2?cit/n2:null,complete_answer_rate:pos.filter(x=>x.verdict==='answered').length/pos.length},annotation:'고정 AI 보조 규칙 라벨; 계획 일치, 근거 제공률, 보류율. 독립 인간 평가·금융 사실 정확도·LLM 환각률이 아님.',details};}
if(typeof process!=='undefined'&&process.argv[2]==='--test'){let empty={fundamentals:{},stocks:[],verified_news:[]};let q=quality(empty);if(q.summary.planning_accuracy!==1||q.summary.negative_abstention!==1)throw Error(JSON.stringify(q.details.filter(x=>!x.correct)));let f={fundamentals:{NVDA:{status:'ok',periods:{annual:{metrics:{revenue:{value:1,unit:'USD',url:'https://www.sec.gov/a',end:'2025-01-01'}}}}}},stocks:[],verified_news:[]};if(solve('NVDA AMD 매출',f).verdict!=='partial'||solve('NVDA 매출',f).rows[0].value!==1)throw Error('partial/grounding');console.log('Sprint31 planner tests passed: 18 labeled cases, partial coverage, no invented values');}
if(typeof process!=='undefined'&&process.argv[2]==='--eval'){console.log(JSON.stringify(quality(JSON.parse(require('fs').readFileSync(process.argv[3],'utf8')))));}
if(typeof document!=='undefined'){const $=x=>document.getElementById(x),el=(t,v)=>{let e=document.createElement(t);e.textContent=v??'—';return e},pct=x=>x==null?'—':(100*x).toFixed(1)+'%',fmt=(v,u)=>v==null?'—':typeof v==='number'?(u==='USD'?'$'+v.toLocaleString('en-US'):v.toLocaleString('ko-KR',{maximumFractionDigits:3})+(u==='%'?'%':'')):v;function row(t,vs,h=false){let r=el('tr','');for(let v of vs){let c=el(h?'th':'td','');if(v instanceof Node)c.append(v);else c.textContent=v??'—';r.append(c)}t.append(r)}function links(xs){let d=el('div','');for(let x of xs){let a=el('a','원문');try{let u=new URL(x,location.href);if(u.protocol==='https:'||u.origin===location.origin){a.href=u.href;a.target='_blank';a.rel='noopener noreferrer';d.append(a,document.createTextNode(' '));}}catch{}}return d}fetch('research31.json',{cache:'no-store'}).then(r=>{if(!r.ok)throw Error(r.status);return r.json()}).then(d=>{$('stamp').textContent='갱신 '+new Date(d.generated_at).toLocaleString('ko-KR',{timeZone:'Asia/Seoul'})+' KST · '+d.scope;for(let c of CASES){let o=el('option',c[0]);$('examples').append(o)}$('examples').onchange=()=>{$('q').value=$('examples').value};function ask(){let r=solve($('q').value,d);$('status').textContent=r.verdict+' · '+r.reason+' · '+r.plan.tasks.length+'개 하위 질문';$('answer').replaceChildren();row($('answer'),['기업','지표','답변','기간 종료','공시일','상태','계산 근거','출처'],true);for(let x of r.rows)row($('answer'),[d.names[x.symbol],x.label,fmt(x.value,x.unit),x.end,x.filed,x.status,x.formula||x.note||x.tag,links(x.sources)]);if(!r.rows.length)row($('answer'),['—','—','답변 보류','—','—','—','—','—']);}$('ask').onclick=ask;$('q').onkeydown=e=>{if(e.key==='Enter')ask()};$('q').value=CASES[0][0];ask();row($('funds'),['기업','수집 상태','연간 종료','분기 종료','매출(연간 USD)','순이익(연간 USD)','출처'],true);for(let [k,name] of Object.entries(d.names)){let f=d.fundamentals[k],a=f?.periods?.annual,b=f?.periods?.quarter;row($('funds'),[name,f?.status||'DART 미연결',a?.end,b?.end,fmt(a?.metrics?.revenue?.value,'USD'),fmt(a?.metrics?.net?.value,'USD'),links(f?[f.source]:[])]);}row($('quality'),['평가 항목','결과'],true);for(let [k,v] of Object.entries(d.quality.summary))row($('quality'),[k,k==='cases'?v:pct(v)]);$('note').textContent=d.quality.annotation;row($('cases'),['질문','계획 일치/음성 보류','응답','근거 하위 질문'],true);for(let x of d.quality.details)row($('cases'),[x.q,x.correct?'✓':'×',x.verdict,x.provided+' / '+x.required]);}).catch(e=>$('stamp').textContent='로딩 실패: '+e.message);}
'''
HTML='''<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SignalBoard | 복합 금융 리서치</title><style>*{box-sizing:border-box}body{margin:0;background:#f4f6f9;color:#24344a;font:14px/1.6 system-ui,sans-serif}header{padding:18px 5%;background:white;border-bottom:1px solid #dbe2ec;display:flex;gap:20px;flex-wrap:wrap}a{color:#1764bb}main{max-width:1180px;margin:auto;padding:24px 18px}section{background:#fff;border:1px solid #dbe2ec;border-radius:9px;padding:20px;margin:16px 0}h1{font-size:28px}h2{font-size:19px;margin-top:0}input,select,button{font:inherit;padding:10px;border:1px solid #b8c5d4;border-radius:6px}input{width:min(100%,650px)}button{background:#1764bb;color:white;cursor:pointer}table{width:100%;border-collapse:collapse;white-space:nowrap}td,th{text-align:left;border-bottom:1px solid #e0e6ed;padding:10px}th{background:#f1f4f8}.scroll{overflow:auto}.muted{color:#596a80;font-size:13px}</style></head><body><header><b>SignalBoard</b><a href="index.html">시장 대시보드</a><a href="rag30.html">AI 리서치</a><a href="rag29.html">답변 검증</a></header><main><h1>복합 금융 리서치</h1><p id="stamp" class="muted">로딩 중</p><section><h2>자연어 복합 질의</h2><input id="q" aria-label="금융 질문"><button id="ask">분석</button><p><select id="examples" aria-label="예시 질문"></select></p><p id="status" role="status"></p><div class="scroll"><table id="answer"></table></div><p class="muted">기업·지표·분기/연간 단위를 분해하는 규칙 기반 질의 엔진입니다. 관련 없는 요청과 미래 전망은 보류하며, 뉴스 생성 답변은 Sprint30의 검증된 스냅샷만 재사용합니다. 상이한 기업 회계기간을 직접 순위화하지 않습니다.</p></section><section><h2>재무제표 및 기업 실적</h2><p class="muted">SEC XBRL 공시, USD, 최신 연간 10-K와 단독 분기 10-Q. 4분기 추정 및 누적 분기 차감은 수행하지 않습니다. 한국 기업은 시장 데이터만 지원합니다.</p><div class="scroll"><table id="funds"></table></div></section><section><h2>품질 평가</h2><div class="scroll"><table id="quality"></table></div><p id="note" class="muted"></p><div class="scroll"><table id="cases"></table></div><a href="research31.json">평가·공시 원자료 JSON</a></section></main><script src="research31.js"></script></body></html>'''
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('command',choices=['test','build']);p.add_argument('--out',default='site');a=p.parse_args();test() if a.command=='test' else build(a.out)
