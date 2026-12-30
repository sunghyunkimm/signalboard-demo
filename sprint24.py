"""Sprint 24: MLflow SQLite registry and gated champion/challenger batch serving."""
import argparse, hashlib, html, json, os, tempfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlparse, unquote
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import pandas as pd
import joblib
import mlflow
from mlflow.tracking import MlflowClient
import sprint23 as live
import sprint21 as s
import sprint22 as opt

SCHEMA='signalboard-registry-v1'
ROOT=Path('.registry-state').resolve()
SYMS=live.NAMES
MIN_TEST=42
MIN_CLASS=5

def utc():return live.utc().isoformat()
def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()
def db(root):
    root.mkdir(parents=True,exist_ok=True)
    uri='sqlite:///'+str(root/'mlflow.db')
    return MlflowClient(tracking_uri=uri,registry_uri=uri)
def initial():return {k:dict(active=None,previous=None,versions={},events=[],comparison=None,quality=None,last_check=None,status='waiting') for k in SYMS}
def load_state():
    p=ROOT/'state.json';local=json.loads(p.read_text()) if p.exists() else None
    try:remote=json.loads(s.g.fetch(s.g.PAGE+'registry.json'))
    except HTTPError as e:
        if e.code!=404:raise
        remote=None
    if remote is not None:
        if remote.get('schema')!=SCHEMA:raise ValueError('registry schema mismatch')
        if local is None or local.get('schema')!=SCHEMA or live.digest(local['registry'])!=remote.get('state_hash'):raise ValueError('registry backup missing or not identical to published state; stop rather than reset model versions')
    if local is not None:
        if local.get('schema')!=SCHEMA or not (ROOT/'mlflow.db').exists():raise ValueError('registry cache incomplete')
        if set(local['registry'])!=set(SYMS):raise ValueError('registry symbols mismatch')
        return local['registry'],'cache+pages' if remote else 'cache'
    return initial(),'bootstrap'
def modelname(sym):return 'SignalBoard-'+sym

def register(client,root,sym,bundle,metrics,kind):
    name=modelname(sym);exp=client.get_experiment_by_name(name)
    expid=exp.experiment_id if exp else client.create_experiment(name,artifact_location=(root/'artifacts'/sym).as_uri())
    existing=client.search_registered_models(filter_string="name = '"+name+"'")
    if not existing:client.create_registered_model(name)
    run=client.create_run(expid,tags={'mlflow.runName':kind,'symbol':sym,'pipeline':'Sprint24'})
    rid=run.info.run_id;meta=bundle['meta']
    try:
        for k in ('kind','train_start','train_end','validation_end','used_through','training_hash','threshold','cutoff','test_start','test_end'):
            client.log_param(rid,k,str(meta[k]))
        client.log_param(rid,'parameters',json.dumps(meta['parameters'],sort_keys=True)[:500])
        for k,v in metrics.items():
            if v is not None:client.log_metric(rid,'holdout_'+k,float(v))
        with tempfile.TemporaryDirectory() as td:
            file=Path(td)/'ensemble.joblib';joblib.dump(bundle,file,compress=3);checksum=sha(file)
            client.log_artifact(rid,str(file),'model')
        client.set_tag(rid,'artifact_sha256',checksum)
        client.set_terminated(rid,status='FINISHED')
        source=run.info.artifact_uri.rstrip('/')+'/model'
        version=client.create_model_version(name,source,run_id=rid,tags={'artifact_sha256':checksum,'kind':kind})
        return dict(meta,version=str(version.version),run_id=rid,sha256=checksum,metrics=metrics,registered_at=utc())
    except Exception:
        client.set_terminated(rid,status='FAILED');raise

def load_model(client,root,sym,meta):
    v=client.get_model_version(modelname(sym),meta['version'])
    if v.run_id!=meta['run_id'] or v.tags.get('artifact_sha256')!=meta['sha256']:raise ValueError('model registry metadata mismatch')
    uri=urlparse(v.source)
    if uri.scheme!='file' or uri.netloc not in ('','localhost'):raise ValueError('non-local model source')
    p=(Path(unquote(uri.path))/'ensemble.joblib').resolve();p.relative_to(root.resolve())
    if sha(p)!=meta['sha256']:raise ValueError('model artifact hash mismatch')
    b=joblib.load(p)
    if b['meta']['training_hash']!=meta['training_hash'] or b['meta']['fields']!=meta['fields']:raise ValueError('bundle metadata mismatch')
    return b

