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
from html.parser import HTMLParser
from concurrent.futures import ThreadPoolExecutor

SCHEMA='signalboard-market-v1'
BASE='https://sunghyunkimm.github.io/signalboard-demo/'
DOLT='https://www.dolthub.com/api/v1alpha1/post-no-preference/stocks'
DOLT_SOURCE='https://www.dolthub.com/repositories/post-no-preference/stocks'
LICENSE='https://creativecommons.org/licenses/by-sa/4.0/'
FRED='https://fred.stlouisfed.org/graph/fredgraph.csv'
MACROS={'DGS10':('미국 10년물 국채금리','%'),'DEXKOUS':('원/달러 환율','KRW/USD'),'DTWEXBGS':('연준 광의 달러지수','Index')}
ZONES={'NVDA':'America/New_York','005930':'Asia/Seoul'}


def fetch(url, limit=2_000_000, timeout=25):
    req=urllib.request.Request(url,headers={'User-Agent':'SignalBoard-capstone/1.0 (academic daily data)'} )
    with urllib.request.urlopen(req,timeout=timeout) as response:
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


DOLT_V2='https://www.dolthub.com/api/v2/databases/post-no-preference/stocks/sql'
PRICE_FIELDS=('date','open','high','low','close','volume')

def trading_candidates(today,calendar_days=150):
    return [d.isoformat() for i in range(1,calendar_days+1) if (d:=today-dt.timedelta(days=i)).weekday()<5]

def price_sql(dates):
    # Exact date keys with NVDA on the composite primary key, not a large range scan.
    days=','.join("'"+dt.date.fromisoformat(d).isoformat()+"'" for d in dates)
    return "SELECT date, open, high, low, close, volume FROM ohlcv WHERE act_symbol='NVDA' AND date IN ("+days+")"

def decode_v2(payload):
    d=payload['data']
    if d.get('status')!='success': raise ValueError('DoltHub v2 query '+str(d.get('status'))+' '+str(d.get('message',''))[:140])
    names=[c['name'].lower() for c in d['columns']]
    if not set(PRICE_FIELDS).issubset(names) or len(set(names))!=len(names): raise ValueError('invalid price schema')
    if any(len(r)!=len(names) for r in d['rows']): raise ValueError('invalid price row')
    return [dict(zip(names,r)) for r in d['rows']]

def validate_history(raw,today):
    rows=parse_price(raw,today)
    if len(rows)<21: raise ValueError('insufficient daily history')
    dates=[dt.date.fromisoformat(r['date']) for r in rows]
    if any(d.weekday()>=5 for d in dates) or any((b-a).days>7 for a,b in zip(dates,dates[1:])) or (today-dates[-1]).days>7:
        raise ValueError('incomplete or stale trading history')
    # A missing holiday is expected; reject sparse weekday coverage rather than
    # computing a 20-day indicator from a handful of widely separated observations.
    elapsed=(dates[-1]-dates[0]).days+1
    expected=sum((dates[0]+dt.timedelta(days=i)).weekday()<5 for i in range(elapsed))
    if len(rows)<expected*.90: raise ValueError('sparse trading history')
    return rows

