"""Sprint 27: publisher RSS supplement, multilingual FAISS, RRF, retrieval audit."""
import argparse,datetime as dt,hashlib,json,math,re,statistics,time
from collections import Counter
from pathlib import Path
from urllib.error import HTTPError
import sprint26 as s

MODEL='sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2'
FEEDS={'Yonhap economy':'https://www.yna.co.kr/rss/economy.xml','Yonhap industry':'https://www.yna.co.kr/rss/industry.xml','Hankyung finance':'https://www.hankyung.com/feed/finance'}
KRS=('005930.KS','000660.KS')
# Fixed questions, fixed title-based proxy judgments; not human relevance or fact checking.
CASES=[('q01','NVDA semiconductor export restrictions','NVDA',r'export|restric|curb|sanction|china|tariff'),('q02','엔비디아 AI 데이터센터 전력과 인프라','NVDA',r'power|grid|data.?cent|infrastructure|전력|데이터센터'),('q03','AAPL memory component supply and costs','AAPL',r'memory|dram|chip|supply|component|cost|메모리|공급'),('q04','애플 인공지능 투자 및 경쟁','AAPL',r'\bai\b|artificial intelligence|openai|인공지능'),('q05','MSFT cloud computing competition','MSFT',r'azure|cloud|aws|클라우드'),('q06','마이크로소프트 AI 투자 지출','MSFT',r'\bai\b|openai|spending|인공지능'),('q07','AMD semiconductor rivals and market share','AMD',r'compet|rival|nvidia|intel|market share|경쟁'),('q08','AMD earnings profitability and valuation','AMD',r'earning|profit|revenue|valuation|stock|실적|수익'),('q09','삼성전자 메모리 반도체 공급','005930.KS',r'메모리|반도체|공급|HBM|D램|DRAM'),('q10','Samsung Electronics quarterly results','005930.KS',r'실적|영업이익|매출|분기|이익|earning|profit'),('q11','SK Hynix high bandwidth memory production','000660.KS',r'HBM|고대역폭|메모리|생산|반도체'),('q12','SK하이닉스 실적 및 매출 증가','000660.KS',r'실적|매출|영업이익|이익|수익'),('n01','중세 도자기 발굴 보고서',None,r'(?!)'),('n02','penguin nesting in Antarctica',None,r'(?!)'),('n03','달 표면 크레이터 지질학',None,r'(?!)')]

def augment(out):
    clock=s.now();p=s.load(s.WORK);prev={}
    try:prev=json.loads(s.fetch(s.PAGE+'rag27.json',12_000_000)).get('domestic',{})
    except (OSError,ValueError,KeyError,TypeError):pass
    status=prev.get('feeds',{});last=prev.get('attempted_at');rows={r['id']:r for r in p['articles']}
    for r in prev.get('articles',[]):
        try:
            if r['symbol'] in KRS and clock-dt.timedelta(days=8)<=dt.datetime.fromisoformat(r['published'])<=clock and s.domain(r['link']) and s.domain(r['publisher_url']):rows[r['id']]=r
        except (KeyError,TypeError,ValueError):pass
    if not last or clock-dt.datetime.fromisoformat(last)>=dt.timedelta(hours=6):
        last=clock.isoformat();newstatus={}
        for name,url in FEEDS.items():
            old=status.get(name,{})
            if old.get('retry_at') and clock<dt.datetime.fromisoformat(old['retry_at']):newstatus[name]=old;continue
            try:
                blob=s.fetch(url,2_000_000);n=0
                for sym in KRS:
                    found,_=s.parse(blob,sym,clock,name)
                    for r in found:
                        r['sentiment']=rows.get(r['id'],{}).get('sentiment');rows[r['id']]=r;n+=1
                newstatus[name]={'status':'ok' if n else 'no relevant title','matched':n,'url':url}
            except (OSError,ValueError,s.ET.ParseError) as ex:
                newstatus[name]={'status':'unavailable','error':'HTTP '+str(ex.code) if isinstance(ex,HTTPError) else type(ex).__name__,'url':url}
                if isinstance(ex,HTTPError) and ex.code in (403,429):newstatus[name]['retry_at']=(clock+dt.timedelta(hours=24)).isoformat()
        status=newstatus
    chosen=[]
    for sym in s.SYMS:
        seen=set()
        for r in sorted((r for r in rows.values() if r['symbol']==sym),key=lambda r:r['published'],reverse=True):
            key=s.normalized(r['title'])
            if key in seen:continue
            seen.add(key);chosen.append(r)
            if len(seen)>=50:break
    todo=[r for r in chosen if r['symbol'] in KRS and r.get('sentiment') is None];err=None
    if todo:
        try:
            import sentiment_news as sn
            results=sn.infer('Korean',[r['title'] for r in todo]);assert len(results)==len(todo)
            for r,v in zip(todo,results):
                assert -1<=float(v['score'])<=1
                r['sentiment']={k:v[k] for k in ('score','label','model','revision')}
        except Exception as e:err=type(e).__name__
    p['articles']=chosen;p['domestic_supplement']={'attempted_at':last,'feeds':status,'model_error':err};s.dump(s.WORK,p)
    print('Sprint27 domestic',json.dumps({'feeds':status,'articles':sum(r['symbol'] in KRS for r in chosen),'scored':sum(r['symbol'] in KRS and r.get('sentiment') is not None for r in chosen),'model_error':err},ensure_ascii=False),flush=True)

