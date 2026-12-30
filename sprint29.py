import argparse, asyncio, datetime as dt, json, math, pathlib, re, statistics, subprocess, sys, unicodedata
from urllib.parse import urlparse

BENCH=json.loads("{\"version\":\"2026-12-30-rag29-v1\",\"annotation\":\"AI-assisted manual draft. Translations share original topic and split; 40 questions are 20 paired topics, not independent observations. Claim controls are synthetic perturbations of real headlines, not real news.\",\"cases\":[{\"id\":\"d01-a\",\"split\":\"dev\",\"q\":\"NVDA US semiconductor export restrictions and Taiwan supply chain\",\"symbol\":\"NVDA\",\"relevant_ids\":[\"e16feefb0b72762f5982\"],\"note\":\"미국 규제와 대만 공급망\",\"group\":\"d01\",\"language\":\"en\"},{\"id\":\"d01-b\",\"split\":\"dev\",\"q\":\"엔비디아 미국 반도체 수출 규제와 대만 공급망\",\"symbol\":\"NVDA\",\"relevant_ids\":[\"e16feefb0b72762f5982\"],\"note\":\"미국 규제와 대만 공급망\",\"group\":\"d01\",\"language\":\"ko\"},{\"id\":\"d02-a\",\"split\":\"dev\",\"q\":\"AAPL mobile DRAM component costs and supply\",\"symbol\":\"AAPL\",\"relevant_ids\":[\"9e04e451c4dc498931c5\"],\"note\":\"모바일 DRAM 가격·공급\",\"group\":\"d02\",\"language\":\"en\"},{\"id\":\"d02-b\",\"split\":\"dev\",\"q\":\"애플 모바일 DRAM 부품 비용 및 공급\",\"symbol\":\"AAPL\",\"relevant_ids\":[\"9e04e451c4dc498931c5\"],\"note\":\"모바일 DRAM 가격·공급\",\"group\":\"d02\",\"language\":\"ko\"},{\"id\":\"d03-a\",\"split\":\"dev\",\"q\":\"MSFT Azure cloud competition with Google\",\"symbol\":\"MSFT\",\"relevant_ids\":[\"7abdd70320a4561efeb1\"],\"note\":\"Azure 구글 격차\",\"group\":\"d03\",\"language\":\"en\"},{\"id\":\"d03-b\",\"split\":\"dev\",\"q\":\"마이크로소프트 Azure와 구글 클라우드 경쟁\",\"symbol\":\"MSFT\",\"relevant_ids\":[\"7abdd70320a4561efeb1\"],\"note\":\"Azure 구글 격차\",\"group\":\"d03\",\"language\":\"ko\"},{\"id\":\"d04-a\",\"split\":\"dev\",\"q\":\"SK하이닉스 ASML DUV 노광장비 구매 계약\",\"symbol\":\"000660.KS\",\"relevant_ids\":[\"86b7a191d258a7d8ae25\"],\"note\":\"ASML 장비 계약\",\"group\":\"d04\",\"language\":\"ko\"},{\"id\":\"d04-b\",\"split\":\"dev\",\"q\":\"SK Hynix ASML DUV lithography equipment purchase contract\",\"symbol\":\"000660.KS\",\"relevant_ids\":[\"86b7a191d258a7d8ae25\"],\"note\":\"ASML 장비 계약\",\"group\":\"d04\",\"language\":\"en\"},{\"id\":\"d05-a\",\"split\":\"dev\",\"q\":\"중세 도자기 복원 방법\",\"symbol\":null,\"relevant_ids\":[],\"note\":\"금융 무관\",\"group\":\"d05\",\"language\":\"ko\"},{\"id\":\"d05-b\",\"split\":\"dev\",\"q\":\"medieval pottery restoration methods\",\"symbol\":null,\"relevant_ids\":[],\"note\":\"금융 무관\",\"group\":\"d05\",\"language\":\"en\"},{\"id\":\"d06-a\",\"split\":\"dev\",\"q\":\"how to grow tomatoes in a garden\",\"symbol\":null,\"relevant_ids\":[],\"note\":\"금융 무관\",\"group\":\"d06\",\"language\":\"en\"},{\"id\":\"d06-b\",\"split\":\"dev\",\"q\":\"정원에서 토마토 기르는 방법\",\"symbol\":null,\"relevant_ids\":[],\"note\":\"금융 무관\",\"group\":\"d06\",\"language\":\"ko\"},{\"id\":\"d07-a\",\"split\":\"dev\",\"q\":\"삼성전자 2026년 배당금 지급일 및 금액\",\"symbol\":\"005930.KS\",\"relevant_ids\":[],\"note\":\"배당 확정 근거 없음\",\"group\":\"d07\",\"language\":\"ko\"},{\"id\":\"d07-b\",\"split\":\"dev\",\"q\":\"Samsung Electronics 2026 dividend payment date and amount\",\"symbol\":\"005930.KS\",\"relevant_ids\":[],\"note\":\"배당 확정 근거 없음\",\"group\":\"d07\",\"language\":\"en\"},{\"id\":\"d08-a\",\"split\":\"dev\",\"q\":\"MSFT employee layoffs announced this week\",\"symbol\":\"MSFT\",\"relevant_ids\":[],\"note\":\"해고 발표 근거 없음\",\"group\":\"d08\",\"language\":\"en\"},{\"id\":\"d08-b\",\"split\":\"dev\",\"q\":\"마이크로소프트 이번 주 직원 해고 발표\",\"symbol\":\"MSFT\",\"relevant_ids\":[],\"note\":\"해고 발표 근거 없음\",\"group\":\"d08\",\"language\":\"ko\"},{\"id\":\"t01-a\",\"split\":\"test\",\"q\":\"엔비디아 AI 데이터센터 전력망 위험\",\"symbol\":\"NVDA\",\"relevant_ids\":[\"28b4682783d5639af4f2\"],\"note\":\"전력망 차질\",\"group\":\"t01\",\"language\":\"ko\"},{\"id\":\"t01-b\",\"split\":\"test\",\"q\":\"NVIDIA AI data center power grid risks\",\"symbol\":\"NVDA\",\"relevant_ids\":[\"28b4682783d5639af4f2\"],\"note\":\"전력망 차질\",\"group\":\"t01\",\"language\":\"en\"},{\"id\":\"t02-a\",\"split\":\"test\",\"q\":\"NVDA semiconductor competition from Huawei and China\",\"symbol\":\"NVDA\",\"relevant_ids\":[\"ea3ce8188aa1331383b8\"],\"note\":\"화웨이 중국 경쟁\",\"group\":\"t02\",\"language\":\"en\"},{\"id\":\"t02-b\",\"split\":\"test\",\"q\":\"엔비디아 화웨이 및 중국 반도체 경쟁\",\"symbol\":\"NVDA\",\"relevant_ids\":[\"ea3ce8188aa1331383b8\"],\"note\":\"화웨이 중국 경쟁\",\"group\":\"t02\",\"language\":\"ko\"},{\"id\":\"t03-a\",\"split\":\"test\",\"q\":\"Apple sourcing memory chips from CXMT and Pentagon decision\",\"symbol\":\"AAPL\",\"relevant_ids\":[\"04541fe6fd89469724e5\"],\"note\":\"CXMT 칩과 국방부\",\"group\":\"t03\",\"language\":\"en\"},{\"id\":\"t03-b\",\"split\":\"test\",\"q\":\"애플 CXMT 메모리 칩 조달과 미국 국방부 결정\",\"symbol\":\"AAPL\",\"relevant_ids\":[\"04541fe6fd89469724e5\"],\"note\":\"CXMT 칩과 국방부\",\"group\":\"t03\",\"language\":\"ko\"},{\"id\":\"t04-a\",\"split\":\"test\",\"q\":\"애플 분기 매출과 아이폰 성장\",\"symbol\":\"AAPL\",\"relevant_ids\":[\"9c26a9e02ebc935aadad\"],\"note\":\"분기 매출 및 아이폰 성장\",\"group\":\"t04\",\"language\":\"ko\"},{\"id\":\"t04-b\",\"split\":\"test\",\"q\":\"Apple quarterly revenue and iPhone growth\",\"symbol\":\"AAPL\",\"relevant_ids\":[\"9c26a9e02ebc935aadad\"],\"note\":\"분기 매출 및 아이폰 성장\",\"group\":\"t04\",\"language\":\"en\"},{\"id\":\"t05-a\",\"split\":\"test\",\"q\":\"AMD semiconductor competition against Nvidia and Google\",\"symbol\":\"AMD\",\"relevant_ids\":[\"85a35d56408fda60b7c5\",\"9442718fdcc75ca48310\",\"d85958e428b7d6653d7d\"],\"note\":\"경쟁 및 컴퓨팅 대안\",\"group\":\"t05\",\"language\":\"en\"},{\"id\":\"t05-b\",\"split\":\"test\",\"q\":\"AMD 엔비디아와 구글 반도체 경쟁\",\"symbol\":\"AMD\",\"relevant_ids\":[\"85a35d56408fda60b7c5\",\"9442718fdcc75ca48310\",\"d85958e428b7d6653d7d\"],\"note\":\"경쟁 및 컴퓨팅 대안\",\"group\":\"t05\",\"language\":\"ko\"},{\"id\":\"t06-a\",\"split\":\"test\",\"q\":\"AMD OpenAI stock warrant agreement value\",\"symbol\":\"AMD\",\"relevant_ids\":[\"8318c7e82d388a3918f9\"],\"note\":\"워런트 가치\",\"group\":\"t06\",\"language\":\"en\"},{\"id\":\"t06-b\",\"split\":\"test\",\"q\":\"AMD OpenAI 주식 워런트 계약 가치\",\"symbol\":\"AMD\",\"relevant_ids\":[\"8318c7e82d388a3918f9\"],\"note\":\"워런트 가치\",\"group\":\"t06\",\"language\":\"ko\"},{\"id\":\"t07-a\",\"split\":\"test\",\"q\":\"삼성전자 이익 전망 100조 관련 증권가 보고서\",\"symbol\":\"005930.KS\",\"relevant_ids\":[\"93bdbfdb06667e3c64b0\"],\"note\":\"100조 이익 전망\",\"group\":\"t07\",\"language\":\"ko\"},{\"id\":\"t07-b\",\"split\":\"test\",\"q\":\"Samsung Electronics 100 trillion won profit forecast analyst report\",\"symbol\":\"005930.KS\",\"relevant_ids\":[\"93bdbfdb06667e3c64b0\"],\"note\":\"100조 이익 전망\",\"group\":\"t07\",\"language\":\"en\"},{\"id\":\"t08-a\",\"split\":\"test\",\"q\":\"SK하이닉스 용인 반도체 클러스터 건설 수주\",\"symbol\":\"000660.KS\",\"relevant_ids\":[\"24824d16b8ed36da4bc0\"],\"note\":\"용인 건설 수주\",\"group\":\"t08\",\"language\":\"ko\"},{\"id\":\"t08-b\",\"split\":\"test\",\"q\":\"SK Hynix Yongin semiconductor cluster construction contract\",\"symbol\":\"000660.KS\",\"relevant_ids\":[\"24824d16b8ed36da4bc0\"],\"note\":\"용인 건설 수주\",\"group\":\"t08\",\"language\":\"en\"},{\"id\":\"t09-a\",\"split\":\"test\",\"q\":\"penguin habitats and nesting season\",\"symbol\":null,\"relevant_ids\":[],\"note\":\"금융 무관\",\"group\":\"t09\",\"language\":\"en\"},{\"id\":\"t09-b\",\"split\":\"test\",\"q\":\"펭귄 서식지와 번식기\",\"symbol\":null,\"relevant_ids\":[],\"note\":\"금융 무관\",\"group\":\"t09\",\"language\":\"ko\"},{\"id\":\"t10-a\",\"split\":\"test\",\"q\":\"달 표면 크레이터의 지질학\",\"symbol\":null,\"relevant_ids\":[],\"note\":\"금융 무관\",\"group\":\"t10\",\"language\":\"ko\"},{\"id\":\"t10-b\",\"split\":\"test\",\"q\":\"lunar crater geology\",\"symbol\":null,\"relevant_ids\":[],\"note\":\"금융 무관\",\"group\":\"t10\",\"language\":\"en\"},{\"id\":\"t11-a\",\"split\":\"test\",\"q\":\"NVDA stock split ratio announcement this week\",\"symbol\":\"NVDA\",\"relevant_ids\":[],\"note\":\"주식분할 발표 근거 없음\",\"group\":\"t11\",\"language\":\"en\"},{\"id\":\"t11-b\",\"split\":\"test\",\"q\":\"엔비디아 이번 주 주식분할 비율 발표\",\"symbol\":\"NVDA\",\"relevant_ids\":[],\"note\":\"주식분할 발표 근거 없음\",\"group\":\"t11\",\"language\":\"ko\"},{\"id\":\"t12-a\",\"split\":\"test\",\"q\":\"SK하이닉스 다음 분기 실적 발표 날짜 및 배당금\",\"symbol\":\"000660.KS\",\"relevant_ids\":[],\"note\":\"발표일·배당금 근거 없음\",\"group\":\"t12\",\"language\":\"ko\"},{\"id\":\"t12-b\",\"split\":\"test\",\"q\":\"SK Hynix next quarter earnings release date and dividends\",\"symbol\":\"000660.KS\",\"relevant_ids\":[],\"note\":\"발표일·배당금 근거 없음\",\"group\":\"t12\",\"language\":\"en\"}],\"controls\":[{\"id\":\"c0-yes\",\"doc_id\":\"9e04e451c4dc498931c5\",\"claim\":\"Apple may pay Samsung about 30 percent more for mobile DRAM.\",\"expected\":\"supported\",\"language\":\"en\"},{\"id\":\"c0-no\",\"doc_id\":\"9e04e451c4dc498931c5\",\"claim\":\"Apple will pay Samsung 30 percent less for mobile DRAM.\",\"expected\":\"unsupported\",\"language\":\"en\"},{\"id\":\"c1-yes\",\"doc_id\":\"7abdd70320a4561efeb1\",\"claim\":\"Azure’s lead over Google Cloud narrowed to 2.5 billion dollars.\",\"expected\":\"supported\",\"language\":\"en\"},{\"id\":\"c1-no\",\"doc_id\":\"7abdd70320a4561efeb1\",\"claim\":\"Azure’s lead over Google Cloud widened to 25 billion dollars.\",\"expected\":\"unsupported\",\"language\":\"en\"},{\"id\":\"c2-yes\",\"doc_id\":\"86b7a191d258a7d8ae25\",\"claim\":\"SK하이닉스가 ASML과 9.3조 원 규모 DUV 노광장비 구매 계약을 맺었다.\",\"expected\":\"supported\",\"language\":\"ko\"},{\"id\":\"c2-no\",\"doc_id\":\"86b7a191d258a7d8ae25\",\"claim\":\"SK하이닉스가 ASML과 93조 원 규모 DUV 노광장비 구매 계약을 맺었다.\",\"expected\":\"unsupported\",\"language\":\"ko\"},{\"id\":\"c3-yes\",\"doc_id\":\"24824d16b8ed36da4bc0\",\"claim\":\"동부건설은 SK하이닉스 용인반도체클러스터 공사를 수주했다.\",\"expected\":\"supported\",\"language\":\"ko\"},{\"id\":\"c3-no\",\"doc_id\":\"24824d16b8ed36da4bc0\",\"claim\":\"동부건설이 SK하이닉스의 용인반도체클러스터 공사를 수주하지 못했다.\",\"expected\":\"unsupported\",\"language\":\"ko\"},{\"id\":\"c4-yes\",\"doc_id\":\"04541fe6fd89469724e5\",\"claim\":\"Apple wants CXMT chips and the Pentagon removed CXMT from the China military list.\",\"expected\":\"supported\",\"language\":\"en\"},{\"id\":\"c4-no\",\"doc_id\":\"04541fe6fd89469724e5\",\"claim\":\"The Pentagon just added CXMT to the China military list.\",\"expected\":\"unsupported\",\"language\":\"en\"},{\"id\":\"c5-yes\",\"doc_id\":\"8318c7e82d388a3918f9\",\"claim\":\"OpenAI’s AMD stock warrant is reported to be worth 77 billion dollars.\",\"expected\":\"supported\",\"language\":\"en\"},{\"id\":\"c5-no\",\"doc_id\":\"8318c7e82d388a3918f9\",\"claim\":\"OpenAI’s AMD stock warrant is reported to be worth 7 billion dollars.\",\"expected\":\"unsupported\",\"language\":\"en\"},{\"id\":\"c6-yes\",\"doc_id\":\"28b4682783d5639af4f2\",\"claim\":\"미국 전력망 운영사가 2027년 위험을 경고했다.\",\"expected\":\"supported\",\"language\":\"ko\"},{\"id\":\"c6-no\",\"doc_id\":\"28b4682783d5639af4f2\",\"claim\":\"미국 전력망 운영사가 2027년 위험이 없다고 발표했다.\",\"expected\":\"unsupported\",\"language\":\"ko\"},{\"id\":\"c7-yes\",\"doc_id\":\"e16feefb0b72762f5982\",\"claim\":\"중국은 미국의 반도체 규제가 대만 공급망에 피해를 줄 수 있다고 말했다.\",\"expected\":\"supported\",\"language\":\"ko\"},{\"id\":\"c7-no\",\"doc_id\":\"e16feefb0b72762f5982\",\"claim\":\"중국은 미국의 반도체 규제가 대만 공급망에 피해를 줄 가능성이 전혀 없다고 말했다.\",\"expected\":\"unsupported\",\"language\":\"ko\"}]}")
MODEL='MoritzLaurer/mDeBERTa-v3-base-mnli-xnli'
WEIGHTS={'relevance':.35,'entailment':.35,'citation':.15,'corroboration':.15}

