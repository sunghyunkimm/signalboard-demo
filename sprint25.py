"""Sprint 25: retrospective walk-forward anomaly monitoring and prospective alert audit."""
import argparse, datetime as dt, html, json, math
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest
import sprint21 as s
import sprint23 as live

SCHEMA='signalboard-supervision-v1'
STOCKS={'NVDA':('엔비디아','미국 주식'),'AAPL':('애플','미국 주식'),'MSFT':('마이크로소프트','미국 주식'),'AMD':('AMD','미국 주식'),'005930.KS':('삼성전자','한국 주식'),'000660.KS':('SK하이닉스','한국 주식'),'SPY':('SPDR S&P 500 ETF','ETF'),'QQQ':('Invesco QQQ ETF','ETF'),'^KS11':('KOSPI','시장지수'),'^KQ11':('KOSDAQ','시장지수'),'^GSPC':('S&P 500','시장지수'),'^IXIC':('NASDAQ Composite','시장지수')}
ASSETS={**{k:(v[0],v[1],'price') for k,v in STOCKS.items()},**{k:(v[0],v[1],v[3]) for k,v in s.g.ASSETS.items()}}
GROUPS=sorted(set(v[1] for v in ASSETS.values()))
REF=252;BLOCK=42;TAIL=90;CONTAM=.05

def now():return dt.datetime.now(dt.timezone.utc)
def equities(sym):
    dates,q,adj,url=s.yahoo(sym);is_index=STOCKS[sym][1]=='시장지수'
    if adj is None and not is_index:raise ValueError('adjusted close unavailable')
    vals=adj if adj is not None else q['close'];vol=q.get('volume') or [None]*len(dates)
    rows=[(d,float(v),float(z) if s.r.finite(z) and z>0 else np.nan) for d,v,z in zip(dates,vals,vol) if s.START.isoformat()<=d<s.TODAY.isoformat() and s.r.finite(v) and v>0]
    if len(rows)<REF+100:raise ValueError('insufficient verified daily prices')
    d=pd.DataFrame(rows,columns=['date','close','volume']).drop_duplicates('date',keep='last').sort_values('date').set_index('date')
    volume=d.volume if not is_index and d.volume.notna().mean()>=.95 else None
    return d.close,volume,dict(source='Yahoo Finance '+('adjusted close' if adj is not None else 'index close'),url=url,n=len(d))

def fetch_one(sym):
    try:
        if sym in STOCKS:a,v,m=equities(sym)
        else:
            a,m=s.macro(sym);v=None
            if a is None:raise ValueError('daily source unavailable')
        a=a.sort_index();a=a[a.index<s.TODAY.isoformat()]
        if not a.index.is_unique or not np.isfinite(a.to_numpy(dtype=float)).all():raise ValueError('invalid observation series')
        return sym,a,v,m,None
    except Exception as e:return sym,None,None,{},str(e)[:150]

def features(a,v,kind):
    unit='bp' if kind=='yield' else 'pt' if kind=='vix' else '%'
    if kind in ('yield','vix'):
        factor=100 if kind=='yield' else 1
        one=a.diff()*factor;five=a.diff(5)*factor
    else:
        one=a.pct_change(fill_method=None)*100;five=a.pct_change(5,fill_method=None)*100
    d=pd.DataFrame(dict(move1=one,move5=five,vol20=one.rolling(20,min_periods=20).std(),shock=(one-one.shift(1).rolling(60).mean()).abs()/one.shift(1).rolling(60).std().replace(0,np.nan)))
    fields=list(d.columns)
    if v is not None:
        d['volume_ratio']=v/v.shift(1).rolling(20,min_periods=18).median().replace(0,np.nan);fields.append('volume_ratio')
    gap=pd.Series(pd.to_datetime(a.index),index=a.index).diff().dt.days
    d=d[gap<=7].replace([np.inf,-np.inf],np.nan).dropna(subset=fields)
    return d,fields,unit

