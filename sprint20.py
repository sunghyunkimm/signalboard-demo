"""Sprint20: cross-asset stress percentile and paired retrospective LightGBM.
No raw global history is published. No trade signal or calibrated probability claim.
"""
import argparse, datetime as dt, json, html, math, statistics
from pathlib import Path
import numpy as np
import pandas as pd
from sklearn.metrics import f1_score
import lightgbm as lgb
import risk_engine as r
import sprint19 as g

GLOBAL=['g_eurusd','g_usdjpy','g_us2y','g_spread','g_gold','g_silver','g_wti','g_btc','g_eth','g_vix']
REL={'EURUSD':'g_eurusd','USDJPY':'g_usdjpy','GOLD':'g_gold','SILVER':'g_silver','WTI':'g_wti','BTC':'g_btc','ETH':'g_eth'}
GROUPS=['환율','국채금리','원자재','가상자산','변동성']
MIN_CORE=100;MIN_NEWS=80;LAG=10

def read(p):return json.loads(Path(p).read_text(encoding='utf-8'))
def finite(x):return r.finite(x)
def percentile(x,ref):return float(100*((ref<x).sum()+.5*(ref==x).sum())/len(ref))
def level(x):return '보류' if x is None else '높음' if x>=80 else '주의' if x>=60 else '보통' if x>=40 else '낮음'
def stress(history,snapshot):
    items=[];groups={}
    for a in snapshot['assets']:
        k=a['id'];kind=a['kind'];rec=history.get(k)
        if not rec or a['status']!='available':continue
        s=rec[0];shock=s if kind=='vix' else s.diff(5).abs()*100 if kind=='yield' else s.pct_change(5,fill_method=None).abs()*100
        shock=shock.dropna();ref=shock.iloc[-121:-1]
        if len(ref)<60:continue
        score=percentile(shock.iloc[-1],ref);group=a['group'];groups.setdefault(group,[]).append(score)
        items.append(dict(id=k,name=a['name'],group=group,date=a['date'],score=round(score,2),n=len(ref),basis='VIX 수준' if kind=='vix' else '5개 관측 간격 절대 금리 변화' if kind=='yield' else '5개 관측 간격 절대 수익률',source=a['source']))
    group_scores={k:round(statistics.mean(v),2) for k,v in groups.items()};score=round(statistics.mean(group_scores.values()),2) if len(items)>=9 and set(groups)==set(GROUPS) else None
    return dict(score=score,status=level(score),coverage=len(items),groups=group_scores,components=items,alerts=[x for x in items if x['score']>=90])

def asof(s,origin,change=False):
    end=(pd.Timestamp(origin)-pd.Timedelta(days=LAG)).strftime('%Y-%m-%d');start=(pd.Timestamp(origin)-pd.Timedelta(days=25)).strftime('%Y-%m-%d')
    v=s.loc[:end]
    if v.empty or v.index[-1]<start:return None
    if change:
        if len(v)<6:return None
        return float(v.iloc[-1]/v.iloc[-6]-1)
    return float(v.iloc[-1])
def global_features(history,origin):
    def get(k,change=False):return asof(history[k][0],origin,change) if k in history else None
    x={v:get(k,True) for k,v in REL.items()};x['g_us2y']=get('US2Y');ten=get('US10Y');two=x['g_us2y'];x['g_spread']=ten-two if finite(ten) and finite(two) else None;x['g_vix']=get('VIX')
    return x

def base_features(row,h):
    d=pd.Timestamp(row['date']);end=(d-pd.Timedelta(days=LAG)).strftime('%Y-%m-%d');start=(d-pd.Timedelta(days=25)).strftime('%Y-%m-%d')
    for name,key in [('us10y','DGS10'),('usdkrw','DEXKOUS'),('fed_broad_dollar','DTWEXBGS')]:
        values=[(day,v) for day,v in h['macros'].get(key,{}).items() if start<=day<=end and finite(v)];row[name]=max(values)[1] if values else None
    return row

def news_observations(h):
    obs={};seen=set()
    for d,e in sorted(h['days'].items()):
        if e.get('status')!='ok':continue
        scores=e.get('scores',{});obs[d]=[float(v) for k,v in scores.items() if k not in seen and finite(v) and abs(v)<=1];seen.update(scores)
    return obs

