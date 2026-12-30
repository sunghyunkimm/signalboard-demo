"""Sprint16: unified multi-asset research dashboard, data health and TreeSHAP."""
import argparse, datetime as dt, json, math, re, statistics, urllib.parse
from pathlib import Path
import sprint15 as wide
import sprint12 as archive
import market_data as market

NAMES={'NVDA':'NVIDIA 엔비디아','AAPL':'Apple 애플','MSFT':'Microsoft 마이크로소프트','AMD':'AMD',**wide.SYMBOLS}
ALIASES={'AMZN':'아마존','GOOGL':'구글 알파벳','TSLA':'테슬라','SPX':'미국 S&P500','IXIC':'나스닥 종합'}

def fred_text(text,today):
    p={}
    for line in text.splitlines():
        m=re.fullmatch(r'\s*(\d{4}-\d{2}-\d{2})\s+([0-9]+(?:\.[0-9]+)?)\s*',line)
        if not m:continue
        day,value=m.groups();v=float(value)
        if (today-dt.timedelta(days=400)).isoformat()<=day<today.isoformat() and v>0 and math.isfinite(v):p[day]={'date':day,'close':v,'volume':0,'open':None,'high':None,'low':None}
    if len(p)<21:raise ValueError('insufficient official index closes')
    return dict(sorted(p.items())[-260:])

def collect(out,work):
    original=wide.price_history
    def fallback(k,s,recent,today):
        z=original(k,s,recent,today)
        if k in {'SPX','IXIC'} and not z['prices']:
            series={'SPX':'SP500','IXIC':'NASDAQCOM'}[k]
            try:
                raw=market.fetch('https://fred.stlouisfed.org/data/'+series+'.txt',timeout=20)
                z.update(prices=fred_text(raw,today),source='FRED official text (close only)',price_error=None)
            except (OSError,ValueError,TypeError) as e:z['price_error']=str(z.get('price_error'))+'; FRED text '+type(e).__name__
        return z
    wide.price_history=fallback
    wide.collect(out,work)

def news_summary(days):
    seen=set();obs=[]
    for day,e in sorted(days.items()):
        if e.get('status')!='ok':continue
        scores=e.get('scores',{});vals=[v for k,v in scores.items() if k not in seen and isinstance(v,(float,int)) and math.isfinite(v) and abs(v)<=1];seen.update(scores)
        if vals:obs.append({'date':day,'mean':statistics.mean(vals),'count':len(vals)})
    return {'latest':obs[-1] if obs else None,'previous':obs[-2] if len(obs)>1 else None,'delta':obs[-1]['mean']-obs[-2]['mean'] if len(obs)>1 else None,'observed_days':len(obs),'completed_days':sum(e.get('status')=='ok' for e in days.values()),'retry_days':sum(e.get('status')!='ok' for e in days.values())}

def summary(k,z,raw,now,shap):
    import risk_engine as r
    import pandas as pd
    sched=r.schedule((now-dt.timedelta(days=15)).date(),(now+dt.timedelta(days=1)).date());past=sched[sched.market_close<=pd.Timestamp(now)];expected=past.index[-1].strftime('%Y-%m-%d') if len(past) else None
    f=r.build_prices(raw);last=raw[-1]['date'] if raw else None
    vol=None
    if len(f)>=20:
        vals=f['return_1d'].iloc[-20:]
        if len(vals)==20 and vals.notna().all():vol=float(vals.std()*math.sqrt(252)*100)
    rec=z.get('latest_snapshot') or {};issued=rec.get('forecasts',{});model=next((n for n in ('proposed','baseline','price_only') if n in issued),None);q=issued.get(model,{})
    historical=z.get('historical',{});trial=z.get('exploratory',{});paired=historical.get('experiment',{});test=trial.get('experiment',{})
    factors=shap.get('price_only',{}).get('models',{}).get('price_only',{}); paired_factors=shap.get('historical',{}).get('models',{}).get('proposed',{})
    return {'ticker':k,'name':NAMES[k],'alias':ALIASES.get(k,''),'group':wide.group(k),'source':z.get('source','DoltHub'),'price_error':z.get('price_error'),'price_days':len(raw),'latest_price':last,'expected_price':expected,'quality':'missing' if not raw else 'stale' if last!=expected or z.get('price_error') else 'ok','vol20':vol,'news':news_summary(z.get('days',{})),'prediction':{'model':model,'date':rec.get('date'),'score':q.get('score'),'alert':q.get('alert'),'threshold':q.get('threshold'),'issued_at':q.get('issued_at'),'targets':rec.get('targets',[])} if model else None,'price_model':test.get('status','waiting'),'paired_model':paired.get('status','waiting'),'paired_rows':paired.get('eligible_rows',0),'test':test.get('models',{}).get('price_only',{}).get('test',{}),'backtest':trial.get('backtest',{}).get('metrics',{}),'shap_global':factors.get('global_test',[]),'shap_local':factors.get('local'),'shap_model_id':factors.get('model_id'),'shap_test_n':factors.get('test_n'),'shap_proposed':paired_factors.get('global_test',[]),'shap_proposed_model_id':paired_factors.get('model_id'),'url':'risk.html' if k=='NVDA' else ('multi.html?ticker='+k if k in {'AAPL','MSFT','AMD'} else 'marketwide.html?ticker='+k)}