def tokens(t):
    parts=re.findall(r'[a-z0-9]+|[가-힣]+',t.lower());out=[]
    for v in parts:
        out.append(v)
        if re.fullmatch('[가-힣]+',v):out.extend(v[i:i+2] for i in range(len(v)-1))
    return out

def lexical(q,docs):
    qt=set(tokens(q));ts=[tokens(r['title']) for r in docs];n=len(ts);avg=sum(map(len,ts))/max(n,1) or 1
    df=Counter(t for x in ts for t in set(x));out=[]
    for i,x in enumerate(ts):
        cnt=Counter(x);score=sum(math.log(1+(n-df[t]+.5)/(df[t]+.5))*cnt[t]*2.2/(cnt[t]+1.2*(.25+.75*len(x)/avg)) for t in qt if cnt[t]);
        if score>0:out.append((i,score))
    return sorted(out,key=lambda z:(-z[1],z[0]))

def fuse(l,v):
    score=Counter()
    for ranked in (l,v):
        for j,(i,_) in enumerate(ranked[:30]):score[i]+=1/(60+j+1)
    return sorted(score.items(),key=lambda z:(-z[1],z[0]))

def measure(ranking,truth,k=5):
    ids=[i for i,_ in ranking[:k]];hits=[int(i in truth) for i in ids];n=sum(hits)
    return {'precision':n/k,'recall':n/len(truth) if truth else None,'mrr':next((1/(j+1) for j,x in enumerate(hits) if x),0.),'ndcg':sum(x/math.log2(j+2) for j,x in enumerate(hits))/sum(1/math.log2(j+2) for j in range(min(k,len(truth)))) if truth else None}

def embeddings(texts):
    import torch,numpy as np
    from transformers import AutoTokenizer,AutoModel
    torch.set_num_threads(2);cache='.rag-model'
    tok=AutoTokenizer.from_pretrained(MODEL,cache_dir=cache,trust_remote_code=False)
    model=AutoModel.from_pretrained(MODEL,cache_dir=cache,trust_remote_code=False,weights_only=True);model.eval();rows=[]
    with torch.inference_mode():
        for i in range(0,len(texts),16):
            x=tok(texts[i:i+16],padding=True,truncation=True,max_length=128,return_tensors='pt');h=model(**x).last_hidden_state;m=x['attention_mask'].unsqueeze(-1);v=(h*m).sum(1)/m.sum(1).clamp(min=1);rows.append(torch.nn.functional.normalize(v,p=2,dim=1).cpu().numpy())
    return np.ascontiguousarray(np.concatenate(rows),dtype='float32'),str(getattr(model.config,'_commit_hash',None) or 'unreported')