def news_features(d,f,obs):
    # Only the previous three scheduled sessions: exclude origin day in full.
    i=f.index.get_loc(d);window=f.index[max(0,i-3):i]
    if len(window)!=3 or not all(x in obs for x in window):return {}
    vals=[obs[x] for x in window if obs[x]]
    if not vals:return {}
    return dict(zip(r.NEWS,[statistics.mean(statistics.mean(v) for v in vals),len(vals),sum(map(len,vals))]))

def fit(rows,variants,minimum,current):
    result={'status':'waiting','eligible_rows':len(rows),'required_rows':minimum,'models':{},'shap':[],'forecast':None}
    if len(rows)<minimum:result['reason']='공통 성숙 표본 부족';return result
    try:tr,va,te,cutoff=r.chronological(rows)
    except ValueError as e:result['reason']=str(e);return result
    result.update(status='ready',cutoff=cutoff,split={k:dict(n=len(z),start=z.date.iloc[0],end=z.date.iloc[-1],positive=int(z.label.sum()),last_target_end=z.target_end.max()) for k,z in [('train',tr),('validation',va),('test',te)]},purged=len(rows)-len(tr)-len(va)-len(te))
    for name,fields in variants.items():
        model=lgb.LGBMClassifier(**r.PARAMS);model.fit(tr[fields],tr.label,eval_set=[(va[fields],va.label)],eval_metric='binary_logloss',callbacks=[lgb.early_stopping(20,first_metric_only=True,verbose=False),lgb.log_evaluation(0)])
        vp=model.predict_proba(va[fields])[:,1];threshold=float(max(np.arange(.10,.901,.025).round(3),key=lambda z:(f1_score(va.label,vp>=z,zero_division=0),z))) if va.label.nunique()==2 else .5
        p=model.predict_proba(te[fields])[:,1];metrics=r.stats(te.label,p,threshold)
        if te.label.nunique()<2:metrics['auc']=None;metrics['f1']=None
        result['models'][name]=dict(test=metrics,threshold=threshold,features=fields,trees=int(model.best_iteration_),threshold_source='validation F1' if va.label.nunique()==2 else 'fixed 0.5; one-class validation')
        if name!=list(variants)[-1]:continue
        booster=model.booster_;X=te[fields];contrib=np.asarray(booster.predict(X,pred_contrib=True));raw=np.asarray(booster.predict(X,raw_score=True));error=float(np.max(np.abs(contrib.sum(axis=1)-raw)))
        if error>1e-6:raise ValueError('TreeSHAP additivity failed')
        result['shap']=sorted([dict(feature=k,mean_abs=round(float(np.abs(contrib[:,i]).mean()),6),last=round(float(contrib[-1,i]),6)) for i,k in enumerate(fields)],key=lambda a:-a['mean_abs']);result['shap_date']=str(te.date.iloc[-1]);result['shap_additivity_error']=error
        if current and r.complete(current,fields):
            cx=pd.DataFrame([current])[fields];prob=float(model.predict_proba(cx)[0,1]);cc=np.asarray(booster.predict(cx,pred_contrib=True))[0];result['forecast']=dict(origin=current['date'],score=prob,threshold=threshold,alert=bool(prob>=threshold),model=name,top=sorted([dict(feature=k,value=round(float(cc[i]),6)) for i,k in enumerate(fields)],key=lambda a:-abs(a['value']))[:5])
    return result

NAMES={'baseline':'Baseline · 가격 + 기존 거시','sentiment':'Sentiment · 기존 + 뉴스','proposed':'Global · 비교 대상 + 글로벌'}
LABELS={'return_1d':'주가 1일 수익률','volatility_10':'10일 변동성','rsi_14':'RSI','ma_ratio':'이동평균 괴리','volume_ratio':'거래량 비율','us10y':'미 10년 금리','usdkrw':'달러/원','fed_broad_dollar':'달러 광의지수','gdelt_sentiment_3session':'뉴스 감성','gdelt_scored_days':'뉴스 관측일','gdelt_observed_count':'기사 관측량','g_eurusd':'유로/달러 변화','g_usdjpy':'달러/엔 변화','g_us2y':'미 2년 금리','g_spread':'10Y−2Y 금리차','g_gold':'금 가격 변화','g_silver':'은 가격 변화','g_wti':'원유 변화','g_btc':'BTC 변화','g_eth':'ETH 변화','g_vix':'VIX 수준'}

