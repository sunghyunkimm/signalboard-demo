"""SignalBoard Sprint08: public GDELT metadata only; no article body, keys or private data."""
import datetime as dt
import hashlib
import json
import os
import re
import time
import urllib.parse as url
import urllib.request as http
from pathlib import Path
from urllib.error import HTTPError

API = "https://api.gdeltproject.org/api/v2/doc/doc"
OLD = "https://sunghyunkimm.github.io/signalboard-demo/live.json"
SYMBOLS = {"NVDA": '("Nvidia" OR "NVIDIA Corporation")', "005930": '"Samsung Electronics"'}
LANGS = {"Korean": "korean", "English": "english"}
WINDOW_H = 24
LIMIT = 40
MAX_AGE_H = 48

def now():
    return dt.datetime.now(dt.timezone.utc)

def iso(t):
    return t.isoformat(timespec="seconds")

def timestamp(s):
    return dt.datetime.strptime(s, "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc)

def get_json(endpoint, params=None):
    request = http.Request(endpoint + ("?" + url.urlencode(params) if params else ""),
                           headers={"User-Agent":"SignalBoard-capstone/0.8 (public research metadata)", "Accept":"application/json"})
    with http.urlopen(request, timeout=25) as r:
        payload = r.read(2_000_001)
        if len(payload) > 2_000_000:
            raise ValueError("response too large")
        data = json.loads(payload)
    if not isinstance(data, dict):
        raise ValueError("invalid response")
    return data

def normalize(a, cutoff, lang):
    if not isinstance(a, dict): return None
    try:
        u = url.urlsplit(a["url"])
        seen = timestamp(a["seendate"])
        if u.scheme not in ("https","http") or not u.hostname or u.username or u.password or len(a["url"]) > 2048: return None
        if not cutoff - dt.timedelta(hours=MAX_AGE_H) <= seen <= cutoff + dt.timedelta(minutes=5): return None
        if str(a.get("language","")).casefold() != lang.casefold(): return None
        host = u.hostname.lower().removeprefix("www.")
        if not re.fullmatch(r"[a-z0-9.-]{3,253}",host) or "." not in host: return None
        query = url.urlencode([(k,v) for k,v in url.parse_qsl(u.query,keep_blank_values=True) if not (k.lower().startswith("utm_") or k.lower() in ("fbclid","gclid"))])
        clean = url.urlunsplit((u.scheme, u.netloc, u.path,query,""))
        key=hashlib.sha256((host+u.path+"?"+query).encode()).hexdigest()[:24]
        # Only the index URL, observed timestamp and hostname are published. No headlines, body, raw vendor response.
        return {"id":key,"url":clean,"domain":host,"seen_at":iso(seen),"language":lang}
    except (ValueError, KeyError, TypeError): return None

def previous_rows(data, ticker, lang, cutoff):
    if data.get("schema") != "signalboard-live-v1": return []
    out=[]
    for record in data.get("feeds",[]):
        if not isinstance(record,dict) or record.get("ticker")!=ticker or record.get("language")!=lang: continue
        for r in record.get("articles",[])[:LIMIT]:
            try:
                raw={"url":r["url"],"seendate":dt.datetime.fromisoformat(r["seen_at"]).astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ"),"language":r["language"]}
                parsed=normalize(raw,cutoff,lang)
                if parsed: out.append(parsed)
            except (KeyError,ValueError,TypeError): pass
    return out

def collect(fetch=get_json, clock=now, pause=time.sleep, prior=None):
    started=clock()
    feeds=[]
    for ticker, term in SYMBOLS.items():
        for lang, operator in LANGS.items():
            if feeds: pause(6)
            status="ok"; error=None
            try:
                result=fetch(API,{"query":f"{term} sourcelang:{operator}","mode":"ArtList","format":"json","maxrecords":LIMIT,"timespan":"24h","sort":"DateDesc"})
                raw=result.get("articles")
                if not isinstance(raw,list): raise ValueError("missing articles")
                rows=[p for a in raw if (p:=normalize(a,clock(),lang))]
                if raw and not rows: raise ValueError("no valid rows")
                rows=list({r["id"]:r for r in rows}.values())
            except (OSError, ValueError, TypeError, HTTPError) as exc:
                rows=previous_rows(prior or {},ticker,lang,clock())
                status="stale" if rows else "unavailable"
                error=f"HTTP {exc.code}" if isinstance(exc,HTTPError) else type(exc).__name__
            rows=sorted(rows,key=lambda r:r["seen_at"],reverse=True)[:LIMIT]
            feeds.append({"ticker":ticker,"language":lang,"status":status,"error":error,"observed_count":len(rows),"domain_count":len({r["domain"] for r in rows}),"articles":rows})
    return {"schema":"signalboard-live-v1","source":"GDELT Project","source_url":"https://www.gdeltproject.org/","attempted_at":iso(started),"window_hours":WINDOW_H,"max_records_per_feed":LIMIT,"feeds":feeds,"scope":"Indexed sample, not full Naver coverage; timestamps are GDELT seen time; no live price, sentiment or predictions."}

def validate(d):
    assert d["schema"]=="signalboard-live-v1" and len(d["feeds"])==4
    assert {(f["ticker"],f["language"]) for f in d["feeds"]}=={(a,b) for a in SYMBOLS for b in LANGS}
    for f in d["feeds"]:
        assert f["status"] in ("ok","stale","unavailable")
        assert f["observed_count"]==len(f["articles"])<=LIMIT
        assert f["domain_count"]==len({a["domain"] for a in f["articles"]})
        assert len({a["id"] for a in f["articles"]})==len(f["articles"])
        for a in f["articles"]: assert set(a)=={"id","url","domain","seen_at","language"}
    return d

if __name__ == "__main__":
    import argparse
    p=argparse.ArgumentParser()
    p.add_argument("--out",default="live.json",type=Path)
    a=p.parse_args()
    try: old=get_json(OLD)
    except (OSError,ValueError,TypeError): old={}
    try: d=collect(prior=old)
    except Exception: raise
    validate(d)
    a.out.parent.mkdir(parents=True,exist_ok=True)
    tmp=a.out.with_suffix(".tmp")
    tmp.write_text(json.dumps(d,ensure_ascii=False,allow_nan=False),encoding="utf-8")
    os.replace(tmp,a.out)
    print(json.dumps([{k:v for k,v in f.items() if k!="articles"} for f in d["feeds"]],ensure_ascii=False))
