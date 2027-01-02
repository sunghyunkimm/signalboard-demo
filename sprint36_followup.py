"""Sprint36 follow-up: independently publish bounded news observations and reuse existing stock panels."""
import argparse, datetime as dt, json, math, re, subprocess, tempfile
from pathlib import Path
import sentiment_news as sn

SCHEMA='signalboard-news-fast-v1'
def load(p):
    try:return json.loads(p.read_text(encoding='utf8'))
    except (OSError,ValueError):return {}

# Fast observation universe: exact product names or distinctive phrases, not broad themes.
FAST_TERMS = {
    'NVDA': r'\bnvidia\b|엔비디아', 'AAPL': r'\bapple(?: inc\b| stock\b| shares\b)|\biphone\b|애플',
    'MSFT': r'\bmicrosoft\b|마이크로소프트', 'AMD': r'\badvanced micro devices\b|\bAMD\b|에이엠디',
    '005930': r'\bsamsung electronics\b|삼성전자', '000660': r'\bsk hynix\b|SK하이닉스|에스케이하이닉스',
    '035420': r'\bnaver\b|네이버', '035720': r'\bkakao(?: corp\b| stock\b| shares\b)|카카오(?!톡)',
    'AMZN': r'\bamazon(?:\.com| stock\b| shares\b| web services\b)|아마존',
    'GOOGL': r'\balphabet(?: inc\b| stock\b| shares\b)|\bgoogle\b|알파벳|구글',
    'TSLA': r'\btesla\b|테슬라', '069500': r'\bkodex\s*200\b|코덱스\s*200',
    '360750': r'\btiger\s*(?:미국\s*)?s[&＆]p\s*500\b|타이거\s*미국\s*s[&＆]p\s*500',
    'SPY': r'\bspdr\s*s[&＆]p\s*500\b|\bSPY\s+ETF\b',
    'QQQ': r'\binvesco\s+qqq\b|\bqqq\s+etf\b', 'SOXX': r'\bishares\s+semiconductor\s+etf\b|\bsoxx\s+etf\b',
    'KOSPI': r'\bkospi\b|코스피', 'KOSDAQ': r'\bkosdaq\b|코스닥',
    'SPX': r'\bs[&＆]p\s*500\b|\bstandard\s*&\s*poor.s\s*500\b',
    'IXIC': r'\bnasdaq\s+composite\b|나스닥\s*종합',
}
FAST_LIMIT=20
FAST_VERSION='marketwide-v1'
_ORIGINAL_REUSE=sn.reuse

def fast_reuse(prior):
    # Existing validator works on 160 rows at a time; do not silently drop later tickers.
    rows=prior.get('articles',[])[:2000]; out={}
    for i in range(0,len(rows),160):
        out.update(_ORIGINAL_REUSE({**prior,'articles':rows[i:i+160]}))
    return out

def fast_validate(data):
    expected={(ticker,lang) for ticker in FAST_TERMS for lang in sn.MODELS}
    feeds=data['feeds']
    assert data['schema']=='signalboard-live-v1' and len(feeds)==len(expected)
    assert {(f['ticker'],f['language']) for f in feeds}==expected
    for f in feeds:
        rows=f['articles']; assert f['status'] in ('ok','stale','unavailable')
        assert f['observed_count']==len(rows)<=FAST_LIMIT
        assert f['domain_count']==len({r['domain'] for r in rows})
        assert len({r['id'] for r in rows})==len(rows)
        assert all(set(r)=={'id','url','domain','seen_at','language'} and r['language']==f['language'] for r in rows)
    return data


# Allowlist: official public-domain releases and the newswire's own CC BY 4.0 headlines.
# No Naver Search API, publisher scraping, or RSS with unconfirmed analysis rights.
RSS_SOURCES = (
    ('fed-press','English','https://www.federalreserve.gov/feeds/press_all.xml'),
    ('ftc-competition','English','https://www.ftc.gov/feeds/press-release-competition.xml'),
 ('ftc-all-press','English','https://www.ftc.gov/feeds/press-release.xml'),
    ('bls-latest','English','https://www.bls.gov/feed/bls_latest.rss'),
    ('bea-news','English','https://apps.bea.gov/rss/rss.xml'),
    ('motir-press','Korean','https://www.motir.go.kr/kor/article/ATCL3f49a5a8c/rss'),
    ('agency-open','English','https://agency.news/api/v0/export/events.jsonl'),
    ('sec-press','English','https://www.sec.gov/news/pressreleases.rss'),
)
SOURCE_RIGHTS = {
    'fed-press':('federalreserve.gov','US public domain; Board-authored releases','https://www.federalreserve.gov/disclaimer.htm'),
    'ftc-competition':('ftc.gov','US public domain; FTC-authored releases','https://www.ftc.gov/policy-notices/website-policy'),
 'ftc-all-press':('ftc.gov','US public domain; FTC-authored releases only','https://www.ftc.gov/policy-notices/website-policy'),
    'bls-latest':('bls.gov','US public domain; BLS publications','https://www.bls.gov/opub/copyright-information.htm'),
    'bea-news':('bea.gov','US public domain; BEA publications','https://www.bea.gov/help/faq/145'),
    'motir-press':('motir.go.kr','KOGL Type 1; 산업통상부 보도자료 (출처표시)','https://www.motir.go.kr/kor/article/ATCL3f49a5a8c'),
    'agency-open':('agency.news','CC BY 4.0; agency.news own headlines only','https://agency.news/data'),
    'mss-press':('mss.go.kr','KOGL Type 1 per-item permission; Ministry of SMEs and Startups headlines','https://mss.go.kr/site/smba/contents/view.do?menuCd=20903030000002024122906&siteCd=smba'),
    'customs-press':('customs.go.kr','KOGL Type 1 per-item permission; Korea Customs Service headlines','https://www.customs.go.kr/kcs/cm/cntnts/cntntsView.do?cntntsId=2610&mi=7421'),
    'sec-press':('sec.gov','US government-authored SEC press releases; public reuse','https://www.sec.gov/files/about/webmaster-faq.htm'),
}
BLOCKED_DOMAINS=('naver.com','etoday.co.kr','koreatimes.co.kr')
def blocked_domain(domain):
    return any(domain==d or domain.endswith('.'+d) for d in BLOCKED_DOMAINS)
def source_origin(name):
    return ('official API: ' if name=='agency-open' else 'official RSS: ')+name
def allowed_origin(origin):
    return origin in {source_origin(name) for name in SOURCE_RIGHTS}
def source_domain(name,domain):
    host=SOURCE_RIGHTS[name][0]
    return domain==host or domain.endswith('.'+host)

def parse_agency(blob,now):
    # Published open-data export explicitly omits third-party headlines.
    # Require its own editorial layers and real publication date; never infer one.
    for line in blob.decode('utf-8').splitlines()[:2000]:
        item=json.loads(line)
        if not isinstance(item,dict) or item.get('layer') not in ('primary','commercial'):continue
        slug=item.get('slug',''); title=' '.join(str(item.get('headline') or '').split())[:512]
        if not re.fullmatch(r'[a-zA-Z0-9_-]{1,200}',slug) or len(title)<8 or sn.HANGUL.search(title):continue
        date=item.get('published_at') or item.get('published') or item.get('publication_date') or item.get('date_published')
        try:
            stamp=dt.datetime.fromisoformat(str(date).replace('Z','+00:00'))
            if stamp.tzinfo is None:continue
            stamp=stamp.astimezone(dt.timezone.utc)
        except (ValueError,TypeError):continue
        if not now-dt.timedelta(hours=24)<=stamp<=now:continue
        row=sn.bulk.normalize({'url':'https://agency.news/e/'+slug,'seendate':stamp.strftime('%Y%m%dT%H%M%SZ'),'language':'English'},now,'English')
        if row:yield row,title,sn.bulk.iso(stamp)

def safe_batch_time(advertised, now):
    # Never read an archive timestamp from the future. Only bounded near-future manifest recovery.
    if advertised < now-dt.timedelta(hours=24) or advertised > now+dt.timedelta(minutes=30):
        raise ValueError('manifest outside 24h/30m window')
    while advertised > now:
        advertised -= dt.timedelta(minutes=15)
    return advertised