def predict(b,x):
    scores={k:np.asarray(m.predict_proba(x[b['meta']['fields']])[:,1],dtype=float) for k,m in b['models'].items()}
    if not scores or any(not np.isfinite(z).all() or (z<0).any() or (z>1).any() for z in scores.values()):raise ValueError('invalid inference score')
    return np.mean(list(scores.values()),axis=0),scores

def quality(f,history,origin,fields,latest,d):
    checks=[]
    def add(name,ok,detail):checks.append(dict(name=name,pass_=bool(ok),detail=str(detail)))
    add('장기 가격 표본',len(f)>=730,len(f))
    add('가격 날짜 순서/중복',f.index.is_unique and f.index.is_monotonic_increasing,'unique / sorted')
    add('최근 정상 종가',len(f)>0 and f.index[-1]==origin and np.isfinite(f.close).all() and (f.close>0).all(),f.index[-1] if len(f) else 'none')
    cal=s.r.schedule((pd.Timestamp(origin)-pd.Timedelta(days=95)).date(),pd.Timestamp(origin).date()).index.strftime('%Y-%m-%d')[-60:]
    missing=sorted(set(cal)-set(f.index));add('최근 60거래일 결측',not missing,','.join(missing) or '0')
    add('현재 18개 피처',len(fields)==18 and latest is not None and len(latest)==1 and np.isfinite(latest[fields].to_numpy(dtype=float)).all(),len(fields))
    add('공통 데이터 중복',d is not None and d.date.is_unique,'unique dates')
    cutoff=(pd.Timestamp(origin)-pd.Timedelta(days=10)).date().isoformat()
    for k in s.g.ASSETS:
        series=history.get(k);eligible=series[series.index<=cutoff] if series is not None else None
        n=0 if eligible is None else len(eligible);last=eligible.index[-1] if n else None
        age=(pd.Timestamp(cutoff)-pd.Timestamp(last)).days if last else 9999
        ok=n>=730 and age<=15 and series.index.is_unique and series.index.is_monotonic_increasing and np.isfinite(series.to_numpy(dtype=float)).all()
        add('거시 '+k,ok,'최근 사용 가능 '+str(last)+' / 지연 '+str(age)+'일 / '+str(n)+'개')
    return dict(origin=origin,checked_at=utc(),pass_=all(x['pass_'] for x in checks),checks=checks)

def split(d,previous_end=None):
    h=d[d.rms.notna() & d.target_end.notna()].copy().sort_values('date')
    if previous_end:te=h[h.date>previous_end].tail(63).copy()
    else:te=h.tail(MIN_TEST).copy()
    if len(te)<MIN_TEST:return None
    t=te.date.iloc[0];before=h[(h.date<t)&(h.target_end<t)];va=before.tail(63).copy()
    if len(va)<63:return None
    v=va.date.iloc[0];tr=h[(h.date<v)&(h.target_end<v)].copy()
    if len(tr)<504:return None
    assert tr.target_end.max()<va.date.min() and va.target_end.max()<te.date.min()
    return tr,va,te

def fit(tr,va,te,fields,cutoff,params,kind):
    tr=tr.copy();va=va.copy();te=te.copy()
    if kind=='challenger':tr=tr.tail(504)
    for x in (tr,va,te):x['label']=(x.rms>=cutoff).astype(int)
    if tr.label.nunique()!=2 or va.label.nunique()!=2 or min(int(te.label.sum()),len(te)-int(te.label.sum()))<MIN_CLASS:raise ValueError('insufficient class balance on untouched validation/holdout')
    models={}
    for name in opt.NAMES:
        model=s.estimator(name) if kind=='baseline' else opt.model(name,params[name]);model.fit(tr[fields],tr.label);models[name]=model
    meta=dict(kind=kind,fields=fields,parameters=params,cutoff=float(cutoff),train_start=tr.date.iloc[0],train_end=tr.date.iloc[-1],train_n=len(tr),train_last_target=tr.target_end.max(),validation_start=va.date.iloc[0],validation_end=va.date.iloc[-1],validation_n=len(va),used_through=va.target_end.max(),test_start=te.date.iloc[0],test_end=te.target_end.max(),training_hash=hashlib.sha256(tr[['date','target_end','rms']+fields].to_csv(index=False,float_format='%.12g').encode()).hexdigest())
    b=dict(meta=meta,models=models);p,_=predict(b,va);meta['threshold']=float(opt.threshold(va.label,p));return b

