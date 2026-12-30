"""Sprint 19: independent cross-asset monitor; derived statistics, no signals to trade."""
import argparse, csv, datetime as dt, html, io, json, math, re, urllib.request, urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import xml.etree.ElementTree as ET
import numpy as np
import pandas as pd
import market_data as market


PAGE='https://sunghyunkimm.github.io/signalboard-demo/'
FED='https://www.federalreserve.gov/Releases/H10/Hist/'
TREASURY='https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml'
WB='https://www.worldbank.org/en/research/commodity-markets'
ASSETS={
 'USDKRW':('달러/원','환율','KRW/USD','price'), 'EURUSD':('유로/달러','환율','USD/EUR','price'),
 'USDJPY':('달러/엔','환율','JPY/USD','price'), 'USD_BROAD':('달러 광의지수','환율','index','price'),
 'US2Y':('미국 국채 2년','국채금리','%','yield'), 'US10Y':('미국 국채 10년','국채금리','%','yield'),
 'GOLD':('금','원자재','USD/oz','price'), 'SILVER':('은','원자재','USD/oz','price'),
 'WTI':('WTI 원유','원자재','USD/bbl','price'), 'BTC':('비트코인','가상자산','USD','crypto'),
 'ETH':('이더리움','가상자산','USD','crypto'), 'VIX':('VIX','변동성','point','vix')}
TODAY=dt.datetime.now(dt.timezone.utc).date()
START=TODAY-dt.timedelta(days=400)


def fetch(url, binary=False):
    req=urllib.request.Request(url,headers={'User-Agent':'SignalBoard academic market monitor/1.0','Accept':'*/*'})
    with urllib.request.urlopen(req,timeout=18) as r:
        data=r.read(18_000_001)
    if len(data)>18_000_000:raise ValueError('response too large')
    return data if binary else data.decode('utf-8',errors='replace')


def clean(rows,kind='price',monthly=False):
    out={}
    for d,v in rows:
        try:
            d=pd.Timestamp(d).date();v=float(str(v).replace(',',''))
            if d<START or d>=TODAY or not math.isfinite(v):continue
            if kind!='yield' and v<=0:continue
            if monthly and (d.year,d.month)>=(TODAY.year,TODAY.month):continue
            out[d.isoformat()]=v
        except (TypeError,ValueError,OverflowError):continue
    return pd.Series(out,dtype=float).sort_index()


def fed(key):
    url={'USDKRW':FED+'dat00_ko.htm','EURUSD':FED+'dat00_eu.htm','USDJPY':FED+'dat00_ja.htm','USD_BROAD':'https://www.federalreserve.gov/releases/h10/summary/jrxwtfb_nb.htm'}[key]
    parser=market.ReleaseTable();parser.feed(fetch(url));rows=[]
    for row in parser.rows:
        if len(row)!=2:continue
        try:rows.append((dt.datetime.strptime(row[0],'%d-%b-%y'),row[1]))
        except ValueError:pass
    return rows,'Federal Reserve H.10 (광의 달러지수는 DXY 아님)',url,'daily'


def treasury(key):
    col={'US2Y':'BC_2YEAR','US10Y':'BC_10YEAR'}[key];rows=[]
    for y in {TODAY.year,START.year}:
        try:
            url=TREASURY+'?'+urllib.parse.urlencode({'data':'daily_treasury_yield_curve','field_tdr_date_value':y})
            root=ET.fromstring(fetch(url))
            for row in root.iter():
                if row.tag.split('}')[-1]!='properties':continue
                fields={x.tag.split('}')[-1]:x.text for x in row}
                if fields.get('NEW_DATE') and fields.get(col):rows.append((fields['NEW_DATE'][:10],fields[col]))
        except Exception as e:print('Treasury',y,type(e).__name__,flush=True)
    return rows,'US Treasury daily par yield curve (CMT)',TREASURY,'daily'