def build(out):
    d=s.load(out/'research-agent.json');docs=d['news']['articles'];dom=d['news'].get('domestic_supplement',{});dom['articles']=[r for r in docs if r['symbol'] in KRS];vec=None;revision=None;error=None;index=None
    if docs:
        try:
            import faiss
            vec,revision=embeddings([r['title'] for r in docs]+[c[1] for c in CASES]);index=faiss.IndexFlatIP(vec.shape[1]);index.add(vec[:len(docs)]);assert index.ntotal==len(docs);faiss.write_index(index,'rag27-local.faiss');assert faiss.read_index('rag27-local.faiss').ntotal==len(docs)
        except Exception as ex:error=type(ex).__name__;vec=None;index=None
    cases=[];metrics={k:[] for k in ('BM25','FAISS','Hybrid')};audit={k:[] for k in metrics}
    for j,(qid,q,sym,rule) in enumerate(CASES):
        truth={i for i,r in enumerate(docs) if sym and r['symbol']==sym and re.search(rule,r['title'],re.I)};l=lexical(q,docs);rank={'BM25':l};
        if index is not None:
            scores,ids=index.search(vec[len(docs)+j:len(docs)+j+1],len(docs));v=[(int(i),float(z)) for i,z in zip(ids[0],scores[0]) if i>=0];rank.update(FAISS=v,Hybrid=fuse(l,v))
        # Fixed target stock filter across methods; negative controls run with all stocks.
        rank={k:[(i,z) for i,z in a if sym is None or docs[i]['symbol']==sym] for k,a in rank.items()}
        if 'FAISS' in rank:rank['Hybrid']=fuse(rank['BM25'],rank['FAISS'])
        per={};retr={}
        for k,a in rank.items():
            if truth:metrics[k].append(measure(a,truth))
            # Evidence gate: exact lexical overlap OR cosine >= .45; not a calibrated probability.
            vi=dict(rank.get('FAISS',[]));li=dict(rank['BM25']);selected=[i for i,_ in a[:5] if i in li or vi.get(i,-1)>=.45];valid=[i for i in selected if s.domain(docs[i]['link']) and docs[i]['id']];
            vals={'answered':bool(valid),'citation_valid':len(valid)/len(selected) if selected else None,'evidence_precision':sum(i in truth for i in valid)/len(valid) if valid and truth else None,'negative_control_pass':not valid if qid.startswith('n') else None}
            audit[k].append(vals);per[k]=dict(measure(a,truth),**vals) if truth else vals;retr[k]=[{'i':i,'score':round(z,6),'accepted':i in valid} for i,z in a[:5]]
        cases.append({'id':qid,'q':q,'symbol':sym,'rule':rule,'truth':sorted(truth),'results':retr,'evaluation':per})
    def avg(vals,key):
        x=[v[key] for v in vals if v.get(key) is not None];return round(statistics.mean(x),5) if x else None
    summary={k:{'queries':len(metrics[k]),**{m:avg(metrics[k],m) for m in ('precision','recall','mrr','ndcg')},'citation_valid':avg(audit[k],'citation_valid'),'evidence_precision':avg(audit[k],'evidence_precision'),'negative_control_pass':avg(audit[k],'negative_control_pass')} for k in metrics}
    data=dict(schema='signalboard-rag27-v1',generated_at=s.now().isoformat(),model=MODEL,revision=revision,index='FAISS IndexFlatIP' if index is not None else None,dimension=int(vec.shape[1]) if vec is not None else None,error=error,documents=docs,domestic=dom,cases=cases,summary=summary,vectors=vec[:len(docs)].round(5).tolist() if vec is not None else [],stocks=d['stocks'])
    s.dump(out/'rag27.json',data);(out/'rag27.html').write_text(HTML.replace('__DATA__',json.dumps(data,ensure_ascii=False,allow_nan=False).replace('<','\\u003c')),encoding='utf-8')
    for name in ('index.html','research-agent.html','platform.html','news.html'):
        p=out/name
        if p.exists():
            t=p.read_text(encoding='utf-8');link='<a href="rag27.html">RAG 검색 평가</a>'
            if 'href="rag27.html"' not in t:p.write_text(t.replace('</nav>',link+'</nav>',1) if '</nav>' in t else t.replace('</body>',link+'</body>',1),encoding='utf-8')
    print('Sprint27 summary',json.dumps(dict(documents=len(docs),index=data['index'],dimension=data['dimension'],error=error,domestic=len(dom['articles']),summary=summary),ensure_ascii=False),flush=True)

