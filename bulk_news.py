"""GDELT published GKG batch files, not DOC search API. Public metadata only."""
import datetime as dt
import hashlib
import html
import io
import json
import re
import zipfile
import os
import urllib.request as http
from pathlib import Path
from collect_news import normalize, previous_rows, validate, now, iso, get_json, OLD, LIMIT, SYMBOLS, LANGS

BASE="https://data.gdeltproject.org/gdeltv2/"
PATTERNS={"NVDA":re.compile(r"\bnvidia\b|엔비디아",re.I),"005930":re.compile(r"\bsamsung electronics\b|삼성전자",re.I)}
FEEDS={"English":"lastupdate.txt","Korean":"lastupdate-translation.txt"}

def download(endpoint,limit):
    req=http.Request(endpoint,headers={"User-Agent":"SignalBoard-capstone/0.8 (public research metadata)"})
    with http.urlopen(req,timeout=35) as res:
        b=res.read(limit+1)
        if len(b)>limit:raise ValueError("download limit")
        return b

def manifest(blob,lang):
    suffix=r"\.translation\.gkg\.csv\.zip" if lang=="Korean" else r"\.gkg\.csv\.zip"
    for line in blob.decode("ascii").splitlines():
        parts=line.split()
        if len(parts)!=3:continue
        size,md5,link=parts
        m=re.fullmatch(r"https?://data\.gdeltproject\.org/gdeltv2/(\d{14}"+suffix+r")",link)
        if m and re.fullmatch(r"[0-9a-f]{32}",md5) and size.isdigit() and 0<int(size)<25_000_000:
            return BASE+m.group(1),int(size),md5
    raise ValueError("invalid manifest")

def parse_archive(blob,lang,cutoff):
    out={ticker:[] for ticker in SYMBOLS}
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        files=[x for x in z.infolist() if not x.is_dir() and x.filename.lower().endswith(".csv")]
        if len(files)!=1 or files[0].file_size>100_000_000:raise ValueError("invalid archive")
        with z.open(files[0]) as f:
            for line in f:
                cells=line.decode("utf-8",errors="replace").rstrip("\r\n").split("\t")
                if len(cells)<27 or cells[2]!="1":continue
                translated=cells[25]
                if lang=="Korean" and not re.search(r"(?:^|;)\s*srclc:kor(?:;|$)",translated,re.I):continue
                if lang=="English" and translated.strip():continue
                title=re.search(r"<PAGE_TITLE>(.*?)</PAGE_TITLE>",cells[26],re.I)
                searchable=html.unescape(title.group(1) if title else "")+" "+cells[13]+" "+cells[14]
                matches=[ticker for ticker,pattern in PATTERNS.items() if pattern.search(searchable)]
                if not matches:continue
                seen=cells[1]
                if not re.fullmatch(r"\d{14}",seen):continue
                normalized=normalize({"url":cells[4],"seendate":seen[:8]+"T"+seen[8:]+"Z","language":lang},cutoff,lang)
                if normalized:
                    for ticker in matches:out[ticker].append(normalized)
    return out

def collect_bulk(fetch=download,clock=now,prior=None):
    started=clock()
    groups=[]
    for lang,filename in FEEDS.items():
        status="ok"; error=None; batch=None
        try:
            endpoint,size,md5=manifest(fetch(BASE+filename,50_000),lang)
            batch=re.search(r"\d{14}",endpoint).group()
            b=fetch(endpoint,25_000_000)
            if len(b)!=size or hashlib.md5(b).hexdigest()!=md5:raise ValueError("archive checksum mismatch")
            results=parse_archive(b,lang,clock())
        except (OSError,ValueError,TypeError,UnicodeError,zipfile.BadZipFile) as e:
            from urllib.error import HTTPError
            status="unavailable";error=f"HTTP {e.code}" if isinstance(e,HTTPError) else type(e).__name__
            results={ticker:[] for ticker in SYMBOLS}
        for ticker in SYMBOLS:
            old=previous_rows(prior or {},ticker,lang,clock())
            rows={a["id"]:a for a in old if dt.datetime.fromisoformat(a["seen_at"])>=clock()-dt.timedelta(hours=24)}
            rows.update({a["id"]:a for a in results[ticker]})
            articles=sorted(rows.values(),key=lambda a:a["seen_at"],reverse=True)[:LIMIT]
            state="stale" if status!="ok" and articles else status
            groups.append({"ticker":ticker,"language":lang,"status":state,"error":error,"batch_id":batch,"observed_count":len(articles),"domain_count":len({a["domain"] for a in articles}),"articles":articles})
    return validate({"schema":"signalboard-live-v1","source":"GDELT Project GKG 2.1","source_url":"https://www.gdeltproject.org/","attempted_at":iso(started),"window_hours":24,"max_records_per_feed":LIMIT,"feeds":groups,"scope":"Latest available English and translingual GKG batches; rolling 24h observed sample, not comprehensive; matching GKG organization or title; observation time, no sentiment or price predictions."})

if __name__=="__main__":
    import argparse
    p=argparse.ArgumentParser();p.add_argument("--out",type=Path,default=Path("live.json"));a=p.parse_args()
    try:prior=get_json(OLD)
    except (OSError,ValueError,TypeError):prior={}
    d=collect_bulk(prior=prior)
    a.out.parent.mkdir(parents=True,exist_ok=True)
    tmp=a.out.with_suffix(".tmp");tmp.write_text(json.dumps(d,ensure_ascii=False,allow_nan=False),encoding="utf-8");os.replace(tmp,a.out)
    print(json.dumps([{k:v for k,v in f.items() if k!="articles"} for f in d["feeds"]],ensure_ascii=False))