def fred(code):
    url='https://fred.stlouisfed.org/graph/fredgraph.csv?'+urllib.parse.urlencode({'id':code,'cosd':START.isoformat()})
    rows=[(r.get('observation_date') or r.get('DATE'),r.get(code)) for r in csv.DictReader(io.StringIO(fetch(url)))]
    return rows,'FRED '+code,'https://fred.stlouisfed.org/series/'+code,'daily'


def cboe():
    url='https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv'
    rows=[(r.get('DATE'),r.get('CLOSE')) for r in csv.DictReader(io.StringIO(fetch(url)))]
    return rows,'Cboe VIX official closing index','https://www.cboe.com/tradable_products/vix/vix_historical_data/','daily'


def kraken(key):
    pair={'BTC':'XBTUSD','ETH':'ETHUSD'}[key];url='https://api.kraken.com/0/public/OHLC?pair='+pair+'&interval=1440'
    obj=json.loads(fetch(url));result=obj.get('result',{});data=next(v for k,v in result.items() if k!='last')
    return [(dt.datetime.fromtimestamp(int(r[0]),dt.timezone.utc),r[4]) for r in data[:-1]],'Kraken USD spot (UTC completed daily candles)','https://docs.kraken.com/api/docs/rest-api/get-ohlc-data/','daily'


def yahoo(symbol,label):
    url='https://query1.finance.yahoo.com/v8/finance/chart/'+urllib.parse.quote(symbol,safe='')+'?range=1y&interval=1d'
    obj=json.loads(fetch(url))['chart']['result'][0]
    rows=zip([dt.datetime.fromtimestamp(x,dt.timezone.utc) for x in obj['timestamp']],obj['indicators']['quote'][0]['close'])
    return list(rows),label,'https://finance.yahoo.com/quote/'+urllib.parse.quote(symbol,safe='')+'/','daily'


def stooq(symbol):
    url='https://stooq.com/q/d/l/?s='+symbol+'&i=d&d1='+START.strftime('%Y%m%d')+'&d2='+TODAY.strftime('%Y%m%d')
    rows=[(r.get('Date'),r.get('Close')) for r in csv.DictReader(io.StringIO(fetch(url)))]
    return rows,'Stooq '+symbol.upper()+' (spot USD/oz)','https://stooq.com/q/?s='+symbol,'daily'


def worldbank():
    # Discover the official monthly workbook from the public commodity page; no hard-coded edition.
    page=html.unescape(fetch(WB));links=re.findall(r'https?://[^\s"<>]+CMO-Historical-Data-Monthly\.xlsx',page,re.I)
    if not links:raise ValueError('monthly workbook link not found')
    url=links[0];book=pd.ExcelFile(io.BytesIO(fetch(url,True)),engine='openpyxl')
    tab=next(s for s in book.sheet_names if 'monthly' in s.lower() and 'price' in s.lower());frame=pd.read_excel(book,sheet_name=tab,header=None)
    result={}
    for key,pattern in {'GOLD':'gold','SILVER':'silver','WTI':'crude oil, wti'}.items():
        column=next((c for c in frame.columns if any(str(x).strip().lower()==pattern for x in frame[c].iloc[:12])),None)
        if column is None:continue
        rows=[]
        for d,v in zip(frame.iloc[:,0],frame[column]):
            m=re.fullmatch(r'(\d{4})M(\d{2})',str(d).strip())
            if m:rows.append((m.group(1)+'-'+m.group(2)+'-01',v))
        result[key]=(rows,'World Bank Pink Sheet monthly average (현물 월평균)',WB,'monthly')
    return result


