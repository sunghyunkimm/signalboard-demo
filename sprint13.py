"""Sprint 13: execution-aware backtests, frozen forecast evaluation and stock explorer.
No investment advice; no private model weights or private research data published.
"""
from __future__ import annotations
import argparse, datetime as dt, html, json, math, statistics, urllib.parse
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo
from urllib.error import HTTPError
import numpy as np
import pandas as pd
import market_data as market
import risk_engine as risk
import sprint12 as archive

FEE=.001  # 10 basis points per side; cash interest assumed zero
SYMBOLS={'NVDA':'NVIDIA','AAPL':'Apple','MSFT':'Microsoft','AMZN':'Amazon','GOOGL':'Alphabet','AMD':'AMD','TSLA':'Tesla'}
SCHEMA='signalboard-explorer-v1'
LABELS={'buy_hold':'단순 보유','price_only':'가격만 (탐색용)','baseline':'Baseline','proposed':'Proposed'}
COLORS={'buy_hold':'#758492','price_only':'#557ba1','baseline':'#557ba1','proposed':'#23846f'}
NY=ZoneInfo('America/New_York')

def dump(path,data):archive.dump(path,data)
def load(path):return archive.load(path)
def finite(x):return risk.finite(x)

def stock_frame(raw):
    if not raw:return pd.DataFrame(columns=['open','close','volume'])
    f=pd.DataFrame(raw)[['date','open','close','volume']].copy();f['date']=f.date.astype(str)
    if f.date.duplicated().any():raise ValueError('duplicate price date')
    dates=risk.schedule(f.date.min(),f.date.max()).index.strftime('%Y-%m-%d')
    if not set(f.date).issubset(set(dates)):raise ValueError('unexpected non-session price')
    return f.set_index('date').sort_index().reindex(dates)

def execution_windows(frame,decisions):
    """Non-overlapping three-session windows. Origin labels may overlap, trades may not."""
    out=[];last=-1;names=None
    for d in sorted(decisions,key=lambda x:x['date']):
        if d['date'] not in frame.index:continue
        i=frame.index.get_loc(d['date']);idx=list(frame.index[i+1:i+4]);flags=d['long']
        if len(idx)!=3 or idx[-1]!=d['target_end'] or i+1<=last or not flags:continue
        if set(flags)!=set(names or flags):raise ValueError('inconsistent strategy names')
        if not np.isfinite(frame.loc[idx,['open','close']].to_numpy(dtype=float)).all() or (frame.loc[idx,['open','close']]<=0).any().any():continue
        names=flags;out.append({'origin':d['date'],'start':idx[0],'end':idx[-1],'long':flags});last=i+3
    return out

def metrics(equity):
    arr=np.asarray([1.]+equity,dtype=float);rets=arr[1:]/arr[:-1]-1;draw=arr/np.maximum.accumulate(arr)-1
    sd=float(np.std(rets,ddof=1)) if len(rets)>1 else 0.
    return {'return':float(arr[-1]-1),'mdd':float(np.min(draw)),'sharpe':float(np.mean(rets)/sd*math.sqrt(252)) if sd>1e-12 else None,'sessions':len(rets)}