def evaluate(b,te):
    y=(te.rms>=b['meta']['cutoff']).astype(int);p,_=predict(b,te)
    if min(int(y.sum()),len(y)-int(y.sum()))<MIN_CLASS:raise ValueError('holdout classes insufficient')
    return s.score(y,p,(p>=b['meta']['threshold']).astype(int))
def gate(a,b):
    return b['f1']>=a['f1']+.02 and b['auc']>=a['auc'] and b['brier']<=a['brier']
def event(st,kind,origin,detail):st['events'].append(dict(at=utc(),origin=origin,event=kind,detail=detail,run=os.environ.get('GITHUB_RUN_ID','local')))
def promote(client,sym,st,new,origin,kind):
    old=st['active'];client.set_registered_model_alias(modelname(sym),'champion',new)
    if old and old!=new:client.set_registered_model_alias(modelname(sym),'previous',old)
    st['previous']=old;st['active']=new;event(st,kind,origin,str(old)+' → '+new)
def active_bundle(client,sym,st,latest,origin):
    a=st['active']
    try:
        if str(client.get_model_version_by_alias(modelname(sym),'champion').version)!=a:raise ValueError('champion alias mismatch')
        b=load_model(client,ROOT,sym,st['versions'][a]);predict(b,latest);return b
    except Exception as err:
        old=st['previous']
        if not old:raise ValueError('champion unavailable; no rollback version') from err
        b=load_model(client,ROOT,sym,st['versions'][old]);predict(b,latest)
        event(st,'integrity_or_inference_failure',origin,type(err).__name__)
        promote(client,sym,st,old,origin,'rollback');return b

def manage(client,sym,st,d,fields,latest,optimization,origin,reason):
    active=st['active'];previous_end=st['comparison']['end'] if st['comparison'] else None
    blocks=split(d,previous_end)
    if active is None or (reason and blocks is not None):
        if blocks is None:raise ValueError('untouched holdout unavailable')
        tr,va,te=blocks;cutoff=float(tr.rms.quantile(.75)) if active is None else st['versions'][active]['cutoff']
        fold=optimization['stocks'][sym]['folds'][-1]
        if optimization['schema']!=opt.SCHEMA or fold['train_end']>=te.date.iloc[0]:raise ValueError('tuned parameters unavailable before holdout')
        params={n:fold['tuning'][n]['params'] for n in opt.NAMES}
        if active is None:
            base=fit(tr,va,te,fields,cutoff,{},'baseline');a=evaluate(base,te)
            m=register(client,ROOT,sym,base,a,'baseline');st['versions'][m['version']]=m;promote(client,sym,st,m['version'],origin,'bootstrap');active=m['version']
        else:
            base=active_bundle(client,sym,st,latest,origin);active=st['active']
            if base['meta']['used_through']>=te.date.iloc[0]:raise ValueError('champion has seen holdout labels')
            a=evaluate(base,te)
        challenger=fit(tr,va,te,fields,cutoff,params,'challenger');b=evaluate(challenger,te)
        m=register(client,ROOT,sym,challenger,b,'challenger');cv=m['version'];st['versions'][cv]=m
        client.set_registered_model_alias(modelname(sym),'challenger',cv)
        ok=gate(a,b);st['comparison']=dict(start=te.date.iloc[0],end=te.target_end.max(),n=len(te),champion=active,challenger=cv,champion_metrics=a,challenger_metrics=b,promoted=bool(ok),reason=reason or 'bootstrap',compared_at=utc())
        event(st,'comparison',origin,'promotion gate passed' if ok else 'retain champion')
        if ok:promote(client,sym,st,cv,origin,'promotion')
    elif reason:st['status']='waiting_fresh_holdout'
    return active_bundle(client,sym,st,latest,origin)