def sources(key):
    if key in ('USDKRW','EURUSD','USDJPY','USD_BROAD'):
        return [lambda:fed(key),lambda:fred({'USDKRW':'DEXKOUS','EURUSD':'DEXUSEU','USDJPY':'DEXJPUS','USD_BROAD':'DTWEXBGS'}[key])]
    if key in ('US2Y','US10Y'):return [lambda:treasury(key),lambda:fred('DGS2' if key=='US2Y' else 'DGS10')]
    if key=='VIX':return [cboe,lambda:fred('VIXCLS')]
    if key in ('BTC','ETH'):return [lambda:kraken(key),lambda:yahoo(key+'-USD','Yahoo Finance '+key+' USD spot reference')]
    if key=='WTI':return [lambda:fred('DCOILWTICO'),lambda:yahoo('CL=F','Yahoo Finance WTI continuous futures (not spot)')]
    return [lambda:stooq('xauusd' if key=='GOLD' else 'xagusd'),lambda:yahoo('GC=F' if key=='GOLD' else 'SI=F','Yahoo Finance continuous futures (not spot)')]


def metrics(key,s,source,url,freq):
    name,group,unit,kind=ASSETS[key];n=len(s);monthly=freq=='monthly';absolute=kind in ('yield','vix');factor=100 if kind=='yield' else 1
    step=(1,4) if monthly else (5,20);period=min(4 if monthly else 20,n)
    def diff(a,b):return (a-b)*factor if absolute else (a/b-1)*100
    def change(k):return round(float(diff(s.iloc[-1],s.iloc[-k-1])),3) if n>k else None
    sample=s.iloc[-period:];std=float(sample.std());z=(float(s.iloc[-1])-float(sample.mean()))/std if std>0 else None
    if absolute:risk=float(s.diff().dropna().iloc[-period:].std())*factor; riskunit=('bp' if kind=='yield' else 'pt')+' 변화 표준편차'
    else:risk=float(s.pct_change().dropna().iloc[-period:].std())*100*math.sqrt(12 if monthly else 365 if kind=='crypto' else 252);riskunit='% 연율화'
    weekly=s.copy();weekly.index=pd.to_datetime(weekly.index);weekly=weekly.resample('W-SUN').last().dropna() if not monthly else weekly
    weekly=weekly.iloc[-26:];origin=weekly.iloc[0]
    chart=[{'date':d.date().isoformat(),'value':round(float(diff(v,origin) if absolute else v/origin*100),3)} for d,v in weekly.items()]
    latest=s.index[-1];age=(TODAY-dt.date.fromisoformat(latest)).days;stale=age>(65 if monthly else 10)
    return dict(id=key,name=name,group=group,unit=unit,kind=kind,source=source,url=url,frequency=freq,date=latest,age_days=age,status='stale' if stale else 'available',count=n,latest=round(float(s.iloc[-1]),4),short=change(step[0]),long=change(step[1]),windows=list(step),delta_unit='bp' if kind=='yield' else 'pt' if kind=='vix' else '%',risk=round(risk,3) if math.isfinite(risk) else None,risk_unit=riskunit,z=round(z,3) if z is not None else None,chart=chart,chart_unit='bp' if kind=='yield' else 'pt' if kind=='vix' else '기준=100')


HISTORY={}

def collect_one(key):
    kind=ASSETS[key][3]
    for get in sources(key):
        try:
            rows,source,url,freq=get();s=clean(rows,kind)
            if len(s)<25:raise ValueError('not enough observations')
            if (TODAY-dt.date.fromisoformat(s.index[-1])).days>15:raise ValueError('stale source')
            result=metrics(key,s,source,url,freq);HISTORY[key]=(s.copy(),source,url,freq);print('global',key,len(s),result['date'],source,flush=True);return result
        except Exception as e:print('global source unavailable',key,type(e).__name__,str(e)[:90],flush=True)
    return None