def simulate(frame,windows,fee=FEE):
    if not windows:return {'status':'waiting','reason':'no matured non-overlapping execution windows','windows':0}
    dates=list(frame.loc[windows[0]['start']:windows[-1]['end']].index);px=frame.loc[dates,['open','close']]
    if not np.isfinite(px.to_numpy(dtype=float)).all() or (px<=0).any().any():return {'status':'waiting','reason':'missing prices within shared interval','windows':len(windows)}
    plans={name:[] for name in windows[0]['long']};plans['buy_hold']=[(dates[0],dates[-1])]
    for w in windows:
        for name,long in w['long'].items():
            if long:plans[name].append((w['start'],w['end']))
    curves={};performance={}
    for name,plan in plans.items():
        starts={s for s,_ in plan};ends={e for _,e in plan};equity=1.;prev=None;long=False;values=[];exposed=0
        for day in dates:
            o,c=float(px.at[day,'open']),float(px.at[day,'close'])
            if day in starts:
                if long:raise ValueError('overlap')
                long=True;equity*=1-fee;equity*=c/o
            elif long:equity*=c/prev
            if long:exposed+=1
            if day in ends:
                if not long:raise ValueError('unmatched exit')
                equity*=1-fee;long=False
            values.append(equity);prev=c
        if long:raise ValueError('unclosed position')
        curves[name]=values;performance[name]={**metrics(values),'round_trips':len(plan),'exposure':exposed/len(dates)}
    return {'status':'ready','start':dates[0],'end':dates[-1],'dates':dates,'windows':len(windows),'curves':curves,'metrics':performance,'fee_per_side':fee}

def retrospective(rows,names,min_rows,price_frame):
    exp,models=risk.fit_models(rows,names,min_rows)
    if exp['status']!='ready':return {'experiment':exp,'backtest':{'status':'waiting','reason':exp['reason'],'windows':0}}
    _,_,test,cut=risk.chronological(rows);decisions=[]
    scores={k:m.predict_proba(test[risk.FEATURES[k]])[:,1] for k,m in models.items()}
    for i,(day,target) in enumerate(zip(test.date,test.target_end)):
        decisions.append({'date':day,'target_end':target,'long':{k:bool(scores[k][i]<exp['models'][k]['threshold']) for k in names}})
    result=simulate(price_frame,execution_windows(price_frame,decisions));return {'experiment':exp,'backtest':result}

def frozen(risk_data,frame,names):
    # Only original issued forecasts and fully observed outcomes; same target cutoff across variants.
    decisions=[];pairs=[]
    for s in sorted(risk_data['ledger'].values(),key=lambda x:x['date']):
        out=s.get('outcome');forecasts=s.get('forecasts',{})
        if not out or not all(k in forecasts for k in names):continue
        if out['target_end']!=s['targets'][-1] or not finite(out.get('rms')):continue
        try:
            if any(not finite(forecasts[k].get('score')) or not finite(forecasts[k].get('cutoff')) or pd.Timestamp(forecasts[k]['issued_at'])>=pd.Timestamp(s['next_open']) or pd.Timestamp(forecasts[k]['issued_at'])<pd.Timestamp(s['captured_at']) or forecasts[k]['training_target_end']>=s['date'] for k in names):continue
            if len({forecasts[k]['cutoff'] for k in names})!=1:continue
            i=frame.index.get_loc(s['date']);targets=list(frame.index[i+1:i+4])
            if targets!=s['targets'] or not np.isfinite(frame.loc[targets,['open','close']].to_numpy(dtype=float)).all():continue
        except (KeyError,TypeError,ValueError):continue
        pairs.append(s);decisions.append({'date':s['date'],'target_end':out['target_end'],'long':{k:not forecasts[k]['alert'] for k in names}})
    # Actual classifier metrics all matured common origins, not only selected execution windows.
    results={}
    if len(pairs)>=20:
        from sklearn.metrics import f1_score,accuracy_score,roc_auc_score
        for k in names:
            y=[int(s['outcome']['rms']>=s['forecasts'][k]['cutoff']) for s in pairs];p=[s['forecasts'][k]['score'] for s in pairs];labels=[int(s['forecasts'][k]['alert']) for s in pairs]
            results[k]={'n':len(y),'positive':sum(y),'f1':float(f1_score(y,labels,zero_division=0)),'accuracy':float(accuracy_score(y,labels)),'auc':float(roc_auc_score(y,p)) if len(set(y))==2 else None}
    issued=sum(all(k in s.get('forecasts',{}) for k in names) for s in risk_data['ledger'].values())
    return {'issued':issued,'matured':len(pairs),'minimum_evaluation':20,'classifier':results,'backtest':simulate(frame,execution_windows(frame,decisions))}

