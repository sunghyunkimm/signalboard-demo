"""Sprint 23: prospective ensemble monitoring; immutable forecast fields, delayed outcome reconciliation."""
import argparse, datetime as dt, hashlib, html, json, os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
import numpy as np
import pandas as pd
import sprint21 as s
import sprint22 as opt

SCHEMA='signalboard-mlops-v1'; NAMES=s.TICKERS
STATE=Path('.mlops-state/ledger.json'); MIN_METRICS=30; SHIFT=.25; WATCH=.10

def utc():return dt.datetime.now(dt.timezone.utc)
def digest(obj):return hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()).hexdigest()
def empty():return {k:{} for k in NAMES}

def verify(book):
    if not isinstance(book,dict) or set(book)!=set(NAMES):raise ValueError('unexpected ledger symbols')
    for sym,items in book.items():
        for day,record in items.items():
            f=record['forecast'];targets=f['targets'];p=f['score'];th=f['threshold']
            if f['symbol']!=sym or f['origin']!=day or record['forecast_hash']!=digest(f):raise ValueError('forecast hash mismatch')
            if len(targets)!=3 or targets!=sorted(set(targets)) or targets[0]<=day or not (0<=p<=1 and 0<=th<=1) or f['alert']!=bool(p>=th):raise ValueError('invalid forecast structure')
            if pd.Timestamp(f['issued_at'])>=pd.Timestamp(f['next_open']):raise ValueError('late forecast record')
            o=record.get('outcome')
            if o is not None and (record.get('outcome_hash')!=digest(o) or o['label']!=int(o['rms']>=f['target_cutoff']) or o['target_end']!=targets[-1]):raise ValueError('outcome hash mismatch')
    return book

def merge(a,b):
    result=json.loads(json.dumps(verify(a)))
    for sym,items in verify(b).items():
        for day,rec in items.items():
            if day not in result[sym]:result[sym][day]=rec;continue
            prev=result[sym][day]
            if prev['forecast_hash']!=rec['forecast_hash']:raise ValueError('conflicting frozen forecasts')
            if prev.get('outcome') and rec.get('outcome') and prev['outcome_hash']!=rec['outcome_hash']:raise ValueError('conflicting outcomes')
            if prev.get('outcome') is None and rec.get('outcome') is not None:result[sym][day]=rec
    return verify(result)

def load_prior():
    cached=None;remote=None
    if STATE.exists():
        obj=json.loads(STATE.read_text(encoding='utf-8'))
        if obj.get('schema')!=SCHEMA:raise ValueError('unexpected cache schema')
        cached=verify(obj['ledger'])
    try:
        obj=json.loads(s.g.fetch(s.g.PAGE+'mlops.json'))
        if obj.get('schema')!=SCHEMA:raise ValueError('unexpected published ledger schema')
        remote=verify(obj['ledger'])
    except HTTPError as e:
        if e.code!=404 and cached is None:raise
        print('Sprint23 prior HTTP',e.code,flush=True)
    except (OSError,TimeoutError) as e:
        if cached is None:raise
        print('Sprint23 prior using verified backup',type(e).__name__,flush=True)
    if remote is None and cached is None:return empty(),'bootstrap'
    return merge(cached or empty(),remote or empty()),'pages+cache' if cached is not None and remote is not None else 'pages' if remote is not None else 'cache'

def clock(now):
    now=pd.Timestamp(now);cal=s.r.schedule((now-pd.Timedelta(days=14)).date(),(now+pd.Timedelta(days=21)).date());past=cal[cal.market_close<=now]
    if past.empty:raise ValueError('no completed session')
    origin=past.index[-1].strftime('%Y-%m-%d');future=cal[cal.index>past.index[-1]].iloc[:3]
    if len(future)!=3:raise ValueError('insufficient calendar horizon')
    return origin,future.index.strftime('%Y-%m-%d').tolist(),future.market_open.iloc[0].isoformat()

