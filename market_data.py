"""Sprint 10 public research snapshot. Daily market data, technical features and observed news.
DoltHub post-no-preference/stocks: CC BY-SA 4.0 for database selection/arrangement;
prices are published as factual data. Market price subset and its derived indicators
are shared under CC BY-SA 4.0. Federal Reserve Board public-domain series via FRED.
No raw Yahoo/KRX/Cboe data or model weights are redistributed.
"""
import argparse, csv, datetime as dt, io, json, math, os, re, statistics, urllib.parse, urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo
from urllib.error import HTTPError

SCHEMA='signalboard-market-v1'
BASE='https://sunghyunkimm.github.io/signalboard-demo/'
DOLT='https://www.dolthub.com/api/v1alpha1/post-no-preference/stocks'
DOLT_SOURCE='https://www.dolthub.com/repositories/post-no-preference/stocks'
LICENSE='https://creativecommons.org/licenses/by-sa/4.0/'
FRED='https://fred.stlouisfed.org/graph/fredgraph.csv'
MACROS={'DGS10':('미국 10년물 국채금리','%'),'DEXKOUS':('원/달러 환율','KRW/USD'),'DTWEXBGS':('연준 광의 달러지수','Index')}
ZONES={'NVDA':'America/New_York','005930':'Asia/Seoul'}


def fetch(url, limit=2_000_000):
    req=urllib.request.Request(url,headers={'User-Agent':'SignalBoard-capstone/1.0 (academic daily data)'} )
    with urllib.request.urlopen(req,timeout=25) as response:
        b=response.read(limit+1)
        if len(b)>limit:raise ValueError('response too large')
        return b.decode('utf-8-sig')


def finite(v):
    n=float(v)
    if not math.isfinite(n):raise ValueError('nonfinite')
    return n


def parse_price(rows,today):
    out={}
    for r in rows:
        try:
            day=dt.date.fromisoformat(str(r['date'])[:10])
            if day>=today:continue # completed US calendar days only, avoids today's partial bar
            o,h,l,c,v=(finite(r[k]) for k in ('open','high','low','close','volume'))
            if l<=0 or not l<=min(o,c)<=max(o,c)<=h or v<0:continue
            out[day.isoformat()]={'date':day.isoformat(),'open':o,'high':h,'low':l,'close':c,'volume':int(v)}
        except (KeyError,ValueError,TypeError,OverflowError):continue
    return sorted(out.values(),key=lambda r:r['date'])[-100:]


def indicators(rows):
    closes=[];returns=[];out=[];gain=loss=None
    for i,r in enumerate(rows):
        c=r['close'];closes.append(c)
        ret=(c/closes[-2]-1) if i else None
        if ret is not None:returns.append(ret)
        if i==14:
            changes=[b-a for a,b in zip(closes,closes[1:])]
            gain=sum(max(x,0) for x in changes)/14;loss=sum(max(-x,0) for x in changes)/14
        elif i>14:
            d=c-closes[-2];gain=(13*gain+max(d,0))/14;loss=(13*loss+max(-d,0))/14
        rsi=None if gain is None else (50 if gain==loss==0 else 100 if loss==0 else 100-100/(1+gain/loss))
        out.append({**r,'return_pct':round(ret*100,4) if ret is not None else None,
                    'sma5':round(statistics.mean(closes[-5:]),4) if i>=4 else None,
                    'sma20':round(statistics.mean(closes[-20:]),4) if i>=19 else None,
                    'rsi14':round(rsi,2) if rsi is not None else None,
                    'volatility20':round(statistics.stdev(returns[-20:])*math.sqrt(252)*100,3) if len(returns)>=20 else None})
    return out


def stock(today):
    query="SELECT date, open, high, low, close, volume FROM ohlcv WHERE act_symbol='NVDA' ORDER BY date DESC LIMIT 100"
    d=json.loads(fetch(DOLT+'?'+urllib.parse.urlencode({'q':query})))
    if d.get('query_execution_status')!='Success':raise ValueError('query failed')
    rows=parse_price(d['rows'],today)
    if len(rows)<21:raise ValueError('insufficient daily history')
    return indicators(rows)


def parse_macro(text,series,today):
    out={}
    for r in csv.DictReader(io.StringIO(text)):
        try:
            day=dt.date.fromisoformat(r.get('observation_date') or r.get('DATE'))
            v=finite(r[series])
            if day<=today and v>0:out[day.isoformat()]={'date':day.isoformat(),'value':v}
        except (KeyError,TypeError,ValueError):continue
    return sorted(out.values(),key=lambda r:r['date'])[-130:]