def backtest(out):
    h=load(out/'history.json');m=load(out/'market.json');r=load(out/'risk.json')
    stock=list(h['prices'].values());sessions=set(risk.schedule(min(h['prices']),max(h['prices'])).index.strftime('%Y-%m-%d')) if stock else set();stock=[x for x in stock if x['date'] in sessions]
    pf=stock_frame(stock);features=risk.build_prices(stock);rows,news_ready=archive.archive_rows(h,features)
    current=m['stocks']['NVDA']['rows'];small=risk.build_prices(current)
    # Same retrospective holdout as Sprint11, separate from the paired historical experiment.
    exploratory=retrospective(risk.rows_from_prices(small),['price_only'],65,stock_frame(current))
    historical=retrospective(rows,['baseline','proposed'],100,pf)
    live=frozen(r,pf,['baseline','proposed']);live_price=frozen(r,pf,['price_only'])
    data={'schema':'signalboard-backtest-v1','generated_at':dt.datetime.now(dt.timezone.utc).isoformat(),'ticker':'NVDA','method':'Next session open entry, third session close exit; no overlapping positions; 10bp per side; buy-and-hold same full execution interval; cash return 0; daily close marks; no dividend/split adjustments or taxes; no trading orders.','historical':historical,'exploratory':exploratory,'live':live,'live_price':live_price,'archival_coverage':{'price_rows':len(stock),'news_ready':news_ready,'paired_rows':len(rows)}}
    dump(out/'backtest.json',data);render_backtest(out,data);print('Sprint13 backtest',json.dumps({'historical':historical['experiment'],'exploratory':{k:v for k,v in exploratory['backtest'].items() if k not in ('curves','dates')},'live':{'issued':live['issued'],'matured':live['matured']},'live_price':{'issued':live_price['issued'],'matured':live_price['matured']}},ensure_ascii=False),flush=True)

