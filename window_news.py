"""Incremental, bounded GKG archive sampling. Never calls the rate-limited DOC API."""
import datetime as dt
import hashlib
import json
import os
import re
import zipfile
from pathlib import Path
from urllib.error import HTTPError
from bulk_news import BASE, FEEDS, SYMBOLS, LIMIT, manifest, download, parse_archive, previous_rows, validate, now, iso, get_json, OLD

MAX_BACKFILL=12  # 3 hours per language on first successful run, no full archive crawl
MAX_INCREMENT=4 # up to 1 hour catchup for each new batch

def prior_batch(prior,lang):
    if prior.get("scope_id")!="gkg_window_v2":return None
    for f in prior.get("feeds",[]):
        if f.get("language")==lang and f.get("status")=="ok":
            try:return dt.datetime.strptime(f["batch_id"],"%Y%m%d%H%M%S").replace(tzinfo=dt.timezone.utc)
            except (TypeError,KeyError,ValueError):pass
    return None

def collect_window(fetch=download,clock=now,prior=None):
    prior=prior or {};started=clock();groups=[]
    for lang,filename in FEEDS.items():
        results={ticker:[] for ticker in SYMBOLS}
        status="ok";error=None;batch=None;successes=0;failures=0
        try:
            endpoint,size,md5=manifest(fetch(BASE+filename,50_000),lang)
            batch=re.search(r"\d{14}",endpoint).group()
            latest=dt.datetime.strptime(batch,"%Y%m%d%H%M%S").replace(tzinfo=dt.timezone.utc)
            old_batch=prior_batch(prior,lang)
            n=MAX_BACKFILL if old_batch is None else max(0,min(MAX_INCREMENT,int((latest-old_batch).total_seconds()//900)))
            if latest>clock()+dt.timedelta(minutes=5) or latest<clock()-dt.timedelta(hours=24):raise ValueError("outdated manifest")
            for i in range(n):
                moment=latest-dt.timedelta(minutes=15*i)
                suffix=".translation.gkg.csv.zip" if lang=="Korean" else ".gkg.csv.zip"
                link=BASE+moment.strftime("%Y%m%d%H%M%S")+suffix
                try:
                    b=fetch(link,25_000_000)
                    if i==0 and (len(b)!=size or hashlib.md5(b).hexdigest()!=md5):raise ValueError("archive checksum mismatch")
                    parsed=parse_archive(b,lang,clock())
                    successes+=1
                    for ticker in SYMBOLS:results[ticker].extend(parsed[ticker])
                except (OSError,ValueError,TypeError,UnicodeError,zipfile.BadZipFile) as exc:
                    failures+=1;error=f"HTTP {exc.code}" if isinstance(exc,HTTPError) else type(exc).__name__
                    # Stop on rate limit; do not evade it.
                    if isinstance(exc,HTTPError) and exc.code==429:break
            if failures:status="stale" if successes else "unavailable"
        except (OSError,ValueError,TypeError,UnicodeError,zipfile.BadZipFile) as exc:
            status="unavailable";error=f"HTTP {exc.code}" if isinstance(exc,HTTPError) else type(exc).__name__
        for ticker in SYMBOLS:
            rows={a["id"]:a for a in previous_rows(prior,ticker,lang,clock()) if dt.datetime.fromisoformat(a["seen_at"])>=clock()-dt.timedelta(hours=24)}
            rows.update({a["id"]:a for a in results[ticker]})
            articles=sorted(rows.values(),key=lambda a:a["seen_at"],reverse=True)[:LIMIT]
            state="stale" if status!="ok" and articles else status
            groups.append({"ticker":ticker,"language":lang,"status":state,"error":error,"batch_id":batch,"batches_read":successes,"batches_failed":failures,"observed_count":len(articles),"domain_count":len({a["domain"] for a in articles}),"articles":articles})
    return validate({"schema":"signalboard-live-v1","scope_id":"gkg_window_v2","source":"GDELT Project GKG 2.1","source_url":"https://www.gdeltproject.org/","attempted_at":iso(started),"window_hours":24,"max_records_per_feed":LIMIT,"feeds":groups,"scope":"Initial three-hour bounded batch sample; subsequent up to four new batches per language; keeps up to 40 links per symbol/language from observed last 24h."})

def main():
    import argparse
    p=argparse.ArgumentParser();p.add_argument("--out",type=Path,default=Path("live.json"));a=p.parse_args()
    try:prior=get_json(OLD)
    except (OSError,ValueError,TypeError):prior={}
    d=collect_window(prior=prior)
    a.out.parent.mkdir(parents=True,exist_ok=True);tmp=a.out.with_suffix(".tmp")
    tmp.write_text(json.dumps(d,ensure_ascii=False,allow_nan=False),encoding="utf-8");os.replace(tmp,a.out)
    print(json.dumps([{k:v for k,v in f.items() if k!="articles"} for f in d["feeds"]],ensure_ascii=False))
if __name__=="__main__":main()