def macro(series,today):
    url=FRED+'?'+urllib.parse.urlencode({'id':series,'cosd':(today-dt.timedelta(days=180)).isoformat(),'coed':today.isoformat()})
    rows=parse_macro(fetch(url),series,today)
    if not rows:raise ValueError('empty macro series')
    return rows


def refresh(name,prior,collect,now):
    old=prior.get(name,{})
    try:
        last=dt.datetime.fromisoformat(old['checked_at'])
        if old.get('status') in ('ok','cached') and old.get('rows') and dt.timedelta(0)<=now-last<dt.timedelta(hours=4):
            return {**old,'status':'cached'}
    except (KeyError,ValueError,TypeError):pass
    try:
        rows=collect()
        return {'status':'ok','checked_at':now.isoformat(),'rows':rows}
    except (OSError,ValueError,TypeError,KeyError) as e:
        return {'status':'stale' if old.get('rows') else 'unavailable','checked_at':old.get('checked_at'),'rows':old.get('rows',[]),'error':f'HTTP {e.code}' if isinstance(e,HTTPError) else type(e).__name__}


def daily_news(live,sentiment,prior,now):
    # Persist only bounded deduplicated observations and numeric headline scores, no titles.
    cutoff=(now.date()-dt.timedelta(days=34)).isoformat()
    current=sentiment.get('attempted_at')==live.get('attempted_at')
    lookup={(a['language'],a['id']):a for a in sentiment.get('articles',[]) if current}
    state={ticker:{} for ticker in ZONES}
    for ticker,days in prior.items():
        if ticker not in state or not isinstance(days,dict):continue
        for day,records in days.items():
            try:dt.date.fromisoformat(day)
            except ValueError:continue
            if cutoff<=day<=now.astimezone(ZoneInfo(ZONES[ticker])).date().isoformat() and isinstance(records,dict):
                clean={}
                for key,val in list(records.items())[:300]:
                    if not re.fullmatch(r'[0-9a-f]{24}',key):continue
                    if val is None or (isinstance(val,(int,float)) and math.isfinite(val) and abs(val)<=1):clean[key]=val
                state[ticker][day]=clean
    for f in live.get('feeds',[]):
        ticker=f['ticker']
        if ticker not in state:continue
        for a in f['articles']:
            key=a['id']
            if not re.fullmatch(r'[0-9a-f]{24}',key):continue
            try:day=dt.datetime.fromisoformat(a['seen_at']).astimezone(ZoneInfo(ZONES[ticker])).date().isoformat()
            except (ValueError,TypeError):continue
            if day<cutoff or day>now.astimezone(ZoneInfo(ZONES[ticker])).date().isoformat():continue
            # If GDELT sees a URL again, keep the first available date in rolling history.
            day=next((d for d,rs in state[ticker].items() if key in rs),day)
            records=state[ticker].setdefault(day,{})
            if len(records)>=300 and key not in records:continue
            rec=lookup.get((f['language'],key),{})
            val=rec.get('score') if rec.get('status')=='scored' else None
            if isinstance(val,(int,float)) and math.isfinite(val) and abs(val)<=1:records[key]=round(val,6)
            elif key not in records:records[key]=None
    summary={}
    for ticker,days in state.items():
        stats={}
        for day,records in sorted(days.items()):
            vals=[x for x in records.values() if x is not None]
            stats[day]={'date':day,'count':len(records),'scored':len(vals),'mean':round(statistics.mean(vals),6) if vals else None}
        for day,r in stats.items():
            date=dt.date.fromisoformat(day)
            last3=[stats.get((date-dt.timedelta(days=n)).isoformat(),{}).get('mean') for n in range(3)]
            last7=[stats.get((date-dt.timedelta(days=n)).isoformat(),{}).get('count') for n in range(1,8)]
            r['sma3']=round(statistics.mean(last3),6) if all(v is not None for v in last3) else None
            r['buzz']=round(r['count']/statistics.mean(last7),4) if all(v is not None for v in last7) and sum(last7)>0 else None
        summary[ticker]=list(stats.values())
    return state,summary


def merge(rows,macros,news):
    # Descriptive date-alignment only, NOT point-in-time-safe training data.
    local={r['date']:r for r in news}
    out=[]
    for r in rows:
        day=r['date'];joined={}
        for series,info in macros.items():
            available=[p for p in info['rows'] if p['date']<=day]
            joined[series]=available[-1] if available else None
        out.append({**r,'macro':joined,'news':local.get(day)})
    return out