def esc(v):return html.escape(str(v),quote=True)
def pct(v):return '—' if v is None else f'{v*100:+.2f}%'
def num(v):return '—' if v is None else f'{v:.3f}'
CSS='''*{box-sizing:border-box}body{margin:0;background:#f5f7f8;color:#24323c;font:14px/1.65 system-ui,sans-serif}header{background:white;border-bottom:1px solid #dce3e7;padding:16px 24px;display:flex;gap:24px;flex-wrap:wrap}header b{font-size:20px}nav{display:flex;gap:18px;flex-wrap:wrap}a{color:#285779;text-decoration:none}a:hover{text-decoration:underline}main{max-width:1120px;margin:auto;padding:22px}h1{font-size:28px;margin:0}h2{font-size:19px;margin:0 0 10px}h3{font-size:16px}p{color:#586a77;margin:7px 0}.panel{background:white;border:1px solid #dce3e7;border-radius:9px;padding:18px;margin:14px 0}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:10px}.card{border:1px solid #dce3e7;padding:12px;border-radius:7px}.card strong{display:block;font-size:25px;font-variant-numeric:tabular-nums}.muted{color:#60727e}.tablewrap{overflow:auto}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}td,th{border-bottom:1px solid #edf0f2;padding:8px;text-align:right;white-space:nowrap}td:first-child,th:first-child{text-align:left}th{color:#586a77;font-size:12px}.legend{display:flex;gap:18px;flex-wrap:wrap}.legend span:before{content:'';display:inline-block;width:12px;height:3px;background:var(--c);vertical-align:middle;margin-right:6px}button,input,select{font:inherit;border:1px solid #dce3e7;border-radius:6px;padding:9px 12px;background:white;color:#24323c}button{cursor:pointer}button:hover,button[aria-pressed=true]{background:#eaf1f5;border-color:#7293a9}canvas{width:100%;height:275px;display:block}@media(max-width:640px){main{padding:14px}header{padding:14px}.panel{padding:12px}}'''
NAV='''<header><b>SignalBoard.</b><nav><a href="./">시장 개요</a><a href="explore.html">종목 탐색</a><a href="news.html">뉴스 감성</a><a href="risk.html">AI 리스크 예측</a><a href="explain.html">SHAP 분석</a><a href="backtest.html">백테스트</a><a href="research.html">과거 연구</a></nav></header>'''
def page(title):return '<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SignalBoard — '+esc(title)+'</title><style>'+CSS+'</style></head><body>'+NAV+'<main><h1>'+esc(title)+'</h1>'
def plot(b):
    dates=b['dates'];curves=b['curves'];vals=[1.]+[v for a in curves.values() for v in a];low=min(vals);high=max(vals);pad=max((high-low)*.1,.01);low-=pad;high+=pad
    x=lambda i:56+ (i/(len(dates) or 1))*820;y=lambda v:210-(v-low)/(high-low)*175
    svg='<svg viewBox="0 0 900 250" style="width:100%;height:auto" role="img" aria-label="누적 수익률 비교 차트">'
    for j in range(5):
        v=low+(high-low)*j/4;yy=y(v);svg+=f'<line x1="56" y1="{yy:.2f}" x2="876" y2="{yy:.2f}" stroke="#e0e7eb"/><text x="50" y="{yy+4:.2f}" font-size="12" text-anchor="end" fill="#60727e">{(v-1)*100:.1f}%</text>'
    for k,arr in curves.items():
        points=' '.join(f'{x(i):.2f},{y(v):.2f}' for i,v in enumerate([1.]+arr));svg+=f'<polyline points="{points}" fill="none" stroke="{COLORS[k]}" stroke-width="2.5" stroke-linejoin="round"/>'
    svg+='<text x="56" y="237" font-size="12" fill="#60727e">'+esc(dates[0])+'</text><text x="876" y="237" font-size="12" text-anchor="end" fill="#60727e">'+esc(dates[-1])+'</text></svg>'
    return svg+'<div class="legend">'+''.join('<span style="--c:'+COLORS[k]+'">'+LABELS[k]+'</span>' for k in curves)+'</div>'
def show_bt(b):
    if b['status']!='ready':return '<p>비교 보류 · '+esc(b.get('reason','데이터 부족'))+'</p>'
    s='<p>'+esc(b['start'])+' ~ '+esc(b['end'])+' · 중복 없는 3거래일 신호 '+str(b['windows'])+'개 · 편도 수수료 0.10%</p>'+plot(b)
    s+='<div class="tablewrap"><table><thead><tr><th>전략</th><th>누적수익률</th><th>MDD</th><th>Sharpe</th><th>거래 횟수</th><th>보유 비중</th><th>거래일 수</th></tr></thead><tbody>'
    for k in ('buy_hold','baseline','proposed','price_only'):
        if k not in b['metrics']:continue
        a=b['metrics'][k];s+='<tr><td>'+LABELS[k]+'</td><td>'+pct(a['return'])+'</td><td>'+pct(a['mdd'])+'</td><td>'+num(a['sharpe'])+'</td><td>'+str(a['round_trips'])+'</td><td>'+f"{a['exposure']*100:.1f}%"+'</td><td>'+str(a['sessions'])+'</td></tr>'
    return s+'</tbody></table></div>'
def show_classifier(results):
    if not results:return '<p>공통 성숙 예측 최소 20개 이후 F1·ROC-AUC·Accuracy 표시. 이전에는 임의 수치를 생성하지 않습니다.</p>'
    return '<div class="tablewrap"><table><thead><tr><th>모델</th><th>F1</th><th>ROC-AUC</th><th>Accuracy</th><th>표본</th><th>양성</th></tr></thead><tbody>'+''.join('<tr><td>'+LABELS[k]+'</td><td>'+num(v['f1'])+'</td><td>'+num(v['auc'])+'</td><td>'+num(v['accuracy'])+'</td><td>'+str(v['n'])+'</td><td>'+str(v['positive'])+'</td></tr>' for k,v in results.items())+'</tbody></table></div>'
