"""Sprint 18: weekly correlation and portfolio scenario analysis.
Only aggregated statistics are published; raw provider price histories stay in runner.
No missing price/FX imputation; no orders, recommendations or live forecasts.
"""
import argparse, datetime as dt, json, math
from pathlib import Path
import numpy as np
import pandas as pd
import pandas_market_calendars as mcal
import sprint12 as archive
import sprint14 as multi
import sprint15 as wide

UTC=dt.timezone.utc
W=dt.timedelta(days=7)
NAMES={'NVDA':'NVIDIA',**multi.SYMBOLS,**wide.SYMBOLS}
MIN=12
WINDOWS=(26,52)

def monday(d):
    d=dt.date.fromisoformat(d) if isinstance(d,str) else d
    return d-dt.timedelta(days=d.weekday())

def number(x):
    try:v=float(x);return v if math.isfinite(v) and v>0 else None
    except (ValueError,TypeError):return None

def week_returns(raw,sessions,fx=None):
    # Each complete calendar week uses its expected last session, not just latest available bar.
    ends={}
    for d in sorted(sessions):ends[monday(d)]=d
    prices={r['date']:number(r.get('close')) for r in raw}
    closes={}
    for w,d in ends.items():
        p=prices.get(d); q=number(fx.get(d)) if fx is not None else 1.
        if p is not None and q is not None:closes[w]=p/q
    values={}
    for w,p in closes.items():
        if w-W in closes:
            v=p/closes[w-W]-1
            if math.isfinite(v):values[w.isoformat()]=v
    return values

def series(k,raw,current_week,fx=None):
    if not raw:return {},0,None
    start=min(r['date'] for r in raw);end=(current_week-dt.timedelta(days=1)).isoformat()
    if start>end:return {},0,max(r['date'] for r in raw)
    cal=mcal.get_calendar('XKRX' if k in wide.KR else 'NYSE' if k in wide.ETF or k=='SPX' else 'NASDAQ')
    sessions=cal.schedule(start_date=start,end_date=end).index.strftime('%Y-%m-%d').tolist()
    v=week_returns(raw,sessions,fx)
    return v,len(sessions),max(r['date'] for r in raw)

def recent(v,current_week,n):return {d:x for d,x in v.items() if (current_week-dt.timedelta(weeks=n)).isoformat()<=d<current_week.isoformat()}

def corr_table(data,keys):
    rows=[]
    for a in keys:
        line=[]
        for b in keys:
            common=sorted(set(data[a])&set(data[b]));n=len(common);v=None
            if n>=MIN:
                x=np.array([data[a][d] for d in common]);y=np.array([data[b][d] for d in common])
                if np.std(x)>1e-12 and np.std(y)>1e-12:v=float(np.clip(np.corrcoef(x,y)[0,1],-1,1))
            line.append({'r':v,'n':n,'start':common[0] if common else None,'end':common[-1] if common else None})
        rows.append(line)
    return rows

def longest_block(dates):
    longest=[];current=[]
    for d in dates:
        if current and dt.date.fromisoformat(d)-dt.date.fromisoformat(current[-1])!=W:current=[]
        current.append(d)
        if len(current)>=len(longest):longest=list(current)
    return longest

def stats(x):
    # Portfolio weekly returns, equal weight rebalanced at each week boundary, frictionless.
    a=np.asarray(x,dtype=float)
    sd=float(a.std(ddof=1));mean=float(a.mean());loss=-a;cut=float(np.quantile(loss,.95));tail=loss[loss>=cut]
    path=np.r_[1.,np.cumprod(1+a)];mdd=float(np.min(path/np.maximum.accumulate(path)-1))
    return {'annual_vol':sd*math.sqrt(52),'annual_mean':mean*52,'sharpe':mean/sd*math.sqrt(52) if sd>1e-12 else None,'hist_var':max(0.,cut),'hist_es':max(0.,float(tail.mean())),'cumulative':float(path[-1]-1),'mdd':mdd}