def walk(d,fields):
    result=[]
    if len(d)<REF+1:return result
    for pos in range(REF,len(d),BLOCK):
        ref=d.iloc[pos-REF:pos];test=d.iloc[pos:pos+BLOCK]
        assert ref.index[-1]<test.index[0]
        clf=IsolationForest(n_estimators=48,max_samples=min(256,len(ref)),contamination=CONTAM,random_state=25,n_jobs=1)
        clf.fit(ref[fields]);ref_score=np.sort(-clf.score_samples(ref[fields]));scores=-clf.score_samples(test[fields])
        ranks=100*np.searchsorted(ref_score,scores,side='right')/len(ref_score)
        flags=clf.predict(test[fields])==-1
        for (day,row),score,rank,flag in zip(test.iterrows(),scores,ranks,flags):
            result.append(dict(date=str(day),score=round(float(rank),2),is_anomaly=bool(flag),raw_score=round(float(score),6),move1=round(float(row.move1),4),move5=round(float(row.move5),4),vol20=round(float(row.vol20),4),shock=round(float(row.shock),4),volume_ratio=round(float(row.volume_ratio),4) if 'volume_ratio' in fields else None,reference_end=str(ref.index[-1])))
    return result

def asset_report(sym,a,v,m,error):
    name,group,kind=ASSETS[sym];base=dict(id=sym,name=name,group=group,kind=kind,status='unavailable',latest=None,history=[],observations=0,error=error or '',source=m.get('source',''),url=m.get('url',''))
    if a is None:return base,[]
    try:
        d,cols,unit=features(a,v,kind);rows=walk(d,cols)
        if not rows:raise ValueError('insufficient complete historical features')
        latest=rows[-1];age=(s.TODAY-dt.date.fromisoformat(latest['date'])).days;limit=3 if sym in STOCKS or kind in ('crypto','vix') else 7
        base.update(status='stale' if age>limit else 'available',latest=latest,age_days=age,observations=len(a),scored_n=len(rows),fields=cols,unit=unit,history=rows[-TAIL:],start=str(a.index[0]),end=str(a.index[-1]),error='')
        return base,rows
    except Exception as e:base['error']=str(e)[:150];return base,[]

def combine(full):
    byday={}
    for sym,rows in full.items():
        for r in rows:byday.setdefault(r['date'],{})[sym]=r
    events=[];counts={g:sum(v[1]==g for v in ASSETS.values()) for g in GROUPS}
    for day,rows in sorted(byday.items()):
        groups={};flags=[]
        for name in GROUPS:
            available=[k for k in rows if ASSETS[k][1]==name];marked=[k for k in available if rows[k]['is_anomaly']];qualified=len(available)>=math.ceil(counts[name]/2)
            groups[name]=dict(n=len(available),total=counts[name],alerts=len(marked),qualified=qualified,rate=len(marked)/len(available)*100 if available else None)
            if qualified:flags.extend(marked)
        eligible=[g for g,a in groups.items() if a['qualified']];affected=[g for g in eligible if groups[g]['alerts']>0]
        sufficient=len(rows)>=math.ceil(.60*len(ASSETS)) and len(eligible)>=5
        breadth=float(np.mean([groups[g]['rate'] for g in eligible])) if sufficient else None
        status='insufficient' if breadth is None else 'critical' if breadth>=30 and len(affected)>=3 and len(flags)>=3 else 'elevated' if breadth>=20 and len(affected)>=2 and len(flags)>=2 else 'normal'
        events.append(dict(date=day,observed=len(rows),universe=len(ASSETS),eligible_groups=len(eligible),affected_groups=affected,alert_count=len(flags),flagged=sorted(flags),breadth=round(breadth,2) if breadth is not None else None,status=status,groups=groups))
    return events

def episodes(days):
    out=[];last=None
    for d in days:
        if d['status'] not in ('critical','elevated'):continue
        # Consecutive flagged dates may be separated by a weekend; non-flagged intervening dates remain visible in the series.
        if last is None or (pd.Timestamp(d['date'])-pd.Timestamp(last['end'])).days>3:
            last=dict(start=d['date'],end=d['date'],signal_days=0,peak=d,symbols=[],categories=[],critical_days=0);out.append(last)
        last['end']=d['date'];last['signal_days']+=1;last['critical_days']+=int(d['status']=='critical')
        last['symbols']=sorted(set(last['symbols'])|set(d['flagged']));last['categories']=sorted(set(last['categories'])|set(d['affected_groups']))
        if d['breadth']>last['peak']['breadth']:last['peak']=d
    return out