def render_backtest(out,d):
    s=page('전략 백테스트 및 실제 예측 검증')+'<p>NVDA · 자동 생성 '+esc(d['generated_at'])+'</p><section class="panel"><h2>실제 발행 예측 · 공통 Baseline / Proposed</h2><p>발행 '+str(d['live']['issued'])+'건 · 결과 확정 '+str(d['live']['matured'])+'건</p>'+show_classifier(d['live']['classifier'])+show_bt(d['live']['backtest'])+'</section>'
    h=d['historical'];e=h['experiment'];s+='<section class="panel"><h2>과거 자료 재학습 · 단순 보유 vs Baseline vs Proposed</h2><p>공통 성숙 학습 표본 '+str(e['eligible_rows'])+' / 최소 '+str(e['required_rows'])+'개. 동일 시간분할 및 검증 구간 임계값 사용.</p><p>후향적 복원 실험: 역사적 뉴스 표본 및 최신 수정 거시자료. 실운영 검증과 구분.</p>'+show_bt(h['backtest'])+'</section>'
    e=d['exploratory']['experiment'];s+='<section class="panel"><h2>가격 기반 탐색 백테스트 (정식 Baseline 아님)</h2><p>가격만 사용한 Sprint11과 같은 홀드아웃. 표본이 작아 참고용이며, 정식 두 모델의 성과를 대체하지 않습니다.</p>'+show_bt(d['exploratory']['backtest'])+'</section><section class="panel"><h2>가격 탐색 모델 · 실제 예측 검증</h2><p>발행 '+str(d['live_price']['issued'])+'건 · 결과 확정 '+str(d['live_price']['matured'])+'건</p>'+show_classifier(d['live_price']['classifier'])+show_bt(d['live_price']['backtest'])+'</section>'
    s+='<section class="panel"><h2>계산 방법</h2><p>고변동성 경보 미만이면 다음 거래일 시가 진입, 3번째 거래일 종가 청산. 경보 이상이면 현금. 중첩 예측은 최초 창만 선택. 단순 보유는 동일 시작 시가~최종 종가 지속 보유. 비용: 진입/청산 각각 10bp, 일별 종가 평가; 현금 수익률 0. MDD는 초기 자본 포함 최대 고점대비 하락률(음수), Sharpe는 일별 평균수익률/표준편차 × √252, 무위험수익률 0 가정. 분모 0이면 표시 안 함. 원천 가격은 기업행동 조정 여부가 확인되지 않아 배당·분할·세금 미반영; 모의 연구 결과이며 실제 주문·수익 보장 아님.</p></section><p class="muted"><a href="backtest.json">성과 JSON</a> · <a href="history.json">공개 수집 데이터</a> · <a href="https://www.dolthub.com/repositories/post-no-preference/stocks">DoltHub (CC BY-SA 4.0)</a></p></main></body></html>'
    (out/'backtest.html').write_text(s,encoding='utf-8')

def collect_symbol(symbol,today):
    # Strict allowlist; exact date keys, one small provider request per stock.
    if symbol not in SYMBOLS:raise ValueError('symbol not allowed')
    days=market.trading_candidates(today,calendar_days=48)[:31];query=market.price_sql(days).replace("act_symbol='NVDA'", "act_symbol='"+symbol+"'")
    url=market.DOLT_V2+'?'+urllib.parse.urlencode({'ref':'master','q':query,'limit':40,'timeout_ms':60000})
    raw=market.decode_v2(json.loads(market.fetch(url,timeout=55)));rows=market.validate_history(raw,today)
    sessions=set(risk.schedule(rows[0]['date'],rows[-1]['date']).index.strftime('%Y-%m-%d'))
    if not set(r['date'] for r in rows).issubset(sessions):raise ValueError('non-session observation')
    return market.indicators(rows)