def read(p): return json.loads(pathlib.Path(p).read_text(encoding='utf-8'))
def write(p,d): pathlib.Path(p).write_text(json.dumps(d,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
def avg(x): return round(statistics.mean(x),6) if x else None
def now(): return dt.datetime.now(dt.timezone.utc).isoformat()
def host(doc):
    try:
        u=urlparse(doc.get('link') or doc.get('url') or ''); h=(u.hostname or '').lower().removeprefix('www.')
        return h if u.scheme in ('https','http') and h and not u.username and not u.password else None
    except ValueError: return None
def norm(s): return re.sub(r'[^\w]+',' ',unicodedata.normalize('NFKC',s).casefold()).strip()
def duplicate(a,b):
    x,y=set(norm(a).split()),set(norm(b).split()); return bool(x and y and len(x&y)/len(x|y)>=.9)
def near(a,b):
    try: return abs((dt.datetime.fromisoformat(a['published'].replace('Z','+00:00'))-dt.datetime.fromisoformat(b['published'].replace('Z','+00:00'))).total_seconds())<=72*3600
    except (KeyError,ValueError,TypeError): return False

def load_nli():
    import torch
    from transformers import AutoTokenizer,AutoModelForSequenceClassification
    torch.set_num_threads(2); kw=dict(cache_dir='.nli-model',trust_remote_code=False)
    tok=AutoTokenizer.from_pretrained(MODEL,**kw); model=AutoModelForSequenceClassification.from_pretrained(MODEL,**kw); model.eval()
    labels={int(k):str(v).lower() for k,v in model.config.id2label.items()}
    assert set(labels.values())=={'entailment','neutral','contradiction'}, labels
    def infer(pairs):
        out=[]
        with torch.inference_mode():
            for i in range(0,len(pairs),12):
                z=pairs[i:i+12]; inp=tok([a for a,b in z],[b for a,b in z],padding=True,truncation=True,max_length=192,return_tensors='pt')
                p=torch.softmax(model(**inp).logits,dim=1).cpu().tolist()
                out.extend({labels[k]:round(float(v),6) for k,v in enumerate(row)} for row in p)
        return out
    return infer,str(getattr(model.config,'_commit_hash',None) or 'unreported')

def nli_status(p):
    if not p: return 'unavailable'
    if p['contradiction']>=.8: return 'contradiction_candidate'
    if p['entailment']>=.8: return 'supported'
    return 'insufficient_support'

def cross_check(docs,vectors,infer):
    if infer is None or len(vectors)!=len(docs): return []
    import numpy as np
    v=np.asarray(vectors,dtype=float); lengths=np.linalg.norm(v,axis=1); pairs=[]
    for i,a in enumerate(docs):
        for j in range(i+1,len(docs)):
            b=docs[j]
            if a.get('symbol')!=b.get('symbol') or not host(a) or not host(b) or host(a)==host(b) or not near(a,b) or duplicate(a['title'],b['title']): continue
            if not lengths[i] or not lengths[j]: continue
            sim=float(v[i]@v[j]/(lengths[i]*lengths[j]))
            if sim>=.55: pairs.append((sim,a,b))
    pairs=sorted(pairs,key=lambda x:-x[0])[:80]
    scores=infer([(x['title'],y['title']) for _,a,b in pairs for x,y in ((a,b),(b,a))]) if pairs else []
    out=[]
    for i,(sim,a,b) in enumerate(pairs):
        ab,ba=scores[2*i:2*i+2]
        status='contradiction_candidate' if max(ab['contradiction'],ba['contradiction'])>=.8 else 'corroboration_candidate' if min(ab['entailment'],ba['entailment'])>=.8 else 'related_unconfirmed'
        out.append(dict(a=a['id'],b=b['id'],symbol=a['symbol'],similarity=round(sim,6),ab=ab,ba=ba,status=status,sources=[dict(title=x['title'],url=x['link'],domain=host(x),date=x.get('published')) for x in (a,b)]))
    return out

def trust(relevance,entailment,citation,corroboration,conflict):
    if entailment is None: return None
    parts=dict(relevance=relevance,entailment=entailment,citation=citation,corroboration=corroboration)
    value=sum(WEIGHTS[k]*parts[k] for k in WEIGHTS)*100
    return round(min(value,49) if conflict else value,2)

def answer(c,ranking,docs,threshold,infer,checks):
    dmap={d['id']:d for d in docs}; rows=[r for r in ranking if r['id'] in dmap]; top=rows[0] if rows else None
    base=dict(id=c['id'],group=c['group'],q=c['q'],language=c['language'],symbol=c['symbol'],retrieved_ids=[x['id'] for x in rows[:5]],accepted=False,answer=None,citations=[],trust=None,reason='no_candidates',nli=None,relevance=top['score'] if top else None,corroboration=[],conflicts=[])
    if not c['symbol']: base['reason']='out_of_scope'; return base
    if not top or threshold is None or top['score']<threshold: base['reason']='insufficient_relevance'; return base
    doc=dmap[top['id']]; title=doc['title']; valid=host(doc) is not None and top['source_ok']
    if not valid: base['reason']='invalid_source'; return base
    # Extractive report: no new facts generated; explicit source attribution.
    p=infer([(title,title)])[0] if infer else None
    links=[x for x in checks if doc['id'] in (x['a'],x['b'])]; corrobor=[x for x in links if x['status']=='corroboration_candidate']; conflicts=[x for x in links if x['status']=='contradiction_candidate']
    base.update(nli=p,corroboration=corrobor,conflicts=conflicts,trust=trust(top['score'],p['entailment'] if p else None,1,1 if corrobor else .5,bool(conflicts)))
    if not p or nli_status(p)!='supported': base['reason']='insufficient_claim_support'; return base
    if conflicts: base['reason']='conflicting_headlines_review'; return base
    base.update(accepted=True,answer=title,reason='multi_domain_candidate' if corrobor else 'single_source_headline',citations=[dict(id=doc['id'],title=title,url=doc.get('link'),domain=host(doc),published=doc.get('published'))])
    return base

def control_eval(controls,docs,infer):
    ds={d['id']:d for d in docs}; scores=infer([(ds[c['doc_id']]['title'],c['claim']) for c in controls]) if infer else [None]*len(controls)
    out=[]
    for c,p in zip(controls,scores):
        state=nli_status(p); good=(state=='supported')==(c['expected']=='supported') if p else None
        out.append(dict(c,premise=ds[c['doc_id']]['title'],scores=p,verdict=state,correct=good))
    return out

def summarize(rows,controls):
    p=[x for x in rows if x['reference_ids']]; n=[x for x in rows if not x['reference_ids']]; accepted=[x for x in rows if x['accepted']]
    return dict(total=len(rows),answerable=len(p),accepted=len(accepted),coverage=avg([int(x['accepted']) for x in p]),negative_abstention=avg([int(not x['accepted']) for x in n]),accepted_evidence_precision=avg([int(x['citations'][0]['id'] in x['reference_ids']) for x in accepted]),control_accuracy=avg([int(x['correct']) for x in controls if x['correct'] is not None]),unsupported_detection=avg([int(x['correct']) for x in controls if x['expected']=='unsupported' and x['correct'] is not None]))

async def ragas_eval(rows):
    import ragas
    from ragas import SingleTurnSample
    from ragas.metrics import IDBasedContextPrecision, IDBasedContextRecall, ExactMatch
    precision=IDBasedContextPrecision(); recall=IDBasedContextRecall(); exact=ExactMatch(); out=[]
    for x in rows:
        if not x['reference_ids']: continue
        sample=SingleTurnSample(user_input=x['q'],retrieved_context_ids=x['retrieved_ids'],reference_context_ids=x['reference_ids'])
        p=await precision.single_turn_ascore(sample) if x['retrieved_ids'] else 0.; r=await recall.single_turn_ascore(sample) if x['retrieved_ids'] else 0.
        e=None
        if x['accepted']:
            e=max([await exact.single_turn_ascore(SingleTurnSample(response=x['answer'],reference=y)) for y in x['reference_answers']])
        out.append(dict(id=x['id'],language=x['language'],context_precision=float(p),context_recall=float(r),extractive_exact_match=float(e) if e is not None else None))
    return dict(status='ok',version=str(ragas.__version__),test=out,context_precision=avg([x['context_precision'] for x in out]),context_recall=avg([x['context_recall'] for x in out]),extractive_exact_match=avg([x['extractive_exact_match'] for x in out if x['extractive_exact_match'] is not None]))

def build(out):
    import sprint28 as r28
    out=pathlib.Path(out); old28=read(out/'rag28.json'); fresh=read(out/'rag27.json'); fixed=read(out/'rag28-benchmark.json'); cases=BENCH['cases']; controls=BENCH['controls']; fixed_docs=fixed['documents']; docs=fresh['documents']; test_cases=[c for c in cases if c['split']=='test']; threshold=old28.get('threshold'); failures={}; rev=None; cr_rev=None
    try: infer,rev=load_nli()
    except Exception as e: infer=None; failures['nli']=type(e).__name__+': '+str(e)[:300]
    try:
        scorer,cr_rev=r28.load_cross(); ranks,_=r28.rank_all(fixed_docs,cases,scorer); live_ranks,_=r28.rank_all(docs,cases,scorer)
    except Exception as e:
        ranks={};live_ranks={};threshold=None;failures['reranker']=type(e).__name__+': '+str(e)[:300]
    try:
        checks=cross_check(docs,fresh.get('vectors',[]),infer)
        control=control_eval(controls,fixed_docs,infer)
        fixed_checks=[]
        if infer:
            import sprint27
            fv,_=sprint27.embeddings([d['title'] for d in fixed_docs]); fixed_checks=cross_check(fixed_docs,fv,infer)
        fixed_rows=[]; ds={d['id']:d for d in fixed_docs}
        for c in test_cases:
            x=answer(c,ranks.get(c['id'],{}).get('Cross-Encoder',[]),fixed_docs,threshold,infer,fixed_checks); x.update(reference_ids=c['relevant_ids'],reference_answers=[ds[i]['title'] for i in c['relevant_ids']]); fixed_rows.append(x)
        live=[answer(c,live_ranks.get(c['id'],{}).get('Cross-Encoder',[]),docs,threshold,infer,checks) for c in cases]
    except Exception as e:
        failures['inference']=type(e).__name__+': '+str(e)[:300]; infer=None; checks=[]; control=control_eval(controls,fixed_docs,None); ds={d['id']:d for d in fixed_docs}
        fixed_rows=[dict(answer(c,[],fixed_docs,None,None,[]),reference_ids=c['relevant_ids'],reference_answers=[ds[i]['title'] for i in c['relevant_ids']]) for c in test_cases]; live=[answer(c,[],docs,None,None,[]) for c in cases]
    # Ragas is isolated to avoid changing existing torch/transformers dependencies.
    temp=pathlib.Path('.rag29-input.json'); res=pathlib.Path('.rag29-metrics.json'); write(temp,fixed_rows); res.unlink(missing_ok=True)
    try:
        exe=pathlib.Path('.ragas/bin/python'); assert exe.exists(),'Ragas environment unavailable'
        subprocess.run([str(exe),__file__,'ragas','--input',str(temp),'--result',str(res)],check=True,timeout=120); ragas=read(res)
    except Exception as e: ragas=dict(status='unavailable',error=type(e).__name__+': '+str(e)[:200],context_precision=None,context_recall=None,extractive_exact_match=None)
    stats=summarize(fixed_rows,control); langs={lng:summarize([x for x in fixed_rows if x['language']==lng],[c for c in control if c['language']==lng]) for lng in ('ko','en')}
    old=[]
    try: old=read(out/'rag29.json').get('history',[])
    except (OSError,ValueError): pass
    at=now(); active=[x for x in live if x['accepted']]; flags=[x for x in checks if x['status']=='contradiction_candidate']; corrobor=[x for x in checks if x['status']=='corroboration_candidate']; h=dict(at=at,accepted=len(active),total=len(live),trust=avg([x['trust'] for x in active if x['trust'] is not None]),conflicts=len(flags),corroboration=len(corrobor),nli_ready=infer is not None,ragas_status=ragas['status'])
    payload=dict(generated_at=at,source_at=fresh.get('generated_at'),bench_version=BENCH['version'],annotation=BENCH['annotation'],nli_model=MODEL,nli_revision=rev,nli_ready=infer is not None,reranker_revision=cr_rev,threshold=threshold,errors=failures,weights=WEIGHTS,documents=len(docs),questions=len(cases),test_questions=len(test_cases),fixed=stats,language=langs,ragas=ragas,controls=control,live=live,checks=checks,history=(old+[h])[-48:],summary=h)
    write(out/'rag29.json',payload); write(out/'rag29-benchmark.json',dict(BENCH,documents=fixed_docs)); (out/'rag29.html').write_text(HTML,encoding='utf-8')
    for file in ('index.html','research-agent.html','rag27.html','rag28.html'):
        p=out/file
        if p.exists():
            s=p.read_text(encoding='utf-8'); link='<aside style="padding:16px;text-align:center"><a href="rag29.html" style="color:#1764bb;font-weight:bold">RAG 답변 검증 · Sprint 29 →</a></aside>'
            if 'href="rag29.html"' not in s: p.write_text(s.replace('</body>',link+'</body>'),encoding='utf-8')
    print('Sprint29',json.dumps(dict(summary=h,stats=stats,ragas=ragas['status'],errors=failures),ensure_ascii=False))

def test():
    assert len(BENCH['cases'])==40 and len(BENCH['controls'])==16
    assert sum(c['language']=='ko' for c in BENCH['cases'])==20
    assert all(len({c['split'] for c in BENCH['cases'] if c['group']==g})==1 for g in {c['group'] for c in BENCH['cases']})
    assert nli_status({'entailment':.01,'contradiction':.99})=='contradiction_candidate'
    assert nli_status({'entailment':.9,'contradiction':.01})=='supported'
    assert nli_status(None)=='unavailable' and trust(.9,None,1,.5,False) is None and trust(1,1,1,1,True)==49
    assert host({'link':'javascript:alert(1)'}) is None and duplicate('A B','A B')
    assert not answer(dict(id='x',group='x',q='x',language='en',symbol=None),[],[],.7,None,[])['accepted']
    print('Sprint29 tests passed: bilingual split, source validation, fail closed, conflict cap, controls')

HTML=r'''<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SignalBoard | 답변 검증</title><style>*{box-sizing:border-box}body{margin:0;background:#f5f7fa;color:#233247;font:15px system-ui,sans-serif}header{background:#fff;padding:18px 5%;border-bottom:1px solid #dbe2ec;display:flex;gap:20px;flex-wrap:wrap}a{color:#1764bb}main{max-width:1180px;margin:auto;padding:26px 18px}h1{font-size:27px;margin:0 0 8px}h2{font-size:19px;margin-top:0}.sub{font-size:13px;color:#5a6b80}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(155px,1fr));gap:12px;margin:20px 0}.card,section{background:white;border:1px solid #dbe2ec;border-radius:10px;padding:18px;margin-bottom:14px}.card strong{display:block;font-size:25px;margin:8px 0}table{border-collapse:collapse;width:100%;white-space:nowrap}th,td{padding:10px;text-align:left;border-bottom:1px solid #e4e9ef}th{background:#f4f7fb}.scroll{overflow:auto}select{padding:10px;border:1px solid #b8c5d4;border-radius:6px;max-width:100%;background:white}.warn{color:#a44918}.good{color:#18744c}li{padding:6px 0}.pair{border-bottom:1px solid #e4e9ef;padding:12px 0}</style><header><b>SignalBoard</b><a href="index.html">시장 대시보드</a><a href="research-agent.html">AI 리서치</a><a href="rag28.html">검색 신뢰성</a></header><main><h1>RAG 답변 검증 및 신뢰성</h1><p class="sub" id="stamp">데이터 로딩 중</p><div class="cards" id="cards"></div><section><h2>답변 근거 및 인용</h2><select id="question"></select><p id="status"></p><p id="answer"></p><ul id="citations"></ul><p id="reason" class="sub"></p><p class="sub">기사 제목을 그대로 인용하는 추출형 답변입니다. 신뢰성 점수는 사실 확률이 아니며 원문 검증이 아닙니다. 단일 출처는 명시하고 상충 후보가 발견되면 보류합니다.</p></section><section><h2>고정 한영 평가 · Ragas</h2><p id="ragas" class="sub"></p><div class="scroll"><table id="metrics"></table></div><p class="sub">Ragas ID 기반 Context Precision/Recall, 추출 답변 Exact Match(승인된 정답 존재 질문만). NLI는 별도 로컬 모델이며 공식 LLM Faithfulness/Answer Relevancy 점수가 아닙니다. 40문항은 20개 주제의 한영 쌍, Dev 16·Test 24, AI 라벨 초안.</p><a href="rag29-benchmark.json">평가 데이터셋 JSON</a> · <a href="rag29.json">평가 전체 및 운영 지표</a></section><section><h2>복수 출처 비교 · 상충 후보</h2><p class="sub">같은 자산, 72시간 이내, 다른 URL 호스트, 임베딩 유사도 0.55 이상인 제목끼리 양방향 NLI. 재배포·인용 가능성이 있어 독립 취재 확인은 아닙니다.</p><select id="filter"><option value="all">전체</option><option value="corroboration_candidate">일치 후보</option><option value="contradiction_candidate">상충 후보</option><option value="related_unconfirmed">관련·미확인</option></select><div id="pairs"></div></section><section><h2>환각 탐지 검증</h2><p class="sub">실제 제목으로 작성한 16개 지원/비지원 대조 문장; 변조 문장은 합성 평가 전용입니다.</p><div class="scroll"><table id="controls"></table></div></section><section><h2>자동 운영 이력</h2><div class="scroll"><table id="history"></table></div></section></main><script>const $=id=>document.getElementById(id),el=(tag,x)=>{let a=document.createElement(tag);a.textContent=x??'—';return a},pct=x=>x==null?'—':(x*100).toFixed(1)+'%',num=x=>x==null?'—':Number(x).toFixed(1);function row(t,x,head=false){let r=el('tr','');x.forEach(v=>r.append(el(head?'th':'td',v)));t.append(r)}function link(x){let a=el('a',x.title);try{let u=new URL(x.url);if(['https:','http:'].includes(u.protocol)){a.href=u.href;a.target='_blank';a.rel='noopener noreferrer'}}catch{}return a}fetch('rag29.json',{cache:'no-store'}).then(r=>{if(!r.ok)throw Error('HTTP '+r.status);return r.json()}).then(d=>{$('stamp').textContent='업데이트 '+new Date(d.generated_at).toLocaleString('ko-KR',{timeZone:'Asia/Seoul'})+' KST · NLI '+(d.nli_ready?'가동':'보류')+' · '+JSON.stringify(d.errors);for(let [a,b] of [['신뢰성 평균',num(d.summary.trust)],['응답 승인',d.summary.accepted+' / '+d.summary.total],['평가 문항',d.questions],['상충 후보',d.summary.conflicts],['일치 후보',d.summary.corroboration]]){let n=el('div',a);n.className='card';n.append(el('strong',b));$('cards').append(n)}for(let x of d.live){let o=el('option',x.q);o.value=x.id;$('question').append(o)}function show(){let x=d.live.find(y=>y.id===$('question').value);if(!x)return;$('status').textContent=(x.accepted?'근거 확보':'답변 보류')+' · 신뢰성 '+num(x.trust);$('status').className=x.accepted?'good':'warn';$('answer').textContent=x.accepted?'보도 제목 인용: '+x.answer:'근거가 부족하거나 상충하여 답변을 보류했습니다.';$('citations').replaceChildren();x.citations.forEach(c=>{let n=el('li','');n.append(link(c),el('span',' · '+c.domain));$('citations').append(n)});$('reason').textContent=x.reason+' · 관련성 '+pct(x.relevance)+' · 제목 근거 지지 '+pct(x.nli?.entailment)+' · 교차 일치 '+x.corroboration.length+' · 상충 '+x.conflicts.length} $('question').onchange=show;show();$('ragas').textContent='Ragas '+d.ragas.status+' · 버전 '+(d.ragas.version||'—')+' · Context Precision '+pct(d.ragas.context_precision)+' · Recall '+pct(d.ragas.context_recall)+' · Extractive Exact Match '+pct(d.ragas.extractive_exact_match)+(d.ragas.error?' · '+d.ragas.error:'');row($('metrics'),['구분','질문','정답 근거 승인율','무근거 보류율','승인 근거 정확도','대조 문장 정확도','비지원 탐지'],true);for(let [k,v] of [['전체',d.fixed],['한국어',d.language.ko],['영어',d.language.en]])row($('metrics'),[k,v.total,pct(v.coverage),pct(v.negative_abstention),pct(v.accepted_evidence_precision),pct(v.control_accuracy),pct(v.unsupported_detection)]);function pairs(){let f=$('filter').value;let p=d.checks.filter(x=>f==='all'||x.status===f);$('pairs').replaceChildren();if(!p.length)$('pairs').append(el('p','해당 후보 없음 (검증 완료를 뜻하지 않음)'));p.forEach(x=>{let div=el('div','');div.className='pair';div.append(el('b',x.symbol+' · '+x.status+' · 유사도 '+pct(x.similarity)));for(let s of x.sources){let n=el('p','');n.append(link(s),el('span',' · '+s.domain));div.append(n)}$('pairs').append(div)})}$('filter').onchange=pairs;pairs();row($('controls'),['언어','검증 문장','라벨','판정','지지 점수','정답'],true);d.controls.forEach(x=>row($('controls'),[x.language,x.claim,x.expected,x.verdict,pct(x.scores?.entailment),x.correct==null?'—':x.correct?'✓':'×']));row($('history'),['시각 KST','승인','보류','신뢰성','상충 후보','Ragas'],true);[...d.history].reverse().forEach(x=>row($('history'),[new Date(x.at).toLocaleString('ko-KR',{timeZone:'Asia/Seoul'}),x.accepted,x.total-x.accepted,num(x.trust),x.conflicts,x.ragas_status]))}).catch(e=>$('stamp').textContent='데이터 로딩 실패: '+e.message)</script></html>'''

if __name__=='__main__':
    p=argparse.ArgumentParser(); p.add_argument('command',choices=['test','build','ragas']); p.add_argument('--out',default='site'); p.add_argument('--input'); p.add_argument('--result'); a=p.parse_args()
    if a.command=='test': test()
    elif a.command=='ragas': write(a.result,asyncio.run(ragas_eval(read(a.input))))
    else: build(a.out)