def main():
    p=argparse.ArgumentParser();p.add_argument('--out',type=Path,default=Path('site'));p.add_argument('--self-test',action='store_true');a=p.parse_args()
    if a.self_test:return selftest()
    now=dt.datetime.now(dt.timezone.utc);today=now.astimezone(ZoneInfo('America/New_York')).date()
    try:prior=json.loads(fetch(BASE+'market.json'))
    except (OSError,ValueError,TypeError):prior={}
    if prior.get('schema')!=SCHEMA:prior={}
    live=json.loads((a.out/'live.json').read_text());sentiment=json.loads((a.out/'sentiment.json').read_text())
    market=refresh('NVDA',prior.get('stocks',{}),lambda:stock(today),now)
    macros={s:refresh(s,prior.get('macros',{}),lambda s=s:macro(s,today),now) for s in MACROS}
    history,news=daily_news(live,sentiment,prior.get('news_observations',{}),now)
    snapshot={'schema':SCHEMA,'generated_at':now.isoformat(),'news_attempted_at':live['attempted_at'],
              'market_source':{'name':'post-no-preference/stocks via DoltHub','url':DOLT_SOURCE,'license':LICENSE,'license_scope':'NVDA price subset and derived technical indicators; adapted/filtered by SignalBoard; no warranty'},
              'macro_source':{'name':'Board of Governors of the Federal Reserve System (US), via FRED','url':'https://fred.stlouisfed.org/','series':MACROS},
              'news_source':'The GDELT Project (https://www.gdeltproject.org/), FinBERT/KR-FinBERT title scores',
              'stocks':{'NVDA':market},'macros':macros,'news_observations':history,'news_daily':news,
              'combined':{'NVDA':merge(market['rows'],macros,news['NVDA'])},
              'scope':'Completed US calendar day bars, unadjusted provider close, no trading advice. Combined dates are descriptive, not point-in-time backtest data. No zero imputation. Samsung and VIX external-source display only.'}
    tmp=a.out/'market.tmp';tmp.write_text(json.dumps(snapshot,ensure_ascii=False,allow_nan=False),encoding='utf-8');os.replace(tmp,a.out/'market.json')
    print(json.dumps({'stocks':{'NVDA':{'status':market['status'],'rows':len(market['rows']),'latest':market['rows'][-1]['date'] if market['rows'] else None,'error':market.get('error')}},'macros':{k:{'status':v['status'],'rows':len(v['rows']),'latest':v['rows'][-1]['date'] if v['rows'] else None,'error':v.get('error')} for k,v in macros.items()},'news_days':{k:len(v) for k,v in news.items()}},ensure_ascii=False))


def selftest():
    import unittest
    class Tests(unittest.TestCase):
        def test_price_indicators(self):
            rows=[{'date':(dt.date(2026,1,1)+dt.timedelta(days=i)).isoformat(),'open':10+i,'close':10+i,'high':11+i,'low':9+i,'volume':100} for i in range(25)]
            out=indicators(parse_price(rows,dt.date(2026,2,1)))
            self.assertEqual(out[-1]['rsi14'],100);self.assertEqual(out[-1]['sma5'],32);self.assertIsNone(out[0]['return_pct']);self.assertIsNone(out[18]['sma20'])
        def test_macro(self):
            self.assertEqual(parse_macro('observation_date,DGS10\n2026-01-01,.\n2026-01-02,4.25\n','DGS10',dt.date(2026,1,3)),[{'date':'2026-01-02','value':4.25}])
        def test_news(self):
            now=dt.datetime(2026,12,29,8,tzinfo=dt.timezone.utc);key='a'*24
            live={'attempted_at':'x','feeds':[{'ticker':'NVDA','language':'English','articles':[{'id':key,'seen_at':now.isoformat()}]*2}]}
            s={'attempted_at':'x','articles':[{'id':key,'language':'English','status':'scored','score':.5}]}
            state,summary=daily_news(live,s,{},now)
            self.assertEqual(summary['NVDA'][0]['count'],1);self.assertEqual(summary['NVDA'][0]['mean'],.5);self.assertIsNone(summary['NVDA'][0]['buzz']);self.assertIsNone(summary['NVDA'][0]['sma3'])
            _,again=daily_news(live,{},state,now);self.assertEqual(again,summary)
        def test_join(self):
            result=merge([{'date':'2026-01-02'}],{'DGS10':{'rows':[{'date':'2026-01-01','value':4},{'date':'2026-01-03','value':5}]}},[])
            self.assertEqual(result[0]['macro']['DGS10']['value'],4);self.assertIsNone(result[0]['news'])
        def test_stale(self):
            now=dt.datetime.now(dt.timezone.utc)
            def failed():raise ValueError('x')
            self.assertEqual(refresh('NVDA',{'NVDA':{'rows':[{'date':'x'}]}},failed,now)['status'],'stale')
    if not unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(Tests)).wasSuccessful():raise SystemExit(1)

if __name__=='__main__':main()