def stock(today):
    days=trading_candidates(today)
    batches=[days[i:i+31] for i in range(0,len(days),31)]
    def block(batch):
        query=price_sql(batch)
        try:
            url=DOLT_V2+'?'+urllib.parse.urlencode({'ref':'master','q':query,'limit':40,'timeout_ms':60000})
            raw=decode_v2(json.loads(fetch(url,timeout=70)))
            if not raw: raise ValueError('empty date block')
            return [{**r,'source':'DoltHub SQL v2'} for r in raw]
        except (OSError,ValueError,TypeError,KeyError) as e:
            print('DoltHub v2 fallback:',type(e).__name__,str(e)[:180],flush=True)
        try:
            url=DOLT+'/master?'+urllib.parse.urlencode({'q':query})
            d=json.loads(fetch(url,timeout=40))
            if d.get('query_execution_status')!='Success': raise ValueError(str(d.get('query_execution_status'))+' '+str(d.get('query_execution_message',''))[:140])
            if not d.get('rows'): raise ValueError('empty date block')
            return [{**r,'source':'DoltHub SQL v1'} for r in d['rows']]
        except (OSError,ValueError,TypeError,KeyError) as e:
            print('DoltHub v1 block failed:',type(e).__name__,str(e)[:180],flush=True)
            return None
    raw=[]
    # Only keep consecutive successful blocks starting at the latest date.
    with ThreadPoolExecutor(max_workers=2) as pool:
        for records in pool.map(block,batches):
            if records is None: break
            raw.extend(records)
    rows=validate_history(raw,today)
    sources={str(r.get('date'))[:10]:r.get('source','DoltHub SQL') for r in raw}
    return [{**r,'source':sources.get(r['date'],'DoltHub SQL')} for r in indicators(rows)]

def parse_macro(text,series,today):
    out={}
    for r in csv.DictReader(io.StringIO(text)):
        try:
            day=dt.date.fromisoformat(r.get('observation_date') or r.get('DATE'))
            v=finite(r[series])
            if day<=today and v>0:out[day.isoformat()]={'date':day.isoformat(),'value':v}
        except (KeyError,TypeError,ValueError):continue
    return sorted(out.values(),key=lambda r:r['date'])[-130:]


class ReleaseTable(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True); self.rows=[]; self.row=None; self.cell=None; self.text=[]
    def handle_starttag(self,tag,attrs):
        if tag=='tr': self.row=[]
        elif tag in ('td','th') and self.row is not None: self.cell=[]
        elif tag=='br' and self.cell is not None: self.cell.append(' ')
    def handle_data(self,data):
        self.text.append(data)
        if self.cell is not None: self.cell.append(data)
    def handle_endtag(self,tag):
        if tag in ('td','th') and self.cell is not None and self.row is not None:
            self.row.append(' '.join(''.join(self.cell).split())); self.cell=None
        elif tag=='tr' and self.row is not None:
            self.rows.append(self.row); self.row=None; self.cell=None

H10='https://www.federalreserve.gov/releases/H10/current/default.htm'
H15='https://www.federalreserve.gov/releases/h15/'

def parse_release(html,series,today):
    parser=ReleaseTable(); parser.feed(html)
    full=' '.join(parser.text)
    match=re.search(r'Release Date:\s*(?:[A-Za-z]+,\s*)?([A-Za-z]+\s+\d{1,2},\s*\d{4})',full,re.I)
    if not match: raise ValueError('release date missing')
    release=dt.datetime.strptime(match.group(1),'%B %d, %Y').date()
    if release>today: raise ValueError('future release')
    dates=[]; values=None; nominal=False
    for row in parser.rows:
        if not row: continue
        first=row[0].upper()
        if series=='DGS10':
            if first.startswith('INSTRUMENTS'):
                dates=[]
                for cell in row[1:]:
                    m=re.search(r'(\d{4})\s+([A-Za-z]{3})\.?\s+(\d{1,2})',cell)
                    if m: dates.append(dt.datetime.strptime(' '.join(m.groups()),'%Y %b %d').date())
            if first.startswith('TREASURY CONSTANT MATURITIES'): nominal=True
            if first.startswith('INFLATION INDEXED'): nominal=False
            if nominal and first=='10-YEAR': values=row[1:]; break
        else:
            if first=='COUNTRY':
                dates=[]
                for cell in row[2:]:
                    m=re.search(r'([A-Za-z]{3})\.?\s+(\d{1,2})',cell)
                    if m:
                        d=dt.datetime.strptime(f'{release.year} '+ ' '.join(m.groups()),'%Y %b %d').date()
                        if d>release: d=d.replace(year=d.year-1)
                        dates.append(d)
            if (series=='DEXKOUS' and 'SOUTH KOREA' in first) or (series=='DTWEXBGS' and 'BROAD' in first and len(row)>1 and 'JAN06' in row[1].upper()):
                values=row[2:]; break
    if not dates or values is None or len(values)!=len(dates): raise ValueError('unexpected release table format')
    out=[]
    for day,v in zip(dates,values):
        try:
            n=finite(v)
            if day<=release and n>0: out.append({'date':day.isoformat(),'value':n,'source':H15 if series=='DGS10' else H10})
        except (TypeError,ValueError): pass
    if not out: raise ValueError('empty release table')
    return out