def scope(data,keys):
    eligible=[k for k in keys if len(data[k])>=MIN]
    excluded=[k for k in keys if k not in eligible]
    common=sorted(set.intersection(*(set(data[k]) for k in eligible))) if eligible else []
    result={'keys':eligible,'excluded':excluded,'n':len(common),'start':common[0] if common else None,'end':common[-1] if common else None,'status':'waiting'}
    if len(common)<MIN or not eligible:return result
    x=np.array([[data[k][d] for k in eligible] for d in common],dtype=float)
    cov=np.atleast_2d(np.cov(x,rowvar=False,ddof=1));mu=x.mean(axis=0)
    if not np.isfinite(cov).all() or np.linalg.eigvalsh(cov).min()<-1e-10:raise ValueError('covariance invalid')
    result.update(status='ready',mean=mu.tolist(),cov=cov.tolist())
    block=longest_block(common);result['block']={'n':len(block),'start':block[0] if block else None,'end':block[-1] if block else None}
    if len(block)>=MIN:
        b=x[[common.index(d) for d in block]];result['presets']={'concentrated':stats(b[:,0]),'equal':stats(b.mean(axis=1)),'reference':eligible[0]}
    else:result['presets']=None
    return result

def run(out):
    h=archive.load(out/'history.json');md=archive.load(Path('multi-work.json'));mw=archive.load(Path('marketwide-work.json'));p=archive.load(out/'platform.json');now=dt.datetime.now(UTC);current=monday(now.date())
    fx=h['macros'].get('DEXKOUS',{});keys=list(NAMES);local={};usd={};info={}
    for k in keys:
        raw=list((h['prices'] if k=='NVDA' else (md if k in md['stocks'] else mw)['stocks'][k]['prices']).values())
        local[k],_,latest=series(k,raw,current)
        usd[k]=series(k,raw,current,fx)[0] if k in wide.KR else local[k]
        asset=next((a for a in p['assets'] if a['ticker']==k),{})
        info[k]={'name':NAMES[k],'region':'KR' if k in wide.KR else 'US','index':k in wide.INDEX,'weeks':len(local[k]),'usd_weeks':len(usd[k]),'last_price':latest,'quality':asset.get('quality','unknown')}
    results={}
    for n in WINDOWS:
        loc={k:recent(local[k],current,n) for k in keys};u={k:recent(usd[k],current,n) for k in keys}
        invest=[k for k in keys if k not in wide.INDEX]
        results[str(n)]={'correlation':corr_table(loc,keys),'scopes':{'US':scope(loc,[k for k in invest if k not in wide.KR]),'KR':scope(loc,[k for k in invest if k in wide.KR]),'GLOBAL':scope(u,invest)}}
    data={'schema':'signalboard-portfolio-v1','generated_at':now.isoformat(),'last_complete_week':(current-W).isoformat(),'keys':keys,'assets':info,'periods':results,'min_weeks':MIN,'method':'weekly last expected exchange session; exact FX on KRX end date; pairwise correlation, common-case covariance; local-currency correlation; US USD/KR KRW/global USD; no raw prices published'}
    archive.dump(out/'portfolio.json',data);render(out,data)
    print('Sprint18 coverage',json.dumps({'assets':{k:{'weeks':v['weeks'],'usd_weeks':v['usd_weeks']} for k,v in info.items()},'scopes':{n:{k:{'n':s['n'],'assets':len(s['keys']),'status':s['status'],'presets':s.get('presets')} for k,s in period['scopes'].items()} for n,period in results.items()}},ensure_ascii=False),flush=True)