def run(out):
    import risk_engine as r
    import pandas as pd
    from sprint13 import page
    now=dt.datetime.now(dt.timezone.utc);marketdata=archive.load(out/'market.json');h=archive.load(out/'history.json');wd=archive.load(out/'marketwide.json');md=archive.load(out/'multi.json');work=archive.load(Path('marketwide-work.json'));mw=archive.load(Path('multi-work.json'));nv=archive.load(out/'risk.json');nvbt=archive.load(out/'backtest.json');ex=archive.load(out/'explain.json')
    original=(r.CAL,r.PRICE,r.BASE,r.FEATURES);rows=[]
    try:
        for k in NAMES:
            r.CAL=r.mcal.get_calendar('XKRX' if k in wide.KR else 'NYSE' if k in wide.ETF or k=='SPX' else 'NASDAQ');r.PRICE=[f for f in original[1] if k not in wide.INDEX or f!='volume_ratio'];r.BASE=r.PRICE+[f for f in original[2] if f not in original[1]];r.FEATURES={'price_only':r.PRICE,'baseline':r.BASE,'proposed':r.BASE+r.NEWS}
            if k=='NVDA':
                src=marketdata['stocks'][k];z={**nvbt,'latest_snapshot':nv.get('latest_snapshot'),'days':h['days'],'source':'DoltHub','price_error':src.get('error') if src.get('status') not in ('ok','cached') else None};raw=src['rows'];sh=ex
            else:
                z=(md if k in md['stocks'] else wd)['stocks'][k];raw=list((mw if k in mw['stocks'] else work)['stocks'][k]['prices'].values());sh={}
            if raw:
                valid=r.schedule(min(x['date'] for x in raw),max(x['date'] for x in raw));valid=set(valid[valid.market_close<=pd.Timestamp(now)].index.strftime('%Y-%m-%d'));raw=sorted([x for x in raw if x['date'] in valid],key=lambda x:x['date'])
            if k!='NVDA':
                f=r.build_prices(raw);sh['price_only']=archive.explain(r.rows_from_prices(f),['price_only'],65,z.get('latest_snapshot'));hist,_=archive.archive_rows({'days':z.get('days',{}),'macros':h['macros']},f);sh['historical']=archive.explain(hist,['baseline','proposed'],100)
            rows.append(summary(k,z,raw,now,sh))
    finally:r.CAL,r.PRICE,r.BASE,r.FEATURES=original
    assert len(rows)==20 and len({x['ticker'] for x in rows})==20
    result={'schema':'signalboard-platform-v1','generated_at':now.isoformat(),'assets':rows,'note':'Only observed prices and news; uncalibrated model scores. Latest two nonempty completed sample days, not necessarily consecutive. No trades.'}
    archive.dump(out/'platform.json',result);render(out,result);print('Sprint16 platform',json.dumps({x['ticker']:{'quality':x['quality'],'prices':x['price_days'],'shap':bool(x['shap_global']),'paired':x['paired_rows'],'scored_days':x['news']['observed_days']} for x in rows},ensure_ascii=False),flush=True)

