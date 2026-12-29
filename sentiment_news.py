"""Sprint 09: financial headline sentiment for the GDELT observation sample.
Input: GKG PAGE_TITLE in memory only; no publisher scraping or title publication.
Noncommercial academic research only. No model weights distributed.
"""
import argparse
import datetime as dt
import html
import io
import json
import math
import os
import re
import zipfile
from pathlib import Path
from unittest import mock
import bulk_news as bulk
import window_news as window

MODELS = {'English': 'ProsusAI/finbert', 'Korean': 'snunlp/KR-FinBert-SC'}
LABELS = ('positive', 'neutral', 'negative')
SCHEMA = 'signalboard-sentiment-v1'
OLD = bulk.OLD.rsplit('/', 1)[0] + '/sentiment.json'
TITLE = re.compile(r'<PAGE_TITLE>(.*?)</PAGE_TITLE>', re.I)
HANGUL = re.compile(r'[가-힣]')


def extract_title(extras, lang):
    m = TITLE.search(extras)
    if not m:
        return None
    text = ' '.join(html.unescape(m.group(1)).split())[:512]
    if len(text) < 8:
        return None
    # Korean GKG records may contain translated titles: never send those to KR-FinBERT.
    if lang == 'Korean' and len(HANGUL.findall(text)) < 3:
        return None
    if lang == 'English' and (HANGUL.search(text) or len(re.findall(r'[A-Za-z]', text)) < 5):
        return None
    return text


def collect_with_titles(prior):
    titles = {}
    def capture(blob, lang, cutoff):
        rows = bulk.parse_archive(blob, lang, cutoff)
        ids = {r['id'] for records in rows.values() for r in records}
        if not ids:
            return rows
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            files = [x for x in z.infolist() if not x.is_dir() and x.filename.lower().endswith('.csv')]
            with z.open(files[0]) as stream:
                for line in stream:
                    cells = line.decode('utf-8', errors='replace').rstrip('\r\n').split('\t')
                    if len(cells) < 27 or cells[2] != '1':
                        continue
                    seen = cells[1]
                    if not re.fullmatch(r'\d{14}', seen):
                        continue
                    row = bulk.normalize({'url': cells[4], 'seendate': seen[:8]+'T'+seen[8:]+'Z', 'language':lang}, cutoff, lang)
                    if row and row['id'] in ids:
                        title = extract_title(cells[26], lang)
                        if title:
                            titles[(lang, row['id'])] = title
        return rows
    # Use Sprint 08's existing bounded collection, validation, dedup and fallback.
    with mock.patch.object(window, 'parse_archive', capture):
        live = window.collect_window(prior=prior)
    return live, titles


def get_prior(url):
    try:
        return bulk.get_json(url)
    except (OSError, ValueError, TypeError):
        return {}


def prediction(probabilities, model, revision):
    p = {k: float(probabilities[k]) for k in LABELS}
    if not all(math.isfinite(v) and 0 <= v <= 1 for v in p.values()) or abs(sum(p.values())-1) > 0.001:
        raise ValueError('invalid probabilities')
    label = max(LABELS, key=p.get)
    return {'status':'scored', 'model': model, 'revision': revision, 'label':label,
            'confidence':round(p[label],6),'score':round(p['positive']-p['negative'],6),
            'probabilities':{k:round(v,6) for k,v in p.items()}}


def infer(lang, texts):
    import torch
    from transformers import AutoTokenizer, AutoModelForSequenceClassification
    torch.set_num_threads(2)
    model_id = MODELS[lang]
    tokenizer = AutoTokenizer.from_pretrained(model_id, trust_remote_code=False)
    model = AutoModelForSequenceClassification.from_pretrained(model_id, trust_remote_code=False, weights_only=True)
    model.eval()
    labels = {int(i):str(label).lower() for i,label in model.config.id2label.items()}
    if set(labels.values()) != set(LABELS) or set(labels) != {0,1,2}:
        raise ValueError('unexpected model label mapping')
    revision = str(getattr(model.config, '_commit_hash', None) or 'unreported')
    output = []
    with torch.inference_mode():
        for i in range(0,len(texts),16):
            inputs = tokenizer(texts[i:i+16], return_tensors='pt', padding=True, truncation=True, max_length=128)
            probs = torch.softmax(model(**inputs).logits, dim=-1).cpu().tolist()
            output.extend(prediction({labels[j]:v for j,v in enumerate(row)},model_id,revision) for row in probs)
    return output


def reuse(prior):
    out = {}
    if prior.get('schema') != SCHEMA:
        return out
    for r in prior.get('articles',[])[:160]:
        try:
            lang, key = r['language'],r['id']
            if r['status'] != 'scored' or r['model'] != MODELS[lang] or not re.fullmatch(r'[0-9a-f]{24}',key):
                continue
            out[(lang,key)] = prediction(r['probabilities'],r['model'],str(r['revision'])[:80])
        except (KeyError,ValueError,TypeError):
            continue
    return out