def audit(records):
    done=[r for r in records if r['outcome'] is not None];alerts=[r for r in records if r['forecast']['alert']];mature_alerts=[r for r in done if r['forecast']['alert']]
    tp=sum(bool(r['forecast']['alert']) and r['outcome']['label']==1 for r in done);fp=sum(bool(r['forecast']['alert']) and r['outcome']['label']==0 for r in done);tn=sum(not bool(r['forecast']['alert']) and r['outcome']['label']==0 for r in done);fn=sum(not bool(r['forecast']['alert']) and r['outcome']['label']==1 for r in done)
    def ratio(a,b):return a/b if b else None
    return dict(issued=len(records),resolved=len(done),pending=len(records)-len(done),alerts=len(alerts),pending_alerts=len(alerts)-len(mature_alerts),tp=tp,fp=fp,tn=tn,fn=fn,precision=ratio(tp,tp+fp),recall=ratio(tp,tp+fn),false_alarm=ratio(fp,tp+fp),false_positive_rate=ratio(fp,fp+tn),accuracy=ratio(tp+tn,len(done)),status='ready' if len(done)>=30 and len(mature_alerts)>=10 else 'insufficient_sample')

def audit_ledger(out):
    d=json.loads((out/'mlops.json').read_text(encoding='utf-8'));book=live.verify(d['ledger']);all_records=[r for entries in book.values() for r in entries.values()]
    versions={}
    for r in all_records:
        f=r['forecast'];key=f['symbol']+' / '+('MLflow v'+str(f['registry_version']) if f.get('registry_version') else 'Sprint23 legacy')
        versions.setdefault(key,[]).append(r)
    return dict(checked_at=d['checked_at'],overall=audit(all_records),stocks={k:audit(list(v.values())) for k,v in book.items()},versions={k:audit(v) for k,v in versions.items()},recent=[dict(symbol=r['forecast']['symbol'],origin=r['forecast']['origin'],end=r['forecast']['targets'][-1],model_id=r['forecast']['model_id'],score=r['forecast']['score'],alert=r['forecast']['alert'],outcome=r['outcome']['label'] if r['outcome'] else None) for r in sorted(all_records,key=lambda r:r['forecast']['origin'],reverse=True)[:80]])

def collect():
    s.g.START=s.START
    with ThreadPoolExecutor(max_workers=6) as ex:raw=list(ex.map(fetch_one,ASSETS))
    assets={};full={}
    for sym,a,v,m,error in raw:
        item,rows=asset_report(sym,a,v,m,error);assets[sym]=item;full[sym]=rows
        print('Sprint25 asset',sym,item['status'],item['observations'],item.get('scored_n',0),item['latest']['date'] if item['latest'] else item['error'],flush=True)
    days=combine(full);eligible=[d for d in days if d['status']!='insufficient'];ev=episodes(days)
    return dict(analysis_day=s.TODAY.isoformat(),computed_at=now().isoformat(),assets=assets,days=days,episodes=ev,latest=eligible[-1] if eligible else None)

def get_analysis():
    try:
        remote=json.loads(s.g.fetch(s.g.PAGE+'supervision.json'))
        if remote['schema']==SCHEMA and remote['analysis']['analysis_day']==s.TODAY.isoformat():
            old=remote['analysis'];all_ready=all(a['status']=='available' for a in old['assets'].values());age=(pd.Timestamp(now())-pd.Timestamp(old['computed_at'])).total_seconds()
            if (all_ready and age<6*3600) or age<2*3600:
                print('Sprint25 daily analysis reused',flush=True);return old,'cache'
    except (HTTPError,OSError,ValueError,KeyError) as e:print('Sprint25 previous snapshot unavailable',type(e).__name__,flush=True)
    return collect(),'fresh'