HTML='''<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>SignalBoard — 글로벌 자산</title><style>
:root{color-scheme:light;--ink:#19283c;--muted:#66778a;--line:#dbe3eb;--blue:#245e9b}*{box-sizing:border-box}body{margin:0;background:#f4f6f9;color:var(--ink);font:14px/1.55 system-ui,sans-serif}header{background:white;border-bottom:1px solid var(--line);padding:18px 4vw}header strong{font-size:20px;letter-spacing:-.5px}nav{display:flex;gap:18px;flex-wrap:wrap;margin-top:12px}a{color:var(--blue);text-decoration:none}a:hover{text-decoration:underline}main{max-width:1320px;margin:auto;padding:24px 4vw 50px}h1{font-size:29px;margin:0 0 5px}h2{font-size:18px;margin:0 0 10px}.muted{color:var(--muted);font-size:13px}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;margin:24px 0}.card,.panel{background:white;border:1px solid var(--line);border-radius:8px;padding:18px}.big{font-size:28px;font-weight:700;font-variant-numeric:tabular-nums}.panel{margin-top:16px}.tools{display:flex;gap:12px;flex-wrap:wrap;align-items:center;margin:14px 0}select{background:white;border:1px solid #afbfce;border-radius:5px;padding:8px;font:inherit;color:var(--ink)}.scroll{overflow:auto}table{border-collapse:collapse;width:100%;min-width:1000px;font-variant-numeric:tabular-nums}td,th{text-align:left;padding:11px 9px;border-bottom:1px solid #e8edf2;white-space:nowrap}th{background:#f6f8fa;color:#46576a;font-size:12px}tbody tr:hover{background:#f5f8fc}button{border:0;background:none;color:var(--blue);font:inherit;font-weight:650;cursor:pointer;text-align:left;padding:0}.pos{color:#08754d}.neg{color:#b63c42}.warn{color:#9b5c00}svg{width:100%;height:260px;display:block}footer{margin-top:24px;color:var(--muted)}@media(max-width:600px){main{padding:20px 12px}.panel{padding:12px}h1{font-size:24px}nav{gap:10px}}
</style></head><body><header><strong>SignalBoard</strong><nav><a href="./">시장 개요</a><a href="platform.html">다중 자산</a><a href="portfolio.html">포트폴리오 리스크</a><a href="ablation.html">모델 성능</a><a href="macroglobal.html" aria-current="page">글로벌 자산</a></nav></header><main><h1>글로벌 자산 모니터</h1><div class="muted">환율 · 국채금리 · 원자재 · 가상자산 · VIX | 일별 / 월별 관측치 기반 연구 지표</div><div id="cards" class="cards"></div><section class="panel"><h2>시장 스냅샷</h2><div class="tools"><label for="group">자산 유형</label><select id="group"><option value="all">전체</option><option>환율</option><option>국채금리</option><option>원자재</option><option>가상자산</option><option>변동성</option></select><span class="muted">종목 클릭 → 아래 추세 차트 · 관측일과 출처 확인</span></div><div class="scroll"><table><thead><tr><th>자산</th><th>최근 관측값</th><th>단기 변화</th><th>중기 변화</th><th>변동성</th><th>Z-score</th><th>관측일 / 상태</th><th>출처</th></tr></thead><tbody id="rows"></tbody></table></div><p class="muted">일별 단기/중기 = 최근 5/20개 관측 간격; 월별 = 1/4개월 관측 간격. 금리 bp, VIX pt, 나머지 %. 변동성은 가격은 연율화 수익률 표준편차, 금리·VIX는 관측 변화의 표준편차. Z-score는 최근 20개 일별 또는 4개 월별 관측값 대비 위치이며 AI 예측이 아닙니다.</p></section><section class="panel"><h2>자산별 최근 추세</h2><div class="tools"><label for="asset">자산</label><select id="asset"></select><span id="chartnote" class="muted"></span></div><svg id="trend" viewBox="0 0 800 260" role="img" aria-label="자산별 추세 차트"></svg><p class="muted">주간 마지막 관측치 또는 월평균을 기준화한 추세. 초기값 100 (가격), 0 (금리 bp/VIX pt). 관측 기간이 다를 수 있습니다.</p></section><footer>무료 GitHub Pages / Actions 배치. 갱신 시도 30분 간격, 공급자 발표 및 지연에 따름. 실시간 호가 아님. 가상자산은 완료된 UTC 일봉. 데이터 미수집 시 추정값을 만들지 않으며 이전 검증 결과가 있으면 캐시로 명시합니다. 신규 자산은 통계 분석이며 기존 주식 AI 모델의 예측 성능을 전이하지 않습니다.</footer></main><script id="data" type="application/json">__DATA__</script><script>
const d=JSON.parse(document.getElementById('data').textContent), rows=document.getElementById('rows'), group=document.getElementById('group'), asset=document.getElementById('asset');
const esc=v=>String(v??'—').replace(/[&<>"']/g,x=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[x]));
const fmt=(x,n=2)=>x==null?'—':Number(x).toLocaleString('en-US',{maximumFractionDigits:n});const delta=(x,u)=>x==null?'—':'<span class="'+(x>0?'pos':x<0?'neg':'')+'">'+(x>0?'+':'')+fmt(x)+' '+esc(u)+'</span>';
const good=d.assets.filter(x=>x.latest!=null);const labels={available:'수집 성공',cached:'이전 캐시',stale:'지연',unavailable:'미수집'};
const spread=d.spread==null?'—':fmt(d.spread)+' bp';document.getElementById('cards').innerHTML=[['실제 수집',d.assets.filter(x=>x.status==='available').length+' / '+d.assets.length],['관측값 확보',good.length+'개'],['미 10Y−2Y 금리차',spread],['배치 생성 (UTC)',d.generated.slice(0,16).replace('T',' ')]].map(x=>'<div class="card"><div class="muted">'+esc(x[0])+'</div><div class="big">'+esc(x[1])+'</div></div>').join('');
function render(){const list=d.assets.filter(x=>group.value==='all'||x.group===group.value);rows.innerHTML=list.map(x=>'<tr><td><button data-id="'+esc(x.id)+'">'+esc(x.name)+'</button><div class="muted">'+esc(x.id)+' · '+esc(x.frequency==='monthly'?'월별':'일별')+'</div></td><td>'+fmt(x.latest,4)+' '+esc(x.unit)+'</td><td>'+delta(x.short,x.delta_unit)+'</td><td>'+delta(x.long,x.delta_unit)+'</td><td>'+fmt(x.risk)+' '+esc(x.risk_unit||'')+'</td><td>'+fmt(x.z)+'</td><td>'+esc(x.date||'—')+'<div class="'+(x.status==='available'?'muted':'warn')+'">'+esc(labels[x.status])+'</div></td><td>'+ (x.url?'<a href="'+esc(x.url)+'" target="_blank" rel="noopener noreferrer">'+esc(x.source)+'</a>':'—')+'</td></tr>').join('');rows.querySelectorAll('button').forEach(b=>b.onclick=()=>{asset.value=b.dataset.id;plot()})}
asset.innerHTML=d.assets.map(x=>'<option value="'+esc(x.id)+'">'+esc(x.name)+'</option>').join('');if(good.length)asset.value=good[0].id;
function plot(){const x=d.assets.find(y=>y.id===asset.value),s=document.getElementById('trend'),p=x.chart||[];document.getElementById('chartnote').textContent=(x.source||'데이터 없음')+' · '+(x.date||'—')+' · '+(x.chart_unit||'');if(p.length<2){s.innerHTML='<text x="400" y="130" text-anchor="middle" fill="#66778a">관측치 부족</text>';return}const vals=p.map(v=>v.value),min=Math.min(...vals),max=Math.max(...vals),span=max-min||1,X=i=>70+690*i/(p.length-1),Y=v=>210-175*(v-min)/span;let grid='';for(let i=0;i<5;i++){let v=min+span*i/4,y=Y(v);grid+='<line x1="70" y1="'+y+'" x2="760" y2="'+y+'" stroke="#e0e7ef"/><text x="60" y="'+(y+4)+'" text-anchor="end" fill="#66778a" font-size="12">'+fmt(v)+'</text>'}s.innerHTML=grid+'<polyline points="'+p.map((v,i)=>X(i)+','+Y(v.value)).join(' ')+'" fill="none" stroke="#245e9b" stroke-width="3" stroke-linejoin="round"/>'+p.map((v,i)=>'<circle cx="'+X(i)+'" cy="'+Y(v.value)+'" r="3" fill="#245e9b"><title>'+esc(v.date)+' : '+fmt(v.value)+'</title></circle>').join('')+'<text x="70" y="240" font-size="12" fill="#66778a">'+esc(p[0].date)+'</text><text x="760" y="240" text-anchor="end" font-size="12" fill="#66778a">'+esc(p[p.length-1].date)+'</text>'}
group.onchange=render;asset.onchange=plot;render();plot();</script></body></html>'''