def analyze(live,titles,prior,runner=infer):
    active = {(f['language'],a['id']) for f in live['feeds'] for a in f['articles']}
    old = reuse(prior)
    results = {k:old[k] for k in active if k in old and k not in titles}
    states = {}
    for lang in MODELS:
        keys = sorted(k for k in active if k[0]==lang and k in titles)
        # Reuse scores when the article ID persists and no new title is available.
        try:
            predictions = runner(lang,[titles[k] for k in keys]) if keys else []
            if len(predictions) != len(keys):
                raise ValueError('unexpected prediction count')
            for k,p in zip(keys,predictions):
                results[k]=p
            states[lang]={'model':MODELS[lang],'status':'ok' if keys else 'no_new_titles','new_scored':len(keys)}
        except Exception as error:
            # Do not substitute another model, invent scores, or log article text.
            states[lang]={'model':MODELS[lang],'status':'unavailable','new_scored':0,'error':type(error).__name__}
            for key in keys:
                if key in old:
                    results[key]=old[key]
    articles=[]
    for lang,key in sorted(active):
        rec=results.get((lang,key),{'status':'model_unavailable' if (lang,key) in titles else 'no_title','model':MODELS[lang]})
        articles.append({'id':key,'language':lang,**rec})
    scored=sum(r['status']=='scored' for r in articles)
    return {'schema':SCHEMA,'attempted_at':live['attempted_at'],'source':'GDELT GKG PAGE_TITLE','source_url':live['source_url'],
            'input_scope':'headline only; not article body or entity-specific prediction','models':states,
            'observed_count':len(articles),'scored_count':scored,'articles':articles}


def write_json(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data,ensure_ascii=False,allow_nan=False),encoding='utf-8')
    os.replace(tmp,path)


def selftest():
    import unittest
    class Tests(unittest.TestCase):
        def test_korean(self):
            self.assertEqual(extract_title('<PAGE_TITLE>&#49340;&#49457;&#51204;&#51088; 실적 개선 전망</PAGE_TITLE>','Korean'),'삼성전자 실적 개선 전망')
            self.assertIsNone(extract_title('<PAGE_TITLE>Samsung expected profits</PAGE_TITLE>','Korean'))
        def test_english(self):
            self.assertEqual(extract_title('<PAGE_TITLE>Nvidia &amp; partners grow</PAGE_TITLE>','English'),'Nvidia & partners grow')
            self.assertIsNone(extract_title('missing','English'))
        def test_probability(self):
            r=prediction({'positive':.7,'negative':.1,'neutral':.2},MODELS['English'],'test')
            self.assertEqual(r['score'],.6); self.assertEqual(r['label'],'positive')
            with self.assertRaises(ValueError):prediction({'positive':1,'negative':1,'neutral':0},'x','x')
        def test_failure_and_reuse(self):
            key='a'*24
            live={'attempted_at':'2026-12-29T00:00:00+00:00','source_url':'https://www.gdeltproject.org/', 'feeds':[{'language':'English','articles':[{'id':key}]}]}
            titles={('English',key):'Nvidia profits grow'}
            def fake(lang,texts):return [prediction({'positive':.7,'negative':.1,'neutral':.2},MODELS[lang],'test') for _ in texts]
            def broken(lang,texts):raise RuntimeError('not available')
            d=analyze(live,titles,{},fake)
            self.assertEqual(d['scored_count'],1);self.assertNotIn('Nvidia profits grow',json.dumps(d))
            self.assertEqual(analyze(live,{},d,broken)['scored_count'],1)
            self.assertEqual(analyze(live,titles,{},broken)['articles'][0]['status'],'model_unavailable')
            self.assertEqual(analyze(live,{}, {},fake)['articles'][0]['status'],'no_title')
    suite=unittest.defaultTestLoader.loadTestsFromTestCase(Tests)
    if not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful():raise SystemExit(1)


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--out',type=Path,default=Path('site'));p.add_argument('--self-test',action='store_true')
    a=p.parse_args()
    if a.self_test:return selftest()
    prior=get_prior(bulk.OLD)
    # First Sprint09 execution reprocesses the bounded three-hour sample for titles.
    s_prior=get_prior(OLD)
    if (s_prior.get('schema')!=SCHEMA or
        any(m.get('status')=='unavailable' for m in s_prior.get('models',{}).values()) or
        (s_prior.get('observed_count',0)>0 and not s_prior.get('scored_count',0))):
        prior.pop('scope_id',None)
    live,titles=collect_with_titles(prior)
    sentiment=analyze(live,titles,s_prior)
    write_json(a.out/'live.json',live);write_json(a.out/'sentiment.json',sentiment)
    print(json.dumps({k:v for k,v in sentiment.items() if k!='articles'},ensure_ascii=False))

if __name__=='__main__':main()