def render(out,d):
    E=lambda x:html.escape(str(x),quote=True)
    F=lambda x,n=3:'—' if x is None else f'{x:.{n}f}'
    st=d['stress'];score=st['score'];color={'높음':'#a93139','주의':'#aa6900','보통':'#245e9b','낮음':'#15704b','보류':'#667789'}[st['status']]
    def bar(x,c='#245e9b'):return '<div class="track"><div style="width:'+str(max(0,min(100,x)))+'%;background:'+c+'"></div></div>'
    def experiment(e,title):
        s='<section class="panel"><h2>'+E(title)+'</h2><p>공통 표본 '+str(e['eligible_rows'])+'건 / 최소 '+str(e['required_rows'])+'건 · 같은 학습·검증·테스트 기간</p>'
        if e['status']!='ready':return s+'<p class="notice">비교 보류: '+E(e.get('reason',''))+'</p></section>'
        s+='<div class="scroll"><table><thead><tr><th>모델</th><th>F1</th><th>ROC-AUC</th><th>Accuracy</th><th>Brier ↓</th><th>Test n</th></tr></thead><tbody>'
        for k,v in e['models'].items():
            m=v['test'];s+='<tr><td>'+E(NAMES[k])+'</td>'+''.join('<td>'+F(m[x])+'</td>' for x in ('f1','auc','accuracy','brier'))+'<td>'+str(m['n'])+'</td></tr>'
        s+='</tbody></table></div>';ref='sentiment' if 'sentiment' in e['models'] else 'baseline';a=e['models'][ref]['test'];b=e['models']['proposed']['test'];s+='<p>글로벌 피처 추가 Δ F1 '+F(b['f1']-a['f1'] if a['f1'] is not None and b['f1'] is not None else None)+' · Δ AUC '+F(b['auc']-a['auc'] if a['auc'] is not None and b['auc'] is not None else None)+'</p>'
        s+='<p>'+E(' / '.join(k+' '+str(v['n'])+'건 '+v['start']+'~'+v['end']+' (고변동 '+str(v['positive'])+'건)' for k,v in e['split'].items()))+' · 경계 제거 '+str(e['purged'])+'건</p><p>학습 구간 RMS 75분위 기준 '+F(e['cutoff']*100,2)+'%. 한 클래스뿐인 테스트의 F1/AUC는 표시하지 않습니다.</p></section><section class="panel"><h2>TreeSHAP · '+E(title)+'</h2><p>테스트 세트 평균 절대 기여도 (log-odds) / 마지막 테스트 관측일 '+E(e['shap_date'])+'의 방향성 기여도. 양수는 모델 위험 점수를 높이는 방향입니다.</p><div class="scroll"><table><thead><tr><th>피처</th><th>평균 |SHAP|</th><th>마지막 SHAP</th></tr></thead><tbody>'
        top=max([x['mean_abs'] for x in e['shap']]+[1e-12])
        for x in e['shap']:s+='<tr><td>'+E(LABELS.get(x['feature'],x['feature']))+'</td><td>'+bar(x['mean_abs']/top*100)+F(x['mean_abs'])+'</td><td>'+F(x['last'])+'</td></tr>'
        return s+'</tbody></table></div><p>가산성 오차 '+E(format(e['shap_additivity_error'],'.2e'))+' · 인과관계 아님.</p></section>'
    fc=[]
    for k,e in d['experiments'].items():
        f=e.get('forecast');fc.append('<article class="card"><small>'+E(k)+'</small><strong>'+('경보' if f['alert'] else '기준 미만' if f else '보류')+'</strong>' if f else '<article class="card"><small>'+E(k)+'</small><strong>보류</strong>')
        if f:fc[-1]+='<p>'+E(f['origin'])+' · 모델 점수 '+F(f['score'])+' / 검증 임계값 '+F(f['threshold'])+'</p><p>'+E(' · '.join(LABELS.get(x['feature'],x['feature'])+' '+F(x['value']) for x in f['top']))+'</p>'
        else:fc[-1]+='<p>현재 완료 거래일의 가격·피처 또는 학습 표본 부족</p>'
        fc[-1]+='</article>'
    s='''<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SignalBoard — 글로벌 시장 위험지수</title><style>*{box-sizing:border-box}body{font:14px/1.6 system-ui,sans-serif;background:#f5f7f9;color:#19283c;margin:0}header{background:white;padding:18px 4vw;border-bottom:1px solid #dbe3eb}header b{font-size:21px}nav{display:flex;flex-wrap:wrap;gap:16px;margin-top:10px}a{color:#245e9b;text-decoration:none}a:hover{text-decoration:underline}main{max-width:1220px;margin:auto;padding:24px 4vw}h1{font-size:28px;margin:0}h2{font-size:19px;margin:0 0 10px}p{color:#607487;margin:8px 0}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px;margin:16px 0}.panel,.card{padding:18px;border:1px solid #dbe3eb;border-radius:8px;background:white}.panel{margin:16px 0}.card strong{display:block;font-size:28px}.scroll{overflow:auto}table{width:100%;border-collapse:collapse;white-space:nowrap}td,th{text-align:left;border-bottom:1px solid #e5ebf0;padding:9px}th{background:#f3f6f8}.track{display:inline-block;width:110px;background:#e8edf2;height:8px;margin-right:12px;vertical-align:middle;border-radius:4px}.track div{height:100%;border-radius:4px}.notice{background:#fff5e4;padding:12px}small{color:#607487}@media(max-width:600px){main{padding:16px 12px}.panel{padding:12px}}</style></head><body><header><b>SignalBoard</b><nav><a href="./">시장 개요</a><a href="platform.html">다중 자산</a><a href="macroglobal.html">글로벌 자산</a><a href="portfolio.html">포트폴리오</a><a href="globalrisk.html" aria-current="page">글로벌 위험지수</a></nav></header><main><h1>글로벌 시장 위험지수</h1><p>자산 간 스트레스 관측 · NVDA LightGBM 고변동성 비교 연구</p>'''
    s+='<p>갱신 UTC '+E(d['generated'])+'</p><div class="grid"><article class="card"><small>글로벌 시장 스트레스</small><strong style="color:'+color+'">'+F(score,1)+' / 100</strong><p>'+E(st['status'])+' · '+str(st['coverage'])+'/12 지표</p>'+bar(score or 0,color)+'</article><article class="card"><small>90백분위 이상 변동</small><strong>'+str(len(st['alerts']))+'건</strong><p>'+E(', '.join(x['name'] for x in st['alerts']) or '해당 없음')+'</p></article></div><section class="panel"><h2>자산군별 위험</h2>'
    for k in GROUPS:s+='<p>'+E(k)+' · '+F(st['groups'].get(k),1)+' '+bar(st['groups'].get(k,0))+'</p>'
    s+='<p>최근 5개 관측 간격 절대 변화(VIX는 수준)를 직전 최대 120개 관측치와 비교한 백분위. 최소 60개 참조 관측, 5개 자산군 평균 동일 가중. 9개 이상 및 모든 자산군 필요. 0~40 미만 낮음, 40~60 보통, 60~80 주의, 80 이상 높음. 확률이나 매수·매도 신호 아님.</p><div class="scroll"><table><thead><tr><th>자산</th><th>스트레스 백분위</th><th>관측일</th><th>비교 관측 수</th><th>지표</th><th>출처</th></tr></thead><tbody>'
    for x in sorted(st['components'],key=lambda v:-v['score']):s+='<tr><td>'+E(x['name'])+'</td><td>'+bar(x['score'])+F(x['score'],1)+'</td><td>'+E(x['date'])+'</td><td>'+str(x['n'])+'</td><td>'+E(x['basis'])+'</td><td>'+E(x['source'])+'</td></tr>'
    s+='</tbody></table></div></section><section class="panel"><h2>현재 AI 위험 경보</h2><div class="grid">'+''.join(fc)+'</div><p>학습 구간 모델을 현재 완료 거래일에 적용한 연구 점수이며 확률 보정되지 않았습니다. 다음 거래 시작 전이며 최신 가격과 모든 피처가 확보될 때만 표시합니다.</p></section>'
    for k,e in d['experiments'].items():s+=experiment(e,k)
    s+='<section class="panel"><h2>검증 기준</h2><p>NVDA 향후 3거래일 수익률 RMS 고변동성 분류. 기존 risk_engine의 LightGBM 설정 재사용. 60/20/20 시간순 분할, 경계 타깃 누출 제거, 학습 구간 75분위 타깃, 검증 임계값. 글로벌·기존 거시 데이터는 관측일 10일 지연 및 최대 25일 허용, 뉴스는 이전 3개 거래일만 포함. 뉴스 공통 표본 실험은 최소 80건의 탐색적 비교. 뉴스 없는 전체 표본과 뉴스 공통 표본의 지표를 직접 비교하지 않습니다. 수정된 과거 데이터의 후향 실험으로 실제 시점별 발표본을 보장하지 않으며 전향 성능이 아닙니다. 금·은 선물과 현물은 혼동하지 않습니다. 신규 글로벌 자료는 메모리에서만 처리하며 원시 이력을 추가 게시하지 않습니다. 경보는 대시보드 표시 방식입니다.</p><a href="globalrisk.json">집계 검증 JSON</a></section></main></body></html>'
    (out/'globalrisk.html').write_text(s,encoding='utf-8')