def explorer(out):
    now=dt.datetime.now(dt.timezone.utc);today=now.astimezone(NY).date();m=load(out/'market.json');prior={}
    try:
        p=json.loads(market.fetch(market.BASE+'explore.json',limit=4_000_000,timeout=20))
        if p.get('schema')==SCHEMA:prior=p.get('stocks',{})
    except (OSError,TypeError,ValueError):pass
    def get(symbol):
        if symbol=='NVDA':return {**m['stocks']['NVDA'],'name':SYMBOLS[symbol],'exchange':'NASDAQ'}
        state=market.refresh(symbol,prior,lambda:collect_symbol(symbol,today),now);return {**state,'name':SYMBOLS[symbol],'exchange':'NASDAQ'}
    with ThreadPoolExecutor(max_workers=2) as pool:stocks=dict(zip(SYMBOLS,pool.map(get,SYMBOLS)))
    result={'schema':SCHEMA,'generated_at':now.isoformat(),'stocks':stocks,'source':'DoltHub post-no-preference/stocks (CC BY-SA 4.0), 31 recent weekday keys; completed US day only, not real-time. NVDA models only.','source_url':market.DOLT_SOURCE}
    dump(out/'explore.json',result);render_explorer(out,result);print('Sprint13 explorer',json.dumps({k:{'status':v.get('status'),'rows':len(v.get('rows',[])),'last':v['rows'][-1]['date'] if v.get('rows') else None,'error':v.get('error')} for k,v in stocks.items()},ensure_ascii=False),flush=True)