def can_issue(now,origin,next_open):
    # UTC day completion, and margin for publication before the forecast target opens.
    return origin<now.date().isoformat() and pd.Timestamp(now)+pd.Timedelta(minutes=20)<pd.Timestamp(next_open)

def frame(sym,origin):
    dates,q,adj,url=s.yahoo(sym)
    if adj is None:raise ValueError('adjusted close unavailable')
    sessions=set(s.r.schedule(s.START,origin).index.strftime('%Y-%m-%d'))
    rows=[dict(date=d,close=float(c),volume=float(v)) for d,c,v in zip(dates,adj,q['volume']) if s.START.isoformat()<=d<=origin and d in sessions and s.r.finite(c) and c>0 and s.r.finite(v) and v>=0]
    if len(rows)<730:raise ValueError('long price history unavailable')
    return s.r.build_prices(rows)

def mature(items,f,origin,now):
    n=0
    for rec in items.values():
        q=rec['forecast'];targets=q['targets']
        if rec['outcome'] is not None or targets[-1]>origin:continue
        ids=[q['origin']]+targets
        try:values=np.asarray([float(f.at[d,'close']) for d in ids])
        except (KeyError,ValueError,TypeError):continue
        if len(values)!=4 or not np.isfinite(values).all() or (values<=0).any():continue
        # All four prices from the SAME current adjusted-close snapshot; freeze the first complete outcome.
        rms=float(np.sqrt(np.mean((values[1:]/values[:-1]-1)**2)));label=int(rms>=q['target_cutoff'])
        o=dict(target_end=targets[-1],rms=rms,label=label,observed_at=now.isoformat(),source='Yahoo Finance adjusted close; same snapshot')
        rec['outcome']=o;rec['outcome_hash']=digest(o);n+=1
    return n

def psi(ref,cur):
    a=np.asarray(ref,dtype=float);b=np.asarray(cur,dtype=float)
    if len(a)<252 or len(b)<60 or not np.isfinite(a).all() or not np.isfinite(b).all():return None
    edges=np.unique(np.quantile(a,np.arange(.1,1,.1)))
    if np.ptp(a)==0:
        c=a[0];eps=max(abs(c)*1e-9,1e-12);edges=np.array([c-eps,c+eps])
    bins=np.r_[-np.inf,edges,np.inf];p=np.histogram(a,bins)[0]+.5;q=np.histogram(b,bins)[0]+.5;p=p/p.sum();q=q/q.sum()
    return float(np.sum((q-p)*np.log(q/p)))

def drift(tr,recent,fields):
    ref=tr.tail(252);cur=recent.tail(60)
    if len(ref)<252 or len(cur)<60 or ref.date.max()>=cur.date.min():return dict(status='waiting',features=[],high=0,watch=0)
    values=[dict(feature=k,psi=psi(ref[k],cur[k])) for k in fields];values=[x for x in values if x['psi'] is not None]
    values.sort(key=lambda x:-x['psi']);high=sum(x['psi']>=SHIFT for x in values);watch=sum(x['psi']>=WATCH for x in values)
    return dict(status='high' if high>=2 else 'watch' if watch else 'normal',features=values,high=high,watch=watch,reference_n=len(ref),recent_n=len(cur),reference_start=ref.date.iloc[0],reference_end=ref.date.iloc[-1],recent_start=cur.date.iloc[0],recent_end=cur.date.iloc[-1])