def run(out):
    out=Path(out);g.run(out);history=g.HISTORY;snapshot=read(out/'macroglobal.json');h=read(out/'history.json');now=dt.datetime.now(dt.timezone.utc)
    raw=list(h['prices'].values());valid=set(r.schedule(min(h['prices']),max(h['prices'])).index.strftime('%Y-%m-%d')) if raw else set();f=r.build_prices([x for x in raw if x['date'] in valid]);obs=news_observations(h)
    core=[];news=[]
    for row in r.rows_from_prices(f):
        base_features(row,h);row.update(global_features(history,row['date']))
        if not r.complete(row,r.BASE+GLOBAL):continue
        core.append(row.copy());row.update(news_features(row['date'],f,obs))
        if r.complete(row,r.BASE+r.NEWS+GLOBAL):news.append(row)
    current=None;gate=r.current_origin(f,now)
    if gate:
        origin=gate[0];current={'date':origin,**r.feature_map(f.loc[origin],r.PRICE)};base_features(current,h);current.update(global_features(history,origin));current.update(news_features(origin,f,obs))
    a=fit(core,{'baseline':r.BASE,'proposed':r.BASE+GLOBAL},MIN_CORE,current)
    b=fit(news,{'baseline':r.BASE,'sentiment':r.BASE+r.NEWS,'proposed':r.BASE+r.NEWS+GLOBAL},MIN_NEWS,current)
    d=dict(schema='signalboard-globalrisk-v20',generated=now.isoformat(),stress=stress(history,snapshot),experiments={'전체 공통 표본 · 글로벌 효과':a,'뉴스 공통 표본 · 감성 및 글로벌 효과':b},feature_coverage={k:len(v[0]) for k,v in history.items()},target='NVDA next-three-session RMS high-volatility',publication_lag_days=LAG)
    (out/'globalrisk.json').write_text(json.dumps(d,ensure_ascii=False,allow_nan=False),encoding='utf-8');render(out,d)
    for name in ('index.html','platform.html','macroglobal.html','portfolio.html','risk.html'):
        p=out/name
        if p.exists():
            s=p.read_text(encoding='utf-8')
            if 'href="globalrisk.html"' not in s:p.write_text(s.replace('</nav>','<a href="globalrisk.html">글로벌 위험지수</a></nav>',1),encoding='utf-8')
    print('Sprint20 summary',json.dumps({'stress':d['stress']['score'],'coverage':d['stress']['coverage'],'experiments':{k:{'status':v['status'],'eligible_rows':v['eligible_rows'],'models':{m:q['test'] for m,q in v['models'].items()},'reason':v.get('reason'),'forecast':v.get('forecast') is not None,'shap_count':len(v['shap'])} for k,v in d['experiments'].items()}},ensure_ascii=False),flush=True)

def test():
    s=pd.Series([100.,101.,102.,103.,104.,105.,106.,999.],index=pd.date_range('2026-01-01',periods=8).strftime('%Y-%m-%d'))
    assert asof(s,'2026-01-17')==106 and asof(s,'2026-01-17',True)==106/101-1
    assert asof(s,'2026-02-15') is None and percentile(4,pd.Series([1,2,3]))==100 and percentile(2,pd.Series([1,2,3]))==50
    assert level(80)=='높음' and stress({}, {'assets':[]})['score'] is None
    assert fit([],{},100,None)['status']=='waiting'
    print('Sprint20 lag, percentile, missing coverage and sample gate tests passed')

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('mode',choices=['run','test']);p.add_argument('--out',default='site');a=p.parse_args();test() if a.mode=='test' else run(a.out)