def render_explorer(out,d):
    s=page('종목 탐색')+'''<p>미국 기술주 일봉 · 자동 수집 가격 및 기술지표 · NVDA만 AI 예측 연구 대상</p><section class="panel"><label for="search">종목명 또는 티커 검색</label><input id="search" style="width:100%;margin:5px 0 10px" placeholder="NVDA, Apple, MSFT …" autocomplete="off"><div id="list" class="cards"></div><p id="empty" hidden>자동 수집 종목에는 없습니다. 아래의 외부 종목 검색으로 이동할 수 있습니다.</p></section><section class="panel"><h2 id="title">종목 선택</h2><p id="status">수집 상태 확인 중</p><div class="cards" id="metrics"></div><h3>최근 종가 및 5·20일 이동평균 (USD)</h3><canvas id="chart" aria-label="선택 종목 일봉 가격 차트"></canvas><p id="chartnote"></p><div id="model"></div><div class="tablewrap"><table><thead><tr><th>거래일</th><th>종가</th><th>일간 등락</th><th>거래량</th><th>RSI14</th></tr></thead><tbody id="rows"></tbody></table></div></section><section class="panel"><h2>다른 종목 탐색</h2><p>자동 수집 목록 외 종목은 외부 제공처 시세 페이지에서 즉시 조회할 수 있습니다. 내부 저장·AI 모델은 아직 연결되지 않습니다.</p><div style="display:flex;gap:8px;flex-wrap:wrap"><select aria-label="거래소" id="exchange"><option>NASDAQ</option><option>NYSE</option><option>AMEX</option><option>KRX</option></select><input id="external" placeholder="티커 또는 6자리 종목 코드" aria-label="외부 종목 티커"><button id="go">외부 시세 열기</button></div><p id="externalerror" role="status"></p><p><a href="https://www.tradingview.com/symbols/KRX-005930/" target="_blank" rel="noopener">삼성전자 외부 시세</a> · <a href="https://www.tradingview.com/symbols/KRX-000660/" target="_blank" rel="noopener">SK하이닉스 외부 시세</a> · <a href="https://www.tradingview.com/symbols/" target="_blank" rel="noopener">시장 전체 검색</a></p></section><p class="muted">가격 출처: DoltHub post-no-preference/stocks · <a href="https://creativecommons.org/licenses/by-sa/4.0/">CC BY-SA 4.0</a> · 지연·결측 가능, 실시간 호가 아님 · <a href="explore.json">자동 수집 JSON</a></p>'''
    s+='<script type="application/json" id="data">'+json.dumps(d,ensure_ascii=False,allow_nan=False).replace('<','\\u003c')+'</script>'+'''<script>"use strict";const D=JSON.parse(document.getElementById('data').textContent),S=D.stocks,$=id=>document.getElementById(id);let selected='NVDA';const fmt=(v,n=2)=>v==null?'—':Number(v).toLocaleString('en-US',{minimumFractionDigits:n,maximumFractionDigits:n});const sign=v=>v==null?'—':(v>=0?'+':'')+fmt(v)+'%';function node(tag,t,cl){const x=document.createElement(tag);x.textContent=t;if(cl)x.className=cl;return x}function list(){const q=$('search').value.trim().toLowerCase();$('list').replaceChildren();let n=0;for(const [k,v] of Object.entries(S)){if(!(k+' '+v.name).toLowerCase().includes(q))continue;n++;const b=node('button','');b.style.textAlign='left';b.setAttribute('aria-pressed',String(k===selected));b.append(node('strong',k+' · '+v.name),node('div',v.rows?.length?'$'+fmt(v.rows.at(-1).close)+' · '+v.rows.at(-1).date:'수집 대기','muted'));b.onclick=()=>{selected=k;list();render()};$('list').append(b)}$('empty').hidden=n!==0}function metric(label,value){const c=node('div','','card');c.append(node('span',label),node('strong',value));return c}function render(){const v=S[selected],rows=v.rows||[],r=rows.at(-1);$('title').textContent=selected+' · '+v.name;$('status').textContent='상태 '+({ok:'정상',cached:'최근 수집',stale:'이전 데이터',unavailable:'수집 대기'}[v.status]||v.status)+' · '+(v.checked_at||'확인 시각 없음')+(r?' · 최신 거래일 '+r.date:'');$('metrics').replaceChildren(metric('종가 USD',r?'$'+fmt(r.close):'—'),metric('일간 등락',sign(r?.return_pct)),metric('거래량',fmt(r?.volume,0)),metric('RSI14',fmt(r?.rsi14,1)));$('rows').replaceChildren();for(const p of rows.slice(-7).reverse()){const tr=document.createElement('tr');for(const t of [p.date,fmt(p.close),sign(p.return_pct),fmt(p.volume,0),fmt(p.rsi14,1)])tr.append(node('td',t));$('rows').append(tr)}$('model').replaceChildren();const msg=node('p',selected==='NVDA'?'NVDA AI 모델 및 백테스트 연구가 연결되어 있습니다.':'시세·기술지표 조회용입니다. 뉴스 감성 및 해당 종목별 모델은 미학습 상태입니다.');$('model').append(msg);if(selected==='NVDA'){const a=node('a','AI 예측 보기');a.href='risk.html';$('model').append(a)}draw(rows)}function draw(rows){const c=$('chart'),w=Math.max(280,c.clientWidth),h=275,dpr=devicePixelRatio||1;c.width=Math.round(w*dpr);c.height=Math.round(h*dpr);const ctx=c.getContext('2d');ctx.scale(dpr,dpr);ctx.clearRect(0,0,w,h);if(!rows.length){ctx.fillStyle='#60727e';ctx.fillText('확보된 시세가 없습니다.',20,30);$('chartnote').textContent='';return}const vals=rows.flatMap(r=>[r.close,r.sma5,r.sma20]).filter(Number.isFinite),lo=Math.min(...vals),hi=Math.max(...vals),pad=Math.max((hi-lo)*.1,.01),min=lo-pad,max=hi+pad,L=50,R=w-14,T=20,B=h-28;const x=i=>L+i/Math.max(1,rows.length-1)*(R-L),y=v=>B-(v-min)/(max-min)*(B-T);ctx.font='11px system-ui';ctx.fillStyle='#60727e';ctx.strokeStyle='#e4e9eb';for(let i=0;i<=4;i++){let v=min+(max-min)*i/4;ctx.beginPath();ctx.moveTo(L,y(v));ctx.lineTo(R,y(v));ctx.stroke();ctx.fillText(fmt(v),2,y(v)+3)}for(const [k,color] of [['close','#285779'],['sma5','#a57b3c'],['sma20','#23846f']]){ctx.beginPath();ctx.strokeStyle=color;ctx.lineWidth=k==='close'?2.5:1.5;let started=false;rows.forEach((r,i)=>{if(!Number.isFinite(r[k])){started=false;return}if(started)ctx.lineTo(x(i),y(r[k]));else{ctx.moveTo(x(i),y(r[k]));started=true}});ctx.stroke()}ctx.fillText(rows[0].date,L,h-5);const tx=rows.at(-1).date;ctx.fillText(tx,R-ctx.measureText(tx).width,h-5);$('chartnote').textContent='종가 (파랑) · SMA5 (황갈색) · SMA20 (초록) · '+rows.length+'개 관측'}$('search').addEventListener('input',list);$('go').onclick=()=>{const ex=$('exchange').value,s=$('external').value.trim().toUpperCase();if(!(ex==='KRX'?/^\d{6}$/.test(s):/^[A-Z][A-Z0-9.\-]{0,9}$/.test(s))){$('externalerror').textContent='거래소에 맞는 종목 코드를 입력하세요.';return}$('externalerror').textContent='외부 시세 페이지를 엽니다.';window.open('https://www.tradingview.com/symbols/'+ex+'-'+encodeURIComponent(s.replace('.','-'))+'/','_blank','noopener')};window.addEventListener('resize',()=>draw(S[selected].rows||[]));list();render();</script></main></body></html>'''
    (out/'explore.html').write_text(s,encoding='utf-8')