def prepare(f,history,origin):
    rows=[]
    for day,v in f.iterrows():
        if day>origin:continue
        feat=s.r.feature_map(v,s.r.PRICE)
        if not s.r.complete(feat,s.r.PRICE):continue
        row=dict(date=day,**feat)
        if s.r.finite(v.rms) and isinstance(v.target_end,str) and v.target_end<=origin:row.update(rms=float(v.rms),target_end=v.target_end)
        rows.append(row)
    enriched,fields=s.enrich(rows,history)
    if not enriched:return None,[],None,None
    d=pd.DataFrame(enriched).sort_values('date');latest=d[d.date==origin]
    if latest.empty or 'rms' not in d:return None,fields,None,None
    historical=d[d.rms.notna() & d.target_end.notna()].copy()
    if len(historical)<600:raise ValueError('insufficient mature common history')
    vday=historical.date.iloc[-63];tr=historical[(historical.date<vday)&(historical.target_end<vday)].copy();va=historical[historical.date>=vday].copy()
    cutoff=float(tr.rms.quantile(.75));assert cutoff>0 and tr.target_end.max()<va.date.min() and va.target_end.max()<=origin
    for block in (tr,va):block['label']=(block.rms>=cutoff).astype(int)
    if tr.label.nunique()!=2:raise ValueError('one-class training')
    return (tr,va,cutoff),fields,latest,d

def issue(sym,f,history,origin,targets,next_open,optimization):
    if f.empty or f.index[-1]!=origin or not s.r.finite(f.at[origin,'close']):raise ValueError('latest completed close unavailable')
    pack,fields,latest,d=prepare(f,history,origin)
    if pack is None or len(fields)!=18:raise ValueError('18-feature current observation incomplete')
    tr,va,cutoff=pack;params={};scores={};validation=[];source={}
    ex=optimization.get('stocks',{}).get(sym,{})
    if optimization.get('schema')!=opt.SCHEMA or ex.get('status')!='ready' or not ex.get('folds'):raise ValueError('Sprint22 optimization unavailable')
    fold=ex['folds'][-1];opt_time=pd.Timestamp(optimization['generated_at'])
    if opt_time>pd.Timestamp(utc()) or fold['train_end']>=origin or fold['test_end']>=origin:raise ValueError('optimization timestamp or fold invalid')
    if (pd.Timestamp(origin)-pd.Timestamp(fold['test_end'])).days>30:raise ValueError('optimization stale')
    for name in opt.NAMES:
        meta=fold['tuning'][name];p=meta['params'];params[name]=p;source[name]=meta['status'];m=opt.model(name,p);m.fit(tr[fields],tr.label)
        validation.append(m.predict_proba(va[fields])[:,1]);scores[name]=float(m.predict_proba(latest[fields])[0,1])
    vp=np.mean(validation,axis=0);th=opt.threshold(va.label,vp);score=float(np.mean(list(scores.values())))
    now=utc()
    if not can_issue(now,origin,next_open):raise ValueError('forecast deadline passed during build')
    drift_report=drift(tr,d,fields)
    training_hash=hashlib.sha256(tr[['date','target_end','rms']+fields].to_csv(index=False,float_format='%.12g').encode()).hexdigest()
    config=dict(params=params,training_hash=training_hash,features=fields,cutoff=cutoff,threshold=th)
    forecast=dict(symbol=sym,origin=origin,issued_at=now.isoformat(),next_open=next_open,targets=targets,score=score,threshold=th,alert=bool(score>=th),target_cutoff=cutoff,component_scores=scores,model_id=digest(config)[:16],training_hash=training_hash,params=params,parameter_source=source,optimization_generated=optimization['generated_at'],optimization_train_end=fold['train_end'],train_n=len(tr),train_start=tr.date.iloc[0],train_end=tr.date.iloc[-1],train_last_target=tr.target_end.max(),validation_n=len(va),validation_start=va.date.iloc[0],validation_end=va.date.iloc[-1],validation_last_target=va.target_end.max(),threshold_source='validation F1' if va.label.nunique()==2 else 'fixed 0.5, single-class validation',fields=fields,drift=drift_report,publication_run=os.environ.get('GITHUB_RUN_ID','local'))
    return dict(forecast=forecast,forecast_hash=digest(forecast),outcome=None,outcome_hash=None)