def fast_window(prior=None):
    # Separate from the daily model's GDELT collector. Archive checksum verified when advertised;
    # older archives use ZIP CRC and existing archive/record validation, never a fabricated checksum.
    import hashlib, zipfile
    from urllib.error import HTTPError
    w=sn.window; prior=prior or {}; started=w.now(); groups=[]
    for lang,filename in w.FEEDS.items():
        rows={t:[] for t in FAST_TERMS}; status='ok'; error=None; batch=None; successes=failures=0
        try:
            endpoint,size,md5=w.manifest(w.download(w.BASE+filename,50000),lang)
            advertised=dt.datetime.strptime(re.search(r'\d{14}',endpoint).group(),'%Y%m%d%H%M%S').replace(tzinfo=dt.timezone.utc)
            latest=safe_batch_time(advertised,started); batch=latest.strftime('%Y%m%d%H%M%S')
            old=w.prior_batch(prior,lang)
            n=4 if old is None else min(4,max(0,int((latest-old).total_seconds()//900)))
            if old is not None and old>latest:
                raise ValueError('manifest older than last valid cursor')
            if advertised!=latest: error='future_manifest_previous_batch'
            for i in range(n):
                moment=latest-dt.timedelta(minutes=15*i)
                suffix='.translation.gkg.csv.zip' if lang=='Korean' else '.gkg.csv.zip'
                try:
                    blob=w.download(w.BASE+moment.strftime('%Y%m%d%H%M%S')+suffix,25000000)
                    if moment==advertised and (len(blob)!=size or hashlib.md5(blob).hexdigest()!=md5):
                        raise ValueError('archive checksum mismatch')
                    parsed=w.parse_archive(blob,lang,started)
                    successes+=1
                    for t in FAST_TERMS: rows[t].extend(parsed[t])
                except (OSError,ValueError,TypeError,UnicodeError,zipfile.BadZipFile) as exc:
                    failures+=1;error='HTTP '+str(exc.code) if isinstance(exc,HTTPError) else str(exc)[:100] if isinstance(exc,ValueError) else type(exc).__name__
                    if isinstance(exc,HTTPError) and exc.code in (403,429): break
            if failures: status='stale' if successes else 'unavailable'
        except (OSError,ValueError,TypeError,UnicodeError,zipfile.BadZipFile) as exc:
            status='unavailable';error='HTTP '+str(exc.code) if isinstance(exc,HTTPError) else str(exc)[:100] if isinstance(exc,ValueError) else type(exc).__name__
        for t in FAST_TERMS:
            merged={x['id']:x for x in w.previous_rows(prior,t,lang,started) if dt.datetime.fromisoformat(x['seen_at'])>=started-dt.timedelta(hours=24)}
            merged.update({x['id']:x for x in rows[t] if dt.datetime.fromisoformat(x['seen_at'])<=started})
            articles=sorted(merged.values(),key=lambda x:x['seen_at'],reverse=True)[:FAST_LIMIT]
            groups.append({'ticker':t,'language':lang,'status':'stale' if status!='ok' and articles else status,'error':error,'batch_id':batch,'batches_read':successes,'batches_failed':failures,'observed_count':len(articles),'domain_count':len({x['domain'] for x in articles}),'articles':articles})
    return fast_validate({'schema':'signalboard-live-v1','scope_id':'gkg_window_v2','source':'GDELT GKG 2.1','source_url':'https://www.gdeltproject.org/','attempted_at':w.iso(started),'feeds':groups})


def parse_rss(blob,lang,now,name=None):
    import xml.etree.ElementTree as ET
    from email.utils import parsedate_to_datetime
    if b'<!DOCTYPE' in blob.upper() or b'<!ENTITY' in blob.upper(): raise ValueError('unsafe RSS XML')
    root=ET.fromstring(blob)
    if root.tag.rsplit('}',1)[-1]!='rss': raise ValueError('unsupported RSS format')
    channel=root.find('channel')
    if channel is None: raise ValueError('missing channel')
    for item in channel.findall('item')[:100]:
        title=' '.join((item.findtext('title') or '').split())[:512]
        url=(item.findtext('link') or '').strip()
        raw_date=(item.findtext('pubDate') or '').strip()
        if name=='motir-press' and re.fullmatch(r'\d{4}-\d{2}-\d{2}',raw_date):
            try: day=dt.date.fromisoformat(raw_date)
            except ValueError: continue
            today=now.astimezone(dt.timezone(dt.timedelta(hours=9))).date()
            if not today-dt.timedelta(days=1)<=day<=today or len(sn.HANGUL.findall(title))<3:continue
            row=sn.bulk.normalize({'url':url,'seendate':now.strftime('%Y%m%dT%H%M%SZ'),'language':lang},now,lang)
            if row:yield row,title,raw_date
            continue
        try:
            published=parsedate_to_datetime(raw_date)
            if published.tzinfo is None: continue
            published=published.astimezone(dt.timezone.utc)
        except (ValueError,TypeError,OverflowError): continue
        if not now-dt.timedelta(hours=24)<=published<=now: continue
        if lang=='Korean' and len(sn.HANGUL.findall(title))<3: continue
        if lang=='English' and (sn.HANGUL.search(title) or len(re.findall(r'[A-Za-z]',title))<5): continue
        row=sn.bulk.normalize({'url':url,'seendate':published.strftime('%Y%m%dT%H%M%SZ'),'language':lang},now,lang)
        if row:
            yield row,title,sn.bulk.iso(published)




def title_key(title):
    import unicodedata
    return ''.join(c for c in unicodedata.normalize('NFKC',str(title)).casefold() if c.isalnum())

def date_in_window(value,now):
    try:
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}',str(value)):
            today=now.astimezone(dt.timezone(dt.timedelta(hours=9))).date()
            return today-dt.timedelta(days=1)<=dt.date.fromisoformat(value)<=today
        stamp=dt.datetime.fromisoformat(str(value))
        return stamp.tzinfo is not None and now-dt.timedelta(hours=24)<=stamp<=now
    except (TypeError,ValueError):return False

def unique_source_items(items):
    ids=set(); headlines=set(); kept=[]
    for row,title,published in items:
        # Only deduplicate within a single publisher; do not merge independent reporting.
        ident=row['id']; textkey=(title_key(title),str(published)[:10])
        if not textkey[0] or ident in ids or textkey in headlines:continue
        ids.add(ident);headlines.add(textkey);kept.append((row,title,published))
    return kept

def remember_releases(releases,prior,now,observed=True):
    previous={str(x.get('id') or x.get('url')):x for x in prior if x.get('id') or x.get('url')}
    result=[];seen=set()
    for x in releases:
        key=str(x.get('id') or x.get('url') or '')
        if not key or key in seen or not date_in_window(x.get('published_date'),now):continue
        seen.add(key);old=previous.get(key,{})
        result.append({**x,'collected_at':old.get('collected_at') or x.get('collected_at') or (sn.bulk.iso(now) if observed else None)})
    return result[:10]

MOFE_API='https://apis.data.go.kr/1053000/brief/list'
MOFE_TERMS='https://www.data.go.kr/data/15162042/openapi.do'
class MofeResponseError(ValueError):pass

def mofe_diagnostic(blob):
    # Expose only fixed categories, never response text, headers, key or requested URL.
    sample=blob[:65536].upper()
    markers={b'SERVICE_KEY_IS_NOT_REGISTERED':'key_not_registered',b'SERVICE_ACCESS_DENIED':'service_access_denied',b'LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS':'quota_exceeded',b'NO_OPENAPI_SERVICE':'service_not_found',b'SERVICE_KEY_IS_EXPIRED':'key_expired',b'INVALID_SERVICE_KEY':'invalid_key',b'SERVICE_KEY_IS_MISSING':'missing_key'}
    for marker,label in markers.items():
        if marker in sample:return label
    if not blob.strip():return 'empty_response'
    trimmed=blob.lstrip()
    if trimmed.startswith((b'{',b'[')):return 'malformed_json_body'
    if trimmed.startswith(b'<?xml'):return 'malformed_xml_body'
    if b'<HTML' in sample or b'<!DOCTYPE HTML' in sample:return 'html_response'
    return 'non_json_non_xml_response'

def normalize_mofe(blob,encoding='',charset=''):
    # Bounded decompression and strict character decoding; never publish raw body.
    if blob.startswith(b'\x1f\x8b') or encoding=='gzip':
        import gzip,io
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(blob)) as f:blob=f.read(2000001)
        except (OSError,EOFError):raise MofeResponseError('invalid_gzip') from None
    if len(blob)>2000000:raise MofeResponseError('response_size_limit')
    if charset in ('euc-kr','cp949','ks_c_5601-1987'):
        try:blob=blob.decode('cp949').encode('utf-8')
        except UnicodeError:raise MofeResponseError('invalid_korean_encoding') from None
    return blob

def decode_mofe(blob):
    # The gateway can return XML errors even when JSON is requested. Never expose raw response text.
    import xml.etree.ElementTree as ET
    try:
        data=json.loads(blob)
    except (json.JSONDecodeError,UnicodeError):
        if b'<!DOCTYPE' in blob.upper() or b'<!ENTITY' in blob.upper():raise MofeResponseError('unsafe_xml')
        try:root=ET.fromstring(blob)
        except ET.ParseError:raise MofeResponseError(mofe_diagnostic(blob)) from None
        for e in root.iter():e.tag=e.tag.rsplit('}',1)[-1]
        reason=root.findtext('.//returnReasonCode')
        if reason is not None:
            code=reason.strip();raise MofeResponseError('gateway_'+code if re.fullmatch(r'[0-9]{1,4}',code) else 'gateway_error')
        result_code=root.findtext('./resultCode') or root.findtext('.//resultCode')
        if not result_code:raise MofeResponseError('unexpected_xml_schema')
        items=[{k:node.findtext(k) for k in ('itemId','title','registDate')} for node in root.findall('.//items/item')[:50]]
        data={'resultCode':result_code,'result':{'items':{'item':items}},'totalCnt':root.findtext('.//totalCnt')}
    if not isinstance(data,dict):raise MofeResponseError('unexpected_json_schema')
    reason=data.get('returnReasonCode')
    if reason is not None:
        code=str(reason);raise MofeResponseError('gateway_'+code if re.fullmatch(r'[0-9]{1,4}',code) else 'gateway_error')
    code=str(data.get('resultCode','')).upper()
    if code not in ('0','00','000','0000','200','SUCCESS'):
        raise MofeResponseError('result_'+code if re.fullmatch(r'[0-9]{1,4}',code) else 'unrecognized_result_code')
    return data

def parse_mofe(data,now):
    # Swagger list_response: result.items.item is object or array. Do not publish body or invent a detail URL.
    if str(data.get('resultCode','')).upper() not in ('0','00','000','0000','200','SUCCESS'):
        raise ValueError('unconfirmed API result code')
    result=data.get('result') or {}; items=(result.get('items') or {}).get('item') or []
    if isinstance(items,dict):items=[items]
    if not isinstance(items,list):raise ValueError('unexpected item shape')
    out=[];seen=set();headlines=set();today=now.astimezone(dt.timezone(dt.timedelta(hours=9))).date()
    for item in items[:50]:
        if not isinstance(item,dict):continue
        iid=str(item.get('itemId') or '').strip(); title=' '.join(str(item.get('title') or '').split())[:512]
        raw=str(item.get('registDate') or '').strip()
        try:
            day=dt.datetime.strptime(raw[:8],'%Y%m%d').date() if re.fullmatch(r'\d{8}',raw[:8]) else dt.date.fromisoformat(raw[:10])
        except ValueError:continue
        if not iid or iid in seen or not title or not today-dt.timedelta(days=1)<=day<=today:continue
        textkey=(title_key(title),day.isoformat())
        if not textkey[0] or textkey in headlines:continue
        seen.add(iid);headlines.add(textkey);out.append({'id':iid,'headline':title,'published_date':day.isoformat(),'url':None})
    return out

def fetch_mofe(started,previous):
    import os
    from urllib.request import Request,urlopen
    from urllib.parse import urlencode,unquote
    from urllib.error import HTTPError
    prior=next((s for s in previous.get('sources',[]) if s['name']=='mofe-api'),{})
    state={'name':'mofe-api','language':'Korean','url':MOFE_API,'terms_url':MOFE_TERMS,'license':'KOGL Type 1; 재정경제부 보도자료','status':'missing_credentials','matched':0,'eligible':0,'last_success_at':prior.get('last_success_at'),'recent_releases':remember_releases(prior.get('recent_releases',[]),prior.get('recent_releases',[]),started,observed=False)}
    key=os.environ.get('DATA_GO_KR_SERVICE_KEY','').strip()
    if not key:return state
    if re.search(r'%[0-9A-Fa-f]{2}',key):key=unquote(key)
    if prior.get('retry_at') and dt.datetime.fromisoformat(prior['retry_at'])>started:
        state.update(status='backoff',retry_at=prior['retry_at']);return state
    state['status']='unavailable'
    today=started.astimezone(dt.timezone(dt.timedelta(hours=9))).date()
    query=urlencode({'serviceKey':key,'start_date':(today-dt.timedelta(days=1)).strftime('%Y%m%d'),'end_date':today.strftime('%Y%m%d'),'page_no':1,'page_unit':10,'result_type':'xml'})
    state['requested_format']='xml'  # official portal sample; do not assume a JSON body
    try:
        with urlopen(Request(MOFE_API+'?'+query,headers={'Accept':'application/xml, text/xml, application/json','User-Agent':'SignalBoard-capstone/1.0'}),timeout=12) as r:
            blob=r.read(2000001)
            mime=r.headers.get_content_type()
            enc=r.headers.get('Content-Encoding','').lower().strip(); charset=(r.headers.get_content_charset() or '').lower()
            state.update(http_status=r.status,response_format=mime if mime in ('application/json','application/xml','text/xml','text/html','text/plain','application/octet-stream') else 'other',response_bytes=len(blob),content_encoding=enc if enc in ('gzip','deflate','br','identity') else 'none_or_other',charset=charset if charset in ('utf-8','utf8','euc-kr','cp949','ks_c_5601-1987','utf-16') else 'none_or_other',gzip_signature=blob.startswith(b'\x1f\x8b'))
            if len(blob)>2000000:raise ValueError('API size limit')
        data=decode_mofe(normalize_mofe(blob,enc,charset)); releases=parse_mofe(data,started)
        state.update(status='ok',last_success_at=sn.bulk.iso(started),eligible=len(releases),recent_releases=remember_releases(releases,prior.get('recent_releases',[]),started),total_available=data.get('totalCnt'))
    except HTTPError as exc:
        state['error']='HTTP '+str(exc.code)
        if exc.code in (401,403,429):state['retry_at']=sn.bulk.iso(started+dt.timedelta(hours=1))
    except MofeResponseError as exc:
        state['error']=str(exc)  # only fixed labels or numeric gateway codes
        if state['error'] in ('key_not_registered','service_access_denied','quota_exceeded','key_expired','invalid_key','missing_key','gateway_20','gateway_22','gateway_30','gateway_31','gateway_32','malformed_json_body','malformed_xml_body','non_json_non_xml_response','html_response','empty_response'):
            state['retry_at']=sn.bulk.iso(started+dt.timedelta(hours=1))
    except Exception as exc:state['error']=type(exc).__name__  # never log request URL or credentials
    return state

SEC_COMPANIES={'NVDA':'0001045810','AAPL':'0000320193','MSFT':'0000789019','AMD':'0000002488'}
def parse_sec_filings(data,ticker,cik,now):
    if ticker not in data.get('tickers',[]) or str(data.get('cik','')).zfill(10)!=cik:raise ValueError('CIK identity mismatch')
    recent=data.get('filings',{}).get('recent',{}); out=[]; seen=set()
    for form,day,acc,doc in zip(*(recent.get(k,[]) for k in ('form','filingDate','accessionNumber','primaryDocument'))):
        if form not in ('8-K','8-K/A','10-Q','10-Q/A','10-K','10-K/A'):continue
        if not re.fullmatch(r'\d{10}-\d{2}-\d{6}',acc) or not re.fullmatch(r'[A-Za-z0-9_.-]+',doc) or doc in ('.','..'):continue
        try:date=dt.date.fromisoformat(day)
        except (ValueError,TypeError):continue
        if not now.date()-dt.timedelta(days=14)<=date<=now.date() or acc in seen:continue
        seen.add(acc);url='https://www.sec.gov/Archives/edgar/data/'+str(int(cik))+'/'+acc.replace('-','')+'/'+doc
        out.append({'ticker':ticker,'form':form,'filing_date':day,'accession':acc,'url':url})
        if len(out)>=3:break
    return out

def sec_agent45():
    import os
    contact=os.environ.get('SEC_CONTACT_EMAIL','').strip()
    if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',contact):return None
    return 'SignalBoard capstone research '+contact

def fetch_sec_filings(started,previous):
    from urllib.request import Request,urlopen
    from urllib.error import HTTPError
    import time
    prior=next((s for s in previous.get('sources',[]) if s['name']=='sec-filings'),{})
    retained=[r for r in prior.get('filings',[]) if r.get('ticker') in SEC_COMPANIES and (started.date()-dt.timedelta(days=14)).isoformat()<=r.get('filing_date','')<=started.date().isoformat()]
    state={'name':'sec-filings','language':'English','url':'https://data.sec.gov/submissions/','terms_url':'https://www.sec.gov/search-filings/edgar-application-programming-interfaces','license':'SEC EDGAR public filing metadata; no text inference','status':'unavailable','eligible':0,'matched':len(retained),'last_success_at':prior.get('last_success_at'),'filings':retained,'company_status':prior.get('company_status',{})}
    companyfacts=previous.get('filing_progress',{}).get('sources',{}).get('sec-companyfacts',{})
    if companyfacts.get('error') in ('HTTP 403','HTTP 429') and companyfacts.get('next_at') and started<dt.datetime.fromisoformat(companyfacts['next_at']):
        state.update(status='backoff',retry_at=companyfacts['next_at']);return state
    if prior.get('retry_at') and dt.datetime.fromisoformat(prior['retry_at'])>started:
        state.update(status='backoff',retry_at=prior['retry_at']);return state
    if prior.get('last_success_at') and started-dt.datetime.fromisoformat(prior['last_success_at'])<dt.timedelta(hours=6):
        state['status']='not_modified';return state
    agent=sec_agent45()
    if not agent:state.update(status='contact_required',retry_at=sn.bulk.iso(started+dt.timedelta(hours=1)));return state
    rows=[];failed=False;state['company_status']={}
    for ticker,cik in SEC_COMPANIES.items():
        try:
            with urlopen(Request('https://data.sec.gov/submissions/CIK'+cik+'.json',headers={'Accept':'application/json','User-Agent':agent}),timeout=8) as r:
                blob=r.read(4000001)
                if len(blob)>4000000:raise ValueError('size limit')
            rows.extend(parse_sec_filings(json.loads(blob),ticker,cik,started));state['company_status'][ticker]='ok'
        except HTTPError as exc:
            failed=True;state['company_status'][ticker]='HTTP '+str(exc.code)
            if exc.code in (403,429):state['retry_at']=sn.bulk.iso(started+dt.timedelta(hours=24));break
        except Exception as exc:
            failed=True;state['company_status'][ticker]=type(exc).__name__
        time.sleep(.3)
    rows.extend(r for r in retained if state['company_status'].get(r['ticker'])!='ok')
    state.update(filings=sorted(rows,key=lambda r:r['filing_date'],reverse=True),matched=len(rows),status='unavailable' if failed else 'ok')
    if failed:state.setdefault('retry_at',sn.bulk.iso(started+dt.timedelta(hours=6)))
    else:state['last_success_at']=sn.bulk.iso(started)
    return state

def add_rss(live,titles,previous,review_candidates=None):
    from concurrent.futures import ThreadPoolExecutor
    from urllib.request import Request,urlopen
    from urllib.error import HTTPError
    started=dt.datetime.fromisoformat(live['attempted_at']); prior={x['name']:x for x in previous.get('sources',[])}
    old={ (a['language'],a['id']):a for a in previous.get('articles',[]) }
    states=[]; metadata={}; additions={}
    def fetch(spec):
        name,lang,url=spec; last=prior.get(name,{})
        state={'name':name,'language':lang,'url':url,'status':'unavailable','matched':0,'last_success_at':last.get('last_success_at'),'etag':last.get('etag'),'modified':last.get('modified'),'retry_at':last.get('retry_at'),'license':SOURCE_RIGHTS[name][1],'terms_url':SOURCE_RIGHTS[name][2]}
        if name=='motir-press':state['recent_releases']=remember_releases(last.get('recent_releases',[]),last.get('recent_releases',[]),started,observed=False)
        try:
            if state['retry_at'] and dt.datetime.fromisoformat(state['retry_at'])>started:
                state['status']='backoff';return state,[]
            if name in ('agency-open','sec-press') and last.get('last_success_at') and started-dt.datetime.fromisoformat(last['last_success_at'])<dt.timedelta(hours=6 if name=='agency-open' else 1):
                state['status']='not_modified';return state,[]
            headers={'User-Agent':'SignalBoard-capstone/1.0 (noncommercial academic RSS metadata)','Accept':'application/rss+xml, application/xml, text/xml, application/json, application/x-ndjson'}
            if name=='sec-press':headers['User-Agent']='SignalBoard-capstone/1.0 (academic RSS reader; https://github.com/sunghyunkimm/signalboard-demo)'
            if state['etag']:headers['If-None-Match']=state['etag']
            if state['modified']:headers['If-Modified-Since']=state['modified']
            # MOTIR's official RSS button submits an empty POST form; GET returns 405.
            request=Request(url,headers=headers,data=b'' if name=='motir-press' else None)
            with urlopen(request,timeout=12) as r:
                blob=r.read(2000001)
                if len(blob)>2000000:raise ValueError('RSS size limit')
                parsed=list(parse_agency(blob,started) if name=='agency-open' else parse_rss(blob,lang,started,name))
                allowed=[p for p in parsed if source_domain(name,p[0]['domain'])]
                if name=='ftc-all-press':
                    from urllib.parse import urlsplit
                    allowed=[p for p in allowed if urlsplit(p[0]['url']).scheme=='https' and urlsplit(p[0]['url']).path.startswith('/news-events/news/press-releases/')]
                if name=='sec-press':
                    from urllib.parse import urlsplit
                    allowed=[p for p in allowed if urlsplit(p[0]['url']).scheme=='https' and urlsplit(p[0]['url']).path.startswith(('/newsroom/press-releases/','/news/press-release/','/news/pressreleases/'))]
                parsed=unique_source_items(allowed)
                state.update(duplicates_removed=len(allowed)-len(parsed))
                if name=='motir-press':state['recent_releases']=remember_releases([{'headline':title,'url':row['url'],'published_date':published} for row,title,published in parsed],last.get('recent_releases',[]),started)
                state.update(status='ok',last_success_at=live['attempted_at'],etag=r.headers.get('ETag'),modified=r.headers.get('Last-Modified'),retry_at=None,eligible=len(parsed))
                return state,parsed
        except HTTPError as exc:
            if exc.code==304:state.update(status='not_modified',last_success_at=live['attempted_at'],retry_at=None)
            else:
                state['error']='HTTP '+str(exc.code)
                if exc.code in (403,405,429):
                    retry=started+dt.timedelta(hours=24 if exc.code in (403,405) else 1)
                    from email.utils import parsedate_to_datetime
                    try:
                        header=exc.headers.get('Retry-After','')
                        requested=started+dt.timedelta(seconds=int(header)) if header.isdigit() else parsedate_to_datetime(header).astimezone(dt.timezone.utc)
                        retry=max(retry,requested)
                    except (TypeError,ValueError,OverflowError):pass
                    state['retry_at']=sn.bulk.iso(retry)
        except Exception as exc:state['error']=type(exc).__name__
        return state,[]
    with ThreadPoolExecutor(max_workers=4) as pool:
        for state,items in pool.map(fetch,RSS_SOURCES):
            for row,title,published in items:
                if review_candidates is not None:review_candidates.append((state['name'],row,title,published))
                matched=[t for t in FAST_TERMS if relevance_v2(t,title)]
                if not matched:continue
                key=(row['language'],row['id']); prev=old.get(key,{})
                row['seen_at']=prev.get('seen_at') or live['attempted_at']
                metadata[key]={'published_at':published,'collection_origin':source_origin(state['name']),'license':state['license'],'terms_url':state['terms_url']}
                titles.setdefault(key,title)
                for t in matched:additions.setdefault((t,row['language']),{})[row['id']]=row
                state['matched']+=1
            states.append(state)
    # Preserve the last published RSS metadata while its original publication time remains within 24h.
    for a in previous.get('articles',[]):
        if not allowed_origin(a.get('collection_origin','')):continue
        try:
            if re.fullmatch(r'\d{4}-\d{2}-\d{2}',str(a.get('published_at',''))):
                day=dt.date.fromisoformat(a['published_at']);today=started.astimezone(dt.timezone(dt.timedelta(hours=9))).date()
                if not today-dt.timedelta(days=1)<=day<=today:continue
            elif not started-dt.timedelta(hours=24)<=dt.datetime.fromisoformat(a['published_at'])<=started:continue
            key=(a['language'],a['id']);metadata.setdefault(key,{'published_at':a['published_at'],'collection_origin':a['collection_origin'],'license':SOURCE_RIGHTS[a['collection_origin'].split(': ',1)[1]][1],'terms_url':SOURCE_RIGHTS[a['collection_origin'].split(': ',1)[1]][2]})
            additions.setdefault((a['ticker'],a['language']),{}).setdefault(a['id'],{k:a[k] for k in ('id','url','domain','seen_at','language')})
        except (KeyError,ValueError,TypeError):continue
    for f in live['feeds']:
        merged={r['id']:r for r in f['articles'] if not blocked_domain(r['domain'])}
        for k,r in additions.get((f['ticker'],f['language']),{}).items():merged.setdefault(k,r)
        f['articles']=sorted(merged.values(),key=lambda r:r['seen_at'],reverse=True)[:FAST_LIMIT]
        f['observed_count']=len(f['articles']);f['domain_count']=len({r['domain'] for r in f['articles']})
    return fast_validate(live),states,metadata

def collect_fast(prior):
    # Only patch the isolated fast-news process. Full daily research keeps its definitions.
    from unittest.mock import patch
    patterns={k:re.compile(v,re.I) for k,v in FAST_TERMS.items()}
    with patch.multiple(sn.bulk,SYMBOLS=FAST_TERMS,PATTERNS=patterns), patch.multiple(sn.window,SYMBOLS=FAST_TERMS,LIMIT=FAST_LIMIT,MAX_BACKFILL=4,MAX_INCREMENT=4,validate=fast_validate,collect_window=fast_window):
        return fast_window(prior),{}  # GDELT index only; no publisher headline sent to AI.

def build_snapshot(live, scores, previous, sources=None, metadata=None):
    metadata=metadata or {}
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
            meta=metadata.get(key[1:]) or (last if allowed_origin(last.get('collection_origin','')) else {})
            if not meta:a['sentiment']={'status':'rights_unconfirmed'}  # Legacy scores stay in history, not live AI.
            if meta:a.update({k:meta[k] for k in ('published_at','collection_origin','license','terms_url') if k in meta})
            articles.append(a)
    # Keep only failed feed's previous rows; do not starve quiet assets with a global cap.
    complete=all(f['status']=='ok' for f in feeds)
    failed={(f['ticker'],f['language']) for f in feeds if f['status']!='ok'}
    articles.extend({**x,'sentiment':x['sentiment'] if allowed_origin(x.get('collection_origin','')) else {'status':'rights_unconfirmed'}} for k,x in old.items() if k not in seen and k[:2] in failed and not blocked_domain(x['domain']) and date_in_window(x.get('published_at') or x.get('seen_at'),dt.datetime.fromisoformat(attempt)))
    articles.sort(key=lambda r:r['seen_at'],reverse=True)
    counts={}; bounded=[]
    for a in articles:
        k=(a['ticker'],a['language']); counts[k]=counts.get(k,0)+1
        if counts[k]<=FAST_LIMIT:bounded.append(a)
    articles=bounded
    # Coverage measures observed records, not correctness. No inferred or fabricated ground truth.
    coverage={}
    for ticker in FAST_TERMS:
        rows=[r for r in articles if r['ticker']==ticker]
        permitted=[r for r in rows if allowed_origin(r.get('collection_origin',''))]
        scored=[r for r in permitted if r.get('sentiment',{}).get('status')=='scored']
        coverage[ticker]={'observed':len(rows),'eligible':len(permitted),'scored':len(scored),'abstained':len(rows)-len(scored),'labeled':0,'accuracy':None,'evaluation_status':'awaiting_independent_labels'}
    return {'schema':SCHEMA,'source':'GDELT GKG 2.1 metadata + licensed official releases and open newswire','sources':sources or [],'policy':{'version':'rights-v1','naver_search_api':'excluded','unverified_publisher_rss':'disabled','gdelt':'metadata only; https://www.gdeltproject.org/','daily_legacy':'historical research unchanged'},'attempted_at':attempt,'last_success_at':attempt if complete else previous.get('last_success_at'),'status':'ok' if complete else 'stale' if articles else 'unavailable','feeds':feeds,'articles':articles,'sentiment_coverage':coverage,'new_observations':sum((x['ticker'],x['language'],x['id']) not in old for x in articles),'new_scored':sum(v['new_scored'] for v in scores['models'].values()),'scope':'GDELT index only; AI title inference only from allowlisted first-party releases and newswire. Only KOGL ministry headlines are stored for attribution; no article bodies. Prior research artifacts unchanged.'}

# Sprint 39: frozen, original synthetic finance scenarios; never mix with live sentiment.
BENCHMARK_VERSION='s39-controlled-v1'
BENCHMARK_ROWS={
 'English':{
 'positive':[
 'The chipmaker raised its annual profit outlook after unexpectedly strong orders.',
 'Operating margins widened as production costs fell while sales remained stable.',
 'The software firm renewed its largest customer contract for three additional years.',
 'The lender reported fewer loan defaults and a stronger capital buffer.',
 'The manufacturer returned to profitability following two quarters of losses.',
 'The retailer exceeded its revenue target and reduced excess inventory.',
 'Free cash flow improved more than management had forecast.',
 'The company secured financing at a materially lower interest rate.',
 'The logistics group resolved the disruption earlier than expected without significant losses.',
 'Although sales were flat, the business beat earnings expectations through efficiency gains.' ],
 'neutral':[
 'The company will announce quarterly results on the second Tuesday of next month.',
 'The board scheduled the annual shareholder meeting for June.',
 'The investor presentation contains the same financial figures disclosed last quarter.',
 'The company published an updated list of its regional offices.',
 'The finance director will present at an industry conference.',
 'The exchange confirmed the effective date of the previously announced ticker change.',
 'The company reported that the audit committee met on Thursday.',
 'Management did not provide a forecast for the next fiscal year.',
 'The bond has a maturity of five years and pays interest twice annually.',
 'The report defines operating income and specifies the accounting period.' ],
 'negative':[
 'The chipmaker cut its annual revenue forecast after orders were cancelled.',
 'Operating margins contracted because input costs rose faster than selling prices.',
 'The software company lost a major customer and lowered guidance.',
 'The lender increased its loan loss provisions following a rise in defaults.',
 'The manufacturer posted a larger net loss than analysts expected.',
 'The retailer recorded a substantial inventory write-down.',
 'Free cash flow turned negative as overdue customer payments accumulated.',
 'The company was unable to refinance debt due next month.',
 'A factory outage disrupted shipments and led to unrecoverable costs.',
 'Despite higher sales, profit fell sharply and the dividend was suspended.' ]},
 'Korean':{
 'positive':[
 '반도체 업체가 예상보다 늘어난 수주를 반영해 연간 이익 전망을 상향했다.',
 '판매량이 유지된 가운데 원재료비 절감으로 영업이익률이 개선됐다.',
 '소프트웨어 업체가 핵심 고객과 장기 공급 계약을 갱신했다.',
 '은행의 연체율이 낮아지고 자본 적정성이 높아졌다.',
 '제조사는 두 분기 연속 적자 이후 영업 흑자로 전환했다.',
 '유통업체가 매출 목표를 초과 달성하고 재고 부담을 낮췄다.',
 '잉여현금흐름이 회사의 기존 예상치를 크게 웃돌았다.',
 '기업이 기존보다 낮은 금리로 차입금 차환에 성공했다.',
 '물류 차질이 예상보다 일찍 해소돼 추가 손실을 피했다.',
 '매출은 정체됐지만 비용 효율화로 시장의 이익 기대치를 넘어섰다.' ],
 'neutral':[
 '회사는 다음 달 둘째 주 화요일에 분기 실적을 발표할 예정이다.',
 '이사회가 정기 주주총회 일정을 6월로 정했다.',
 '투자자 설명자료에는 지난 분기에 공개된 수치가 동일하게 기재됐다.',
 '기업이 국내외 사무소의 최신 주소 목록을 공개했다.',
 '재무 담당 임원이 업계 컨퍼런스에 참석할 예정이다.',
 '거래소는 이미 발표된 종목명 변경의 적용일을 안내했다.',
 '회사는 감사위원회가 목요일에 개최됐다고 밝혔다.',
 '경영진은 다음 회계연도의 실적 전망을 제시하지 않았다.',
 '해당 채권은 만기 5년이며 이자를 반기마다 지급한다.',
 '보고서는 영업이익의 정의와 회계 대상 기간을 명시했다.' ],
 'negative':[
 '반도체 업체가 주문 취소 증가로 연간 매출 전망을 하향했다.',
 '원재료 가격 상승을 판매 가격에 반영하지 못해 영업이익률이 악화됐다.',
 '소프트웨어 기업이 핵심 고객을 잃고 실적 가이던스를 낮췄다.',
 '은행이 부실채권 증가로 대손충당금을 추가 적립했다.',
 '제조사의 순손실이 시장 예상보다 큰 폭으로 확대됐다.',
 '유통업체가 판매 부진으로 대규모 재고 평가손실을 반영했다.',
 '매출채권 회수가 지연되며 잉여현금흐름이 적자로 돌아섰다.',
 '기업이 다음 달 만기인 차입금을 차환하지 못했다.',
 '공장 가동 중단으로 출하 일정이 지연되고 추가 비용이 발생했다.',
 '외형은 성장했으나 순이익이 급감하고 배당 지급이 중단됐다.' ]}}

def bench_metrics(truth,predicted):
    labels=list(sn.LABELS)
    if not truth or len(truth)!=len(predicted) or any(x not in labels for x in truth+predicted):raise ValueError('invalid benchmark labels')
    cm=[[sum(a==x and b==y for a,b in zip(truth,predicted)) for y in labels] for x in labels]
    rows={}
    for i,label in enumerate(labels):
        tp=cm[i][i]; support=sum(cm[i]); guesses=sum(r[i] for r in cm)
        p=tp/guesses if guesses else 0.;r=tp/support if support else 0.;f=2*p*r/(p+r) if p+r else 0.
        rows[label]={'precision':p,'recall':r,'f1':f,'support':support}
    return {'n':len(truth),'accuracy':sum(cm[i][i] for i in range(3))/len(truth),'macro_precision':sum(v['precision'] for v in rows.values())/3,'macro_recall':sum(v['recall'] for v in rows.values())/3,'macro_f1':sum(v['f1'] for v in rows.values())/3,'labels':labels,'confusion_matrix':cm,'per_class':rows}

# Synthetic exact-entity relevance tests, intentionally including aliases and ambiguous tokens.
REL_CASES=[('NVDA','NVIDIA announces a new graphics product',True),('NVDA','A processor vendor unveiled a new product',False),('AAPL','Apple Inc reports quarterly revenue',True),('AAPL','Apple harvest expected to rise',False),('AAPL','애플 신제품 출시 일정 발표',True),('MSFT','Microsoft revises its forecast',True),('MSFT','A software company revises its forecast',False),('AMD','Advanced Micro Devices announces earnings',True),('AMD','AMD is a common retinal disorder',False),('005930','삼성전자 반도체 생산 계획 발표',True),('005930','삼성물산 건설 계약 발표',False),('000660','SK하이닉스 설비 투자 발표',True),('000660','SK텔레콤 신규 서비스 공개',False),('AMZN','Amazon.com reports financial results',True),('AMZN','The Amazon river flooded',False),('GOOGL','Google announces cloud expansion',True),('GOOGL','A search engine launches a feature',False),('SPX','S&P 500 closes higher',True),('SPX','Nasdaq Composite closes higher',False),('IXIC','나스닥 종합 지수 상승',True)]

def sentiment_benchmark(previous,now,runner=sn.infer):
    import hashlib
    digest=hashlib.sha256(json.dumps([BENCHMARK_ROWS,REL_CASES],ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    old=previous.get('sentiment_benchmark',{})
    if old.get('version')==BENCHMARK_VERSION and old.get('dataset_sha256')==digest:
        if all(old.get('models',{}).get(l,{}).get('status')=='ok' for l in sn.MODELS):return old
        try:
            if now-dt.datetime.fromisoformat(old['attempted_at'])<dt.timedelta(hours=24):return old
        except (ValueError,KeyError,TypeError):pass
    states={}
    for lang,groups in BENCHMARK_ROWS.items():
        pairs=[(label,text) for label,texts in groups.items() for text in texts];truth=[l for l,_ in pairs];texts=[t for _,t in pairs]
        state={'model':sn.MODELS[lang],'status':'unavailable','sample_count':len(truth),'metrics':None,'neutral_baseline':bench_metrics(truth,['neutral']*len(truth))}
        try:
            preds=runner(lang,texts)
            if len(preds)!=len(truth) or any(p.get('status')!='scored' or p.get('model')!=sn.MODELS[lang] for p in preds):raise ValueError('unverified inference')
            y=[p['label'] for p in preds]; revisions=sorted({p.get('revision','unreported') for p in preds})
            state.update(status='ok',metrics=bench_metrics(truth,y),revisions=revisions,errors=[{'text':t,'expected':a,'predicted':b,'confidence':p['confidence']} for t,a,b,p in zip(texts,truth,y,preds) if a!=b])
        except Exception as exc:state['error']=type(exc).__name__
        states[lang]=state
    rel=[]
    for ticker,title,expected in REL_CASES:
        pred=bool(re.search(FAST_TERMS[ticker],title,re.I));rel.append({'ticker':ticker,'text':title,'expected':expected,'predicted':pred})
    tp=sum(x['expected'] and x['predicted'] for x in rel);tn=sum(not x['expected'] and not x['predicted'] for x in rel);fp=sum(not x['expected'] and x['predicted'] for x in rel);fn=sum(x['expected'] and not x['predicted'] for x in rel)
    return {'version':BENCHMARK_VERSION,'dataset_sha256':digest,'attempted_at':sn.bulk.iso(now),'dataset_kind':'original AI-authored, pre-labeled fictional scenarios; no human adjudication; not actual news','models':states,'relevance':{'n':len(rel),'accuracy':(tp+tn)/len(rel),'tp':tp,'tn':tn,'fp':fp,'fn':fn,'cases':rel},'real_news':{'labeled':0,'accuracy':None,'status':'awaiting_independent_human_labels'}}

# Sprint 40: prospective, rights-filtered evaluation cohort. No publisher text persisted.
REVIEW_VERSION='s40-prospective-v1'
REVIEW_TARGET=250
REVIEW_THRESHOLD=.80

def relevance_v2(ticker,title):
    if not re.search(FAST_TERMS[ticker],title,re.I):return False
    # AMD alone is ambiguous outside corporate/market context; full company name is sufficient.
    if ticker=='AMD' and not re.search(r'advanced micro devices|에이엠디',title,re.I):
        return bool(re.search(r'\b(?:shares?|stock|earnings|revenue|chip(?:s|maker)?|semiconductor|processor|gpu|nasdaq|forecast)\b|반도체|주가|실적|매출|칩',title,re.I)) and not bool(re.search(r'retina|retinal|macular|ophthalm|황반|망막',title,re.I))
    return True

def lexicon_review(lang,title):
    # Frozen minimal lexical comparator; not a trained language model.
    pos,neg=(r'\b(?:rise[sn]?|rose|growth|gain[s]?|improve[sd]?|record high|profit[s]?|expansion)\b',r'\b(?:fall[s]?|fell|loss(?:es)?|decline[sd]?|default[s]?|recession|layoffs?|downgrade[sd]?)\b') if lang=='English' else (r'증가|상승|개선|흑자|성장|확대',r'감소|하락|악화|적자|침체|부도|감원')
    a,b=len(re.findall(pos,title,re.I)),len(re.findall(neg,title,re.I))
    return 'positive' if a>b else 'negative' if b>a else 'neutral'

def review_cohort(previous,candidates,now,runner=sn.infer):
    import hashlib
    from urllib.parse import urlsplit
    old=previous.get('real_news_evaluation',{})
    rows=list(old.get('samples',[])) if old.get('version')==REVIEW_VERSION else []
    seen={x['id'] for x in rows}; headlines={(x['language'],x['title_sha256']) for x in rows}; pending={l:[] for l in sn.MODELS}
    counts={l:sum(x['language']==l for x in rows) for l in sn.MODELS}
    # Select prospectively from the already permitted RSS stream, not by model output.
    for name,row,title,published in sorted(candidates,key=lambda v:(str(v[3]),v[0],v[1]['id'])):
        lang=row['language'];url=row['url'];host=urlsplit(url).hostname or ''
        if lang not in pending or name not in SOURCE_RIGHTS or not source_domain(name,host) or urlsplit(url).scheme!='https' or not (archive_day(published,now) if row.get('archive') else date_in_window(published,now)):continue
        if lang=='Korean' and len(sn.HANGUL.findall(title))<3:continue
        if lang=='English' and sn.HANGUL.search(title):continue
        digest=hashlib.sha256(title_key(title).encode()).hexdigest(); ident=hashlib.sha256((lang+'|'+url).encode()).hexdigest()
        if ident in seen or (lang,digest) in headlines or counts[lang]>=REVIEW_TARGET or len(pending[lang])>=100:continue
        seen.add(ident);headlines.add((lang,digest));counts[lang]+=1
        rec={'id':ident,'language':lang,'source':name,'url':url,'published_at':published,'collected_at':sn.bulk.iso(now),'title_sha256':digest,'license':SOURCE_RIGHTS[name][1],'terms_url':SOURCE_RIGHTS[name][2],'sampling':'retrospective' if row.get('archive') else 'prospective','lexical':lexicon_review(lang,title),'prediction':None,'status':'unavailable'}
        rows.append(rec);pending[lang].append((rec,title))
    for lang,batch in pending.items():
        if not batch:continue
        try:
            results=runner(lang,[title for _,title in batch])
            if len(results)!=len(batch):raise ValueError('wrong result count')
            for (rec,_),p in zip(batch,results):
                if p.get('status')=='scored' and p.get('model')==sn.MODELS[lang] and p.get('label') in sn.LABELS and math.isfinite(p.get('confidence',float('nan'))) and 0<=p['confidence']<=1:
                    rec.update(status='scored',prediction={k:p.get(k) for k in ('model','revision','label','confidence')})
        except Exception:pass # no scores synthesized; failures stay visible and cannot count as predictions
    return {'version':REVIEW_VERSION,'attempted_at':sn.bulk.iso(now),'target_per_language':REVIEW_TARGET,'confidence_threshold':REVIEW_THRESHOLD,'scope':'allowlisted official release and open newswire titles; prospective and retrospective marked separately; not representative of all financial news; no article bodies or titles retained','samples':rows}

def review_results(cohort,document):
    # Labels must come from two separately submitted human reviews of original titles, not AI.
    reviewers=document.get('reviewers',[]) if isinstance(document,dict) and document.get('version')==REVIEW_VERSION else []
    valid=len(reviewers)==2 and all(isinstance(r,dict) and isinstance(r.get('reviewer'),str) and r['reviewer'].strip() and r.get('independent_human_review') is True and isinstance(r.get('labels'),dict) for r in reviewers)
    valid=valid and reviewers[0]['reviewer'].strip()!=reviewers[1]['reviewer'].strip() if valid else False
    states={}
    for lang in sn.MODELS:
        rows=[r for r in cohort['samples'] if r['language']==lang]; paired=[]; agreed=[]
        for r in rows:
            if not valid:continue
            a,b=(u['labels'].get(r['id']) for u in reviewers)
            if a in sn.LABELS and b in sn.LABELS:
                paired.append((a,b))
                if a==b:agreed.append((r,a))
        scored=[(r,a) for r,a in agreed if r['status']=='scored' and r.get('prediction')]
        high=[(r,a) for r,a in scored if r['prediction']['confidence']>=REVIEW_THRESHOLD]
        truth=[a for _,a in scored];preds=[r['prediction']['label'] for r,_ in scored]
        state={'collected':len(rows),'inferred':sum(r['status']=='scored' for r in rows),'paired':len(paired),'agreed':len(agreed),'disagreed':len(paired)-len(agreed),'agreement':len(agreed)/len(paired) if paired else None,'evaluation_n':len(scored),'metrics':None,'neutral_baseline':None,'lexicon_baseline':None,'selective_metrics':None,'selective_coverage':len(high)/len(scored) if scored else None,'status':'awaiting_independent_human_labels' if not valid else 'insufficient_labeled_classes'}
        if len(truth)>=30 and set(truth)==set(sn.LABELS):
            state.update(status='ok',metrics=bench_metrics(truth,preds),neutral_baseline=bench_metrics(truth,['neutral']*len(truth)),lexicon_baseline=bench_metrics(truth,[r['lexical'] for r,_ in scored]))
            if high:state['selective_metrics']=bench_metrics([a for _,a in high],[r['prediction']['label'] for r,_ in high])
        states[lang]=state
    return states

# Sprint 41: bounded retrospective archive, separate from live observations and trained models.
ARCHIVE_VERSION='s41-archive-v1'
ARCHIVE_YEARS=(2025,2024,2023,2022,2026)
ARCHIVE_LIMIT=3000

def archive_day(day,now):
    try:
        value=dt.date.fromisoformat(str(day));return dt.date(2022,1,1)<=value<=now.date()
    except (ValueError,TypeError):return False

def parse_archive41(blob,name,now):
    from html.parser import HTMLParser
    from urllib.parse import urljoin,urlsplit
    class Parser(HTMLParser):
        def __init__(self):super().__init__(convert_charrefs=True);self.rows=[];self.links=[];self.current=None;self.row=None;self.text=[]
        def handle_starttag(self,tag,attrs):
            attrs=dict(attrs)
            if tag=='tr':self.row={'text':[],'links':[]}
            if tag=='a' and attrs.get('href'):self.current=[attrs['href'],[]]
        def handle_data(self,data):
            self.text.append(data)
            if self.row is not None:self.row['text'].append(data)
            if self.current is not None:self.current[1].append(data)
        def handle_endtag(self,tag):
            if tag=='a' and self.current is not None:
                x=(self.current[0],' '.join(' '.join(self.current[1]).split()));self.links.append(x)
                if self.row is not None:self.row['links'].append(x)
                self.current=None
            if tag=='tr' and self.row is not None:self.rows.append(self.row);self.row=None
    parser=Parser();parser.feed(blob.decode('utf-8-sig'));items=[]
    def keep(url,title,day,lang):
        u=urlsplit(url)
        if u.scheme!='https' or not source_domain(name,u.hostname or '') or not archive_day(day,now) or not 8<=len(title)<=512:return
        if lang=='Korean' and len(sn.HANGUL.findall(title))<3:return
        if lang=='English' and sn.HANGUL.search(title):return
        import hashlib
        canonical=u._replace(query='',fragment='').geturl();ident=hashlib.sha256(canonical.encode()).hexdigest()
        items.append((name,{'id':ident,'url':canonical,'language':lang,'archive':True},title,day))
    if name=='fed-press':
        for href,title in parser.links:
            url=urljoin('https://www.federalreserve.gov/',href);path=urlsplit(url).path
            m=re.fullmatch(r'/newsevents/pressreleases/[a-z]+(\d{8})[a-z]?\.htm',path)
            if not m:continue
            try:day=dt.datetime.strptime(m[1],'%Y%m%d').date().isoformat()
            except ValueError:continue
            keep(url,title,day,'English')
    elif name=='motir-press':
        notice=' '.join(' '.join(parser.text).split())
        if not re.search(r'공공누리\s*(?:제\s*)?1유형\s*\(출처표시\)',notice):raise ValueError('missing KOGL notice')
        for row in parser.rows:
            content=' '.join(' '.join(row['text']).split());day=re.search(r'\b20\d{2}-\d{2}-\d{2}\b',content)
            if not day or not re.search(r'\b보도자료\b',content):continue
            for href,title in row['links']:
                url=urljoin('https://www.motir.go.kr/',href)
                if re.fullmatch(r'/kor/article/ATCL3f49a5a8c/\d+/view',urlsplit(url).path):keep(url,title,day[0],'Korean')
    return list({x[1]['id']:x for x in items}.values())

# Sprint 45: only per-item licensed Korea Customs Service RSS headlines.
CUSTOMS_RSS45='https://www.customs.go.kr/kcs/selectBoardRss.do?mi=15265&bbsId=1362'
def customs_right45(blob,title):
    import html
    from html.parser import HTMLParser
    class Plain(HTMLParser):
        def __init__(self):super().__init__(convert_charrefs=True);self.parts=[]
        def handle_data(self,data):self.parts.append(data)
    p=Plain();p.feed(blob.decode('utf-8-sig'));s=' '.join(' '.join(p.parts).split())
    for m in re.finditer(r'관세청\s*이\(가\)\s*창작한\s*(.{1,650}?)\s*저작물은\s*공공누리\s*["“]출처표시["”]\s*조건',s):
        if title_key(m[1])==title_key(title):return True
    return False

def customs_collect45(state,rows,candidates,now):
    from urllib.request import Request,urlopen
    from urllib.error import HTTPError
    from urllib.parse import urlsplit,parse_qs
    from email.utils import parsedate_to_datetime
    import xml.etree.ElementTree as ET,hashlib
    name='customs-press';prior=state.get(name,{});s=dict(prior);checked=dict(prior.get('checked',{}))
    if prior.get('next_at') and now<dt.datetime.fromisoformat(prior['next_at']):return
    s.update(status='unavailable',attempted_at=sn.bulk.iso(now),next_at=sn.bulk.iso(now+dt.timedelta(hours=6)),url=CUSTOMS_RSS45,eligible=0);s.pop('error',None)
    def read(url,accept):
        with urlopen(Request(url,headers={'User-Agent':'SignalBoard-capstone/1.0 (academic research; attributed release metadata)','Accept':accept}),timeout=12) as r:
            u=urlsplit(r.geturl())
            if u.scheme!='https' or not source_domain(name,u.hostname or ''):raise ValueError('redirect outside source')
            b=r.read(2000001)
        if len(b)>2000000:raise ValueError('size bound')
        return b
    try:
        blob=read(CUSTOMS_RSS45,'application/rss+xml, application/xml, text/xml')
        if b'<!DOCTYPE' in blob.upper() or b'<!ENTITY' in blob.upper():raise ValueError('unsafe XML')
        root=ET.fromstring(blob);channel=root.find('channel')
        if channel is None:raise ValueError('missing RSS channel')
        attempts=0
        for item in channel.findall('item')[:100]:
            title=' '.join((item.findtext('title') or '').split());u=urlsplit((item.findtext('link') or '').strip());q=parse_qs(u.query)
            if not 8<=len(title)<=512 or len(sn.HANGUL.findall(title))<3 or not source_domain(name,u.hostname or '') or u.path!='/kcs/na/ntt/selectNttInfo.do' or q.get('bbsId')!=['1362'] or not re.fullmatch(r'\d{1,12}',(q.get('nttSn') or [''])[0]):continue
            try:
                d=parsedate_to_datetime(item.findtext('pubDate',''))
                if d.tzinfo is None:continue
                day=d.astimezone(dt.timezone(dt.timedelta(hours=9))).date().isoformat()
            except (ValueError,TypeError,OverflowError):continue
            if not archive_day(day,now):continue
            url=u._replace(scheme='https',fragment='').geturl();ident=hashlib.sha256((name+':'+q['nttSn'][0]).encode()).hexdigest()
            if ident in checked or ident in rows:continue
            if attempts>=5:break
            attempts+=1
            if not customs_right45(read(url,'text/html'),title):checked[ident]='rights_unverified';continue
            checked[ident]='KOGL1';r={'id':ident,'url':url,'language':'Korean','archive':True}
            candidates.append((name,r,title,day));s['eligible']+=1
            if len(rows)<ARCHIVE_LIMIT:rows[ident]={'id':ident,'language':'Korean','source':name,'url':url,'published_at':day,'observed_at':sn.bulk.iso(now),'title_sha256':hashlib.sha256(title_key(title).encode()).hexdigest(),'tickers':[t for t in FAST_TERMS if relevance_v2(t,title)],'license':SOURCE_RIGHTS[name][1],'terms_url':SOURCE_RIGHTS[name][2]}
        s.update(status='ok',last_success_at=sn.bulk.iso(now),next_at=sn.bulk.iso(now+dt.timedelta(hours=2)),checked_count=attempts)
    except HTTPError as exc:
        s['error']='HTTP '+str(exc.code)
        if exc.code in (403,429):s['next_at']=sn.bulk.iso(now+dt.timedelta(hours=24))
    except Exception as exc:s['error']=type(exc).__name__
    s['checked']=dict(list(checked.items())[-200:]);state[name]=s

# Sprint45: independent official RSS; only source-specific item-level type-1 permission.
MSS_RSS45='https://mss.go.kr/rss/smba/board/86.do'
def mss_right45(blob,title):
    from html.parser import HTMLParser
    class Page(HTMLParser):
        def __init__(self):super().__init__(convert_charrefs=True);self.text=[];self.marks=[]
        def handle_data(self,data):self.text.append(data)
        def handle_starttag(self,tag,attrs):
            a=dict(attrs)
            if tag=='img':self.marks.append(a.get('alt',''))
    p=Page();p.feed(blob.decode('utf-8-sig'));text=' '.join(' '.join(p.text).split())
    # Require the page-specific release title and explicit type 1 mark; footer generic KOGL words are not enough.
    if title_key(title) not in title_key(text):return False
    return any(title_key(title) in title_key(m.group(0)) for m in re.finditer(r'.{0,650}저작물.{0,100}공공누리\s*(?:제\s*)?1\s*유형\s*\(\s*출처표시\s*\)',text)) and not bool(re.search(r'공공누리\s*(?:제\s*)?[234]\s*유형',text))

def mss_collect45(state,rows,candidates,now):
    from urllib.request import Request,urlopen
    from urllib.error import HTTPError
    from urllib.parse import urlsplit,parse_qs,urlencode
    from email.utils import parsedate_to_datetime
    import xml.etree.ElementTree as ET,hashlib,time
    name='mss-press';prior=state.get(name,{});s=dict(prior);checked=dict(prior.get('checked',{}))
    if prior.get('next_at') and now<dt.datetime.fromisoformat(prior['next_at']):return
    s.update(status='unavailable',attempted_at=sn.bulk.iso(now),next_at=sn.bulk.iso(now+dt.timedelta(hours=6)),url=MSS_RSS45,eligible=0);s.pop('error',None)
    def read(url,accept):
        with urlopen(Request(url,headers={'User-Agent':'SignalBoard-capstone/1.0 (academic research; attributed release metadata)','Accept':accept}),timeout=12) as r:
            u=urlsplit(r.geturl())
            if u.scheme!='https' or not source_domain(name,u.hostname or ''):raise ValueError('redirect outside source')
            b=r.read(2000001)
        if len(b)>2000000:raise ValueError('size bound')
        return b
    try:
        blob=read(MSS_RSS45,'application/rss+xml, application/xml, text/xml')
        if b'<!DOCTYPE' in blob.upper() or b'<!ENTITY' in blob.upper():raise ValueError('unsafe XML')
        root=ET.fromstring(blob);channel=root.find('channel')
        if channel is None:raise ValueError('missing RSS channel')
        attempts=0
        for item in channel.findall('item')[:100]:
            title=' '.join((item.findtext('title') or '').split());u=urlsplit((item.findtext('link') or '').strip());q=parse_qs(u.query)
            if not 8<=len(title)<=512 or len(sn.HANGUL.findall(title))<3 or not source_domain(name,u.hostname or '') or u.path.lower()!='/site/smba/ex/bbs/view.do' or q.get('cbIdx')!=['86'] or not re.fullmatch(r'\d{1,12}',(q.get('bcIdx') or [''])[0]):continue
            raw=item.findtext('pubDate','')
            try:
                try:day=dt.date.fromisoformat(raw.strip()[:10]).isoformat()
                except ValueError:
                    d=parsedate_to_datetime(raw)
                    if d.tzinfo is None:continue
                    day=d.astimezone(dt.timezone(dt.timedelta(hours=9))).date().isoformat()
            except (ValueError,TypeError,OverflowError):continue
            if not archive_day(day,now):continue
            url='https://www.mss.go.kr/site/smba/ex/bbs/View.do?'+urlencode({'bcIdx':q['bcIdx'][0],'cbIdx':'86'});ident=hashlib.sha256((name+':'+q['bcIdx'][0]).encode()).hexdigest()
            if ident in checked or ident in rows:continue
            if attempts>=15:break
            attempts+=1;time.sleep(1)
            if not mss_right45(read(url,'text/html'),title):checked[ident]='rights_unverified';continue
            checked[ident]='KOGL1';r={'id':ident,'url':url,'language':'Korean','archive':True}
            candidates.append((name,r,title,day));s['eligible']+=1
            if len(rows)<ARCHIVE_LIMIT:rows[ident]={'id':ident,'language':'Korean','source':name,'url':url,'published_at':day,'observed_at':sn.bulk.iso(now),'title_sha256':hashlib.sha256(title_key(title).encode()).hexdigest(),'tickers':[t for t in FAST_TERMS if relevance_v2(t,title)],'license':SOURCE_RIGHTS[name][1],'terms_url':SOURCE_RIGHTS[name][2]}
        s.update(status='ok',last_success_at=sn.bulk.iso(now),next_at=sn.bulk.iso(now+dt.timedelta(hours=2)),checked_count=attempts)
    except HTTPError as exc:
        s['error']='HTTP '+str(exc.code)
        if exc.code in (403,429):s['next_at']=sn.bulk.iso(now+dt.timedelta(hours=24))
    except Exception as exc:s['error']=type(exc).__name__
    if s.get('eligible',0) and s.get('status')!='ok':s['status']='partial'
    s['checked']=dict(list(checked.items())[-500:]);state[name]=s

# Sprint45: BOK copyright policy permits deep links, not unapproved AI storage/analysis.
BOK_RSS45='https://www.bok.or.kr/portal/bbs/B0000552/news.rss?menuNo=200690'
BOK_TERMS45='https://www.bok.or.kr/portal/main/contents.do?menuNo=200228'
def bok_links45(blob):
    from urllib.parse import urlsplit,parse_qs,urlencode
    import xml.etree.ElementTree as ET
    if len(blob)>2000000 or b'<!DOCTYPE' in blob.upper() or b'<!ENTITY' in blob.upper():raise ValueError('unsafe RSS')
    channel=ET.fromstring(blob).find('channel')
    if channel is None:raise ValueError('missing RSS channel')
    links=[]
    for item in channel.findall('item')[:100]:
        u=urlsplit((item.findtext('link') or '').strip()); q=parse_qs(u.query)
        if u.scheme not in ('http','https') or u.hostname not in ('www.bok.or.kr','bok.or.kr') or u.username or u.password or u.port is not None:continue
        if not re.fullmatch(r'/portal/bbs/[BP][0-9]{7}/view\.do',u.path):continue
        ids=q.get('nttId',[]); menus=q.get('menuNo',[])
        if len(ids)!=1 or not re.fullmatch(r'[0-9]{1,15}',ids[0]):continue
        query={'nttId':ids[0]}
        if len(menus)==1 and re.fullmatch(r'[0-9]{1,10}',menus[0]):query['menuNo']=menus[0]
        link='https://www.bok.or.kr'+u.path+'?'+urlencode(query)
        if link not in links:links.append(link)
    return links

def bok_collect45(state,now):
    from urllib.request import Request,urlopen
    from urllib.error import HTTPError
    from urllib.parse import urlsplit
    name='bok-press-links';prior=state.get(name,{});s=dict(prior)
    if prior.get('next_at') and now<dt.datetime.fromisoformat(prior['next_at']):return
    s.update(status='unavailable',attempted_at=sn.bulk.iso(now),next_at=sn.bulk.iso(now+dt.timedelta(hours=2)),url=BOK_RSS45,terms_url=BOK_TERMS45,eligible=0,rights='deep_links_only; AI approval unconfirmed');s.pop('error',None)
    try:
        with urlopen(Request(BOK_RSS45,headers={'User-Agent':'SignalBoard-capstone/1.0 (academic research; deep links only)','Accept':'application/rss+xml, application/xml, text/xml'}),timeout=12) as r:
            u=urlsplit(r.geturl())
            if u.scheme!='https' or u.hostname not in ('www.bok.or.kr','bok.or.kr'):raise ValueError('redirect outside source')
            blob=r.read(2000001)
        links=bok_links45(blob)
        s.update(status='links_only' if links else 'no_verified_links',last_success_at=sn.bulk.iso(now),links=links,link_count=len(links))
    except HTTPError as exc:
        s['error']='HTTP '+str(exc.code)
        if exc.code in (403,429):s['next_at']=sn.bulk.iso(now+dt.timedelta(hours=24))
    except Exception as exc:s['error']=type(exc).__name__
    state[name]=s

# Sprint45: official local-government document API, approval-gated schema probe only.
LOCAL_DOCS_URL='https://apis.data.go.kr/B551982/lpd/doc_info'
LOCAL_DOCS_TERMS='https://www.data.go.kr/data/15179326/openapi.do'
def local_doc_schema45(blob):
    # Only report sanitized field names and sample count, never document text or personal data.
    if len(blob)>2000000:raise ValueError('response_size_limit')
    data=json.loads(blob.decode('utf-8-sig'))
    if not isinstance(data,dict):raise ValueError('unexpected_schema')
    obj=data.get('response',data)
    if not isinstance(obj,dict):raise ValueError('unexpected_schema')
    header=obj.get('header');body=obj.get('body')
    if not isinstance(header,dict):raise ValueError('missing_header')
    code=str(header.get('resultCode','')).strip()
    if code not in ('0','00','0000'):
        raise ValueError('gateway_'+code if re.fullmatch(r'[0-9]{1,4}',code) else 'gateway_unknown')
    if not isinstance(body,dict):raise ValueError('unexpected_body')
    rows=body.get('items',body.get('item',body.get('data',[])))
    if isinstance(rows,dict):rows=rows.get('item',[])
    if isinstance(rows,dict):rows=[rows]
    if not isinstance(rows,list) or len(rows)>100:raise ValueError('unexpected_rows')
    fields=sorted({k for row in rows if isinstance(row,dict) for k in row if re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,39}',k)})[:50]
    return len([r for r in rows if isinstance(r,dict)]),fields

def local_docs_probe45(state,now):
    import os
    from urllib.request import Request,urlopen
    from urllib.error import HTTPError
    from urllib.parse import urlencode,unquote,urlsplit
    name='local-docs-api';prior=state.get(name,{});s=dict(prior)
    key=os.environ.get('LOCAL_DOCS_API_KEY','').strip()
    if not key:
        state[name]={'status':'key_required','eligible':0,'url':LOCAL_DOCS_TERMS,'rights':'development approval required; schema probe only','attempted_at':sn.bulk.iso(now)};return
    if prior.get('next_at') and now<dt.datetime.fromisoformat(prior['next_at']):return
    if re.search(r'%[0-9A-Fa-f]{2}',key):key=unquote(key)
    s.update(status='unavailable',eligible=0,url=LOCAL_DOCS_TERMS,attempted_at=sn.bulk.iso(now),next_at=sn.bulk.iso(now+dt.timedelta(hours=24)),rights='schema probe only; no AI or public document metadata until approval and validation');s.pop('error',None)
    params=urlencode({'serviceKey':key,'pageNo':1,'numOfRows':10,'type':'JSON','docTtl':'수출'})
    try:
        with urlopen(Request(LOCAL_DOCS_URL+'?'+params,headers={'Accept':'application/json','User-Agent':'SignalBoard-capstone/1.0'}),timeout=12) as r:
            u=urlsplit(r.geturl())
            if u.scheme!='https' or u.hostname!='apis.data.go.kr':raise ValueError('redirect outside source')
            blob=r.read(2000001)
        n,fields=local_doc_schema45(blob);s.update(status='schema_verified' if n else 'no_sample_rows',sample_count=n,sample_fields=fields,last_success_at=sn.bulk.iso(now))
    except HTTPError as exc:s['error']='HTTP '+str(exc.code)
    except (ValueError,UnicodeError) as exc:
        label=str(exc);s['error']=label if re.fullmatch(r'(response_size_limit|unexpected_schema|missing_header|unexpected_body|unexpected_rows|gateway_(?:[0-9]{1,4}|unknown)|redirect outside source)',label) else type(exc).__name__
    except Exception as exc:s['error']=type(exc).__name__
    state[name]=s

def archive_collect41(previous,now):
    from urllib.request import Request,urlopen
    from urllib.error import HTTPError
    import hashlib
    old=previous.get('archive_progress',{});state=dict(old.get('sources',{}));rows={r['id']:r for r in old.get('rows',[]) if isinstance(r,dict) and 'id' in r}; candidates=[]
    for name in ('fed-press','motir-press'):
        prior=state.get(name,{});cursor=int(prior.get('cursor',0));s={**prior,'status':'waiting','cursor':cursor}
        try:
            # One controlled retry of a transport failure, never HTTP 403/429 or provider Retry-After.
            transport_retry=name=='motir-press' and prior.get('error')=='URLError' and not prior.get('s45_transport_retry') and now-dt.datetime.fromisoformat(prior['attempted_at'])>=dt.timedelta(hours=1)
            fed_refill=name=='fed-press' and prior.get('status')=='ok' and sum(x.get('language')=='English' for x in previous.get('real_news_evaluation',{}).get('samples',[]))<250 and prior.get('last_success_at') and now-dt.datetime.fromisoformat(prior['last_success_at'])>=dt.timedelta(hours=1)
            if prior.get('next_at') and now<dt.datetime.fromisoformat(prior['next_at']) and not transport_retry and not fed_refill:continue
            if transport_retry:s['s45_transport_retry']=True
        except (ValueError,TypeError):pass
        if name=='fed-press':
            year=ARCHIVE_YEARS[cursor%len(ARCHIVE_YEARS)];urls=['https://www.federalreserve.gov/newsevents/pressreleases/'+str(year)+'-press.htm']
        else:urls=['https://www.motir.go.kr/kor/article/ATCL3f49a5a8c/?pageIndex='+str(cursor+i) for i in range(1,5)]
        s.update(attempted_at=sn.bulk.iso(now),status='unavailable',eligible=0,next_at=sn.bulk.iso(now+dt.timedelta(hours=6)),url=urls[0])
        try:
            for url in urls:
                with urlopen(Request(url,headers={'User-Agent':'SignalBoard-capstone/1.0 (academic research; public release metadata)','Accept':'text/html'}),timeout=15) as reply:
                    if not source_domain(name,__import__('urllib.parse',fromlist=['urlsplit']).urlsplit(reply.geturl()).hostname or ''):raise ValueError('redirect outside source')
                    blob=reply.read(4000001)
                    if len(blob)>4000000:raise ValueError('archive size limit')
                parsed=parse_archive41(blob,name,now)
                if not parsed:raise ValueError('no verified archive rows')
                candidates.extend(parsed);s['eligible']+=len(parsed)
                for origin,row,title,day in parsed:
                    if row['id'] in rows or len(rows)>=ARCHIVE_LIMIT:continue
                    rows[row['id']]={'id':row['id'],'language':row['language'],'source':origin,'url':row['url'],'published_at':day,'observed_at':sn.bulk.iso(now),'title_sha256':hashlib.sha256(title_key(title).encode()).hexdigest(),'tickers':[t for t in FAST_TERMS if relevance_v2(t,title)],'license':SOURCE_RIGHTS[origin][1],'terms_url':SOURCE_RIGHTS[origin][2]}
                s.update(cursor=s['cursor']+1,last_success_at=sn.bulk.iso(now))
            s.update(status='ok');s.pop('error',None)
            if name=='motir-press':s['next_at']=sn.bulk.iso(now+dt.timedelta(hours=2))
            elif fed_refill:s['next_at']=sn.bulk.iso(now+dt.timedelta(hours=1))
        except HTTPError as exc:
            s['error']='HTTP '+str(exc.code)
            if exc.code in (403,429):s['next_at']=sn.bulk.iso(now+dt.timedelta(hours=24))
        except Exception as exc:s['error']=type(exc).__name__
        if s.get('eligible',0)>0 and s.get('status')!='ok':s['status']='partial'
        state[name]=s
    customs_collect45(state,rows,candidates,now)
    mss_collect45(state,rows,candidates,now)
    bok_collect45(state,now)
    local_docs_probe45(state,now)
    return {'version':ARCHIVE_VERSION,'attempted_at':sn.bulk.iso(now),'sources':state,'rows':list(rows.values()),'limit':ARCHIVE_LIMIT,'scope':'retrospective metadata only; never point-in-time prediction history or model training labels'},candidates

def archive_summary41(archive,cohort):
    import hashlib
    heldout={(r['language'],r['title_sha256']) for r in cohort['samples']};rows=archive['rows']
    available=[r for r in rows if (r['language'],r['title_sha256']) not in heldout]
    counts={}
    for ticker in FAST_TERMS:
        rs=[r for r in available if ticker in r['tickers']];counts[ticker]={'candidate_records':len(rs),'candidate_days':len({r['published_at'] for r in rs}),'training_ready':False}
    return {'archive_records':len(rows),'languages':{l:sum(r['language']==l for r in rows) for l in sn.MODELS},'evaluation_holdout_records':len(rows)-len(available),'candidate_records':len(available),'ticker_candidates':counts,'earliest':min((r['published_at'] for r in rows),default=None),'latest':max((r['published_at'] for r in rows),default=None),'evaluation_historical':sum(r.get('sampling')=='retrospective' for r in cohort['samples']),'evaluation_prospective':sum(r.get('sampling')!='retrospective' for r in cohort['samples'])}

# Sprint 42: separate historical filing metadata from news labels and model observations.
FILING_US={**SEC_COMPANIES,'AMZN':'0001018724','GOOGL':'0001652044','TSLA':'0001318605'}
FILING_KR=('005930','000660','035420','035720')
FILING_LIMIT=10000
FILING_FORMS={'10-K','10-Q','8-K','10-K/A','10-Q/A','8-K/A'}
def filing_date42(value,now):
    try:
        day=dt.date.fromisoformat(value);return day.isoformat() if dt.date(2022,1,1)<=day<=now.date() else None
    except (ValueError,TypeError):return None

def filing_record42(ticker,form,day,ident,url,source,now):
    return {'id':source+':'+ident,'ticker':ticker,'form':form,'filed':day,'eligible_not_before':(dt.date.fromisoformat(day)+dt.timedelta(days=1)).isoformat(),'url':url,'source':source,'observed_at':sn.bulk.iso(now),'amendment':form.endswith('/A') or '정정' in form,'training_ready':False}

def parse_sec_index42(blob,now):
    mapping={str(int(cik)):ticker for ticker,cik in FILING_US.items()};rows=[]
    for line in blob.decode('latin-1').splitlines():
        pieces=line.split('|')
        if len(pieces)!=5:continue
        cik,_,form,day,path=pieces; ticker=mapping.get(cik);day=filing_date42(day,now)
        if not ticker or form not in FILING_FORMS or not day:continue
        m=re.fullmatch(r'edgar/data/(\d+)/(\d{10}-\d{2}-\d{6})\.txt',path)
        if not m or m.group(1)!=cik:continue
        rows.append(filing_record42(ticker,form,day,m.group(2),'https://www.sec.gov/Archives/'+path,'SEC',now))
    return rows

def parse_dart42(payload,ticker,corp,now):
    rows=[]
    for r in payload.get('list',[]):
        if r.get('corp_code')!=corp or r.get('stock_code')!=ticker:continue
        ident=r.get('rcept_no','');raw=r.get('rcept_dt','');form=r.get('report_nm','')
        if not re.fullmatch(r'\d{14}',ident) or not re.fullmatch(r'\d{8}',raw) or not any(x in form for x in ('사업보고서','반기보고서','분기보고서')):continue
        day=filing_date42(raw[:4]+'-'+raw[4:6]+'-'+raw[6:],now)
        if day:rows.append(filing_record42(ticker,form[:100],day,ident,'https://dart.fss.or.kr/dsaf001/main.do?rcpNo='+ident,'OpenDART',now))
    return rows

# Sprint 43: verified receipt-linked Korean financial facts; no forward fill or training approval.
EARN43_TAGS={'revenue':('ifrs-full_Revenue','dart_OperatingRevenue'),'operating_income':('dart_OperatingIncomeLoss','ifrs-full_ProfitLossFromOperatingActivities'),'net_income':('ifrs-full_ProfitLoss',),'assets':('ifrs-full_Assets',),'liabilities':('ifrs-full_Liabilities',),'equity':('ifrs-full_Equity',)}
def parse_earn43(payload,ticker,corp,year,code,filings,now):
    if payload.get('status')!='000':return None
    by={r['id'].split(':',1)[-1]:r for r in filings if r.get('ticker')==ticker and r.get('source')=='OpenDART'}
    values={};receipts=set();fields={}
    for target,tags in EARN43_TAGS.items():
        for tag in tags:
            matches=[]
            for r in payload.get('list',[]):
                if r.get('corp_code')!=corp or r.get('bsns_year')!=str(year) or r.get('reprt_code')!=code or r.get('currency')!='KRW' or r.get('account_id')!=tag:continue
                if r.get('sj_div') not in (('BS',) if target in ('assets','liabilities','equity') else ('IS','CIS')):continue
                receipt=r.get('rcept_no','');raw=str(r.get('thstrm_amount','')).replace(',','').strip()
                if receipt not in by or not re.fullmatch(r'-?\d{1,22}',raw):continue
                matches.append((receipt,int(raw)))
            if len(set(matches))==1:
                receipt,value=matches[0];values[target]=value;fields[target]=tag;receipts.add(receipt);break
            if matches:break
    if len(receipts)!=1 or not values:return None
    rec=by[next(iter(receipts))]
    return {'id':rec['id']+':'+str(year)+':'+code,'ticker':ticker,'fiscal_year':year,'report_code':code,'filed':rec['filed'],'eligible_not_before':rec['eligible_not_before'],'url':rec['url'],'currency':'KRW','scope':'CFS; thstrm_amount as reported, not annualized','values':values,'account_ids':fields,'observed_at':sn.bulk.iso(now),'training_ready':False}

# SEC companyfacts: accession-linked USD as-reported duration facts, not a prediction feature.
def parse_sec_earn45(payload,ticker,cik,filings,now):
    if str(payload.get('cik','')).lstrip('0')!=cik.lstrip('0'):return []
    by={r['id'].split(':',1)[-1]:r for r in filings if r.get('ticker')==ticker and r.get('source')=='SEC' and r.get('form') in ('10-K','10-Q')}
    tags={'revenue':('RevenueFromContractWithCustomerExcludingAssessedTax','Revenues','SalesRevenueNet'),'operating_income':('OperatingIncomeLoss',),'net_income':('NetIncomeLoss',)}
    us=payload.get('facts',{}).get('us-gaap',{});out=[]
    for acc,rec in by.items():
        groups={}
        for field,options in tags.items():
            for tag in options:
                matched=[]
                for item in us.get(tag,{}).get('units',{}).get('USD',[]):
                    if item.get('accn')!=acc or item.get('filed')!=rec['filed'] or item.get('form')!=rec['form']:continue
                    start=item.get('start','');end=item.get('end','');val=item.get('val');fy=item.get('fy')
                    try:duration=(dt.date.fromisoformat(end)-dt.date.fromisoformat(start)).days
                    except (ValueError,TypeError):continue
                    if not isinstance(val,(int,float)) or isinstance(val,bool) or not math.isfinite(val) or not isinstance(fy,int) or not 2022<=fy<=2026 or end>rec['filed']:continue
                    if not (330<=duration<=380 if rec['form']=='10-K' else 70<=duration<=110):continue
                    matched.append((start,end,fy,val))
                by_period={}
                for start,end,fy,val in matched:by_period.setdefault((start,end,fy),set()).add(val)
                for period,vals in by_period.items():
                    if len(vals)==1:groups.setdefault(period,{}).setdefault(field,(next(iter(vals)),tag))
        if not groups:continue
        period=max(groups,key=lambda p:(p[1],p[0]));vals=groups[period]
        if not vals:continue
        out.append({'id':rec['id']+':companyfacts','ticker':ticker,'fiscal_year':period[2],'report_code':rec['form'],'filed':rec['filed'],'eligible_not_before':rec['eligible_not_before'],'url':rec['url'],'currency':'USD','scope':'SEC companyfacts US-GAAP; exact accession and filing date, discrete fiscal period; no training approval','period_start':period[0],'period_end':period[1],'values':{k:v[0] for k,v in vals.items()},'account_ids':{k:v[1] for k,v in vals.items()},'observed_at':sn.bulk.iso(now),'training_ready':False})
    return out

def sec_earn_collect45(states,records,earnings,previous,now):
    from urllib.request import Request,urlopen
    from urllib.error import HTTPError
    from urllib.parse import urlsplit
    name='sec-companyfacts';prior=states.get(name,{});s=dict(prior);s['contact_configured']=bool(sec_agent45())
    states[name]=s
    if not sec_agent45():s.update(status='contact_required',error='SEC_CONTACT_EMAIL required');return
    # Same data.sec.gov host: honor submissions' existing denial cooldown and require a successful recent response.
    recent=next((x for x in previous.get('sources',[]) if x.get('name')=='sec-filings'),{})
    if recent.get('status') not in ('ok','not_modified') or not recent.get('last_success_at'):
        s.update(status='waiting',error='waiting for successful SEC submissions');return
    if prior.get('next_at') and now<dt.datetime.fromisoformat(prior['next_at']):return
    if states.get('sec-quarterly',{}).get('status') in ('unavailable','contact_required'):s.update(status='waiting',error='waiting for official index');return
    targets=[t for t in FILING_US if any(r.get('ticker')==t and r.get('source')=='SEC' and r.get('form') in ('10-K','10-Q') and r['id']+':companyfacts' not in earnings for r in records.values())]
    if not targets:s.update(status='waiting',error='no unmatched SEC periodic filings');return
    cursor=int(prior.get('ticker_cursor',0));ticker=targets[cursor%len(targets)];cik=FILING_US[ticker]
    s.update(status='unavailable',period=ticker,attempted_at=sn.bulk.iso(now),next_at=sn.bulk.iso(now+dt.timedelta(hours=6)),eligible=0);s.pop('error',None)
    try:
        url='https://data.sec.gov/api/xbrl/companyfacts/CIK'+cik+'.json'
        with urlopen(Request(url,headers={'User-Agent':sec_agent45(),'Accept':'application/json'}),timeout=20) as r:
            if urlsplit(r.geturl()).hostname!='data.sec.gov':raise ValueError('redirect')
            blob=r.read(15000001)
        if len(blob)>15000000:raise ValueError('size bound')
        facts=parse_sec_earn45(json.loads(blob),ticker,cik,records.values(),now)
        for row in facts:earnings.setdefault(row['id'],row)
        s.update(status='ok' if facts else 'partial',eligible=len(facts),last_success_at=sn.bulk.iso(now),ticker_cursor=cursor+1)
    except HTTPError as exc:
        s['error']='HTTP '+str(exc.code)
        if exc.code in (403,429):s['next_at']=sn.bulk.iso(now+dt.timedelta(hours=24))
    except Exception as exc:s['error']=type(exc).__name__

def filing_collect42(previous,now):
    from urllib.request import Request,urlopen
    from urllib.error import HTTPError
    from urllib.parse import urlencode,urlsplit
    import os,io,zipfile,xml.etree.ElementTree as ET
    old=previous.get('filing_progress',{});states=dict(old.get('sources',{}));earnings={r['id']:r for r in old.get('earnings',[]) if isinstance(r,dict) and 'id' in r};records={r['id']:r for r in old.get('rows',[]) if isinstance(r,dict) and 'id' in r}
    def read(url,host,limit):
        agent=sec_agent45() if host=='www.sec.gov' else 'SignalBoard academic research (https://github.com/sunghyunkimm/signalboard-demo)'
        if not agent:raise ValueError('SEC contact required')
        with urlopen(Request(url,headers={'User-Agent':agent,'Accept':'*/*'}),timeout=20) as r:
            if urlsplit(r.geturl()).hostname!=host:raise ValueError('redirect')
            b=r.read(limit+1)
        if len(b)>limit:raise ValueError('size limit')
        return b
    def remember(rows):
        for r in rows:
            if r['id'] not in records and len(records)<FILING_LIMIT:records[r['id']]=r
    quarters=[(y,q) for y in range(2026,2021,-1) for q in (4,3,2,1) if (y,q)<=(now.year,(now.month-1)//3+1)]
    import time
    dart_successes=0;dart_deadline=time.monotonic()+420
    for name in ('sec-quarterly',)+('opendart-periodic',)*18:
        if name=='opendart-periodic' and time.monotonic()>=dart_deadline:break
        prior=states.get(name,{});cursor=int(prior.get('cursor',0));s={**prior,'cursor':cursor}
        if name=='sec-quarterly':
            s['contact_configured']=bool(sec_agent45());states[name]=s
        backlog_upgrade=name=='opendart-periodic' and prior.get('status')=='ok' and not prior.get('s45_backlog_v2') and not prior.get('earnings_errors') and cursor<20 and bool(prior.get('last_success_at')) and now-dt.datetime.fromisoformat(prior['last_success_at'])>=dt.timedelta(minutes=5)
        backfill=name=='opendart-periodic' and cursor>0 and prior.get('status')=='ok' and 'earnings_attempted' not in prior and bool(os.environ.get('DART_API_KEY','').strip())
        try:
            if prior.get('next_at') and now<dt.datetime.fromisoformat(prior['next_at']) and not (name=='opendart-periodic' and prior.get('status')=='ok' and not prior.get('s45_cadence') and not prior.get('earnings_errors') or name=='opendart-periodic' and dart_successes>0 and prior.get('status')=='ok' and not prior.get('earnings_errors')) and not backlog_upgrade and not (name=='sec-quarterly' and prior.get('status')=='contact_required' and sec_agent45()) and not backfill and not (name=='opendart-periodic' and prior.get('status')=='key_required' and os.environ.get('DART_API_KEY','').strip()):continue
        except (ValueError,TypeError):pass
        s.update(status='unavailable',attempted_at=sn.bulk.iso(now),next_at=sn.bulk.iso(now+dt.timedelta(hours=6)),eligible=0);s.pop('error',None)
        try:
            if name=='sec-quarterly':
                # Official bulk quarterly index, not individual article scraping. Pause on access denial.
                if cursor>=len(quarters):s.update(status='complete');states[name]=s;continue
                y,q=quarters[cursor];url=f'https://www.sec.gov/Archives/edgar/full-index/{y}/QTR{q}/master.idx';s['period']=f'{y} Q{q}'
                if not sec_agent45():
                    s.update(status='contact_required',error='SEC_CONTACT_EMAIL required',next_at=sn.bulk.iso(now+dt.timedelta(hours=1)));states[name]=s;continue
                blob=read(url,'www.sec.gov',35_000_000)
                if b'CIK|Company Name|Form Type|Date Filed|Filename' not in blob:raise ValueError('unexpected index')
                rows=parse_sec_index42(blob,now)
            else:
                key=os.environ.get('DART_API_KEY','').strip()
                if not key:s.update(status='key_required',next_at=sn.bulk.iso(now+dt.timedelta(hours=1)));states[name]=s;continue
                def dart(api,limit=4_000_000,**params):
                    return read('https://opendart.fss.or.kr/api/'+api+'?'+urlencode(dict(crtfc_key=key,**params)),'opendart.fss.or.kr',limit)
                codes=dict(s.get('codes',{}))
                if not codes:
                    blob=dart('corpCode.xml',20_000_000)
                    if not zipfile.is_zipfile(io.BytesIO(blob)):
                        m=re.search(rb'<status>([0-9]{3})</status>',blob[:65536]);s['error']='DART '+m[1].decode() if m else 'unexpected corpCode response';raise ValueError('DART response')
                    with zipfile.ZipFile(io.BytesIO(blob)) as z:
                        n=next(a for a in z.infolist() if a.filename.upper().endswith('.XML'))
                        if n.file_size>35_000_000:raise ValueError('corp code size')
                        root=ET.fromstring(z.read(n));codes={r.findtext('stock_code'):r.findtext('corp_code') for r in root.findall('list') if r.findtext('stock_code') in FILING_KR and re.fullmatch(r'\d{8}',r.findtext('corp_code') or '')}
                    s['codes']=codes
                tasks=[(t,y) for y in range(min(now.year,2026),2021,-1) for t in FILING_KR]
                if cursor>=len(tasks) and not backfill:s.update(status='complete');states[name]=s;continue
                ticker,y=tasks[cursor-1 if backfill else cursor];s['period']=f'{ticker} {y}'
                if ticker not in codes:raise ValueError('corp code missing')
                rows=[r for r in records.values() if r.get('ticker')==ticker and r.get('source')=='OpenDART' and str(r.get('filed','')).startswith(str(y)+'-')] if backfill else [];page=1
                while not backfill and page<=5:
                    d=json.loads(dart('list.json',corp_code=codes[ticker],bgn_de=f'{y}0101',end_de=min(f'{y}1231',now.date().strftime('%Y%m%d')),pblntf_ty='A',page_no=page,page_count=100))
                    if d.get('status')=='013':break
                    if d.get('status')!='000':s['error']='DART '+str(d.get('status'))[:3];raise ValueError('DART status')
                    rows.extend(parse_dart42(d,ticker,codes[ticker],now))
                    if page>=int(d.get('total_page',1)):break
                    page+=1
                if page>5:raise ValueError('page bound')
                # Annual report for previous FY plus interim releases for current FY, all receipt-linked.
                remember(rows);s['earnings_attempted']=0;s['earnings_verified']=0;s['earnings_errors']=[]
                for fiscal,code in ((y-1,'11011'),(y,'11013'),(y,'11012'),(y,'11014')):
                    if fiscal<2022 or not rows:continue
                    try:
                        s['earnings_attempted']+=1
                        payload=json.loads(dart('fnlttSinglAcntAll.json',corp_code=codes[ticker],bsns_year=str(fiscal),reprt_code=code,fs_div='CFS'))
                        status=payload.get('status');result=parse_earn43(payload,ticker,codes[ticker],fiscal,code,rows,now)
                        if result:earnings.setdefault(result['id'],result);s['earnings_verified']+=1
                        elif status not in ('000','013'):s['earnings_errors'].append('DART '+str(status)[:3]);break
                    except HTTPError as exc:
                        s['earnings_errors'].append('HTTP '+str(exc.code))
                        if exc.code in (403,429):s['next_at']=sn.bulk.iso(now+dt.timedelta(hours=24));break
                    except Exception as exc:s['earnings_errors'].append(type(exc).__name__);break
            remember(rows);s.update(status='ok',cursor=cursor+(0 if backfill else 1),eligible=len(rows),last_success_at=prior.get('last_success_at') if backfill else sn.bulk.iso(now),reused_filing_metadata=bool(backfill))
        except HTTPError as exc:
            s['error']='HTTP '+str(exc.code)
            if exc.code in (403,429):s['next_at']=sn.bulk.iso(now+dt.timedelta(hours=24))
        except Exception as exc:s.setdefault('error',type(exc).__name__)
        if name=='opendart-periodic' and s.get('status')=='ok':
            s['s44_cadence']=True;s['s45_cadence']=True;s['s45_backlog_v2']=True
            if not s.get('earnings_errors'):
                dart_successes+=1;s['next_at']=sn.bulk.iso(now+dt.timedelta(minutes=15))
                print('DART historical progress',s.get('period'),s['cursor'],'/ 20',len(records),len(earnings),flush=True)
            else:
                s.update(status='partial',cursor=cursor) # retry same year; receipt dedup preserves successful facts
        states[name]=s
    sec_earn_collect45(states,records,earnings,previous,now)
    rows=list(records.values());counts={}
    for t in (*FILING_US,*FILING_KR):
        rs=[r for r in rows if r['ticker']==t];counts[t]={'records':len(rs),'days':len({r['filed'] for r in rs}),'periodic':sum(r['form'] in ('10-K','10-Q') or (r['source']=='OpenDART' and not r['amendment']) for r in rs),'amendments':sum(r['amendment'] for r in rs),'earliest':min((r['filed'] for r in rs),default=None),'latest':max((r['filed'] for r in rs),default=None),'training_ready':False,'earnings':sum(r['ticker']==t for r in earnings.values())}
    return {'version':'s42-filings-v1','attempted_at':sn.bulk.iso(now),'sources':states,'rows':rows,'earnings':list(earnings.values()),'summary':{'earnings_records':len(earnings),'records':len(rows),'by_ticker':counts,'dart_tasks_completed':min(20,int(states.get('opendart-periodic',{}).get('cursor',0))),'dart_tasks_target':20,'dart_filing_years':{str(y):sum(r['source']=='OpenDART' and r['filed'].startswith(str(y)+'-') for r in rows) for y in range(2022,2027)},'aligned_verified':0,'training_ready':0},'scope':'Retrospective filing metadata plus receipt-linked CFS monetary facts; 8-K is not necessarily an earnings release; actual price session join and training approval pending.'}

# Sprint 44: match filing dates against observed OHLCV dates, never fabricate weekdays.
def observed_match44(day,days,today):
    try:d=dt.date.fromisoformat(day)
    except (ValueError,TypeError):return None
    choices=[x for x in days if (d+dt.timedelta(days=1)).isoformat()<=x<=min(today-dt.timedelta(days=1),d+dt.timedelta(days=7)).isoformat()]
    return min(choices,default=None)

def align44(filing,previous,now):
    import market_data as market
    from urllib.request import Request,urlopen
    from urllib.parse import urlencode
    from urllib.error import HTTPError
    import xml.etree.ElementTree as ET
    old=previous.get('filing_progress',{}).get('alignment',{});matches={r['id']:r for r in old.get('matches',[])};states=dict(old.get('sources',{}))
    pending=[r for r in filing['rows'] if r['id'] not in matches]
    for ticker in dict.fromkeys(r['ticker'] for r in pending):
        prior=states.get(ticker,{});rows=[r for r in pending if r['ticker']==ticker]
        if prior.get('next_at') and now<dt.datetime.fromisoformat(prior['next_at']):continue
        state={'status':'unavailable','attempted_at':sn.bulk.iso(now),'next_at':sn.bulk.iso(now+dt.timedelta(hours=6))};states[ticker]=state
        try:
            today=now.astimezone(market.ZoneInfo('Asia/Seoul' if ticker in FILING_KR else 'America/New_York')).date()
            if ticker in FILING_KR:
                url='https://fchart.stock.naver.com/sise.nhn?'+urlencode({'symbol':ticker,'timeframe':'day','count':260,'requestType':0})
                with urlopen(Request(url,headers={'User-Agent':'SignalBoard-capstone/1.0 (academic daily data)'}),timeout=20) as resp:blob=resp.read(2000001)
                if len(blob)>2000000:raise ValueError('size limit')
                try:xml=blob.decode('utf-8-sig')
                except UnicodeDecodeError:xml=blob.decode('cp949')
                raw=[]
                for item in ET.fromstring(xml).findall('.//item'):
                    a=item.get('data','').split('|')
                    if len(a)==6 and re.fullmatch(r'\d{8}',a[0]):raw.append(dict(zip(market.PRICE_FIELDS,[a[0][:4]+'-'+a[0][4:6]+'-'+a[0][6:]]+a[1:])))
                source='Naver Finance chart (date only; raw OHLCV not published)'
            else:
                # Existing licensed DoltHub source; bounded historical window around oldest pending filing.
                day=dt.date.fromisoformat(rows[0]['filed']);dates=[(day+dt.timedelta(days=i)).isoformat() for i in range(1,8)]
                sql=market.price_sql(dates).replace("act_symbol='NVDA'","act_symbol='"+ticker+"'")
                url=market.DOLT_V2+'?'+urlencode({'ref':'master','q':sql,'limit':40,'timeout_ms':20000})
                raw=market.decode_v2(json.loads(market.fetch(url,timeout=25)));source='DoltHub CC BY-SA 4.0'
            valid=set()
            for i in range(0,len(raw),90):valid.update(r['date'] for r in market.parse_price(raw[i:i+90],today))
            if not valid:raise ValueError('no validated daily prices')
            for r in rows:
                day=observed_match44(r['filed'],valid,today)
                if day:matches[r['id']]={'id':r['id'],'ticker':ticker,'filed':r['filed'],'observed_price_date':day,'source':source,'verified_at':sn.bulk.iso(now),'training_ready':False}
            state.update(status='ok',valid_dates=len(valid),last_success_at=sn.bulk.iso(now))
        except HTTPError as exc:
            state['error']='HTTP '+str(exc.code)
            if exc.code in (403,429):state['next_at']=sn.bulk.iso(now+dt.timedelta(hours=24))
        except Exception as exc:state['error']=type(exc).__name__
        break # one ticker per run; keep fast workflow lightweight
    ids={r['id'] for r in filing['rows']};verified=[r for k,r in matches.items() if k in ids];filing['summary']['aligned_verified']=len(verified)
    filing['alignment']={'matches':verified,'sources':states,'scope':'Earliest valid observed OHLCV date strictly after filing and within seven calendar days; exchange calendar completeness and point-in-time vintage not verified; no training approval.'}
    return filing

def fast(out):
    out=Path(out);out.mkdir(parents=True,exist_ok=True)
    prior=load(out/'live.json'); scoreprior=load(out/'sentiment.json'); previous=load(out/'news-live.json')
    # Start from the last published Pages snapshot if the independent branch is empty.
    if not prior:prior=sn.get_prior(sn.bulk.OLD)
    if not scoreprior:scoreprior=sn.get_prior(sn.OLD)
    if prior.get('fast_version')!=FAST_VERSION or any(x.get('status')=='unavailable' for x in scoreprior.get('models',{}).values()):
        prior.pop('scope_id',None)  # bounded retry for titles that could not be scored
    live,titles=collect_fast(prior)
    review_candidates=[]
    live,sources,metadata=add_rss(live,titles,previous,review_candidates)
    sources.append(fetch_mofe(dt.datetime.fromisoformat(live['attempted_at']),previous))
    sources.append(fetch_sec_filings(dt.datetime.fromisoformat(live['attempted_at']),previous))
    live['fast_version']=FAST_VERSION
    old=fast_reuse(scoreprior)
    new_titles={k:v for k,v in titles.items() if k in metadata and k not in old}
    permitted_prior={**scoreprior,'articles':[r for r in scoreprior.get('articles',[]) if (r.get('language'),r.get('id')) in metadata]}
    from unittest.mock import patch
    with patch.object(sn,'reuse',fast_reuse):
        scores=sn.analyze(live,new_titles,permitted_prior)
    # Retain scored keys from recent prior observations even if not in current collection.
    present={(r['language'],r['id']) for r in scores['articles']}
    for r in scoreprior.get('articles',[]):
        key=(r.get('language'),r.get('id'))
        if key not in present and key in old and len(scores['articles'])<2000:
            scores['articles'].append({'language':key[0],'id':key[1],**old[key]});present.add(key)
    # observed_count/scored_count describe active observations; cache rows are separate metadata.
    scores['cache_count']=len(scores['articles'])
    snap=build_snapshot(live,scores,previous,sources,metadata)
    snap['sentiment_benchmark']=sentiment_benchmark(previous,dt.datetime.fromisoformat(live['attempted_at']))
    # Reuse attributed ministry headline metadata already published by the collector, if RSS is unchanged.
    for source in sources:
        if source['name']!='motir-press':continue
        for item in source.get('recent_releases',[]):
            if item.get('url') and item.get('headline'):
                review_candidates.append(('motir-press',{'id':item['url'],'language':'Korean','url':item['url']},item['headline'],item.get('published_date')))
    archived,candidates=archive_collect41(previous,dt.datetime.fromisoformat(live['attempted_at']))
    cohort=review_cohort(previous,review_candidates+candidates,dt.datetime.fromisoformat(live['attempted_at']))
    archived['summary']=archive_summary41(archived,cohort)
    snap['archive_progress']=archived
    snap['filing_progress']=align44(filing_collect42(previous,dt.datetime.fromisoformat(live['attempted_at'])),previous,dt.datetime.fromisoformat(live['attempted_at']))
    print('Sprint42 filings:',json.dumps({k:v for k,v in snap['filing_progress'].items() if k not in ('rows','earnings','alignment')},ensure_ascii=False))
    print('Sprint44 alignment:',json.dumps({'count':snap['filing_progress']['summary']['aligned_verified'],'sources':snap['filing_progress']['alignment']['sources'],'matches':snap['filing_progress']['alignment']['matches'][:10]},ensure_ascii=False))
    print('Sprint41 archive:',json.dumps({'summary':archived['summary'],'sources':archived['sources']},ensure_ascii=False))
    label_doc=load(Path(__file__).with_name('sprint40-labels.json'))
    cohort['results']=review_results(cohort,label_doc)
    cohort['by_sampling']={scope:review_results({**cohort,'samples':[r for r in cohort['samples'] if r.get('sampling','prospective')==scope]},label_doc) for scope in ('prospective','retrospective')}
    snap['real_news_evaluation']=cohort
    print('Sprint40 review counts:',json.dumps(cohort['results'],ensure_ascii=False))
    for name,data in [('live.json',live),('sentiment.json',scores),('news-live.json',snap)]:sn.write_json(out/name,data)
    print(json.dumps({k:v for k,v in snap.items() if k not in ('articles','real_news_evaluation','archive_progress','filing_progress')},ensure_ascii=False))

JS=r'''<script id="sb36-followup-script">(()=>{'use strict';
const $=(s,r=document)=>r.querySelector(s),mk=(tag,text,cls)=>{let x=document.createElement(tag);if(text!==undefined)x.textContent=text;if(cls)x.className=cls;return x},path=location.pathname.split('/').pop()||'index.html',main=$('main');if(!main)return;
const raw='https://raw.githubusercontent.com/sunghyunkimm/signalboard-demo/news-live/news-live.json',fmt=x=>{if(!x)return '미확인';let d=new Date(x);return Number.isNaN(+d)?'미확인':d.toLocaleString('ko-KR',{timeZone:'Asia/Seoul'})+' KST'};
// Share one validated public snapshot across panels. Only resolve the immutable commit if branch data is stale or unavailable.
let liveSnapshot=null,livePending=null,liveCheckedAt=0,refCheckedAt=0,liveTransport='branch';
const snapshotStamp=d=>Date.parse(d?.attempted_at);
function validSnapshot(d){return d?.schema==='signalboard-news-fast-v1'&&Array.isArray(d.articles)&&Number.isFinite(snapshotStamp(d))&&snapshotStamp(d)<=Date.now()+300000}
async function snapshotJson(url){const r=await fetch(url,{cache:'no-store',signal:AbortSignal.timeout(12000)});if(!r.ok)throw Error('HTTP '+r.status);return r.json()}
async function readLiveSnapshot(){if(livePending)return livePending;if(liveSnapshot&&Date.now()-liveCheckedAt<10000)return liveSnapshot;livePending=(async()=>{let fresh=null,mode='branch';try{const candidate=await snapshotJson(raw+'?refresh='+Date.now());if(validSnapshot(candidate))fresh=candidate}catch(e){}if((!fresh||Date.now()-snapshotStamp(fresh)>40*60000)&&Date.now()-refCheckedAt>=5*60000){refCheckedAt=Date.now();try{const ref=await snapshotJson('https://api.github.com/repos/sunghyunkimm/signalboard-demo/git/ref/heads/news-live');const sha=ref?.object?.sha;if(ref.ref==='refs/heads/news-live'&&ref.object.type==='commit'&&typeof sha==='string'&&/^[a-f0-9]{40}$/.test(sha)){const candidate=await snapshotJson(raw.replace('/news-live/','/'+sha+'/'));if(validSnapshot(candidate)&&(!fresh||snapshotStamp(candidate)>snapshotStamp(fresh))){fresh=candidate;mode='commit'}}}catch(e){}}if(!fresh)throw Error('public snapshot unavailable');if(liveSnapshot&&snapshotStamp(fresh)<snapshotStamp(liveSnapshot))return liveSnapshot;liveSnapshot=fresh;liveTransport=mode;liveCheckedAt=Date.now();return fresh})();try{return await livePending}finally{livePending=null}}
let newsData=null,fetching=false,platformData=null; const boxes=[];
async function platform(){if(platformData)return platformData;const r=await fetch('platform.json',{cache:'no-cache',signal:AbortSignal.timeout(15000)});if(!r.ok)throw Error('HTTP '+r.status);const d=await r.json();if(d.schema!=='signalboard-platform-v1'||!Array.isArray(d.assets))throw Error('schema');platformData=d;return d}
function quality(q){return ({ok:'정상',ready:'정상',stale:'갱신 지연',unavailable:'수집 실패',missing:'데이터 부족'})[q]||q||'미확인'}
function riskHome(box){const panel=mk('section',undefined,'panel sb36-fast-news'),body=mk('div');panel.append(mk('h2','종목별 위험 신호'),mk('p','기존 일봉 모델의 발행 기록이며 최신 뉴스로 즉시 재계산하지 않습니다.'),body);body.textContent='공개 위험 분석 데이터 읽는 중…';box.after(panel);platform().then(d=>{body.replaceChildren(mk('p','분석 데이터 생성 '+fmt(d.generated_at)));let all=d.assets.slice().sort((a,b)=>Number(b.prediction?.alert===true)-Number(a.prediction?.alert===true));for(const a of all.slice(0,6)){let p=a.prediction,r=mk('article',undefined,'sb36-news-row');r.append(link('marketwide.html?ticker='+encodeURIComponent(a.ticker),a.name+' ('+a.ticker+')'),mk('p','가격 '+quality(a.quality)+' · 거래일 '+(a.latest_price||'미수집')));r.append(mk('p',p&&Number.isFinite(p.score)&&p.issued_at?(p.alert?'경보':'기준 미만')+' · '+p.model+' · 점수 '+p.score.toFixed(3)+' · 발행 '+fmt(p.issued_at)+' · 기준일 '+p.date:'예측 발행 보류'));body.append(r)}}).catch(()=>body.textContent='위험 데이터 읽기 실패 · 판단 보류')}
function link(url,label){const a=mk('a',label);a.href=url;return a}
function renderNews(b){const d=newsData,t=b.ticker?.();b.rows.replaceChildren();if(!d){b.status.textContent='경량 뉴스 데이터를 아직 읽지 못했습니다. 기존 분석은 유지됩니다.';return}const elapsed=(Date.now()-Date.parse(d.attempted_at))/6e4,delay=!(elapsed>=0&&elapsed<=40);b.status.textContent=(d.status==='ok'?(delay?'갱신 지연':'정상 수집'):d.status==='stale'?'수집 실패 · 마지막 정상 데이터 유지':'수집 실패 · 데이터 없음')+' | 수집 시도 '+fmt(d.attempted_at)+' | 마지막 정상 '+fmt(d.last_success_at)+' | 새 관측 '+d.new_observations+'건 · 신규 분석 '+d.new_scored+'건';if(delay&&d.status!=='ok')b.status.textContent+=' | 갱신 지연';const op=d.operation;if(op){b.status.textContent+=' | 실행 '+(op.declared_origin==='external_scheduler_declared'?'외부 호출(신고값)':({schedule:'예약',workflow_dispatch:'수동',workflow_run:'보조 실행',push:'코드 변경 자동'}[op.event]||'미확인'))+' | 마지막 예약 실행 '+fmt(op.last_scheduled_run_at)+' | 마지막 예약 정상 수집 '+fmt(op.last_scheduled_ok_at)+' | 15분 예약 목표'}else b.status.textContent+=' | 예약 실행 확인 정보 없음';if(d.sources?.length)b.status.textContent+=' | 허용 수집원 '+d.sources.map(s=>s.name+': '+({ok:'정상',not_modified:'변경 없음',backoff:'요청 대기',missing_credentials:'인증키 등록 대기',unavailable:'수집 실패'}[s.status]||'미확인')+' ('+(s.eligible??0)+'건 수집 / '+s.matched+'건 연결'+(s.duplicates_removed?' · 중복 '+s.duplicates_removed+'건 제거':'')+(s.recent_releases?.length?' · 현재 보도자료 '+s.recent_releases.length+'건':'')+(s.error?' · '+s.error:'')+')').join(' / ');if(d.policy?.version==='rights-v1')b.status.textContent+=' | 네이버 API 제외 · GDELT 인덱스만 · 허용 소스만 AI 분석';if(t){const c=d.sentiment_coverage?.[t];if(c)b.status.textContent+=' | 감성 품질: 관측 '+c.observed+'건 · AI 허용 '+c.eligible+'건 · 분석 '+c.scored+'건 · 보류 '+c.abstained+'건 · 독립 정답 라벨 '+c.labeled+'건 · 정확도 검증 보류';const feeds=(d.feeds||[]).filter(f=>f.ticker===t);if(feeds.length)b.status.textContent+=' | 종목별 '+feeds.map(f=>f.language+': '+(f.status==='ok'?(f.observed_count?'정상':'데이터 부족'):f.status==='stale'?'수집 실패 · 이전 표본':'수집 실패')+' ('+(f.observed_count??0)+'건)').join(' / ')}const fs=(d.sources||[]).find(s=>s.name==='sec-filings');if(fs&&(!t||['NVDA','AAPL','MSFT','AMD'].includes(t))){const filings=(fs.filings||[]).filter(x=>!t||x.ticker===t);b.rows.append(mk('p','SEC EDGAR 기업 공식 공시 · 최근 14일 · '+quality(fs.status)+' · 뉴스 감성 추론 제외'));if(!filings.length)b.rows.append(mk('p','확인된 최신 공시 표본 없음 · '+(t?(fs.company_status?.[t]||'미확인'):'수집 상태 확인')));for(const a of filings.slice(0,6)){try{const u=new URL(a.url);if(u.protocol!=='https:'||u.hostname!=='www.sec.gov')continue;const item=mk('article',undefined,'sb36-news-row');item.append(mk('b',a.ticker+' · '+a.form),mk('p','공시일 '+a.filing_date+' · 감성 판단 보류'),link(u.href,'SEC 공식 공시 원문'));b.rows.append(item)}catch(e){}}}if(!t){for(const s of d.sources||[]){if(!s.recent_releases?.length)continue;const name=s.name==='mofe-api'?'재정경제부':'산업통상부';b.rows.append(mk('p',name+' 공식 보도자료 · 공공누리 제1유형 · 종목 미연결'));for(const a of s.recent_releases.slice(0,5)){const item=mk('article',undefined,'sb36-news-row');item.append(mk('b',a.headline),mk('p',name+' | 발행일 '+a.published_date+' (발행 시각 미제공) | 수집 '+fmt(a.collected_at)+' | 종목 영향 판단 보류'));if(s.name==='mofe-api'){item.append(link(s.terms_url,'공식 API 출처 (개별 원문 주소 미확인)'))}try{const u=new URL(a.url);if(u.protocol==='https:'&&u.hostname.endsWith('.motir.go.kr')){const l=link(u.href,'원문 보기');l.target='_blank';l.rel='noopener noreferrer';item.append(l)}}catch(e){}b.rows.append(item)}}}let rows=d.articles.filter(a=>!t||a.ticker===t);if(!rows.length){b.rows.append(mk('p','이 종목의 최신 뉴스 표본이 없습니다. 수집 상태를 확인해 주세요. 판단 보류.'));return}for(const a of rows.slice(0,b.limit||12)){const item=mk('article',undefined,'sb36-news-row'),heading=mk('b',a.headline||'기사 제목 미공개 · '+a.domain);item.append(heading,mk('p',a.ticker+' · '+a.language+' | 발행 '+(/^\d{4}-\d{2}-\d{2}$/.test(a.published_at||'')?a.published_at+' (시각 미제공)':fmt(a.published_at))+' | 관측 '+fmt(a.seen_at)+' | 첫 경량 수집 '+fmt(a.collected_at)+' | '+(a.collection_origin||'GDELT')+(a.license?' | '+a.license:'')));const s=a.sentiment||{};item.append(mk('p',s.status==='scored'?'제목 감성: '+s.label+' ('+Number(s.score).toFixed(3)+') · 종목 관련성 및 핵심 이슈 미검증, 판단 보류':s.status==='rights_unconfirmed'?'AI 사용 권리 미확인 · 감성분석 제외':'감성 및 핵심 이슈 판단 보류'));try{const u=new URL(a.url);if(['https:','http:'].includes(u.protocol)){let l=link(u.href,'원문 보기');l.target='_blank';l.rel='noopener noreferrer';item.append(l)}}catch(e){}b.rows.append(item)}}
async function refreshNews(){if(fetching)return;fetching=true;for(const b of boxes){b.button.disabled=true;b.status.textContent='공개 뉴스 JSON 재조회 중…'}try{const d=await readLiveSnapshot();if(d.schema!=='signalboard-news-fast-v1'||!Array.isArray(d.articles)||!Number.isFinite(Date.parse(d.attempted_at)))throw Error('schema');if(newsData&&Date.parse(d.attempted_at)<Date.parse(newsData.attempted_at))throw Error('older snapshot');newsData=d;for(const b of boxes)renderNews(b)}catch(e){for(const b of boxes){renderNews(b);b.status.textContent='재조회 실패 · '+b.status.textContent}}finally{fetching=false;for(const b of boxes)b.button.disabled=false}}
function newsBox(ticker,limit){const box=mk('section',undefined,'panel sb36-fast-news'),h=mk('h2','최신 뉴스 관측'),status=mk('p','뉴스 데이터 로딩 중…'),button=mk('button','공개 뉴스 JSON 다시 읽기'),rows=mk('div');status.setAttribute('role','status');button.type='button';button.onclick=refreshNews;box.append(h,status,button,mk('p','15분 예약 목표 · 제공처 갱신 및 스케줄 지연 가능. 발행 시각과 관측 시각을 구분하며 일봉 AI 예측 점수와 별개입니다.'),rows);boxes.push({ticker,limit,button,status,rows});return box}
if(path==='index.html'||path==='news.html'){const box=newsBox(null,path==='index.html'?5:20);const h=$('h1',main);if(h)h.after(box);else main.prepend(box);if(path==='index.html'){let l=mk('p');l.append(link('marketwide.html','종목별 위험 신호 및 데이터 상태 확인'));box.append(l);riskHome(box)}}
if(path==='marketwide.html'){const sel=$('#ticker'),control=sel?.closest('section');if(sel&&control){const input=mk('input');input.type='search';input.placeholder='종목명 또는 티커 검색';input.setAttribute('aria-label','종목명 또는 티커 검색');let originals=[...sel.options].map(o=>({o,text:o.textContent,value:o.value}));const aliases={NVDA:'엔비디아 NVIDIA',AAPL:'애플 Apple',MSFT:'마이크로소프트 Microsoft',AMD:'AMD',SPX:'S&P500 S&P 500',IXIC:'나스닥 Nasdaq'};let status=mk('p',''),tabs=mk('div',undefined,'sb36-detail-tabs'),extra=mk('section',undefined,'panel'),active='개요',serial=0;status.setAttribute('role','status');control.insertBefore(input,sel);control.append(status,tabs);control.after(extra);let news=newsBox(()=>sel.value,15);extra.after(news);const buttons=['개요','최신 뉴스','감성·이슈','재무제표','AI 위험 예측','SHAP 근거','백테스트'];function tab(t){active=t;draw()}for(const t of buttons){let b=mk('button',t);b.type='button';b.onclick=()=>tab(t);tabs.append(b)}
function frame(file,t){const i=mk('iframe');i.title=t;i.src=file;i.loading='lazy';i.style.cssText='width:100%;height:760px;border:1px solid #dbe4ec;border-radius:8px';extra.append(i,link(file,'원래 상세 페이지 열기'))}
const companies={NVDA:'NVIDIA',AAPL:'Apple',MSFT:'Microsoft',AMD:'AMD','005930':'삼성전자','000660':'SK하이닉스'};let multi=null,financial=null;
async function page(file){const r=await fetch(file,{cache:'no-cache',signal:AbortSignal.timeout(15000)});if(!r.ok)throw Error('HTTP '+r.status);return new DOMParser().parseFromString(await r.text(),'text/html')}
function panelMatch(e,t){let h=e.querySelector('h2')?.textContent||'';if(t==='개요')return !/뉴스 감성|실제 발행|과거 복원|백테스트/.test(h);if(t==='감성·이슈')return /뉴스 감성/.test(h);if(t==='AI 위험 예측')return /실제 발행 AI 예측|과거 복원/.test(h);if(t==='백테스트')return /백테스트|실제 발행 Baseline|실제 발행 가격/.test(h);return false}
async function draw(){const n=++serial,v=sel.value;for(const b of tabs.children)b.setAttribute('aria-pressed',String(b.textContent===active));status.textContent='선택: '+(sel.selectedOptions[0]?.textContent||v)+' · 일봉 연구 결과 (최신 뉴스와 구분)';extra.replaceChildren();extra.hidden=true;news.hidden=active!=='최신 뉴스'&&active!=='감성·이슈';for(const sec of document.querySelectorAll('section[data-ticker]')){sec.hidden=sec.dataset.ticker!==v;for(const ch of sec.children)ch.hidden=!panelMatch(ch,active)}const local=[...document.querySelectorAll('section[data-ticker]')].find(e=>e.dataset.ticker===v);if(active==='최신 뉴스'){boxes.filter(b=>b.ticker).forEach(renderNews);return}if(active==='감성·이슈')boxes.filter(b=>b.ticker).forEach(renderNews);if(active==='재무제표'){extra.hidden=false;extra.append(mk('h2','재무제표 · 검증된 기존 공시'));if(!companies[v]){extra.append(mk('p','해당 자산의 재무제표 데이터 없음. 판단 보류.'));return}try{financial=financial||await page('fundamentals32.html');if(n!==serial)return;let table=financial.querySelector('table'),row=[...(table?.rows||[])].find(r=>r.cells[0]?.textContent.trim()===companies[v]);if(!row)throw Error('no filing');let t=mk('table');t.append(table.rows[0].cloneNode(true),row.cloneNode(true));extra.append(t,link('fundamentals32.html','재무 데이터 출처 · 상세 보기'))}catch(e){if(n===serial)extra.append(mk('p','재무 자료 미확인 · 판단 보류'))}return}if(active==='SHAP 근거'){extra.hidden=false;extra.append(mk('h2','SHAP 예측 근거'));try{const d=await platform();if(n!==serial)return;const a=d.assets.find(x=>x.ticker===v),local=a?.shap_local;if(local&&a.prediction&&local.date===a.prediction.date&&Array.isArray(local.factors)){extra.append(mk('p','실제 발행 예측 기준일 '+local.date+' · 발행 '+fmt(a.prediction.issued_at)+' · '+a.prediction.model));let t=mk('table'),head=mk('tr');for(const x of ['피처','값','SHAP (logit)'])head.append(mk('th',x));t.append(head);for(const f of local.factors){let row=mk('tr');for(const x of [f.feature,Number.isFinite(f.value)?f.value.toFixed(3):'—',Number.isFinite(f.shap)?f.shap.toFixed(3):'—'])row.append(mk('td',x));t.append(row)}extra.append(t,mk('p','모델 raw logit의 기여도이며 원인·투자 추천이 아닙니다.'))}else extra.append(mk('p','동일 종목·동일 발행일의 검증된 개별 SHAP 자료 부족 · 판단 보류'));extra.append(link('platform.html','원본 통합 리스크 및 검증 근거'));if(v==='NVDA')extra.append(mk('p'),link('explain.html','NVDA 과거 연구 및 SHAP 상세'))}catch(e){if(n===serial)extra.append(mk('p','SHAP 데이터 조회 실패 · 판단 보류'))}return}
if(v==='NVDA'&&active!=='개요'){extra.hidden=false;frame({'감성·이슈':'news.html','AI 위험 예측':'risk.html','백테스트':'backtest.html'}[active],v+' '+active);return}if(['AAPL','MSFT','AMD'].includes(v)){try{multi=multi||await page('multi.html');if(n!==serial)return;let sec=[...multi.querySelectorAll('section[data-ticker]')].find(s=>s.dataset.ticker===v);if(!sec)throw Error('missing');extra.hidden=false;for(const ch of sec.children)if(panelMatch(ch,active)){let clone=ch.cloneNode(true);clone.hidden=false;for(const script of clone.querySelectorAll('script'))script.remove();extra.append(clone)}}catch(e){if(n===serial){extra.hidden=false;extra.append(mk('p','상세 데이터 재조회 실패 · 기존 링크 사용'),link('multi.html?ticker='+encodeURIComponent(v),'기존 종목 상세'))}}}else if(!local||![...local.children].some(ch=>!ch.hidden)){extra.hidden=false;extra.append(mk('p','해당 항목의 검증 결과 없음 · 판단 보류'))}}
input.addEventListener('input',()=>{let q=input.value.trim().toLowerCase(),matches=originals.filter(x=>(x.text+' '+x.value+' '+(aliases[x.value]||'')).toLowerCase().includes(q));for(const x of originals)x.o.hidden=!matches.includes(x);if(matches.length&&!matches.some(x=>x.value===sel.value)){sel.value=matches[0].value;sel.dispatchEvent(new Event('change',{bubbles:true}))}if(!matches.length)status.textContent='검색 결과 없음 · 현재 선택 유지'});sel.addEventListener('change',()=>{history.replaceState(null,'','?ticker='+encodeURIComponent(sel.value));draw()});draw()}}
if(path==='ablation.html'){const p=mk('section',undefined,'panel sb36-fast-news'),head=mk('h2','Sprint 39 · 금융 감성 모델 검증'),status=mk('p','평가 결과 조회 중…'),btn=mk('button','평가 결과 다시 읽기'),body=mk('div');p.append(head,mk('p','고정된 한국어·영어 가상 금융 예문(각 30개). AI 작성·사전 라벨링이며 실제 뉴스나 독립 인간 검수 표본이 아닙니다. 실제 뉴스 정확도는 검증 보류.'),status,btn,body);main.prepend(p);status.setAttribute('role','status');const pct=v=>Number.isFinite(v)?(v*100).toFixed(1)+'%':'—';const table=(headers,rows)=>{const t=mk('table'),h=mk('tr');for(const x of headers)h.append(mk('th',String(x)));t.append(h);for(const r of rows){const tr=mk('tr');for(const x of r)tr.append(mk('td',String(x)));t.append(tr)}return t};async function drawBench(){btn.disabled=true;status.textContent='평가 데이터 조회 중…';try{const d=await readLiveSnapshot(),b=d.sentiment_benchmark;if(!b||b.version!=='s39-controlled-v1'){status.textContent='평가 결과 아직 미발행';return}body.replaceChildren();status.textContent='평가 시각 '+fmt(b.attempted_at)+' · 실제 뉴스 독립 정답 '+b.real_news.labeled+'건 · 정확도 미확인';for(const [lang,m] of Object.entries(b.models)){body.append(mk('h3',lang+' · '+m.model));if(m.status!=='ok'||!m.metrics){body.append(mk('p','실제 모델 추론 실패 · '+(m.error||'원인 미확인')+' · 수치 표시 보류'));continue}const v=m.metrics;body.append(mk('p','표본 '+v.n+'개 · Accuracy '+pct(v.accuracy)+' · Macro F1 '+pct(v.macro_f1)+' · Macro Precision '+pct(v.macro_precision)+' · Macro Recall '+pct(v.macro_recall)+' · 중립 고정 baseline Accuracy '+pct(m.neutral_baseline.accuracy)),mk('p','모델 revision: '+m.revisions.join(', ')),mk('p','혼동행렬: 행=정답, 열=예측'),table(['정답 / 예측',...v.labels],v.confusion_matrix.map((r,i)=>[v.labels[i],...r])),table(['클래스','Precision','Recall','F1','표본'],Object.entries(v.per_class).map(([k,x])=>[k,pct(x.precision),pct(x.recall),pct(x.f1),x.support])));const det=mk('details');det.append(mk('summary','오분류 사례 ('+m.errors.length+'건)'));if(m.errors.length)det.append(table(['가상 예문','정답','예측','신뢰도'],m.errors.map(e=>[e.text,e.expected,e.predicted,pct(e.confidence)])));body.append(det)}const a=b.relevance;body.append(mk('h3','종목 관련성 규칙 검증 (가상 예문)'),mk('p','표본 '+a.n+' · Accuracy '+pct(a.accuracy)+' · TP '+a.tp+' · TN '+a.tn+' · FP '+a.fp+' · FN '+a.fn+' · 실제 뉴스 관련성 정확도는 아님'));const e=mk('details');e.append(mk('summary','관련성 오류 사례'),table(['종목','예문','정답','예측'],a.cases.filter(x=>x.expected!==x.predicted).map(x=>[x.ticker,x.text,x.expected,x.predicted])));body.append(e,mk('p','데이터 SHA-256: '+b.dataset_sha256));}catch(e){status.textContent='평가 데이터 조회 실패 · 기존 결과 유지';}finally{btn.disabled=false}}btn.onclick=drawBench;drawBench()}
if(path==='ablation.html'){const p=mk('section',undefined,'panel sb36-fast-news'),state=mk('p','실제 뉴스 평가 표본 조회 중…'),body=mk('div'),reload=mk('button','실제 뉴스 평가 다시 읽기');state.setAttribute('role','status');p.append(mk('h2','Sprint 40 · 실제 뉴스 독립 평가'),mk('p','공식 보도자료·허용 뉴스와이어 제목을 수집 시점에 고정합니다. 과거 아카이브와 신규 관측 표본이 함께 포함될 수 있습니다. 250건씩 목표이며 전체 금융뉴스 대표 표본은 아닙니다. 사람 2명이 모델 답을 보지 않고 원문 제목만 평가합니다.'),state,reload,body);main.prepend(p);const pct=v=>Number.isFinite(v)?(100*v).toFixed(1)+'%':'—';async function realDraw(){reload.disabled=true;try{const d=(await readLiveSnapshot()).real_news_evaluation;if(!d||d.version!=='s40-prospective-v1'){state.textContent='실제 뉴스 표본 아직 미발행';return}state.textContent='갱신 '+fmt(d.attempted_at)+' · 모델 정확도는 독립 정답 최소 30건 및 3개 클래스 확보 후 표시';body.replaceChildren();for(const [lang,r] of Object.entries(d.results)){body.append(mk('h3',lang==='English'?'영문 뉴스':'국문 뉴스'),mk('p','표본 '+r.collected+' / '+d.target_per_language+' · 실제 추론 '+r.inferred+' · 독립 평가 쌍 '+r.paired+' · 일치 '+r.agreed+' · 불일치 '+r.disagreed+' · 평가 가능 '+r.evaluation_n),mk('p','평가자 일치율 '+pct(r.agreement)+' · FinBERT Accuracy '+pct(r.metrics?.accuracy)+' · Macro F1 '+pct(r.metrics?.macro_f1)+' · 중립 기준 F1 '+pct(r.neutral_baseline?.macro_f1)+' · 어휘 기준 F1 '+pct(r.lexicon_baseline?.macro_f1)),mk('p','신뢰도 '+pct(d.confidence_threshold)+' 이상 예측의 평가 범위 '+pct(r.selective_coverage)+' · 선택적 정확도 '+pct(r.selective_metrics?.accuracy)));const counts=new Map();for(const x of d.samples.filter(x=>x.language===lang))counts.set(x.source,(counts.get(x.source)||0)+1);body.append(mk('p','출처별 표본: '+([...counts].map(([k,v])=>k+' '+v).join(' · ')||'미확보')))}const det=mk('details');det.append(mk('summary','블라인드 평가용 원문 목록 ('+d.samples.length+'건)'));const ol=mk('ol');for(const x of d.samples){const li=mk('li');if(/^https:\/\//.test(x.url))li.append(link(x.url,x.language+' · '+x.source+' · '+x.published_at));li.append(mk('small',' · ID '+x.id.slice(0,12)));ol.append(li)}det.append(ol);body.append(det,mk('p','라벨 기준: 원문 제목의 금융적 긍정 / 중립 / 부정. 금융 효과가 불명확하거나 제목 변경·접근 불가이면 skip. 각각 별도 작성하고 모델 결과는 보지 않습니다. 템플릿의 ID는 삭제하지 마세요. 두 평가 파일을 나중에 병합·검증할 수 있습니다.'));const exportBtn=mk('button','블라인드 라벨 템플릿 내려받기');exportBtn.onclick=()=>{const template={version:d.version,reviewer:'',independent_human_review:false,labels:Object.fromEntries(d.samples.map(x=>[x.id,'skip'])),references:d.samples.map(({id,language,source,url,published_at,title_sha256})=>({id,language,source,url,published_at,title_sha256}))};const a=mk('a');a.href=URL.createObjectURL(new Blob([JSON.stringify(template,null,2)],{type:'application/json'}));a.download='signalboard-s40-blind-review.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000)};body.append(exportBtn,mk('p','실제 뉴스 라벨이 없으면 정확도를 생성하지 않습니다. Sprint 39 가상 예문과 기존 일봉 모델의 연구 기록은 별도 유지됩니다.'));}catch(e){state.textContent='실제 뉴스 평가 조회 실패 · 마지막 화면 유지'}finally{reload.disabled=false}}reload.onclick=realDraw;realDraw()}
if(path==='ablation.html'){const p=mk('section',undefined,'panel sb36-fast-news'),s=mk('p','아카이브 진척 조회 중…'),body=mk('div'),b=mk('button','데이터 확보 현황 다시 읽기');s.setAttribute('role','status');p.append(mk('h2','Sprint 41 · 데이터 확보 현황'),mk('p','공식 과거 보도자료를 제한된 주기로 조회합니다. 평가 표본과 학습 후보는 분리하며, 과거 아카이브를 당시 실제 수집된 뉴스나 확정 학습 표본으로 간주하지 않습니다.'),s,b,body);main.prepend(p);async function drawArchive(){b.disabled=true;try{const a=(await readLiveSnapshot()).archive_progress;if(!a||a.version!=='s41-archive-v1'){s.textContent='아카이브 데이터 미발행';return}const v=a.summary;s.textContent='최근 확인 '+fmt(a.attempted_at)+(liveTransport==='commit'?' · 커밋 확인 조회':'')+' · 제공처별 제한 수집, 오류 시 대기';body.replaceChildren(mk('p','과거 자료 '+v.archive_records+' / '+a.limit+'건 · 국문 '+v.languages.Korean+' · 영문 '+v.languages.English+' · 발행일 '+(v.earliest||'—')+' ~ '+(v.latest||'—')),mk('p','평가용으로 분리된 아카이브 '+v.evaluation_holdout_records+'건 · 기타 후보 '+v.candidate_records+'건. 전체 평가 표본 중 과거 '+v.evaluation_historical+' · 향후 관측 '+v.evaluation_prospective+'건.'),mk('p','표본은 보도자료 중심이며 전체 금융뉴스 대표성 없음. 발행일만 있는 자료는 시각을 복원하지 않으며, 기존 모델 학습에 자동 투입하지 않음.'));for(const [name,x] of Object.entries(a.sources)){const q=mk('p',name+' · '+x.status+' · 최근 확인 '+x.eligible+'건 · 마지막 성공 '+fmt(x.last_success_at)+' · 다음 허용 '+fmt(x.next_at)+(x.error?' · '+x.error:''));if(x.url)q.append(' · ',link(x.url,'출처'));body.append(q);if(name==='bok-press-links'){const detail=mk('details');detail.append(mk('summary','한국은행 원문 링크 '+(x.link_count??0)+'건 · AI 분석 제외'),mk('p','저작권 정책상 링크만 제공. 사전 이용 승인 전까지 감성분석·저장·평가 표본에서 제외합니다.'),link(x.terms_url,'한국은행 이용조건'));for(const [i,u] of (x.links||[]).entries()){try{const parsed=new URL(u);if(parsed.protocol==='https:'&&parsed.hostname==='www.bok.or.kr'){const row=mk('p');row.append(link(u,'한국은행 보도자료 원문 '+(i+1)));detail.append(row)}}catch(e){}}body.append(detail)}}const t=mk('table'),h=mk('tr');for(const name of ['종목','기존 공통 학습 표본 / 100','추가 과거 후보 건수','후보 날짜수'])h.append(mk('th',name));t.append(h);const existing={};for(const sec of main.querySelectorAll('section[data-ticker],section[id],div[id]')){const key=sec.dataset.ticker||sec.id;if(!Object.hasOwn(v.ticker_candidates,key))continue;const m=sec.textContent.match(/공통 학습 표본\s*(\d+)\s*\/\s*100/);if(m)existing[key]=m[1]};for(const [ticker,x] of Object.entries(v.ticker_candidates)){let tr=mk('tr');for(const val of [ticker,existing[ticker]===undefined?'—':existing[ticker]+' / 100',x.candidate_records,x.candidate_days])tr.append(mk('td',String(val)));t.append(tr)}const details=mk('details');details.append(mk('summary','20개 종목 학습 데이터 부족 현황'),t);body.append(details,mk('p','후보 날짜는 가격·거시·시점 정합성 확인 전이므로 기존 공통 표본 수에 합산하지 않습니다.'));}catch(e){s.textContent='아카이브 조회 실패 · 기존 화면 유지'}finally{b.disabled=false}}b.onclick=drawArchive;drawArchive()}
if(path==='ablation.html'){const p=mk('section',undefined,'panel sb36-fast-news'),stat=mk('p','공시 확보 현황 읽는 중…'),body=mk('div'),b=mk('button','공시 현황 다시 읽기');stat.setAttribute('role','status');p.append(mk('h2','Sprint 45 · 2022~2026 기업 공시·실적 확보'),mk('p','공시와 접수번호가 일치하는 연결재무제표 수치를 별도 누적합니다. 공시 당일 제외, 7일 이내 실제 관측 일봉 날짜를 검증합니다. 거래소 달력 완전성·당시 데이터 빈티지는 별도 확인 전이며 학습 승인하지 않습니다.'),stat,b,body);main.prepend(p);async function drawFiling(){b.disabled=true;try{const f=(await readLiveSnapshot()).filing_progress;if(!f||f.version!=='s42-filings-v1'){stat.textContent='공시 데이터 미발행';return}stat.textContent='확인 '+fmt(f.attempted_at)+' · 누적 '+f.summary.records+'건 · 실적 '+(f.summary.earnings_records??0)+'건 · 거래일 결합 검증 '+f.summary.aligned_verified+'건 · 학습 승인 '+f.summary.training_ready+'건';body.replaceChildren();if(f.summary.dart_tasks_target)body.append(mk('p','국내 기업·연도 처리 '+f.summary.dart_tasks_completed+' / '+f.summary.dart_tasks_target+' · 공시연도 '+Object.entries(f.summary.dart_filing_years||{}).map(([y,n])=>y+': '+n+'건').join(' / ')));for(const [key,v] of Object.entries(f.sources)){body.append(mk('p',key+' · '+({ok:'정상',key_required:'인증키 필요',contact_required:'SEC 연락처 설정 필요',partial:'일부 실적 오류',unavailable:'수집 실패',complete:'범위 완료'}[v.status]||v.status)+' · '+(v.period||'—')+' · '+(v.error||'')+' · 다음 확인 '+fmt(v.next_at)+(key==='sec-quarterly'&&v.contact_configured!==undefined?' · 연락처 '+(v.contact_configured?'설정 확인':'미등록'):'')))}const table=mk('table'),head=mk('tr');for(const x of ['종목','공시','정기공시','정정','실적','발행일 범위'])head.append(mk('th',x));table.append(head);for(const [t,v] of Object.entries(f.summary.by_ticker)){let tr=mk('tr');for(const x of [t,v.records,v.periodic,v.amendments,v.earnings??0,(v.earliest||'—')+' ~ '+(v.latest||'—')])tr.append(mk('td',String(x)));table.append(tr)}let scroll=mk('div');scroll.style.overflowX='auto';scroll.append(table);body.append(scroll,mk('p','SEC 접근 제한 시 공식 대량 데이터 다운로드를 이용할 수 있습니다. 자동 요청은 프로젝트 연락 이메일을 User-Agent에 선언하고 차단 시 재시도 대기합니다.'),link('https://www.sec.gov/dera/data/financial-statement-data-sets.html','SEC 공식 분기별 재무제표 데이터'));const ed=mk('details'),et=mk('table'),eh=mk('tr');ed.append(mk('summary','검증 실적 수치 ('+(f.earnings||[]).length+'건)'));for(const x of ['종목·회계연도','공시일','통화','매출','영업이익','순이익','원문'])eh.append(mk('th',x));et.append(eh);for(const v of (f.earnings||[]).slice().sort((a,b)=>b.filed.localeCompare(a.filed)).slice(0,80)){const tr=mk('tr');for(const x of [v.ticker+' '+v.fiscal_year+' '+v.report_code,v.filed,v.currency||'—',...['revenue','operating_income','net_income'].map(k=>Number.isFinite(v.values[k])?v.values[k].toLocaleString('ko-KR'):'—')])tr.append(mk('td',x));const td=mk('td');if(v.url.startsWith('https://dart.fss.or.kr/dsaf001/'))td.append(link(v.url,'DART'));else if(v.url.startsWith('https://www.sec.gov/Archives/'))td.append(link(v.url,'SEC'));tr.append(td);et.append(tr)}ed.append(et,mk('p','DART 연결 기준 당기 보고금액(KRW) 및 SEC accession 일치 US-GAAP 기간별 보고금액(USD). 서로 다른 통화·기간을 합산하지 않으며 누락 값은 —로 표시합니다.'));body.append(ed);const ad=mk('details'),at=mk('table'),ah=mk('tr');ad.append(mk('summary','공시 이후 관측 일봉 결합 ('+(f.alignment?.matches||[]).length+'건)'));for(const x of ['종목','공시일','관측 일봉일','출처'])ah.append(mk('th',x));at.append(ah);for(const v of (f.alignment?.matches||[]).slice(0,100)){let tr=mk('tr');for(const x of [v.ticker,v.filed,v.observed_price_date,v.source])tr.append(mk('td',x));at.append(tr)}ad.append(at);for(const [t,v] of Object.entries(f.alignment?.sources||{}))ad.append(mk('p',t+' · '+v.status+' · '+(v.error||'')+' · 다음 확인 '+fmt(v.next_at)));body.append(ad);for(const v of f.rows.slice().sort((a,b)=>b.filed.localeCompare(a.filed)).slice(0,6)){let row=mk('p'),a=mk('a',v.ticker+' · '+v.form+' · '+v.filed);if(v.url.startsWith('https://www.sec.gov/Archives/')||v.url.startsWith('https://dart.fss.or.kr/dsaf001/')){a.href=v.url;a.target='_blank';a.rel='noopener noreferrer'}row.append(a);body.append(row)}}catch(e){stat.textContent='공시 현황 조회 실패 · 마지막 정상 화면 유지'}finally{b.disabled=false}}b.addEventListener('click',drawFiling);drawFiling();setInterval(()=>{if(!document.hidden)drawFiling()},900000)}
if(boxes.length){refreshNews();setInterval(()=>{if(!document.hidden)refreshNews()},900000);document.addEventListener('visibilitychange',()=>{if(!document.hidden)refreshNews()})}
})();</script>'''
STYLE='''<style id="sb36-followup-style">.sb36-fast-news{margin:18px 0;padding:18px;background:#fff;border:1px solid #dbe4ec;border-radius:8px}.sb36-news-row{padding:12px 0;border-bottom:1px solid #dbe4ec;overflow-wrap:anywhere}.sb36-news-row p{margin:4px 0;color:#526679;font-size:13px}.sb36-detail-tabs{display:flex;flex-wrap:wrap;gap:8px;margin:12px 0}.sb36-detail-tabs button[aria-pressed="true"]{background:#176a89;color:white}.sb36-detail-tabs button{cursor:pointer;border:1px solid #dbe4ec;border-radius:6px;padding:8px 12px}.sb36-fast-news button{margin:8px 0}.sb36-fast-news[hidden],main section[hidden],main section[data-ticker]>[hidden]{display:none!important}input[type=search]{margin-right:8px;max-width:100%;padding:8px;border:1px solid #dbe4ec;border-radius:6px}</style>'''
def apply(out):
    for name in ('index.html','marketwide.html','news.html','ablation.html'):
        p=Path(out)/name;s=p.read_text(encoding='utf8')
        # Grant only the exact host needed for public news metadata; preserve all other CSP restrictions.
        s=s.replace("connect-src 'self';","connect-src 'self' https://raw.githubusercontent.com https://api.github.com;")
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
    assert local_doc_schema45(b'{"response":{"header":{"resultCode":"00"},"body":{"items":[{"docTtl":"example","docUnqId":"id"}]}}}')==(1,['docTtl','docUnqId'])
    try:local_doc_schema45(b'{"header":{"resultCode":"30"},"body":{}}');raise AssertionError('gateway failure accepted')
    except ValueError as exc:assert str(exc)=='gateway_30'
    assert bok_links45(b'<rss><channel><item><link>https://www.bok.or.kr/portal/bbs/B0000552/view.do?nttId=123&amp;menuNo=200690</link></item><item><link>https://invalid.example/portal/bbs/B0000552/view.do?nttId=1</link></item></channel></rss>')==['https://www.bok.or.kr/portal/bbs/B0000552/view.do?nttId=123&menuNo=200690']
    assert bok_links45(b'<rss><channel><item><link>https://www.bok.or.kr/portal/bbs/B0000552/view.do?nttId=x</link></item></channel></rss>')==[]
    assert mss_right45('<h1>중소기업 금융 정책 발표</h1><p>중소기업 금융 정책 발표 저작물은 공공누리 제1유형(출처표시)</p>'.encode(),'중소기업 금융 정책 발표')
    assert not mss_right45('<h1>중소기업 금융 정책 발표</h1><p>공공누리 제4유형</p>'.encode(),'중소기업 금융 정책 발표')
    assert customs_right45('<p>관세청 이(가) 창작한 “수출입무역통계 발표” 저작물은 공공누리 \"출처표시\" 조건에 따라 이용할 수 있습니다.</p>'.encode(),'수출입무역통계 발표')
    assert not customs_right45('<p>관세청 이(가) 창작한 “다른 뉴스” 저작물은 공공누리 \"출처표시\" 조건에 따라 이용할 수 있습니다.</p>'.encode(),'수출입무역통계 발표')
    assert observed_match44('2026-12-24',{'2026-12-24','2026-12-28'},dt.date(2026,12,31))=='2026-12-28'
    assert observed_match44('2026-12-24',{'2026-12-24','2027-01-02'},dt.date(2027,1,3)) is None
    assert observed_match44('2026-12-30',{'2026-12-31'},dt.date(2026,12,31)) is None
    now=dt.datetime(2026,12,31,3,51,tzinfo=dt.timezone.utc)
    fixture42=b'CIK|Company Name|Form Type|Date Filed|Filename\n1045810|NVIDIA|10-Q|2025-11-20|edgar/data/1045810/0001045810-25-000001.txt\n1045810|NVIDIA|10-Q|2025-11-20|edgar/data/999/0001045810-25-000001.txt'
    f42=parse_sec_index42(fixture42,now);assert len(f42)==1 and f42[0]['eligible_not_before']=='2025-11-21' and not f42[0]['training_ready']
    secfact={'cik':1045810,'facts':{'us-gaap':{'Revenues':{'units':{'USD':[{'accn':'0001045810-25-000001','filed':'2025-11-20','form':'10-Q','start':'2025-08-01','end':'2025-10-31','fy':2025,'val':123}]}}}}}
    assert parse_sec_earn45(secfact,'NVDA','0001045810',f42,now)[0]['values']['revenue']==123
    assert not parse_sec_earn45(secfact,'NVDA','0001045810',[],now)
    d42=parse_dart42({'list':[{'corp_code':'00126380','stock_code':'005930','rcept_no':'20250301000001','rcept_dt':'20250301','report_nm':'사업보고서 (2024.12)'}]},'005930','00126380',now);assert len(d42)==1 and d42[0]['eligible_not_before']=='2025-03-02'
    e43={'status':'000','list':[{'corp_code':'00126380','bsns_year':'2024','reprt_code':'11011','currency':'KRW','account_id':'ifrs-full_Revenue','sj_div':'IS','rcept_no':'20250301000001','thstrm_amount':'1,234'}]}
    assert parse_earn43(e43,'005930','00126380',2024,'11011',d42,now)['values']['revenue']==1234
    assert parse_earn43(e43,'005930','00126380',2024,'11011',[],now) is None
    assert all(len(v)==3 and all(len(x)==10 for x in v.values()) for v in BENCHMARK_ROWS.values())
    m=bench_metrics(['positive','neutral','negative'],['positive','neutral','neutral']);assert m['confusion_matrix']==[[1,0,0],[0,1,0],[0,1,0]] and abs(m['accuracy']-2/3)<1e-8
    assert bench_metrics(['positive','neutral','negative'],['neutral']*3)['macro_f1']==1/6
    fake=sentiment_benchmark({},now,runner=lambda lang,texts: (_ for _ in ()).throw(RuntimeError('test')));assert fake['models']['English']['metrics'] is None and fake['real_news']['accuracy'] is None
    assert not relevance_v2('AMD','AMD is a common retinal disorder') and relevance_v2('AMD','AMD chip revenues rise') and relevance_v2('AMD','Advanced Micro Devices announces update')
    row={'id':'a','language':'English','url':'https://www.federalreserve.gov/newsevents/pressreleases/test.htm'}
    candidates=[('fed-press',row,'Profit growth improves',sn.bulk.iso(now)),('fed-press',row,'Profit growth improves',sn.bulk.iso(now)),('fed-press',{**row,'url':'https://invalid.example/news'},'Rejected',sn.bulk.iso(now))]
    cohort=review_cohort({},candidates,now,runner=lambda l,t:[{'status':'scored','model':sn.MODELS[l],'label':'positive','confidence':.9,'revision':'test'} for _ in t])
    assert len(cohort['samples'])==1 and cohort['samples'][0]['status']=='scored' and 'headline' not in cohort['samples'][0] and 'title' not in cohort['samples'][0]
    assert review_results(cohort,{})['English']['metrics'] is None
    assert len(review_cohort({'real_news_evaluation':cohort},candidates,now)['samples'])==1
    ident=cohort['samples'][0]['id'];doc={'version':REVIEW_VERSION,'reviewers':[{'reviewer':'a','independent_human_review':True,'labels':{ident:'positive'}},{'reviewer':'b','independent_human_review':True,'labels':{ident:'negative'}}]}
    assert review_results(cohort,doc)['English']['disagreed']==1 and review_results(cohort,doc)['English']['metrics'] is None
    fed=b'<a href="/newsevents/pressreleases/monetary20251101a.htm">Policy release with market relevance</a><a href="https://bad.example/newsevents/pressreleases/monetary20251101a.htm">Reject external material</a>'
    f41=parse_archive41(fed,'fed-press',now);assert len(f41)==1 and f41[0][3]=='2025-11-01' and f41[0][1]['archive']
    kr41='<p>공공누리 1유형(출처표시)</p><table><tr><td>보도자료</td><td><a href="/kor/article/ATCL3f49a5a8c/123/view?pageIndex=1">삼성전자 반도체 관련 정책 발표</a></td><td>2025-11-01</td></tr></table>'.encode()
    assert len(parse_archive41(kr41,'motir-press',now))==1
    try:parse_archive41(kr41.replace('공공누리'.encode(),b'X'),'motir-press',now);raise AssertionError('rights check missing')
    except ValueError:pass
    test_cohort=review_cohort({},f41,now,runner=lambda l,t:[{'status':'scored','model':sn.MODELS[l],'label':'neutral','confidence':.9,'revision':'test'} for _ in t]);assert test_cohort['samples'][0]['sampling']=='retrospective'
    assert archive_summary41({'rows':[]},test_cohort)['evaluation_historical']==1
    assert blocked_domain('n.news.naver.com') and blocked_domain('etoday.co.kr') and blocked_domain('koreatimes.co.kr')
    assert allowed_origin('official RSS: fed-press') and allowed_origin('official API: agency-open') and not allowed_origin('official RSS: etoday-market')
    sample={'slug':'nvidia-test','layer':'primary','headline':'NVIDIA announces update','published_at':'2026-12-31T03:45:00+00:00'}
    invalid={**sample,'layer':'republished','slug':'not-owned'}
    assert len(list(parse_agency(('\n'.join(json.dumps(x) for x in (sample,invalid))).encode(),now)))==1

    assert safe_batch_time(now.replace(hour=4,minute=0),now)==now.replace(minute=45)
    try:safe_batch_time(now+dt.timedelta(hours=1),now);raise AssertionError('future accepted')
    except ValueError:pass
    xml=b'<rss><channel><item><title>NVIDIA announces update</title><link>https://example.org/a?utm_source=rss</link><pubDate>Thu, 31 Dec 2026 03:45:00 GMT</pubDate></item><item><title>NVIDIA future article</title><link>https://example.org/b</link><pubDate>Thu, 31 Dec 2026 04:45:00 GMT</pubDate></item></channel></rss>'
    parsed=list(parse_rss(xml,'English',now));assert len(parsed)==1 and parsed[0][0]['url']=='https://example.org/a' and parsed[0][2]=='2026-12-31T03:45:00+00:00'
    kr='<rss><channel><item><title>삼성전자 관련 정책 발표</title><link>https://www.motir.go.kr/kor/article/ATCL3f49a5a8c/123/view</link><pubDate>2026-12-31</pubDate></item></channel></rss>'.encode()
    parsed_kr=list(parse_rss(kr,'Korean',now,'motir-press'));assert len(parsed_kr)==1 and parsed_kr[0][2]=='2026-12-31' and source_domain('motir-press',parsed_kr[0][0]['domain'])
    mock={'resultCode':'00','result':{'items':{'item':{'itemId':'123','registDate':'20261231','title':'재정 정책 발표','contents':'excluded'}}}}
    assert parse_mofe(mock,now)==[{'id':'123','headline':'재정 정책 발표','published_date':'2026-12-31','url':None}]
    assert decode_mofe(json.dumps(mock).encode())==mock
    import gzip
    assert decode_mofe(normalize_mofe(gzip.compress(json.dumps(mock).encode())))==mock
    assert decode_mofe(normalize_mofe(json.dumps(mock,ensure_ascii=False).encode('cp949'),charset='euc-kr'))==mock
    xml_mofe=b'<response><resultCode>00</resultCode><result><items><item><itemId>123</itemId><title>Policy</title><registDate>20261231</registDate></item></items></result></response>'
    assert parse_mofe(decode_mofe(xml_mofe),now)[0]['id']=='123'
    try:decode_mofe(b'<OpenAPI_ServiceResponse><cmmMsgHeader><returnReasonCode>30</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>');raise AssertionError('gateway error accepted')
    except MofeResponseError as exc:assert str(exc)=='gateway_30'
    testsec={'cik':1045810,'tickers':['NVDA'],'filings':{'recent':{'form':['8-K','4'],'filingDate':['2026-12-30','2026-12-30'],'accessionNumber':['0001045810-26-000001','0001045810-26-000002'],'primaryDocument':['test.htm','test2.htm']}}}
    assert parse_sec_filings(testsec,'NVDA','0001045810',now)==[{'ticker':'NVDA','form':'8-K','filing_date':'2026-12-30','accession':'0001045810-26-000001','url':'https://www.sec.gov/Archives/edgar/data/1045810/000104581026000001/test.htm'}]
    try:parse_sec_filings(testsec,'AAPL','0000320193',now);raise AssertionError('wrong ticker accepted')
    except ValueError:pass
    assert mofe_diagnostic(b'<html>unavailable</html>')=='html_response'
    assert mofe_diagnostic(b'{broken-json')=='malformed_json_body'
    assert mofe_diagnostic(b'<?xml broken')=='malformed_xml_body'
    assert allowed_origin('official RSS: sec-press') and source_domain('sec-press','www.sec.gov') and not source_domain('sec-press','sec.gov.example.org')
    assert mofe_diagnostic(b'SERVICE_KEY_IS_NOT_REGISTERED_ERROR')=='key_not_registered'
    assert mofe_diagnostic(b'')=='empty_response'
    assert title_key('삼성전자 · 실적')==title_key('삼성전자 실적')
    assert len(unique_source_items([parsed_kr[0],parsed_kr[0]]))==1
    assert date_in_window('2026-12-31',now) and not date_in_window('2026-12-29',now) and not date_in_window('2027-01-01',now)
    saved=remember_releases([{'id':'123','headline':'정책','published_date':'2026-12-31'}],[],now)
    assert remember_releases(saved,saved,now+dt.timedelta(minutes=15))[0]['collected_at']==saved[0]['collected_at']
    live={'attempted_at':'2026-12-31T00:00:00+00:00','feeds':[{'ticker':'NVDA','language':'English','status':'ok','articles':[{'id':'a','language':'English','url':'https://example.com/a','domain':'example.com','seen_at':'2026-12-31T00:00:00+00:00'}]}]}
    scores={'articles':[],'models':{}}
    first=build_snapshot(live,scores,{})
    assert first['new_observations']==1 and first['articles'][0]['published_at'] is None
    live['attempted_at']='2026-12-31T00:05:00+00:00';live['feeds'][0]['status']='unavailable';live['feeds'][0]['articles']=[]
    stale=build_snapshot(live,scores,first);assert stale['status']=='stale' and len(stale['articles'])==1 and stale['last_success_at']==first['last_success_at'] and stale['new_observations']==0
    assert first['sentiment_coverage']['NVDA']=={'observed':1,'eligible':0,'scored':0,'abstained':1,'labeled':0,'accuracy':None,'evaluation_status':'awaiting_independent_labels'}
    live['attempted_at']='2027-01-01T01:00:00+00:00'
    expired=build_snapshot(live,scores,first);assert not expired['articles'] and expired['status']=='unavailable'
    with tempfile.TemporaryDirectory() as tmp:
        p=Path(tmp)/'test.js';p.write_text(re.search(r'<script[^>]*>(.*)</script>',JS,re.S)[1]);subprocess.run(['node','--check',str(p)],check=True)
    assert len(FAST_TERMS)==20
    full={'schema':'signalboard-live-v1','feeds':[{'ticker':t,'language':l,'status':'ok','articles':[],'observed_count':0,'domain_count':0} for t in FAST_TERMS for l in sn.MODELS]}
    assert len(fast_validate(full)['feeds'])==40
    rows=[{'id':f'{i:024x}','language':'English',**sn.prediction({'positive':.6,'negative':.2,'neutral':.2},sn.MODELS['English'],'test')} for i in range(200)]
    assert len(fast_reuse({'schema':sn.SCHEMA,'articles':rows}))==200
    print('Follow-up: 20 assets / 40 feeds, cache beyond 160, failure retention, no invented dates and JavaScript syntax passed')
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('command',choices=['test','fast','apply']);p.add_argument('--out',default='site');a=p.parse_args();test() if a.command=='test' else fast(a.out) if a.command=='fast' else apply(a.out)