def add_nav(out):
    for name in ('index.html','news.html','risk.html','explain.html'):
        p=out/name;s=p.read_text(encoding='utf-8');s=s.replace('</nav>','<a href="explore.html">종목 탐색</a><a href="backtest.html">백테스트</a></nav>',1);p.write_text(s,encoding='utf-8')
def selftest():
    # Synthetic deterministic unit tests only; results never published as market data.
    dates=['a','b','c','d','e','f','g'];f=pd.DataFrame({'open':[100]*7,'close':[100,110,120,130,110,90,100]},index=dates)
    ds=[{'date':'a','target_end':'d','long':{'baseline':True,'proposed':False}},{'date':'b','target_end':'e','long':{'baseline':True,'proposed':True}},{'date':'d','target_end':'g','long':{'baseline':False,'proposed':True}}]
    w=execution_windows(f,ds);assert len(w)==2 and w[1]['start']=='e';b=simulate(f,w,fee=0)
    assert abs(b['metrics']['baseline']['return']-.3)<1e-12 and abs(b['metrics']['proposed']['return'])<1e-12 and abs(b['metrics']['buy_hold']['return'])<1e-12
    b=simulate(f,w,fee=.001);assert abs(b['metrics']['baseline']['return']-(1.3*.999**2-1))<1e-12 and b['metrics']['buy_hold']['mdd']<0
    assert metrics([1.,1.,1.])['sharpe'] is None;assert simulate(f,[])['status']=='waiting';print('Sprint13 non-overlap, next-open, cost, MDD, Sharpe and missing-window tests passed')
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('mode',choices=['run','test']);p.add_argument('--out',type=Path,default=Path('site'));a=p.parse_args()
    if a.mode=='test':selftest()
    else:backtest(a.out);explorer(a.out);add_nav(a.out)