def issue(sym,b,st,origin,targets,next_open,latest,drift):
    score,components=predict(b,latest);p=float(score[0]);m=b['meta'];now=live.utc()
    if not live.can_issue(now,origin,next_open):raise ValueError('issuance deadline passed')
    version=st['versions'][st['active']];th=m['threshold']
    f=dict(symbol=sym,origin=origin,issued_at=now.isoformat(),next_open=next_open,targets=targets,score=p,threshold=th,alert=bool(p>=th),target_cutoff=m['cutoff'],component_scores={k:float(v[0]) for k,v in components.items()},model_id='mlflow-'+sym+'-v'+st['active']+'-'+version['sha256'][:8],registry_version=st['active'],registry_run_id=version['run_id'],training_hash=m['training_hash'],params=m['parameters'],train_n=m['train_n'],train_start=m['train_start'],train_end=m['train_end'],train_last_target=m['train_last_target'],validation_n=m['validation_n'],validation_start=m['validation_start'],validation_end=m['validation_end'],validation_last_target=m['used_through'],threshold_source='frozen registry validation F1',fields=m['fields'],drift=drift,publication_run=os.environ.get('GITHUB_RUN_ID','local'))
    return dict(forecast=f,forecast_hash=live.digest(f),outcome=None,outcome_hash=None)

def render(data,out):
    esc=lambda v:html.escape(str(v),quote=True)
    fmt=lambda v:'—' if v is None else f'{v:.3f}'
    def table(h,rows):return '<div class="scroll"><table><thead><tr>'+''.join('<th>'+esc(x)+'</th>' for x in h)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+esc(x)+'</td>' for x in row)+'</tr>' for row in rows)+'</tbody></table></div>'
    page='''<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SignalBoard — 모델 레지스트리</title><style>*{box-sizing:border-box}body{margin:0;background:#f4f6f9;color:#19283c;font:14px/1.6 system-ui,sans-serif}header{background:white;border-bottom:1px solid #dbe3eb;padding:18px 4vw}nav{display:flex;flex-wrap:wrap;gap:18px;margin-top:12px}a{color:#245e9b;text-decoration:none}main{max-width:1280px;margin:auto;padding:24px 4vw}h1{font-size:28px;margin:0}h2{font-size:20px;margin:0}h3{font-size:16px;margin:20px 0 8px}p{color:#66778a}.panel{border:1px solid #dbe3eb;background:white;border-radius:8px;padding:18px;margin:16px 0}.scroll{overflow:auto}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}th,td{text-align:left;padding:10px 9px;border-bottom:1px solid #e8edf2;white-space:nowrap}th{background:#f6f8fa;font-size:12px}select{padding:8px}summary{cursor:pointer;color:#245e9b}</style><header><strong>SignalBoard</strong><nav><a href="./">시장 개요</a><a href="mlops.html">MLOps 운영</a><a href="optimization.html">모델 최적화</a><a href="registry.html" aria-current="page">모델 레지스트리</a></nav></header><main><h1>MLflow 모델 레지스트리</h1><p>Champion–Challenger · 품질 게이트 · 자동 교체 및 롤백</p>'''
    page+='<p>최근 배치 UTC '+esc(data['checked_at'])+' · 원장 '+esc(data['state_source'])+' · '+esc(data['origin'])+'</p><section class="panel"><h2>운영 상태</h2>'+table(['종목','Champion','직전 버전','등록 모델 수','품질 검사','상태'],[[k,x['active'] or '—',x['previous'] or '—',len(x['versions']),'통과' if x['quality'] and x['quality']['pass_'] else '대기/차단',x['status']] for k,x in data['registry'].items()])+'<p><label>종목 <select id="symbol"><option value="all">전체</option>'+''.join('<option>'+k+'</option>' for k in SYMS)+'</select></label></p></section>'
    for sym,x in data['registry'].items():
        page+='<section class="panel" data-symbol="'+sym+'"><h2>'+sym+'</h2><h3>동일 미사용 구간 검증</h3>';c=x['comparison']
        if c:
            page+='<p>'+esc(c['start'])+' ~ '+esc(c['end'])+' · '+esc(c['n'])+'건 · '+('승격' if c['promoted'] else '기존 모델 유지')+'</p>'+table(['모델','버전','F1','ROC-AUC','Brier ↓','정확도'],[[k,c[k],fmt(c[k+'_metrics']['f1']),fmt(c[k+'_metrics']['auc']),fmt(c[k+'_metrics']['brier']),fmt(c[k+'_metrics']['accuracy'])] for k in ('champion','challenger')])
        else:page+='<p>미사용 비교 표본 대기.</p>'
        page+='<h3>MLflow 등록 버전</h3>'+table(['버전','유형','학습 종료','검증 타깃 종료','F1','AUC','MLflow Run ID','SHA-256'],[[v,m['kind'],m['train_end'],m['used_through'],fmt(m['metrics']['f1']),fmt(m['metrics']['auc']),m['run_id'],m['sha256'][:16]] for v,m in x['versions'].items()])
        q=x['quality'];page+='<h3>데이터 품질 검사</h3>'+('<p>'+esc(q['origin'])+' · '+('통과' if q['pass_'] else '차단')+'</p>'+table(['검사 항목','상태','결과'],[[r['name'],'통과' if r['pass_'] else '실패',r['detail']] for r in q['checks']]) if q else '<p>검사 대기.</p>')
        page+='<h3>운영 이력</h3>'+table(['UTC','기준일','이벤트','사유','배치'],[[e['at'],e['origin'],e['event'],e['detail'],e['run']] for e in reversed(x['events'][-20:])])+'</section>'
    page+='''<section class="panel"><h2>운영 정책</h2><p>MLflow SQLite Tracking/Model Registry, Champion/Previous/Challenger alias, 실제 joblib 모델 및 SHA-256 검증. 모델 파일과 SQLite는 Actions 캐시에만 저장하며 공개 사이트는 메타데이터만 제공. 기존 Sprint23 예측은 변경하지 않고 다음 신규 예측부터 등록 모델 사용.</p><p>장기 가격 + 글로벌 18개 피처. 최초 기본 모델과 Optuna 파라미터 적용 최근 504개 학습 후보를 동일 42개 이상 과거 미사용 테스트에 비교. 이후 드리프트 검토 또는 정기 재평가 시 이전 비교 종료 이후 최소 42개 확정 표본 확보 필요. 동일 고변동 RMS 정답 기준 유지. F1 +0.02 이상, AUC 악화 없음, Brier 악화 없음에서만 승격. 모델 파일/추론 장애 시 직전 정상 버전 검증 후 롤백, 복구 불가 시 신규 발행 중단. 실제 미래 적중 성능은 MLOps 원장에서 별도 검증. 장기 뉴스 미포함, 비교는 수정 시세 기반 후향 검증.</p><p>캐시 누락 또는 공개 상태 불일치 시 새 레지스트리로 덮지 않고 배치를 중단. 별도 상시 MLflow UI/서버 없음.</p></section><footer><a href="registry.json">메타데이터 JSON</a> · <a href="mlops.html">실제 예측 원장</a></footer></main><script>document.getElementById('symbol').onchange=e=>document.querySelectorAll('[data-symbol]').forEach(x=>x.hidden=e.target.value!=='all'&&x.dataset.symbol!==e.target.value)</script>'''
    (out/'registry.html').write_text(page,encoding='utf-8')
    for name in ('index.html','mlops.html','optimization.html','platform.html'):
        p=out/name
        if p.exists():
            txt=p.read_text(encoding='utf-8');link='<a href="registry.html">모델 레지스트리</a>'
            if 'href="registry.html"' not in txt:p.write_text(txt.replace('</nav>',link+'</nav>',1) if '</nav>' in txt else txt.replace('</body>',link+'</body>',1),encoding='utf-8')