def metrics(records,min_n=MIN_METRICS):
    done=[r for r in records if r['outcome'] is not None];y=np.array([r['outcome']['label'] for r in done],dtype=int);p=np.array([r['forecast']['score'] for r in done]);pred=np.array([int(r['forecast']['alert']) for r in done],dtype=int)
    tp=int(sum((y==1)&(pred==1)));fp=int(sum((y==0)&(pred==1)));tn=int(sum((y==0)&(pred==0)));fn=int(sum((y==1)&(pred==0)))
    m=dict(n=len(done),positive=int(y.sum()),positive_alerts=tp+fp,tp=tp,fp=fp,tn=tn,fn=fn,f1=None,auc=None,accuracy=None,brier=None,false_positive_rate=None,false_negative_rate=None,status='waiting')
    if len(done)>=min_n:
        m.update(s.score(y,p,pred));m['status']='ready' if len(set(y))==2 else 'one_class';m['false_positive_rate']=fp/(fp+tn) if fp+tn else None;m['false_negative_rate']=fn/(fn+tp) if fn+tp else None
        if len(set(y))<2:m['f1']=None
    return m

def decision(items,origin):
    records=[items[k] for k in sorted(items)];done=[r for r in records if r['outcome'] is not None];recent=done[-30:];older=[r for r in done if recent and r['forecast']['targets'][-1]<recent[0]['forecast']['origin']][-30:]
    a=metrics(older);b=metrics(recent);perf=False;delta=None
    if a['status']=='ready' and b['status']=='ready' and min(a['positive'],a['n']-a['positive'],b['positive'],b['n']-b['positive'])>=5:
        delta=dict(f1=b['f1']-a['f1'],brier=b['brier']-a['brier']);perf=delta['f1']<=-.10 and delta['brier']>=.03
    fresh=bool(records and records[-1]['forecast']['origin']==origin);d=records[-1]['forecast']['drift'] if records else None
    consecutive=bool(len(records)>=2 and records[-2]['forecast']['targets'][0]==records[-1]['forecast']['origin'] and records[-2]['forecast']['drift']['status']=='high' and d['status']=='high')
    reasons=[]
    if perf:reasons.append('실측 F1 0.10 이상 하락 및 Brier 0.03 이상 증가')
    if fresh and consecutive:reasons.append('연속 2거래일 PSI 0.25 이상 피처 2개 이상')
    status='retrain_review' if reasons else 'waiting' if not fresh or d['status']=='waiting' else 'watch' if d['status'] in ('high','watch') else 'monitor'
    return dict(status=status,reasons=reasons,latest_origin=records[-1]['forecast']['origin'] if records else None,drift=d,perf_ready=delta is not None,performance_delta=delta,reference=a,recent=b,consecutive_feature_drift=consecutive if fresh else False)