def render(data,out):
    e=lambda x:html.escape(str(x),quote=True)
    fmt=lambda x,n=2:'—' if x is None else f'{x:.{n}f}'
    rate=lambda x:'—' if x is None else f'{x*100:.1f}%'
    labels={'normal':'정상','elevated':'주의','critical':'높음','insufficient':'표본 부족'}
    a=data['analysis'];last=a['latest'];audit_data=data['audit'];o=audit_data['overall']
    def table(headers,rows):return '<div class="scroll"><table><thead><tr>'+''.join('<th>'+e(h)+'</th>' for h in headers)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+e(v)+'</td>' for v in row)+'</tr>' for row in rows)+'</tbody></table></div>'
    p='''<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>SignalBoard — 통합 위험 관제</title><style>*{box-sizing:border-box}body{margin:0;background:#f4f6f9;color:#19283c;font:14px/1.55 system-ui,sans-serif}header{background:white;border-bottom:1px solid #dbe3eb;padding:18px 4vw}header strong{font-size:20px}nav{display:flex;gap:18px;flex-wrap:wrap;margin-top:12px}a{color:#245e9b;text-decoration:none}a:hover{text-decoration:underline}main{max-width:1320px;margin:auto;padding:24px 4vw 50px}h1{font-size:29px;margin:0}h2{font-size:19px;margin:0 0 8px}h3{font-size:16px;margin:18px 0 8px}.muted,p{color:#66778a}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin:20px 0}.card,.panel{background:white;border:1px solid #dbe3eb;border-radius:8px;padding:18px}.card strong{font-size:26px;display:block;font-variant-numeric:tabular-nums}.panel{margin-top:16px}.scroll{overflow:auto}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}td,th{text-align:left;padding:10px 9px;white-space:nowrap;border-bottom:1px solid #e8edf2}th{background:#f6f8fa;font-size:12px}select{border:1px solid #afbfce;background:white;border-radius:4px;padding:8px;font:inherit}.tools{display:flex;gap:16px;align-items:center;flex-wrap:wrap;margin:12px 0}.high{color:#9d3434}.warn{color:#9b5c00}.ok{color:#08754d}.bar{background:#e7edf3;border-radius:3px;min-width:100px;height:10px}.fill{height:10px;background:#4676a6;border-radius:3px}.fill.high{background:#bc7142}svg{width:100%;height:auto;display:block;max-height:270px}.groups{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px}.group{border:1px solid #e0e7ef;border-radius:6px;padding:12px}.group strong{font-size:19px;display:block}footer{color:#66778a;margin-top:20px}@media(max-width:600px){main{padding:16px 12px}.panel{padding:12px}h1{font-size:24px}nav{gap:12px}}</style></head><body><header><strong>SignalBoard</strong><nav><a href="./">시장 개요</a><a href="platform.html">다중 자산</a><a href="globalrisk.html">글로벌 위험지수</a><a href="mlops.html">MLOps 운영</a><a href="registry.html">모델 레지스트리</a><a href="supervision.html" aria-current="page">통합 위험 관제</a></nav></header><main><h1>통합 위험 관제</h1><p>Isolation Forest · 다중 자산 이상 신호 · 시장 위험 이벤트 · 실제 AI 경보 감사</p>'''
    p+='<p>배치 UTC '+e(data['checked_at'])+' · 이상 탐지 계산 UTC '+e(a['computed_at'])+' · '+e(data['analysis_source'])+' · 일봉 지연 반영</p>'
    ready=sum(item['status']=='available' for item in a['assets'].values());anomalies=sum(item['status']=='available' and item['latest'] and item['latest']['is_anomaly'] for item in a['assets'].values());status=labels[last['status']] if last else '대기'
    cards=[('현재 가용 자산',f'{ready}/{len(ASSETS)}'),('최신 자산별 이상',str(anomalies)),('동일 날짜 위험',status),('동일 날짜 관측',last['date'] if last else '—'),('실제 발행 경보',str(o['alerts'])),('확정 경보 적중률',rate(o['precision']))]
    p+='<div class="cards">'+''.join('<div class="card"><span class="muted">'+e(k)+'</span><strong>'+e(v)+'</strong></div>' for k,v in cards)+'</div>'
    p+='<section class="panel"><h2>다중 자산 동시 신호</h2>'
    if last:
        p+='<p>같은 관측일 '+e(last['date'])+' · '+e(last['observed'])+'/'+e(last['universe'])+'개 관측 · '+e(last['eligible_groups'])+'개 그룹 평가 · '+e(last['alert_count'])+'개 이상 · 동일 가중 그룹 이상 비중 '+fmt(last['breadth'])+'%</p><div class="groups">'
        for g,x in last['groups'].items():
            p+='<div class="group"><span>'+e(g)+'</span><strong>'+e(f"{x['alerts']}/{x['n']}")+'</strong><span class="muted">'+e(f"관측 {x['n']}/{x['total']}" if x['qualified'] else '표본 부족 · 집계 제외')+'</span><div class="bar"><div class="fill '+('high' if (x['rate'] or 0)>=30 else '')+'" style="width:'+str(x['rate'] or 0)+'%"></div></div></div>'
        p+='</div><p>이상 자산: '+e(', '.join(last['flagged']) or '없음')+'</p>'
    else:p+='<p>동일 날짜 충분한 데이터가 없습니다.</p>'
    p+='<p class="muted">그룹당 절반 이상 관측, 전체 60% 이상 관측 및 5개 이상 그룹 충족 시만 분석. 동일 날짜는 거래시간이 동일하다는 뜻이 아닙니다. 기준일이 최신 자산별 관측과 달라질 수 있습니다.</p></section>'
    p+='<section class="panel"><h2>Isolation Forest 자산별 이상 탐지</h2><div class="tools"><label>자산군 <select id="group"><option value="all">전체</option>'+''.join('<option>'+e(g)+'</option>' for g in GROUPS)+'</select></label><label><input type="checkbox" id="flag"> 이상 신호만</label></div><div class="scroll"><table><thead><tr><th>자산</th><th>분류</th><th>관측일</th><th>이상 백분위</th><th>1관측 변화</th><th>5관측 변화</th><th>20관측 변동성</th><th>상대 거래량</th><th>상태</th><th>학습 기준 종료</th><th>출처</th></tr></thead><tbody>'
    for sym,x in sorted(a['assets'].items(),key=lambda kv:-((kv[1]['latest'] or {}).get('score',-1))):
        r=x['latest'];flag=x['status']=='available' and r and r['is_anomaly'];state='이상 감지' if flag else '정상' if x['status']=='available' else '지연' if x['status']=='stale' else '미수집'
        p+='<tr data-group="'+e(x['group'])+'" data-flag="'+str(int(bool(flag)))+'"><td><strong>'+e(sym)+'</strong><div class="muted">'+e(x['name'])+'</div></td><td>'+e(x['group'])+'</td><td>'+e(r['date'] if r else '—')+'</td><td>'+e(fmt(r['score']) if r else '—')+'</td>'+''.join('<td>'+e(fmt(r[k])+' '+x['unit'] if r else '—')+'</td>' for k in ('move1','move5','vol20'))+'<td>'+e(fmt(r['volume_ratio']) if r else '—')+'</td><td class="'+('high' if flag else 'ok' if x['status']=='available' else 'warn')+'">'+e(state)+'</td><td>'+e(r['reference_end'] if r else '—')+'</td><td>'+e(x['source'] or x['error'])+'</td></tr>'
    p+='</tbody></table></div><p>각 자산의 직전 252개 완전 관측을 학습, 다음 42개 관측을 순서대로 검사. 이상 백분위는 학습 표본보다 얼마나 이례적인지 나타내며 확률이나 가격 하락 예측이 아닙니다. 금리 bp, VIX pt, 기타 %.</p></section>'
    p+='<section class="panel"><h2>시장 위험 이벤트 타임라인</h2><p>충분한 표본에서 감지된 위험 비중 (최근 120 관측일). 20% 이상 및 2개 그룹 이상은 주의, 30% 이상 및 3개 그룹 이상은 높은 위험 후보입니다.</p>'
    series=[d for d in a['days'] if d['breadth'] is not None][-120:];w=920;h=230
    if len(series)>1:
        X=lambda i:50+850*i/(len(series)-1);Y=lambda v:192-1.65*v
        p+='<svg viewBox="0 0 920 230" role="img" aria-label="최근 동시 이상 신호 지수">'+''.join(f'<line x1="50" y1="{Y(n)}" x2="900" y2="{Y(n)}" stroke="'+('#d99755' if n in (20,30) else '#dce5ed')+'" stroke-dasharray="'+('5 4' if n in (20,30) else '0')+'"/><text x="42" y="'+str(Y(n)+4)+'" text-anchor="end" font-size="11" fill="#66778a">'+str(n)+'%</text>' for n in (0,20,30,50,100))+'<polyline fill="none" stroke="#245e9b" stroke-width="2" points="'+ ' '.join(f'{X(i):.1f},{Y(d["breadth"]):.1f}' for i,d in enumerate(series))+'"/>'
        for i,d in enumerate(series):
            if d['status']!='normal':p+=f'<circle cx="{X(i):.1f}" cy="{Y(d["breadth"]):.1f}" r="3.5" fill="'+('#ae3b40' if d['status']=='critical' else '#b87a39')+'"><title>'+e(d['date']+' '+fmt(d['breadth'])+'%')+'</title></circle>'
        p+='<text x="50" y="216" font-size="12" fill="#66778a">'+e(series[0]['date'])+'</text><text x="900" y="216" text-anchor="end" font-size="12" fill="#66778a">'+e(series[-1]['date'])+'</text></svg>'
    else:p+='<p>시계열 표본 부족.</p>'
    p+='<h3>감지된 이벤트 구간 (최근 30건 / 전체 '+e(len(a['episodes']))+'건)</h3>'+table(['시작','종료','신호일','높음 일수','최고 비중','최고 관측일','영향 자산군','이상 자산'],[[x['start'],x['end'],x['signal_days'],x['critical_days'],fmt(x['peak']['breadth'])+'%',x['peak']['date'],', '.join(x['categories']),', '.join(x['symbols'])] for x in reversed(a['episodes'][-30:])])+'<p>최대 3일 간격의 감지일을 하나로 묶은 통계적 위험 후보입니다. 특정 역사적 위기 또는 뉴스 인과관계를 확정하지 않습니다. 수정된 장기 시세 기반 후향 워크포워드 결과이며 과거 실시간 발행 이력은 아닙니다.</p></section>'
    p+='<section class="panel"><h2>AI 위험 경보 적중률</h2><p>실제 저장된 MLOps 미래 3거래일 고변동성 예측 원장의 확정 결과만 평가합니다. Isolation Forest의 이상 신호와는 다른 지표입니다.</p>'
    def audit_rows(items):return [[k,v['issued'],v['resolved'],v['alerts'],v['pending_alerts'],v['tp'],v['fp'],v['tn'],v['fn'],rate(v['precision']),rate(v['recall']),rate(v['false_alarm']),'표본 충분' if v['status']=='ready' else '표본 부족'] for k,v in items]
    headers=['대상','발행','결과 확정','경보','경보 대기','TP','FP','TN','FN','경보 적중률','재현율','오경보 비율','상태']
    p+=table(headers,audit_rows([('전체',o)]+list(audit_data['stocks'].items())))+'<p>경보 적중률 = TP / (TP + FP), 오경보 비율 = FP / (TP + FP). 미확정 예측은 분모에 넣지 않으며 분모 0은 — 처리. 확정 예측 30개 및 확정 경보 10개 미만은 탐색적 표본 부족으로 표시.</p><h3>모델 버전별 성능</h3>'+table(headers,audit_rows(list(audit_data['versions'].items())))+'<h3>최근 실제 발행 이력</h3>'+table(['종목','기준일','평가 종료','모델 ID','점수','경보','실제 결과'],[[r['symbol'],r['origin'],r['end'],r['model_id'],rate(r['score']),'경보' if r['alert'] else '기준 미만','대기' if r['outcome'] is None else '고변동' if r['outcome'] else '기준 미만'] for r in audit_data['recent']])+'</section>'
    p+='<section class="panel"><h2>데이터 및 운영 기준</h2><p>최대 5년 일별 가격 · 금리 · 글로벌 지표. 42개 관측마다 이전 252개 관측으로 Isolation Forest(48 trees, 학습 오염률 5%) 재학습. 1/5관측 변화, 20관측 변동성, 이전 60관측 대비 변화 충격, 가용 시 거래량 비율을 사용합니다. 거래일과 자산별 관측일은 다를 수 있고, 뉴스 감성은 장기 공통 데이터가 부족해 이상 탐지에 포함하지 않습니다. 자산별 계산은 최대 6시간 캐시 활용, 일부 미수집은 2시간 이후 재시도. 경보 감사 및 웹페이지는 기존 30분 배치마다 갱신 시도합니다.</p></section><footer>교육 연구용 · <a href="supervision.json">전체 분석 JSON</a> · <a href="mlops.html">실제 예측 원장</a> · 투자 판단 또는 실시간 위험 보장 아님</footer></main><script>const g=document.getElementById("group"),f=document.getElementById("flag");function filter(){document.querySelectorAll("[data-group]").forEach(x=>x.hidden=(g.value!=="all"&&x.dataset.group!==g.value)||(f.checked&&x.dataset.flag!=="1"))}g.onchange=filter;f.onchange=filter</script></body></html>'
    (out/'supervision.html').write_text(p,encoding='utf-8')
    for name in ('index.html','platform.html','globalrisk.html','macroglobal.html','mlops.html','registry.html','portfolio.html'):
        f=out/name
        if f.exists():
            txt=f.read_text(encoding='utf-8');link='<a href="supervision.html">통합 위험 관제</a>'
            if 'href="supervision.html"' not in txt:f.write_text(txt.replace('</nav>',link+'</nav>',1) if '</nav>' in txt else txt.replace('</body>',link+'</body>',1),encoding='utf-8')