def run(out):
    out=Path(out);s.g.START=s.START;now=live.utc();origin,targets,next_open=live.clock(now);window=live.can_issue(now,origin,next_open)
    book,prior=live.load_prior();registry,source=load_state();client=db(ROOT);resolved=0;new=0;statuses={}
    due={sym:any(r['outcome'] is None and r['forecast']['targets'][-1]<=origin for r in book[sym].values()) for sym in SYMS}
    need=[sym for sym in SYMS if origin<now.date().isoformat() and (registry[sym]['last_check']!=origin or not registry[sym]['active'] or (window and origin not in book[sym]) or due[sym])]
    history={};optimization={}
    if need:
        with ThreadPoolExecutor(max_workers=4) as pool:macro=dict(zip(s.g.ASSETS,pool.map(s.macro,s.g.ASSETS)))
        history={k:v[0] for k,v in macro.items()};optimization=json.loads((out/'optimization.json').read_text(encoding='utf-8'))
    for sym in SYMS:
        st=registry[sym];msg='';status='issued' if origin in book[sym] else 'waiting_price' if origin>=now.date().isoformat() else 'closed' if not window else 'waiting_data'
        if sym in need:
            try:
                f=live.frame(sym,origin);resolved+=live.mature(book[sym],f,origin,live.utc())
                pack,fields,latest,d=live.prepare(f,history,origin)
                q=quality(f,history,origin,fields,latest,d);st['quality']=q
                if not q['pass_'] or pack is None:raise ValueError('quality gate blocked')
                tr,va,_=pack;dr=live.drift(tr,d,fields);decision=live.decision(book[sym],origin)
                reason='drift review' if decision['status']=='retrain_review' or dr['status']=='high' else 'periodic review' if st['comparison'] and (pd.Timestamp(origin)-pd.Timestamp(st['comparison']['end'])).days>=63 else None
                st['status']='ready';b=manage(client,sym,st,d,fields,latest,optimization,origin,reason);st['last_check']=origin
                if window and origin not in book[sym]:
                    rec=issue(sym,b,st,origin,targets,next_open,latest,dr);book[sym][origin]=rec;new+=1;status='issued'
                msg='등록 모델 품질 및 추론 확인; 기존 발행 이력 유지'
            except Exception as e:
                msg=str(e)[:180];st['status']='blocked: '+msg;print('Sprint24 blocked',sym,type(e).__name__,msg,flush=True)
                if st['quality'] is None or st['quality']['origin']!=origin:st['quality']=dict(origin=origin,checked_at=utc(),pass_=False,checks=[dict(name='수집/전처리',pass_=False,detail=msg)])
                if status!='issued':status='waiting_data'
        statuses[sym]=dict(status=status,message=msg,metrics=live.metrics(list(book[sym].values())),decision=live.decision(book[sym],origin))
    live.verify(book);ledger=dict(schema=live.SCHEMA,checked_at=utc(),origin=origin,next_open=next_open,prior_source=prior,ledger=book,stocks=statuses,new_issued=new,new_resolved=resolved)
    (out/'mlops.json').write_text(json.dumps(ledger,ensure_ascii=False,allow_nan=False),encoding='utf-8');live.render(ledger,out)
    data=dict(schema=SCHEMA,checked_at=utc(),origin=origin,state_source=source,registry=registry,state_hash=live.digest(registry),mlflow_version=mlflow.__version__)
    (ROOT/'state.json').write_text(json.dumps(data,ensure_ascii=False,allow_nan=False),encoding='utf-8');(out/'registry.json').write_text(json.dumps(data,ensure_ascii=False,allow_nan=False),encoding='utf-8');render(data,out)
    print('Sprint24 summary',json.dumps({k:dict(champion=x['active'],versions=len(x['versions']),quality=x['quality']['pass_'] if x['quality'] else None,status=x['status'],comparison=x['comparison']) for k,x in registry.items()},ensure_ascii=False),flush=True)