def run(out):
    out=Path(out);out.mkdir(exist_ok=True,parents=True);HISTORY.clear()
    with ThreadPoolExecutor(max_workers=4) as pool:results=dict(zip(ASSETS,pool.map(collect_one,ASSETS)))
    missing=[k for k in ('GOLD','SILVER','WTI') if results[k] is None]
    if missing:
        try:
            monthly=worldbank()
            for k in missing:
                rows,source,url,freq=monthly[k];s=clean(rows,ASSETS[k][3],True)
                if len(s)>=6:results[k]=metrics(k,s,source,url,freq);print('global monthly',k,len(s),flush=True)
        except Exception as e:print('World Bank monthly unavailable',type(e).__name__,str(e)[:100],flush=True)
    old={}
    if any(v is None for v in results.values()):
        try:old={x['id']:x for x in json.loads(fetch(PAGE+'macroglobal.json'))['assets'] if x.get('latest') is not None}
        except Exception:pass
    for k,v in results.items():
        if v is not None:continue
        if k in old:
            results[k]=dict(old[k],status='cached',age_days=(TODAY-dt.date.fromisoformat(old[k]['date'])).days)
        else:
            name,group,unit,kind=ASSETS[k];results[k]=dict(id=k,name=name,group=group,unit=unit,kind=kind,status='unavailable',latest=None,chart=[])
    a,b=results['US10Y'],results['US2Y'];spread=round((a['latest']-b['latest'])*100,2) if a.get('date') and a.get('date')==b.get('date') and a.get('latest') is not None and b.get('latest') is not None else None
    data=dict(schema=1,generated=dt.datetime.now(dt.timezone.utc).isoformat(),assets=list(results.values()),spread=spread)
    raw=json.dumps(data,ensure_ascii=False,allow_nan=False);(out/'macroglobal.json').write_text(raw,encoding='utf-8');(out/'macroglobal.html').write_text(HTML.replace('__DATA__',raw.replace('<','\\u003c')),encoding='utf-8')
    for filename in ('index.html','platform.html','portfolio.html'):
        p=out/filename
        if p.exists():
            text=p.read_text(encoding='utf-8')
            if 'href="macroglobal.html"' not in text:text=text.replace('</nav>','<a href="macroglobal.html">글로벌 자산</a></nav>',1)
            p.write_text(text,encoding='utf-8')
    print('Sprint19 coverage',sum(v['status']=='available' for v in results.values()),'/',len(results),'available; cached',sum(v['status']=='cached' for v in results.values()),flush=True)


def test():
    s=pd.Series({(TODAY-dt.timedelta(days=40-i)).isoformat():float(100+i) for i in range(40)})
    m=metrics('BTC',s,'test','https://example.com','daily');assert m['short']>0 and m['delta_unit']=='%' and m['chart'][0]['value']==100
    y=metrics('US10Y',s/100,'test','https://example.com','daily');assert y['short']==5 and y['delta_unit']=='bp' and y['chart'][0]['value']==0
    assert clean([(TODAY,10),(TODAY-dt.timedelta(days=1),20),('bad','x')]).tolist()==[20.]
    assert len(ASSETS)==12 and 'macroglobal.html' in HTML
    print('Sprint19 units, completed dates and charts: passed')


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('mode',choices=['run','test']);p.add_argument('--out',default='site');a=p.parse_args();test() if a.mode=='test' else run(a.out)