def test():
    docs=[{'title':'Nvidia semiconductor export restrictions'},{'title':'penguin research'},{'title':'삼성전자 반도체 공급'}];assert lexical('Nvidia export',docs)[0][0]==0;assert lexical('반도체',docs)[0][0]==2;assert measure([(0,1.)],{0})['recall']==1;assert fuse([(0,1.)],[(1,1.),(0,.7)])[0][0]==0;assert measure([],{1})['mrr']==0;print('Sprint27 deterministic BM25 RRF metric checks passed',flush=True)

HTML=r'''<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>SignalBoard — RAG 검색 평가</title><style>*{box-sizing:border-box}body{margin:0;background:#f4f6f9;color:#17283c;font:14px/1.6 system-ui,sans-serif}header,section{background:#fff;padding:20px;border:1px solid #dce3ed;border-radius:10px}header{border-radius:0;padding:18px 4vw}nav{display:flex;flex-wrap:wrap;gap:18px}a{color:#285c94}main{max-width:1240px;margin:auto;padding:24px}h1,h2{margin:0 0 12px}section{margin:18px 0}table{border-collapse:collapse;width:100%}td,th{text-align:left;padding:10px;border-bottom:1px solid #dce3ed}th{background:#f0f4f9}button,select,input{font:inherit;padding:10px;border:1px solid #aebfd1;border-radius:6px;color:#17283c;background:white}button{background:#224b78;color:white;cursor:pointer}input{flex:1;min-width:180px}.controls{display:flex;gap:8px;flex-wrap:wrap}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}.stat{padding:12px;background:#eef3f8;border-radius:7px}.stat strong{display:block;font-size:21px}.news{padding:10px 0;border-bottom:1px solid #dce3ed}.muted{color:#52677f;font-size:13px}.warn{color:#92400e}.scroll{overflow:auto}pre{white-space:pre-wrap}progress{width:90px}</style></head><body><header><strong>SignalBoard</strong><nav><a href="./">시장 개요</a><a href="research-agent.html">AI 리서치</a><a href="rag27.html">RAG 검색 평가</a><a href="supervision.html">위험 관제</a></nav></header><main><h1>하이브리드 금융 뉴스 검색</h1><p class="muted" id="meta"></p><div class="cards" id="cards"></div><section><h2>검색 및 근거 응답</h2><p class="muted">평가 질문은 배치 FAISS 결과를 즉시 사용합니다. 자유 질의는 브라우저에서 다국어 ONNX 모델을 다운로드해 내적 검색을 수행합니다(첫 실행 지연 및 다운로드 필요). 실패하면 명시적으로 BM25로 전환합니다.</p><div class="controls"><select id="preset" aria-label="평가 질문"><option value="">자유 질문</option></select><select id="method" aria-label="검색 방식"><option>Hybrid</option><option>FAISS</option><option>BM25</option></select><input id="q" aria-label="검색 질문" placeholder="예: 삼성전자 반도체 공급"><button id="search">검색</button></div><p id="status" role="status"></p><div id="answer"></div></section><section><h2>검색 방식 비교 · @5</h2><p>같은 문서·고정 질문·동일 종목 필터. 제목 정규식 관련성(대리 정답)으로 평가하며, 관련 문서가 없는 질문은 검색 성능 평균에서 제외합니다. 사람 평가나 실제 정확성 보장은 아닙니다.</p><div class="scroll" id="eval"></div><h3>질문별 평가</h3><div class="scroll" id="cases"></div></section><section><h2>국내 뉴스 수집 현황</h2><div id="domestic"></div></section><section><h2>답변 신뢰성 검사 기준</h2><p>인용 URL 형태 및 문서 ID 일치율, 대리 정답에 해당하는 근거 비율, 무관한 음성 대조 질문의 판단 보류 비율을 표시합니다. 제목 관련성·코사인 0.45 게이트는 검증용 휴리스틱으로 정확성 확률이 아닙니다. 기사 원문 사실 검증이나 매수·매도 조언을 수행하지 않습니다.</p><a href="rag27.json">평가 원자료 JSON</a></section></main><script type="application/json" id="data">__DATA__</script><script>
const D=JSON.parse(document.getElementById('data').textContent),A=D.documents,$=x=>document.getElementById(x),esc=x=>String(x??'—').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])),pct=x=>x==null?'—':(100*x).toFixed(1)+'%',fm=x=>x==null?'—':Number(x).toFixed(3);const keys=['BM25','FAISS','Hybrid'];
$('meta').textContent='UTC '+D.generated_at+' · '+D.model+' · '+(D.index||'벡터 인덱스 미확보')+' · '+(D.revision||'모델 버전 미확보');$('cards').innerHTML=[['검색 문서',A.length],['국내 뉴스',D.domestic.articles.length],['벡터 차원',D.dimension],['평가 질의',D.cases.length]].map(v=>'<div class="stat">'+esc(v[0])+'<strong>'+esc(v[1])+'</strong></div>').join('');
$('eval').innerHTML='<table><thead><tr><th>방식</th><th>유효 질의</th><th>Precision</th><th>Recall</th><th>MRR</th><th>nDCG</th><th>인용 유효</th><th>근거 적합</th><th>무관 질문 보류</th></tr></thead><tbody>'+keys.map(k=>{let v=D.summary[k];return '<tr><th>'+k+'</th><td>'+v.queries+'</td>'+['precision','recall','mrr','ndcg','citation_valid','evidence_precision','negative_control_pass'].map(m=>'<td>'+pct(v[m])+'</td>').join('')+'</tr>'}).join('')+'</tbody></table>';
$('cases').innerHTML='<table><tr><th>질문</th><th>대리 정답 수</th><th>BM25 MRR</th><th>FAISS MRR</th><th>Hybrid MRR</th></tr>'+D.cases.map(c=>'<tr><td>'+esc(c.q)+'</td><td>'+c.truth.length+'</td>'+keys.map(k=>'<td>'+fm(c.evaluation[k]?.mrr)+'</td>').join('')+'</tr>').join('')+'</table>';
$('domestic').innerHTML=Object.entries(D.domestic.feeds||{}).map(([k,v])=>'<p><a href="'+esc(v.url)+'">'+esc(k)+'</a> · '+esc(v.status)+' · '+esc(v.matched??v.error??'—')+'</p>').join('')+'<p>수집 시도 UTC '+esc(D.domestic.attempted_at)+' · KR-FinBERT 분석 '+D.domestic.articles.filter(r=>r.sentiment).length+'건 / '+D.domestic.articles.length+'건</p>';
$('preset').innerHTML+=D.cases.map(c=>'<option value="'+c.id+'">'+esc(c.q)+'</option>').join('');$('preset').onchange=()=>{$('q').value=D.cases.find(c=>c.id===$('preset').value)?.q||''};
function tokens(t){return (t.toLowerCase().match(/[a-z0-9]+|[가-힣]+/g)||[]).flatMap(w=>/^[가-힣]+$/.test(w)?[w,...Array.from({length:Math.max(0,w.length-1)},(_,i)=>w.slice(i,i+2))]:[w])}function lex(q){let qt=[...new Set(tokens(q))],ts=A.map(r=>tokens(r.title)),n=ts.length,avg=ts.reduce((a,x)=>a+x.length,0)/Math.max(1,n)||1;return ts.map((x,i)=>({i,score:qt.reduce((z,t)=>{let c=x.filter(w=>w===t).length,df=ts.filter(y=>y.includes(t)).length;return z+(c?Math.log(1+(n-df+.5)/(df+.5))*c*2.2/(c+1.2*(.25+.75*x.length/avg)):0)},0)})).filter(x=>x.score>0).sort((a,b)=>b.score-a.score||a.i-b.i)}function fuse(l,v){let m=new Map;for(const arr of [l,v])arr.slice(0,30).forEach((r,j)=>m.set(r.i,(m.get(r.i)||0)+1/(61+j)));return [...m].map(([i,score])=>({i,score})).sort((a,b)=>b.score-a.score||a.i-b.i)}
let encoder;async function vector(q){if(!D.vectors.length)throw Error('no index');if(!encoder){const {pipeline}=await import('https://cdn.jsdelivr.net/npm/@xenova/transformers@2.17.2');encoder=await pipeline('feature-extraction','Xenova/paraphrase-multilingual-MiniLM-L12-v2',{quantized:true})}let x=await encoder(q,{pooling:'mean',normalize:true});let v=Array.from(x.data);if(v.length!==D.dimension)throw Error('dimension mismatch');return D.vectors.map((r,i)=>({i,score:r.reduce((z,a,j)=>z+a*v[j],0)})).sort((a,b)=>b.score-a.score||a.i-b.i)}
function render(results,caption){const accepted=results.filter(r=>r.accepted);$('status').textContent=caption+' · 후보 '+results.length+'건 · 근거 '+accepted.length+'건';$('answer').innerHTML=(!accepted.length?'<p class="warn">관련 근거 부족 — 판단 보류</p>':'<p>검색된 제목과 감성 점수만 제시합니다. 원문 사실 및 인과관계 검증이 아닙니다.</p>')+results.map(x=>{let r=A[x.i];let url=/^https?:\/\//i.test(r.link)?r.link:'#';return '<div class="news"><a href="'+esc(url)+'" target="_blank" rel="noopener noreferrer">'+esc(r.title)+'</a> <span class="muted">'+(x.accepted?'근거 채택':'후보만')+'</span><div class="muted">'+esc(r.symbol)+' · '+esc(r.domain)+' · '+esc(r.published)+' · [N-'+esc(r.id)+'] · 검색점수 '+fm(x.score)+' · 감성 '+fm(r.sentiment?.score)+'</div></div>'}).join('');}
$('search').onclick=async()=>{let q=$('q').value.trim();if(!q){$('status').textContent='질문을 입력하세요.';return}let method=$('method').value,preset=D.cases.find(c=>c.q===q);$('search').disabled=true;try{if(preset){let actual=preset.results[method]?method:'BM25';render(preset.results[actual]||[],actual+' · 배치 계산 결과'+(actual!==method?' (벡터 미확보)':''));return}let l=lex(q),v=[],actual=method;if(method!=='BM25'){try{$('status').textContent='다국어 모델 로딩 및 벡터 검색 중…';v=await vector(q)}catch(e){actual='BM25';$('status').textContent='벡터 모델 미확보'}}let ranking=actual==='BM25'?l:actual==='FAISS'?v:fuse(l,v),li=new Set(l.map(x=>x.i)),vi=new Map(v.map(x=>[x.i,x.score]));render(ranking.slice(0,5).map(r=>({...r,accepted:li.has(r.i)||(vi.get(r.i)??-1)>=.45})),actual+(actual!==method?' · 브라우저 벡터 로딩 실패, 키워드 대체':actual==='BM25'?' · 자유 질의':' · 브라우저 내적 (FAISS 배치와 구분)'))}finally{$('search').disabled=false}};
</script></body></html>'''
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('mode',choices=['test','augment','build']);p.add_argument('--out',default='site');a=p.parse_args();(test() if a.mode=='test' else augment(Path(a.out)) if a.mode=='augment' else build(Path(a.out)))