def test():
    good=dict(f1=.62,auc=.7,brier=.15);bad=dict(f1=.6,auc=.7,brier=.16)
    assert gate(bad,dict(f1=.63,auc=.71,brier=.15)) and not gate(good,bad)
    dates=pd.bdate_range('2020-01-01',periods=900).strftime('%Y-%m-%d');d=pd.DataFrame(dict(date=dates[:-3],target_end=dates[3:],rms=np.ones(len(dates)-3)))
    a,v,t=split(d);assert a.target_end.max()<v.date.min() and v.target_end.max()<t.date.min() and split(d,t.target_end.max()) is None
    with tempfile.TemporaryDirectory() as td:
        root=Path(td);client=db(root);meta=dict(kind='baseline',train_start='2020-01-01',train_end='2021-01-01',validation_end='2021-02-01',used_through='2021-02-04',training_hash='test',threshold=.5,cutoff=.02,test_start='2021-02-05',test_end='2021-04-01',parameters={},fields=['x'])
        b=dict(meta=meta,models={});one=register(client,root,'TEST',b,good,'baseline');two=register(client,root,'TEST',b,bad,'challenger')
        st=dict(active=None,previous=None,events=[]);promote(client,'TEST',st,one['version'],'2021-04-02','bootstrap');promote(client,'TEST',st,two['version'],'2021-04-03','promotion');assert str(client.get_model_version_by_alias(modelname('TEST'),'champion').version)==two['version'];assert load_model(client,root,'TEST',one)['meta']==meta
        promote(client,'TEST',st,one['version'],'2021-04-04','rollback');assert str(client.get_model_version_by_alias(modelname('TEST'),'champion').version)==one['version']
    print('Sprint24 paired temporal holdout, promotion policy, actual MLflow registration/hash/alias/rollback tests passed',flush=True)
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('mode',choices=['test','run']);p.add_argument('--out',default='site');a=p.parse_args();test() if a.mode=='test' else run(a.out)