def render(data,out):
    esc=lambda x:html.escape(str(x),quote=True);fmt=lambda x:'—' if x is None else f'{x:.3f}';pct=lambda x:'—' if x is None else f'{x*100:.2f}%'
    def table(h,rows):return '<div class="scroll"><table><thead><tr>'+''.join('<th>'+esc(x)+'</th>' for x in h)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+esc(x)+'</td>' for x in row)+'</tr>' for row in rows)+'</tbody></table></div>'
    status_labels={'issued':'발행 완료','waiting_price':'완료 일봉 대기','closed':'발행 시간 종료','waiting_data':'데이터 또는 모델 대기'}
    decision_labels={'retrain_review':'재학습 검토 필요','waiting':'판단 보류','watch':'변화 관찰','monitor':'정상 모니터링'}
    page='''<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SignalBoard — MLOps 운영</title><style>*{box-sizing:border-box}body{margin:0;background:#f4f6f9;color:#19283c;font:14px/1.6 system-ui,sans-serif}header{background:white;border-bottom:1px solid #dbe3eb;padding:18px 4vw}header strong{font-size:20px}nav{display:flex;flex-wrap:wrap;gap:18px;margin-top:12px}a{color:#245e9b;text-decoration:none}a:hover{text-decoration:underline}main{max-width:1280px;margin:auto;padding:24px 4vw}h1{font-size:28px;margin:0}h2{font-size:20px;margin:0}h3{font-size:16px;margin:20px 0 8px}p{color:#66778a}.panel,.card{border:1px solid #dbe3eb;background:white;border-radius:8px;padding:18px;margin:16px 0}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px}.card{margin:0}.card strong{font-size:25px;display:block}.scroll{overflow:auto}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}th,td{text-align:left;padding:10px 9px;border-bottom:1px solid #e8edf2;white-space:nowrap}th{background:#f6f8fa;font-size:12px}summary{cursor:pointer;color:#245e9b;margin:12px 0}select{padding:8px;font:inherit;border:1px solid #afbfce;border-radius:5px;background:white}.warn{color:#a35b13}.track{height:12px;background:#e7edf3;border-radius:2px}.bar{height:12px;background:#4676a6}.bar.high{background:#bc7142}.barrow{display:grid;grid-template-columns:minmax(110px,1fr) 2fr 56px;gap:9px;align-items:center;margin:7px 0;max-width:650px}footer{color:#66778a}@media(max-width:600px){main{padding:16px 12px}.panel{padding:12px}h1{font-size:24px}}</style></head><body><header><strong>SignalBoard</strong><nav><a href="./">시장 개요</a><a href="platform.html">다중 자산</a><a href="optimization.html">모델 최적화</a><a href="walkforward.html">Walk-Forward</a><a href="mlops.html" aria-current="page">MLOps 운영</a></nav></header><main><h1>MLOps 운영 · 예측 이력</h1><p>실제 발행한 미래 3거래일 고변동성 예측과 사후 결과 추적. 백테스트와 별개입니다.</p>'''
    total=sum(len(x) for x in data['ledger'].values());matured=sum(r['outcome'] is not None for x in data['ledger'].values() for r in x.values());alerts=sum(r['forecast']['alert'] for x in data['ledger'].values() for r in x.values());review=sum(x['decision']['status']=='retrain_review' for x in data['stocks'].values())
    page+='<p>최근 배치 확인 UTC '+esc(data['checked_at'])+' · 완료 거래일 '+esc(data['origin'])+' · 다음 개장 '+esc(data['next_open'])+' · 원장 복원 '+esc(data['prior_source'])+'</p><div class="cards">'+''.join('<div class="card"><span>'+esc(k)+'</span><strong>'+esc(v)+'</strong></div>' for k,v in [('발행 예측',total),('결과 확정',matured),('위험 경보',alerts),('재학습 검토',review)])+'</div><section class="panel"><h2>종목별 운영 상태</h2>'+table(['종목','발행 상태','누적 발행','확정','경보','최근 PSI 위험 피처','재학습 판단'],[[sym,status_labels[x['status']],len(data['ledger'][sym]),x['metrics']['n'],sum(r['forecast']['alert'] for r in data['ledger'][sym].values()),x['decision']['drift']['high'] if x['decision']['drift'] else '—',decision_labels[x['decision']['status']]] for sym,x in data['stocks'].items()])+'<p><label for="symbol">종목 </label><select id="symbol"><option value="all">전체</option>'+''.join('<option>'+x+'</option>' for x in NAMES)+'</select> <label><input type="checkbox" id="alertOnly"> 경보 이력만 보기</label></p></section>'
    for sym,x in data['stocks'].items():
        recs=sorted(data['ledger'][sym].values(),key=lambda r:r['forecast']['origin'],reverse=True);m=x['metrics'];d=x['decision'];latest=recs[0]['forecast'] if recs else None
        page+='<section class="panel" data-symbol="'+esc(sym)+'"><h2>'+esc(sym)+'</h2><p>'+esc(status_labels[x['status']])+' · '+esc(x.get('message',''))+'</p>'
        if latest:
            page+='<h3>마지막 실제 발행 예측</h3><p>기준일 '+esc(latest['origin'])+' · 발행 UTC '+esc(latest['issued_at'])+' · 다음 목표 세션 '+esc(' / '.join(latest['targets']))+'</p>'+table(['모델','점수 (비보정)','경보 임계값','고변동 RMS 기준','경보'],[['앙상블',pct(latest['score']),pct(latest['threshold']),pct(latest['target_cutoff']),'발행' if latest['alert'] else '기준 미만']]+[[k,pct(v),'—','—','—'] for k,v in latest['component_scores'].items()])+'<p>모델 ID '+esc(latest['model_id'])+' · 학습 '+esc(latest['train_n'])+'건 · 검증 '+esc(latest['validation_n'])+'건 · 미래 가격 사용 없음 · <a href="https://github.com/sunghyunkimm/signalboard-demo/actions/runs/'+esc(latest['publication_run'])+'">발행 배치</a></p>'
        else:page+='<p>아직 발행된 예측이 없습니다. 과거 백테스트를 실제 기록으로 채우지 않습니다.</p>'
        page+='<h3>실제 사후 평가</h3>'+table(['확정','TP','FP','TN','FN','F1','ROC-AUC','오탐률','미탐률','Brier'],[[m['n'],m['tp'],m['fp'],m['tn'],m['fn'],fmt(m['f1']),fmt(m['auc']),pct(m['false_positive_rate']),pct(m['false_negative_rate']),fmt(m['brier'])]])+'<p>'+('30건 이상 결과 확정 전까지 성능 지표 보류.' if m['n']<MIN_METRICS else '발행 당시 동결한 임계값과 RMS 기준에 따라 평가. ROC-AUC는 여러 발행일의 점수 합산이며 보정된 확률이 아닙니다.')+'</p>'
        page+='<h3>드리프트 및 재학습 판단</h3><p><strong>'+esc(decision_labels[d['status']])+'</strong> · '+esc(' / '.join(d['reasons']) if d['reasons'] else '뚜렷한 복합 재학습 조건 미확인')+'</p>'
        dr=d['drift']
        if dr and dr['features']:
            page+='<p>마지막 발행 '+esc(d['latest_origin'])+' · 학습 참조 '+esc(dr['reference_n'])+'개 ('+esc(dr['reference_start'])+' ~ '+esc(dr['reference_end'])+') · 최근 '+esc(dr['recent_n'])+'개 ('+esc(dr['recent_start'])+' ~ '+esc(dr['recent_end'])+') · PSI ≥ 0.25: '+esc(dr['high'])+'개</p>'
            scale=max(.25,max(v['psi'] for v in dr['features']))
            for v in dr['features'][:8]:page+='<div class="barrow"><span>'+esc(v['feature'])+'</span><div class="track"><div class="bar '+('high' if v['psi']>=SHIFT else '')+'" style="width:'+str(v['psi']/scale*100)+'%"></div></div><span>'+fmt(v['psi'])+'</span></div>'
            page+='<details><summary>전체 피처 PSI</summary>'+table(['피처','PSI','상태'],[[v['feature'],fmt(v['psi']),'높음' if v['psi']>=SHIFT else '주의' if v['psi']>=WATCH else '낮음'] for v in dr['features']])+'</details>'
        else:page+='<p>피처 분포 비교 표본 미확보.</p>'
        delta=d['performance_delta'];page+='<p>성능 드리프트: '+('F1 변화 '+fmt(delta['f1'])+' · Brier 변화 '+fmt(delta['brier']) if delta else '이전·최근 각각 30개 이상 성숙 예측 및 양쪽 클래스 최소 5개 필요. 현재 판단 보류.')+'</p>'
        page+='<h3>발행 · 경보 이력 (최근 60건)</h3><div class="scroll"><table><thead><tr><th>기준일</th><th>발행 UTC</th><th>평가 종료일</th><th>모델 ID</th><th>점수</th><th>경보</th><th>실제 RMS</th><th>결과</th></tr></thead><tbody>'
        for rec in recs[:60]:
            q=rec['forecast'];o=rec['outcome'];label='결과 대기' if o is None else ('TP' if q['alert'] and o['label'] else 'FP' if q['alert'] else 'FN' if o['label'] else 'TN')
            page+='<tr data-alert="'+str(int(q['alert']))+'">'+''.join('<td>'+esc(v)+'</td>' for v in [q['origin'],q['issued_at'],q['targets'][-1],q['model_id'],pct(q['score']),'경보' if q['alert'] else '기준 미만',pct(o['rms']) if o else '—',label])+'</tr>'
        if not recs:page+='<tr><td colspan="8">발행 대기</td></tr>'
        page+='</tbody></table></div></section>'
    page+='<section class="panel"><h2>운영 기준</h2><p>미국 NASDAQ 완료 세션 기준, 다음 개장 20분 전까지만 실제 예측을 기록. Sprint 22의 마지막 검증 fold에서 선택한 파라미터를 이용해 완료된 장기 데이터로 학습, 최근 검증에서 F1 임계값 결정. 종목·기준일당 한 번 발행하며 모델 ID는 설정·학습 표본 해시입니다. 원장 SHA-256 검증 및 Pages·Actions 캐시 복원; 절대 불변 저장소나 독립적 인증 시각은 아닙니다. 미래 3개 거래일이 모두 완료된 후 동일 스냅샷 수정종가로 실현 RMS 산출.</p><p>PSI: 학습 참조 252개 대 최근 60개, 분위수 구간 및 0.5 카운트 평활화. 0.10 이상 관찰, 0.25 이상 피처 2개가 연속 2거래일이면 재학습 검토. 실측 성능은 최근 30개와 그 이전 비중첩 30개의 F1 0.10 이상 하락 및 Brier 0.03 이상 증가가 동시 발생할 때 검토. 휴리스틱이며 통계적 유의성을 보장하지 않습니다. 일상적 재학습과 별개로 자동 판단을 기록하되 모델 강제 교체는 하지 않습니다. 뉴스 5년 이력은 포함하지 않음.</p></section><footer>교육 연구용 · <a href="mlops.json">전체 발행 원장 JSON</a> · <a href="optimization.html">장기 검증 결과</a> · 30분마다 갱신 시도, 실시간 거래 신호 아님</footer></main><script>const sel=document.getElementById("symbol"),check=document.getElementById("alertOnly");function apply(){document.querySelectorAll("[data-symbol]").forEach(x=>x.hidden=sel.value!=="all"&&x.dataset.symbol!==sel.value);document.querySelectorAll("[data-alert]").forEach(x=>x.hidden=check.checked&&x.dataset.alert!=="1")}sel.onchange=apply;check.onchange=apply</script></body></html>'
    (out/'mlops.html').write_text(page,encoding='utf-8')
    for name in ('index.html','platform.html','walkforward.html','globalrisk.html','risk.html','optimization.html','ablation.html'):
        p=out/name
        if p.exists():
            txt=p.read_text(encoding='utf-8');link='<a href="mlops.html">MLOps 운영</a>'
            if 'href="mlops.html"' not in txt:p.write_text(txt.replace('</nav>',link+'</nav>',1) if '</nav>' in txt else txt.replace('</body>',link+'</body>',1),encoding='utf-8')