def run(out):
    out=Path(out);analysis,source=get_analysis();data=dict(schema=SCHEMA,checked_at=now().isoformat(),analysis=analysis,analysis_source=source,audit=audit_ledger(out));(out/'supervision.json').write_text(json.dumps(data,ensure_ascii=False,allow_nan=False),encoding='utf-8');render(data,out)
    last=analysis['latest'];print('Sprint25 summary',json.dumps(dict(assets=len(ASSETS),available=sum(x['status']=='available' for x in analysis['assets'].values()),latest=last,episodes=len(analysis['episodes']),audit=data['audit']['overall']),ensure_ascii=False),flush=True)

def test():
    rng=np.random.default_rng(25);dates=pd.bdate_range('2022-01-03',periods=500).strftime('%Y-%m-%d');a=pd.Series(100*np.exp(np.cumsum(rng.normal(0,.01,len(dates)))),index=dates)
    a.iloc[-1]*=1.8;d,fields,_=features(a,None,'price');rows=walk(d,fields);assert rows[-1]['is_anomaly'] and all(r['reference_end']<r['date'] for r in rows)
    before=walk(d.iloc[:-1],fields);assert rows[:-1]==before
    day='2024-01-02';all_rows={k:[dict(date=day,is_anomaly=True)] for k in ASSETS};assert combine(all_rows)[0]['status']=='critical' and combine({'NVDA':all_rows['NVDA']})[0]['status']=='insufficient';assert len(episodes(combine(all_rows)))==1
    fixture=[dict(forecast=dict(alert=True),outcome=dict(label=1)),dict(forecast=dict(alert=True),outcome=dict(label=0)),dict(forecast=dict(alert=True),outcome=None),dict(forecast=dict(alert=False),outcome=dict(label=1))];m=audit(fixture);assert m['tp']==m['fp']==m['fn']==1 and m['precision']==.5 and m['pending_alerts']==1 and audit([])['precision'] is None
    print('Sprint25 walk-forward/no-lookahead, shock detection, cross-asset coverage and pending-alert audit tests passed',flush=True)
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('mode',choices=['test','run']);p.add_argument('--out',default='site');a=p.parse_args();test() if a.mode=='test' else run(a.out)