def render(out,data):
    from sprint13 import page
    body=page('포트폴리오 리스크 · 분산투자 실험')
    body+=r'''<style>
#p-controls,.inline-controls{display:flex;gap:12px;align-items:center;flex-wrap:wrap}.topinfo{color:#526875;font-size:13px}.pgrid{display:grid;grid-template-columns:minmax(260px,1fr) minmax(320px,1.7fr);gap:18px}.weight-row{display:grid;grid-template-columns:1fr 82px 66px;gap:8px;align-items:center;padding:6px 0;border-bottom:1px solid #edf0f2}.weight-row input{width:100%;min-width:0;text-align:right}.weight-row label{font-size:13px;overflow-wrap:anywhere}.weight-row small{text-align:right}.weight-list{max-height:430px;overflow:auto}.chartpanel{padding:12px;border:1px solid #dce3e7;border-radius:7px;margin-top:12px}canvas{display:block;width:100%;height:285px}.metric-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(125px,1fr));gap:8px}.metric{background:#f7f9fa;border:1px solid #e2e8ec;padding:12px;border-radius:7px}.metric strong{display:block;font-size:21px;line-height:1.5;font-variant-numeric:tabular-nums}.metric small{display:block;color:#60727e}.heat-wrap{overflow:auto;max-height:650px}.heat-table{border-collapse:separate;border-spacing:2px;font-size:12px;min-width:820px}.heat-table th{position:sticky;top:0;background:#fff;z-index:1}.heat-table th:first-child{left:0;z-index:3}.heat-table tbody th{position:sticky;left:0;top:auto;background:#fff;z-index:2}.heat-table td{padding:0;text-align:center;border:none}.heat-table button{width:100%;min-width:37px;min-height:30px;border:0;border-radius:3px;font:inherit;cursor:pointer}.legend{display:flex;gap:4px;align-items:center;font-size:12px;margin:8px 0}.legend i{width:26px;height:12px;display:inline-block}.muted-note{font-size:12px;color:#647785}.notice{background:#edf2f5;border-left:3px solid #557d96;padding:12px;margin:12px 0}#rc td:first-child{text-align:left}#rc td:nth-child(2){min-width:78px}input[type=number],select,button{font:inherit}button{cursor:pointer}#preset h3{margin-top:10px}@media(max-width:760px){.pgrid{grid-template-columns:1fr}.weight-list{max-height:330px}canvas{height:240px}.heat-wrap{max-height:440px}}
</style><p class="topinfo">실제 완료 주간 가격 데이터 기반 · 역사적 분석 및 가상 비중 실험 · 자동 갱신 <span id="stamp"></span></p>
<section class="panel"><h2>1. 자산 간 상관관계</h2><div id="p-controls"><label for="horizon">관측 기간</label><select id="horizon"><option value="26">최근 26주</option><option value="52" selected>최근 52주</option></select><label for="filter">표시 시장</label><select id="filter"><option value="ALL">전체 자산</option><option value="US">미국</option><option value="KR">국내</option></select></div><p>현지 통화 주간 수익률 Pearson 상관계수. 같은 주의 관측된 수익률만 결합하며 최소 12개 표본이 필요합니다. 셀을 누르면 기간과 표본 수를 확인할 수 있습니다.</p><div class="legend"><span>-1</span><i style="background:#427fa9"></i><i style="background:#a7c6d8"></i><i style="background:#f0f2f3"></i><i style="background:#ebc0b9"></i><i style="background:#b4594e"></i><span>+1</span><span> · 회색 — 미확보</span></div><div class="heat-wrap"><table class="heat-table" id="heat"></table></div><p id="pair" role="status" class="notice">셀을 선택하여 상관계수와 공통 표본을 확인하세요.</p></section>
<section class="panel"><h2>2. 포트폴리오 비중 실험</h2><div class="inline-controls"><label for="scope">투자 대상</label><select id="scope"><option value="US">미국 주식·ETF (USD)</option><option value="KR">국내 주식·ETF (KRW)</option><option value="GLOBAL">국내외 혼합 (USD 환산)</option></select><button id="equal" type="button">동일 비중</button><button id="single" type="button">첫 종목 집중</button></div><p id="coverage" role="status"></p><div class="pgrid"><div><h3>가상 비중 설정</h3><p class="muted-note">0~100 입력값은 상대 비중으로 정규화됩니다. 공매도·레버리지 없음. 개인 정보나 실제 보유 내역은 전송하지 않습니다.</p><div id="weights" class="weight-list"></div></div><div><h3>리스크 측정</h3><div id="metrics" class="metric-grid"></div><p id="risknote" class="muted-note"></p><div class="chartpanel"><h3>가상 배분 분산도</h3><canvas id="scatter" role="img" aria-label="가상 비중별 연율 변동성과 과거 평균 수익률 산점도"></canvas><p class="muted-note">회색 점: 고정 난수 가상 비중 300개 · 파란 점: 동일 비중 · 붉은 점: 현재 설정. 과거 표본의 평균과 공분산을 이용한 비교이며 미래 예상 수익률이나 추천 포트폴리오가 아닙니다.</p></div><h3>위험 기여도</h3><div class="tablewrap"><table id="rc"><thead><tr><th>종목</th><th>정규 비중</th><th>분산 기여율</th></tr></thead><tbody></tbody></table></div></div></div></section>
<section class="panel" id="preset"><h2>3. 과거 표본 분산 효과 비교</h2><div id="back"></div><p class="muted-note">동일한 연속 관측 주간에서 첫 종목 집중과 전체 동일 비중을 비교합니다. 주간 재조정, 거래비용·세금·배당·분할 조정 여부 미반영. 과거 기간 결과는 미래 성과를 보장하지 않습니다.</p></section>
<section class="panel"><h2>4. 데이터 품질 및 계산 기준</h2><div class="tablewrap"><table><thead><tr><th>자산</th><th>현지 주간 표본</th><th>USD 환산 표본</th><th>최신 가격일</th><th>가격 상태</th></tr></thead><tbody id="quality"></tbody></table></div><p>완료된 달력 주의 거래소 마지막 예정 거래일 종가를 사용합니다. 이전 주 또는 현재 주의 예정 종가가 누락되면 해당 수익률은 결측 처리합니다. 해외 혼합 실험의 국내 자산은 동일 날짜 DEXKOUS(원/USD) 관측값으로 환산하며, 환율 누락일은 제외합니다. 한국·미국 장 마감 및 환율 고시 시간은 다르므로 동시 체결 수익률은 아닙니다. 표본별 공통 관측 수가 다르고 12주 수준에서는 추정 불확실성이 큽니다. 지수는 상관관계에만 포함합니다.</p><p>공분산은 동일한 공통 주간에서 추정합니다. 연율화 변동성 √52, 산술 평균 ×52, Sharpe 무위험 수익률 0 가정. 정규분포 기반 1주 VaR 95% 및 ES는 모형 추정치이며 손실 한도가 아닙니다. 실제 역사적 VaR/ES는 연속 구간 비교 표에서만 계산합니다. 원시 종가 대신 집계된 통계만 게시합니다.</p><p><a href="portfolio.json">집계 검증 데이터</a> · <a href="platform.html">통합 리스크</a> · <a href="ablation.html">감성 모델 검증</a></p></section>'''
    body+='<script type="application/json" id="payload">'+json.dumps(data,ensure_ascii=False,allow_nan=False).replace('<','\\u003c')+'</script>'
    body+=r'''<script>
'use strict';const D=JSON.parse(document.getElementById('payload').textContent),$=id=>document.getElementById(id),E=(tag,text)=>{let n=document.createElement(tag);if(text!==undefined)n.textContent=text;return n};const fmt=(v,d=2)=>typeof v==='number'&&Number.isFinite(v)?v.toFixed(d):'—',pct=v=>typeof v==='number'&&Number.isFinite(v)?fmt(v*100)+'%':'—';const label=k=>k+' · '+D.assets[k].name;let S=null,weights={},points=[];const period=()=>D.periods[$('horizon').value];$('stamp').textContent=new Date(D.generated_at).toLocaleString('ko-KR',{timeZone:'Asia/Seoul'})+' KST';function addRow(table,values,header=false){let tr=E('tr');for(const value of values)tr.append(E(header?'th':'td',value));table.append(tr);return tr}function heat(){let keys=D.keys.filter(k=>$('filter').value==='ALL'||D.assets[k].region===$('filter').value),table=$('heat');table.replaceChildren();let head=E('thead');addRow(head,['종목',...keys],true);table.append(head);let tb=E('tbody');for(const a of keys){let tr=E('tr');tr.append(E('th',a));for(const b of keys){let item=period().correlation[D.keys.indexOf(a)][D.keys.indexOf(b)],td=E('td'),btn=E('button',fmt(item.r));if(item.r===null)btn.style.background='#e8ebed';else{let t=Math.abs(item.r),target=item.r<0?[42,106,150]:[167,66,55];btn.style.background='rgb('+target.map(x=>Math.round(244+(x-244)*t)).join(',')+')';btn.style.color=t>.65?'white':'#22303b'}let msg=label(a)+' / '+label(b)+' · r '+fmt(item.r)+' · 공통 '+item.n+'주 · '+(item.start||'—')+' ~ '+(item.end||'—');btn.title=msg;btn.setAttribute('aria-label',msg);btn.onclick=()=>{$('pair').textContent=msg};td.append(btn);tr.append(td)}tb.append(tr)}table.append(tb);$('pair').textContent='셀을 선택하여 상관계수와 공통 표본을 확인하세요.'}
function calc(w){let mu=0,v=0,marg=[];for(let i=0;i<w.length;i++){mu+=w[i]*S.mean[i];let m=0;for(let j=0;j<w.length;j++)m+=S.cov[i][j]*w[j];marg.push(m);v+=w[i]*m}v=Math.max(0,v);let sd=Math.sqrt(v);return {mean:mu*52,vol:sd*Math.sqrt(52),sharpe:sd>1e-12?mu/sd*Math.sqrt(52):null,var95:Math.max(0,1.64485362695147*sd-mu),es95:Math.max(0,2.06271280750743*sd-mu),contrib:w.map((x,i)=>v>1e-20?x*marg[i]/v:null)}}
function normalized(){let a=S.keys.map(k=>Math.max(0,Math.min(100,Number(weights[k])||0))),s=a.reduce((x,y)=>x+y,0);return s>0?a.map(x=>x/s):null}function makePoints(){points=[];let state=123456789;const rng=()=>{state=(Math.imul(1664525,state)+1013904223)>>>0;return (state+.5)/4294967296};for(let n=0;n<300;n++){let w=S.keys.map(()=>-Math.log(rng())),sum=w.reduce((a,b)=>a+b,0);points.push(calc(w.map(x=>x/sum)))}}
function renderWeights(){let list=$('weights');list.replaceChildren();S.keys.forEach(k=>{let row=E('div');row.className='weight-row';let l=E('label',label(k));l.htmlFor='w-'+k;let input=E('input');input.id='w-'+k;input.type='number';input.min=0;input.max=100;input.step=1;input.value=weights[k];input.addEventListener('input',()=>{weights[k]=input.value;draw()});let rate=E('small','—');rate.id='rate-'+k;row.append(l,input,rate);list.append(row)})}
function metric(title,value,note){let n=E('div');n.className='metric';n.append(E('small',title),E('strong',value),E('small',note));$('metrics').append(n)}
function plot(current){let c=$('scatter'),ctx=c.getContext('2d'),rect=c.getBoundingClientRect(),w=Math.max(280,Math.round(rect.width)),h=Math.max(220,Math.round(rect.height)),scale=window.devicePixelRatio||1;c.width=w*scale;c.height=h*scale;ctx.scale(scale,scale);ctx.clearRect(0,0,w,h);if(!S||S.status!=='ready')return;let eq=calc(S.keys.map(()=>1/S.keys.length)),all=[...points,eq,...(current?[current]:[])],pad={l:55,r:16,t:12,b:38},x0=Math.max(0,Math.min(...all.map(a=>a.vol))-.02),x1=Math.max(x0+.01,Math.max(...all.map(a=>a.vol))+.02),y0=Math.min(...all.map(a=>a.mean))-.02,y1=Math.max(y0+.01,Math.max(...all.map(a=>a.mean))+.02),X=v=>pad.l+(v-x0)/(x1-x0)*(w-pad.l-pad.r),Y=v=>h-pad.b-(v-y0)/(y1-y0)*(h-pad.t-pad.b);ctx.font='11px system-ui';ctx.fillStyle='#536675';ctx.strokeStyle='#e2e8ec';for(let i=0;i<=4;i++){let vx=x0+(x1-x0)*i/4,vy=y0+(y1-y0)*i/4;ctx.beginPath();ctx.moveTo(X(vx),pad.t);ctx.lineTo(X(vx),h-pad.b);ctx.moveTo(pad.l,Y(vy));ctx.lineTo(w-pad.r,Y(vy));ctx.stroke();ctx.textAlign='center';ctx.fillText(fmt(vx*100,0)+'%',X(vx),h-pad.b+15);ctx.textAlign='right';ctx.fillText(fmt(vy*100,0)+'%',pad.l-5,Y(vy)+4)}ctx.textAlign='center';ctx.fillText('연율 변동성',w/2,h-5);function dot(a,color,r){ctx.fillStyle=color;ctx.beginPath();ctx.arc(X(a.vol),Y(a.mean),r,0,Math.PI*2);ctx.fill()}points.forEach(a=>dot(a,'rgba(98,115,128,.32)',2.4));dot(eq,'#2c729d',5);if(current)dot(current,'#b4594e',6)}
function draw(){let m=$('metrics');m.replaceChildren();let tb=$('rc').querySelector('tbody');tb.replaceChildren();if(!S||S.status!=='ready'){m.append(E('p','공통 관측 표본 부족: 계산 보류'));$('risknote').textContent='';plot(null);return}let w=normalized();S.keys.forEach((k,i)=>{$('rate-'+k).textContent=w?pct(w[i]):'—'});if(!w){m.append(E('p','한 개 이상의 비중을 입력하세요.'));$('risknote').textContent='';plot(null);return}let r=calc(w),eq=calc(w.map(()=>1/w.length));metric('연율 변동성',pct(r.vol),'주간 표본 기준');metric('1주 VaR 95%',pct(r.var95),'정규분포 모형');metric('1주 ES 95%',pct(r.es95),'정규분포 모형');metric('과거 산술 평균',pct(r.mean),'연율화, 예측 아님');metric('Sharpe',fmt(r.sharpe),'무위험 0 가정');metric('동일 비중 대비 변동성',pct(r.vol-eq.vol),'퍼센트포인트 차이');$('risknote').textContent='주간 표본 '+S.n+'개 · 추정 구간 '+S.start+' ~ '+S.end+' · 실제 손실은 VaR/ES를 초과할 수 있습니다.';S.keys.forEach((k,i)=>addRow(tb,[label(k),pct(w[i]),pct(r.contrib[i])]));plot(r)}
function presets(){let b=$('back');b.replaceChildren();if(!S||!S.presets){b.append(E('p','최소 12개의 연속 공통 주간이 없어 과거 누적·MDD 비교를 보류합니다.'));return}let p=S.presets;b.append(E('p','비교 구간 '+S.block.start+' ~ '+S.block.end+' · '+S.block.n+'주 · 집중 종목 '+label(p.reference)));let wrap=E('div');wrap.className='tablewrap';let t=E('table');addRow(t,['가상 전략','누적수익률','연율 변동성','MDD','Sharpe','역사적 1주 VaR','역사적 1주 ES'],true);for(const [k,name] of [['concentrated','첫 종목 100%'],['equal','동일 비중']]){let v=p[k];addRow(t,[name,pct(v.cumulative),pct(v.annual_vol),pct(v.mdd),fmt(v.sharpe),pct(v.hist_var),pct(v.hist_es)])}wrap.append(t);b.append(wrap)}
function change(){S=period().scopes[$('scope').value];$('coverage').textContent='공통 표본 '+S.n+'주 · 사용 '+S.keys.length+'종목 · 제외 '+(S.excluded.map(label).join(', ')||'없음')+' · '+(S.start||'—')+' ~ '+(S.end||'—');weights=Object.fromEntries(S.keys.map(k=>[k,100/S.keys.length]));renderWeights();if(S.status==='ready')makePoints();else points=[];draw();presets();$('equal').disabled=S.status!=='ready';$('single').disabled=S.status!=='ready'}function setweights(single){S.keys.forEach((k,i)=>weights[k]=single?(i===0?100:0):100/S.keys.length);renderWeights();draw()}
$('horizon').onchange=()=>{heat();change()};$('filter').onchange=heat;$('scope').onchange=change;$('equal').onclick=()=>setweights(false);$('single').onclick=()=>setweights(true);window.addEventListener('resize',()=>{if(S&&S.status==='ready')draw()});for(const k of D.keys){let v=D.assets[k];addRow($('quality'),[label(k),String(v.weeks),String(v.usd_weeks),v.last_price||'—',({ok:'정상',stale:'지연',missing:'미수집'})[v.quality]||'미확인'])}heat();change();
</script></main></body></html>'''
    (out/'portfolio.html').write_text(body,encoding='utf-8')
    for p in out.glob('*.html'):
        if p.name in ('research.html','portfolio.html'):continue
        s=p.read_text(encoding='utf-8');s=s.replace('</nav>','<a href="portfolio.html">포트폴리오</a></nav>',1);p.write_text(s,encoding='utf-8')