def run(out):
    out=Path(out);out.mkdir(parents=True,exist_ok=True);s.g.START=s.START;now=utc();origin,targets,next_open=clock(now);book,prior=load_prior();window=can_issue(now,origin,next_open)
    due={sym:any(r['outcome'] is None and r['forecast']['targets'][-1]<=origin for r in book[sym].values()) for sym in NAMES}
    need=[sym for sym in NAMES if origin<now.date().isoformat() and (due[sym] or (window and origin not in book[sym]))]
    history={};opt_data={};new=0;resolved=0;status={}
    if window and any(origin not in book[sym] for sym in NAMES):
        with ThreadPoolExecutor(max_workers=4) as pool:macro=dict(zip(s.g.ASSETS,pool.map(s.macro,s.g.ASSETS)))
        history={k:v[0] for k,v in macro.items()};opt_data=json.loads((out/'optimization.json').read_text(encoding='utf-8'))
    for sym in NAMES:
        msg='';state='issued' if origin in book[sym] else 'waiting_price' if origin>=now.date().isoformat() else 'closed' if not window else 'waiting_data'
        if sym in need:
            try:
                f=frame(sym,origin);resolved+=mature(book[sym],f,origin,utc())
                if window and origin not in book[sym]:
                    rec=issue(sym,f,history,origin,targets,next_open,opt_data);book[sym][origin]=rec;new+=1;state='issued'
                msg='장기 수정종가 확인'
            except Exception as e:
                msg=str(e)[:160];print('Sprint23 data wait',sym,type(e).__name__,msg,flush=True)
                if state!='issued':state='waiting_data'
        status[sym]=dict(status=state,message=msg,metrics=metrics(list(book[sym].values())),decision=decision(book[sym],origin))
    verify(book);data=dict(schema=SCHEMA,checked_at=utc().isoformat(),origin=origin,next_open=next_open,prior_source=prior,ledger=book,stocks=status,new_issued=new,new_resolved=resolved)
    raw=json.dumps(data,ensure_ascii=False,allow_nan=False);(out/'mlops.json').write_text(raw,encoding='utf-8');render(data,out)
    print('Sprint23 summary',json.dumps(dict(origin=origin,prior=prior,new_issued=new,new_resolved=resolved,stocks={sym:dict(status=x['status'],n=len(book[sym]),matured=x['metrics']['n'],drift=x['decision']['drift']['high'] if x['decision']['drift'] else None,decision=x['decision']['status']) for sym,x in status.items()}),ensure_ascii=False),flush=True)