def macro(series,today):
    url=FRED+'?'+urllib.parse.urlencode({'id':series,'cosd':(today-dt.timedelta(days=180)).isoformat(),'coed':today.isoformat()})
    try:
        rows=parse_macro(fetch(url),series,today)
        if not rows: raise ValueError('empty macro series')
        return [{**r,'source':'https://fred.stlouisfed.org/series/'+series} for r in rows]
    except (OSError,ValueError,TypeError,KeyError):
        return parse_release(fetch(H15 if series=='DGS10' else H10),series,today)

# Verified reference observations from the Board's 2026-12-28 official release.
# Used only if no previous data exists; never counted as an automatic fetch.
def macro_reference():
    dates=['2026-12-21','2026-12-22','2026-12-23','2026-12-24']
    values={'DGS10':[5.02,5.02,5.03,5.04],'DEXKOUS':[1334.45,1336.92,1339.2,1333.06],'DTWEXBGS':[125.6953,125.6654,125.7082,125.3748]}
    return {s:{'status':'stale','checked_at':None,'rows':[{'date':d,'value':v,'source':H15 if s=='DGS10' else H10,'reference_only':True} for d,v in zip(dates,vs)]} for s,vs in values.items()}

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
    cached_macros={**macro_reference(),**{k:v for k,v in prior.get('macros',{}).items() if v.get('rows')}}
    with ThreadPoolExecutor(max_workers=4) as pool:
        price_job=pool.submit(refresh,'NVDA',prior.get('stocks',{}),lambda:stock(today),now)
        macro_jobs={s:pool.submit(refresh,s,cached_macros,lambda s=s:macro(s,today),now) for s in MACROS}
        market=price_job.result()
        macros={s:j.result() for s,j in macro_jobs.items()}
    for s,result in macros.items():
        if result['status']=='ok':
            rows={r['date']:r for r in cached_macros[s]['rows']}
            rows.update({r['date']:r for r in result['rows']})
            result['rows']=sorted(rows.values(),key=lambda r:r['date'])[-130:]
    history,news=daily_news(live,sentiment,prior.get('news_observations',{}),now)
    joined=merge(market['rows'],macros,news['NVDA'])
    audit={'price_rows':len(joined),'technical_ready':sum(r.get('volatility20') is not None and r.get('rsi14') is not None and r.get('sma20') is not None for r in joined),'news_joined':sum(r['news'] is not None and r['news'].get('mean') is not None for r in joined),'all_macros_joined':sum(all(r['macro'].get(s) is not None for s in MACROS) for r in joined),'all_features_joined':sum(r.get('volatility20') is not None and r['news'] is not None and r['news'].get('mean') is not None and all(r['macro'].get(s) is not None for s in MACROS) for r in joined)}
    snapshot={'schema':SCHEMA,'generated_at':now.isoformat(),'news_attempted_at':live['attempted_at'],
              'market_source':{'name':'post-no-preference/stocks via DoltHub','url':DOLT_SOURCE,'license':LICENSE,'license_scope':'NVDA price subset and derived technical indicators; adapted/filtered by SignalBoard; no warranty'},
              'macro_source':{'name':'Board of Governors of the Federal Reserve System (US), via FRED or H.10/H.15 release','url':'https://fred.stlouisfed.org/','series':MACROS},
              'news_source':'The GDELT Project (https://www.gdeltproject.org/), FinBERT/KR-FinBERT title scores',
              'stocks':{'NVDA':market},'macros':macros,'news_observations':history,'news_daily':news,
              'combined':{'NVDA':joined},'validation':audit,
              'scope':'Completed US calendar day bars, unadjusted provider close, no trading advice. Combined dates are descriptive, not point-in-time backtest data. No zero imputation. Samsung and VIX external-source display only.'}
    tmp=a.out/'market.tmp';tmp.write_text(json.dumps(snapshot,ensure_ascii=False,allow_nan=False),encoding='utf-8');os.replace(tmp,a.out/'market.json')
    print(json.dumps({'stocks':{'NVDA':{'status':market['status'],'rows':len(market['rows']),'latest':market['rows'][-1]['date'] if market['rows'] else None,'error':market.get('error')}},'macros':{k:{'status':v['status'],'rows':len(v['rows']),'latest':v['rows'][-1]['date'] if v['rows'] else None,'error':v.get('error')} for k,v in macros.items()},'news_days':{k:len(v) for k,v in news.items()},'validation':audit,'latest_price':market['rows'][-1] if market['rows'] else None},ensure_ascii=False))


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
        def test_official_release(self):
            html='<p>Release Date: December 28, 2026</p><table><tr><th>COUNTRY</th><th>CURRENCY</th><th>Dec. 21</th><th>Dec. 22</th></tr><tr><td>SOUTH KOREA</td><td>WON</td><td>1334.45</td><td>ND</td></tr><tr><td>1) BROAD</td><td>JAN06=100</td><td>125.69</td><td>125.66</td></tr></table>'
            self.assertEqual(parse_release(html,'DEXKOUS',dt.date(2026,12,29))[0]['value'],1334.45)
            self.assertEqual(len(parse_release(html,'DTWEXBGS',dt.date(2026,12,29))),2)
            h15='<p>Release Date: December 28, 2026</p><table><tr><th>Instruments</th><th>2026<br>Dec<br>21</th><th>2026<br>Dec<br>22</th></tr><tr><td>Treasury constant maturities</td></tr><tr><td>Nominal</td></tr><tr><td>10-year</td><td>5.02</td><td>5.03</td></tr></table>'
            self.assertEqual(parse_release(h15,'DGS10',dt.date(2026,12,29))[-1]['value'],5.03)
            self.assertEqual(macro_reference()['DGS10']['status'],'stale')
        def test_dolt_v2(self):
            cols=[{'name':k} for k in PRICE_FIELDS]
            raw=decode_v2({'data':{'status':'success','columns':cols,'rows':[['2026-12-28','138.65','142.29','137.71','141.85','141866691']]}})
            self.assertEqual(raw[0]['close'],'141.85')
            with self.assertRaises(ValueError): decode_v2({'data':{'status':'timeout','rows':[]}})
            days=trading_candidates(dt.date(2026,12,29),7)
            self.assertIn('2026-12-28',days); self.assertNotIn('2026-12-27',days)
            self.assertIn("WHERE act_symbol='NVDA' AND date IN",price_sql(days)); self.assertNotIn('FORCE INDEX',price_sql(days))
        def test_history_coverage_and_join(self):
            today=dt.date(2026,12,29); days=trading_candidates(today,50)
            rows=[{'date':d,'open':100,'close':101,'high':103,'low':99,'volume':1000} for d in days]
            out=indicators(validate_history(rows,today)); self.assertEqual(out[-1]['date'],'2026-12-28')
            self.assertEqual(out[-1]['rsi14'],50)
            joined=merge(out,{},[{'date':'2026-12-28','mean':.2}])
            self.assertEqual(joined[-1]['news']['mean'],.2); self.assertIsNone(joined[-2]['news'])
            with self.assertRaises(ValueError): validate_history(rows[::2],today)
        def test_stale(self):
            now=dt.datetime.now(dt.timezone.utc)
            def failed():raise ValueError('x')
            self.assertEqual(refresh('NVDA',{'NVDA':{'rows':[{'date':'x'}]}},failed,now)['status'],'stale')
    if not unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(Tests)).wasSuccessful():raise SystemExit(1)

if __name__=='__main__':main()