def render(out,data):
    from sprint13 import page
    body=page('멀티자산 리스크 모니터')
    body+=r'''<style>#controls{display:flex;gap:8px;flex-wrap:wrap;align-items:center}#search{flex:1;min-width:180px}#asset-table td{vertical-align:middle}.name{font-weight:600}.sub{font-size:12px;color:#60727e}.heat{display:inline-block;padding:4px 9px;border-radius:4px;font-variant-numeric:tabular-nums;text-align:right;min-width:70px}.good{background:#dcefe8;color:#175e48}.bad{background:#f9e3e0;color:#9b342a}.neutral{background:#edf1f4;color:#485b69}.attention{color:#a35a13}.star{font-size:18px;padding:2px 7px}.factor{display:grid;grid-template-columns:minmax(110px,1fr) 2fr 70px;gap:12px;align-items:center;margin:9px 0}.track{background:#edf1f4;height:12px;border-radius:3px;overflow:hidden}.bar{height:100%;background:#3b779e}@media(max-width:640px){.factor{grid-template-columns:1fr 1fr 60px}#asset-table{min-width:850px}}</style><p>국내외 주식 · ETF · 시장지수 / 20거래일 연율화 변동성 · 뉴스 감성 · 개별 AI 모델</p><div id="stats" class="cards"></div><section class="panel"><h2>시장 비교</h2><div id="controls"><input id="search" type="search" placeholder="종목, 회사명, 티커 검색" aria-label="종목 검색"><select id="group" aria-label="시장 분류"><option value="">전체 시장</option></select><select id="sort" aria-label="정렬"><option value="name">기본 순서</option><option value="vol">변동성 높은 순</option><option value="sent">감성 낮은 순</option><option value="delta">감성 변화 큰 순</option></select><button id="watch" aria-pressed="false">관심 종목만</button></div><p>관심 목록은 이 브라우저에 저장됩니다. 결측값은 —, 과거 가격은 지연으로 표시합니다.</p><div class="tablewrap"><table id="asset-table"><thead><tr><th>관심</th><th>종목</th><th>가격 상태</th><th>20일 변동성</th><th>감성 / 기사</th><th>감성 변화</th><th>최근 발행 AI</th><th>정식 학습</th></tr></thead><tbody id="rows"></tbody></table></div><p id="empty" hidden>일치하는 종목이 없습니다.</p></section><section class="panel"><h2>뉴스 감성 급변 순위</h2><p>최근 두 유효 표본 평균의 차이 절댓값 기준. 표본 날짜와 기사 수가 다를 수 있어 참고용입니다.</p><div id="ranking"></div></section><section class="panel"><h2>선택 종목의 AI 근거 · 검증</h2><label for="detail">종목</label> <select id="detail"></select><div id="explain"></div></section><section class="panel"><h2>수집 파이프라인 상태</h2><p>최종 배치 <span id="time"></span> · 목표 30분 주기 · 데이터 공급 지연 및 휴장 구분 · 실패 종목은 이후 배치에서 재시도</p><div class="tablewrap"><table><thead><tr><th>종목</th><th>공급원</th><th>최신/기대 거래일</th><th>가격 수집</th><th>뉴스 완료일</th><th>뉴스 재시도일</th><th>오류</th></tr></thead><tbody id="health"></tbody></table></div></section><p>연구용 지표. AI 점수는 종목별 임계값 기반이며 보정 확률이 아니므로 서로 직접 순위화하지 않습니다. 시장지수는 직접 매매 불가. 정식 Baseline/Proposed는 공통 성숙 표본 100개 이상에서만 평가합니다. <a href="platform.json">검증 JSON</a> · <a href="https://github.com/sunghyunkimm/signalboard-demo/actions/workflows/sprint08.yml">자동 실행 기록</a></p>'''
    payload=json.dumps(data,ensure_ascii=False,allow_nan=False).replace('<','\\u003c')
    body+='<script type="application/json" id="payload">'+payload+'</script>'
    body+=r'''<script>"use strict";const D=JSON.parse(document.getElementById('payload').textContent),A=D.assets,$=id=>document.getElementById(id);let fav=[];try{fav=JSON.parse(localStorage.getItem('signalboard-watch-v1')||'[]');if(!Array.isArray(fav))fav=[]}catch(e){fav=[]}let only=false;const E=(tag,text,cls)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n},fmt=(v,d=2)=>Number.isFinite(v)?v.toFixed(d):'—',pct=v=>Number.isFinite(v)?(v*100).toFixed(2)+'%':'—',status=a=>({ok:'정상',stale:'지연',missing:'미수집'}[a.quality]),label=a=>a.name+' ('+a.ticker+')';function option(s,v,t){s.append(new Option(t,v))}for(const g of [...new Set(A.map(a=>a.group))])option($('group'),g,g);A.forEach(a=>option($('detail'),a.ticker,label(a)));$('time').textContent=new Date(D.generated_at).toLocaleString('ko-KR',{timeZone:'Asia/Seoul'})+' KST';function card(t,v){let c=E('div',undefined,'card');c.append(E('div',t),E('strong',v));$('stats').append(c)}card('분석 대상',A.length+'개');card('가격 확보',A.filter(a=>a.price_days>0).length+'개');card('최신 거래일 정상',A.filter(a=>a.quality==='ok').length+'개');card('가격 모델 학습',A.filter(a=>a.price_model==='ready').length+'개');card('정식 감성 결합 학습',A.filter(a=>a.paired_model==='ready').length+'개');function td(tr,t,cls){let c=E('td',typeof t==='string'?t:undefined,cls);if(t instanceof Node)c.append(t);tr.append(c);return c}function heat(t,cl){return E('span',t,'heat '+cl)}function rankval(a,k){return k==='vol'?(a.vol20??-Infinity):k==='sent'?(a.news.latest?-a.news.latest.mean:-Infinity):k==='delta'?(a.news.delta===null?-Infinity:Math.abs(a.news.delta)):0}function draw(){let q=$('search').value.trim().toLowerCase(),g=$('group').value,k=$('sort').value,items=A.filter(a=>(!q||(a.ticker+' '+a.name+' '+a.alias).toLowerCase().includes(q))&&(!g||a.group===g)&&(!only||fav.includes(a.ticker)));if(k!=='name')items.sort((a,b)=>rankval(b,k)-rankval(a,k));$('rows').replaceChildren();$('empty').hidden=items.length>0;items.forEach(a=>{let tr=E('tr'),b=E('button',fav.includes(a.ticker)?'★':'☆','star');b.setAttribute('aria-label',label(a)+' 관심 등록/해제');b.setAttribute('aria-pressed',String(fav.includes(a.ticker)));b.onclick=()=>{fav=fav.includes(a.ticker)?fav.filter(x=>x!==a.ticker):[...fav,a.ticker];try{localStorage.setItem('signalboard-watch-v1',JSON.stringify(fav))}catch(e){}draw()};td(tr,b);let n=E('button',label(a),'name');n.onclick=()=>{$('detail').value=a.ticker;detail();$('explain').scrollIntoView({block:'center'})};let wrap=E('div');wrap.append(n,E('div',a.group,'sub'));td(tr,wrap);td(tr,status(a)+' · '+(a.latest_price||'—'));td(tr,heat(Number.isFinite(a.vol20)?fmt(a.vol20,1)+'%':'—',a.vol20>=50?'bad':a.vol20>=25?'neutral':a.vol20!==null?'good':'neutral'));let s=a.news.latest;td(tr,heat(s?fmt(s.mean)+' / '+s.count:'—',s?s.mean<-.15?'bad':s.mean>.15?'good':'neutral':'neutral'));td(tr,fmt(a.news.delta));let p=a.prediction;td(tr,p?p.model+' '+fmt(p.score)+ (p.alert?' · 경보':' · 기준 미만')+' ('+p.date+')':'미발행');td(tr,a.paired_rows+'/100');$('rows').append(tr)})}function detail(){let a=A.find(x=>x.ticker===$('detail').value);if(!a)return;let c=$('explain');c.replaceChildren(E('h3',label(a)));let link=E('a','기존 상세 · 뉴스 · 백테스트 열기');link.href=a.url;c.append(link,E('p','가격 기반 홀드아웃 F1 '+fmt(a.test.f1,3)+' · ROC-AUC '+fmt(a.test.auc,3)+' · 검증 표본 '+(a.test.n??'—')));for(const [k,v] of Object.entries(a.backtest))c.append(E('p',k+' : 누적 '+pct(v.return)+' · MDD '+pct(v.mdd)+' · Sharpe '+fmt(v.sharpe,3)));c.append(E('h3','TreeSHAP · 가격 모델 홀드아웃'));const factors=a.shap_global,max=Math.max(0,...factors.map(f=>f.mean_abs_shap));if(!factors.length)c.append(E('p','학습 표본 부족 또는 SHAP 미확보'));else{c.append(E('p','검증 '+a.shap_test_n+'개 · 모델 '+a.shap_model_id+' · 평균 절대 기여도 (log-odds). 인과관계가 아닙니다.'));for(const f of factors){let r=E('div',undefined,'factor'),t=E('div',undefined,'track'),b=E('div',undefined,'bar');b.style.width=(max?100*f.mean_abs_shap/max:0)+'%';t.append(b);r.append(E('span',f.feature),t,E('span',fmt(f.mean_abs_shap,4)));c.append(r)}}if(a.shap_local){c.append(E('h3','실제 발행 예측의 SHAP ('+a.shap_local.date+')'));for(const f of a.shap_local.factors)c.append(E('p',f.feature+' '+fmt(f.shap,4)))}else c.append(E('p','실제 발행 모델과 정확히 일치하는 경우에만 개별 예측 기여도 표시.'));c.append(E('h3','감성 결합 모델 SHAP'));if(a.shap_proposed.length)for(const f of a.shap_proposed)c.append(E('p',f.feature+' '+fmt(f.mean_abs_shap,4)));else c.append(E('p','공통 학습 표본 부족 또는 모델 준비 중 ('+a.paired_rows+'/100)'))}const ranks=A.filter(a=>a.news.delta!==null).sort((a,b)=>Math.abs(b.news.delta)-Math.abs(a.news.delta));if(!ranks.length)$('ranking').append(E('p','비교 가능한 표본 부족'));ranks.slice(0,10).forEach(a=>$('ranking').append(E('p',label(a)+' · '+fmt(a.news.delta)+' · '+a.news.previous.date+' ('+a.news.previous.count+'건) → '+a.news.latest.date+' ('+a.news.latest.count+'건)')));A.forEach(a=>{let tr=E('tr');[a.ticker,a.source,(a.latest_price||'—')+' / '+(a.expected_price||'—'),status(a)+' ('+a.price_days+'일)',String(a.news.completed_days),String(a.news.retry_days),a.price_error||'—'].forEach(t=>td(tr,t));$('health').append(tr)});$('search').oninput=draw;$('group').onchange=draw;$('sort').onchange=draw;$('watch').onclick=()=>{only=!only;$('watch').setAttribute('aria-pressed',String(only));draw()};$('detail').onchange=detail;draw();detail();</script></main></body></html>'''
    (out/'platform.html').write_text(body.replace('</nav>','<a href="platform.html">통합 리스크</a></nav>',1),encoding='utf-8')
    for name in ('index.html','news.html','risk.html','explain.html','backtest.html','explore.html','multi.html','marketwide.html'):
        p=out/name;t=p.read_text(encoding='utf-8');p.write_text(t.replace('</nav>','<a href="platform.html">통합 리스크</a></nav>',1),encoding='utf-8')

def test():
    d={'2026-12-01':{'status':'ok','scores':{'a':.5}},'2026-12-02':{'status':'ok','scores':{'a':.5}},'2026-12-03':{'status':'ok','scores':{'b':-.5}},'2026-12-04':{'status':'retry','scores':{'c':1}}};assert news_summary(d)['delta']==-1;assert news_summary({})['delta'] is None
    today=dt.date(2026,12,30);rows='\n'.join((today-dt.timedelta(days=i)).isoformat()+' 123.45' for i in range(1,30));p=fred_text(rows,today);assert len(p)==29 and all(v['open'] is None for v in p.values());assert len(NAMES)==20;print('Sprint16 data health, news change, close-only fallback tests passed')

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('mode',choices=['collect','run','test']);p.add_argument('--out',type=Path,default=Path('site'));p.add_argument('--work',type=Path,default=Path('marketwide-work.json'));a=p.parse_args();test() if a.mode=='test' else collect(a.out,a.work) if a.mode=='collect' else run(a.out)