def test():
    now=dt.datetime(2024,1,3,12,tzinfo=dt.timezone.utc);origin='2024-01-02';targets=['2024-01-03','2024-01-04','2024-01-05'];next_open='2024-01-03T14:30:00+00:00'
    assert can_issue(now,origin,next_open) and not can_issue(dt.datetime(2024,1,3,14,20,tzinfo=dt.timezone.utc),origin,next_open)
    assert psi(np.linspace(0,1,252),np.linspace(0,1,60))<.02 and psi(np.linspace(0,1,252),np.linspace(10,11,60))>.25
    q=dict(symbol='NVDA',origin=origin,issued_at=now.isoformat(),targets=targets,next_open=next_open,score=.6,threshold=.5,alert=True,target_cutoff=.02,drift=dict(status='normal'))
    book=empty();book['NVDA'][origin]=dict(forecast=q,forecast_hash=digest(q),outcome=None,outcome_hash=None);copy=json.loads(json.dumps(book));verify(book)
    f=pd.DataFrame({'close':[100.,103.,106.,109.]},index=[origin]+targets)
    assert mature(book['NVDA'],f,targets[1],now)==0 and mature(book['NVDA'],f,targets[-1],dt.datetime(2024,1,6,tzinfo=dt.timezone.utc))==1
    assert mature(book['NVDA'],f*2,targets[-1],now)==0 and merge(copy,book)['NVDA'][origin]['outcome']['label']==1
    assert metrics(list(book['NVDA'].values()))['status']=='waiting' and metrics(list(book['NVDA'].values()))['tp']==1
    assert decision(book['NVDA'],origin)['status']=='monitor';assert decision(book['NVDA'],targets[-1])['status']=='waiting'
    altered=json.loads(json.dumps(book));altered['NVDA'][origin]['forecast']['score']=.7
    try:verify(altered)
    except ValueError:pass
    else:raise AssertionError('changed forecast accepted')
    print('Sprint23 issuance gate, PSI, immutable ledger merge, maturation and review checks passed',flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('mode',choices=['run','test']);p.add_argument('--out',default='site');a=p.parse_args();test() if a.mode=='test' else run(a.out)