def test():
    days=['2026-01-02','2026-01-09','2026-01-16','2026-01-23'];raw=[{'date':d,'close':p} for d,p in zip(days,[100,110,121,133.1])]
    r=week_returns(raw,days);assert len(r)==3 and all(abs(x-.1)<1e-9 for x in r.values())
    assert len(week_returns(raw[:1]+raw[2:],days))==1
    assert len(week_returns(raw,days,{days[0]:1300,days[1]:1300,days[3]:1300}))==1
    dates=[(dt.date(2026,1,5)+i*W).isoformat() for i in range(15)];a={d:(i-7)/100 for i,d in enumerate(dates)};b={d:-v for d,v in a.items()};c=corr_table({'a':a,'b':b},['a','b']);assert c[0][1]['r']<-0.999 and c[0][1]['n']==15
    s=scope({'a':a,'b':b},['a','b']);assert s['status']=='ready' and s['n']==15 and abs(s['presets']['equal']['annual_vol'])<1e-10
    assert s['presets']['equal']['mdd']==0 and s['presets']['concentrated']['mdd']<0 and len(longest_block(dates[:3]+dates[5:]))==10
    assert scope({'a':{},'b':b},['a','b'])['excluded']==['a']
    print('Sprint18 weekly gaps, FX gaps, Pearson correlation, covariance, diversification and drawdown tests passed')

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('mode',choices=['run','test']);p.add_argument('--out',type=Path,default=Path('site'));a=p.parse_args()
    if a.mode=='run':run(a.out)
    else:test()
