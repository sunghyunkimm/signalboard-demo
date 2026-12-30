"""Sprint36: shared presentation layer over existing generated site; preserve data and app scripts."""
import argparse, html, json, re, subprocess, tempfile
from html.parser import HTMLParser
from pathlib import Path

GROUPS = [
 ('시장 개요', [('index.html','시장 개요'),('marketwide.html','국내외·ETF·지수'),('platform.html','통합 리스크'),('macroglobal.html','글로벌 자산'),('globalrisk.html','글로벌 위험지수'),('supervision.html','위험 관제')]),
 ('종목 분석', [('multi.html','종목별 AI 분석'),('explore.html','종목 탐색'),('news.html','뉴스 감성'),('risk.html','AI 리스크 예측'),('explain.html','SHAP 근거'),('fundamentals32.html','재무 건전성'),('valuation33.html','기업 가치평가')]),
 ('AI 리서치', [('research-agent.html','뉴스 리서치'),('rag30.html','금융 질의응답'),('research31.html','복합 리서치')]),
 ('포트폴리오', [('portfolio.html','분산 투자'),('allocation35.html','AI 자산배분'),('stress34.html','스트레스 테스트'),('backtest.html','백테스트')]),
 ('연구·운영', [('research.html','과거 연구'),('ablation.html','감성 검증'),('walkforward.html','Walk-Forward'),('optimization.html','모델 최적화'),('mlops.html','MLOps'),('registry.html','모델 버전'),('rag27.html','검색 평가'),('rag28.html','RAG 모니터링'),('rag29.html','답변 검증')])]
PAGES={p:i for i,(_,items) in enumerate(GROUPS) for p,_ in items}

class Regions(HTMLParser):
    """Locate real markup without rewriting scripts/styles or serialized data."""
    def __init__(self,s):
        super().__init__(convert_charrefs=False);self.s=s;self.lines=[0]+[m.end() for m in re.finditer('\n',s)];self.starts={};self.regions=[];self.body=None;self.head_end=None;self.body_end=None
        self.feed(s)
    def pos(self):
        l,c=self.getpos();return self.lines[l-1]+c
    def handle_starttag(self,tag,attrs):
        pos=self.pos();end=pos+len(self.get_starttag_text());
        if tag=='body' and self.body is None:self.body=end
        if tag in ('header','section','aside'):self.starts.setdefault(tag,[]).append(pos)
    def handle_endtag(self,tag):
        pos=self.pos();end=self.s.find('>',pos)+1
        if tag=='head':self.head_end=pos
        if tag=='body':self.body_end=pos
        if self.starts.get(tag):self.regions.append((tag,self.starts[tag].pop(),end))

def esc(s):return html.escape(s,quote=True)
def header(page):
    active=PAGES[page]
    def link(file,label,attr=''):return '<a href="'+esc(file)+'"'+attr+'>'+esc(label)+'</a>'
    top=''.join(link(items[0][0],title,' class="sb36-selected"'+(' aria-current="page"' if items[0][0]==page else '') if i==active else '') for i,(title,items) in enumerate(GROUPS))
    sub=''.join(link(file,label,' class="sb36-selected" aria-current="page"' if file==page else '') for file,label in GROUPS[active][1])
    return '<header class="sb36-shell" data-sb36="v1"><div class="sb36-top"><a class="sb36-brand" href="index.html">SignalBoard<span>.</span></a><nav class="sb36-primary" aria-label="주 메뉴">'+top+'</nav></div><div class="sb36-sub"><nav class="sb36-tabs" aria-label="'+esc(GROUPS[active][0])+' 하위 메뉴">'+sub+'</nav></div></header>'

CSS=r'''<style id="sb36-style">
:root{--sb-ink:#192e43;--sb-muted:#526679;--sb-accent:#176a89;--sb-bg:#f4f7fa;--sb-border:#dbe4ec;--sb-surface:#fff;--sb-radius:8px;--sb-width:1240px;--sb-font:system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI","Apple SD Gothic Neo","Noto Sans KR",sans-serif}
html{background:var(--sb-bg);color-scheme:light}body{margin:0!important;padding:0!important;background:var(--sb-bg)!important;color:var(--sb-ink);font-family:var(--sb-font)!important;font-size:14px;line-height:1.55;min-width:0!important}body *{box-sizing:border-box}
header.sb36-shell{position:relative!important;inset:auto!important;display:block!important;width:100%!important;max-width:none!important;margin:0!important;padding:0!important;background:#fff!important;color:var(--sb-ink)!important;border:0!important;border-bottom:1px solid var(--sb-border)!important;box-shadow:none!important;z-index:10!important;font-family:var(--sb-font)!important}
.sb36-top{max-width:var(--sb-width);margin:0 auto;min-height:64px;display:flex;align-items:center;gap:38px;padding:0 24px}.sb36-brand{flex-shrink:0;font-size:24px!important;font-weight:800!important;line-height:1.3!important;letter-spacing:-1.2px;color:#17334a!important;text-decoration:none!important;white-space:nowrap}.sb36-brand span{color:var(--sb-accent)!important}
header.sb36-shell nav.sb36-primary,header.sb36-shell nav.sb36-tabs{display:flex!important;align-items:center!important;gap:4px!important;flex:1!important;flex-wrap:wrap!important;margin:0!important;padding:0!important;max-width:none!important;min-width:0!important;background:none!important;border:0!important;position:static!important}
header.sb36-shell nav a{color:var(--sb-muted)!important;text-decoration:none!important;border:0!important;margin:0!important;display:inline-flex!important;align-items:center;white-space:nowrap!important;font-family:var(--sb-font)!important;font-size:14px!important;line-height:1.25!important;font-weight:600!important;border-radius:5px!important;padding:12px 15px!important;background:transparent!important;box-shadow:none!important}
header.sb36-shell nav.sb36-primary a.sb36-selected{color:var(--sb-accent)!important;background:#e9f3f6!important;font-weight:750!important}header.sb36-shell nav a:hover{background:#eff4f7!important;color:var(--sb-ink)!important}header.sb36-shell a:focus-visible{outline:3px solid #91c9d9;outline-offset:2px}
.sb36-sub{border-top:1px solid #edf1f5;background:#fbfcfd}.sb36-sub nav.sb36-tabs{max-width:var(--sb-width)!important;margin:0 auto!important;padding:0 24px!important;gap:8px!important}.sb36-sub nav a{padding:11px 13px!important;font-size:13px!important;border-radius:0!important;border-bottom:2px solid transparent!important}.sb36-sub nav a.sb36-selected{color:var(--sb-accent)!important;border-bottom-color:var(--sb-accent)!important;font-weight:750!important;background:transparent!important}
body>main{max-width:var(--sb-width)!important;width:100%!important;margin:0 auto!important;padding:30px 24px 48px!important;min-width:0!important}body>main h1{font-family:var(--sb-font)!important;color:var(--sb-ink)!important;font-size:clamp(24px,3vw,32px)!important;line-height:1.25!important;font-weight:750!important;letter-spacing:-.6px!important;margin-top:0!important;margin-bottom:8px!important}body>main h2{font-family:var(--sb-font)!important;color:var(--sb-ink)!important;font-size:20px!important;line-height:1.4!important;font-weight:700!important;letter-spacing:-.3px!important}body>main h3{font-size:16px!important;line-height:1.5!important;color:var(--sb-ink)!important}body>main p{overflow-wrap:anywhere}body>main section,body>main .panel{min-width:0!important}body>main .panel,body>main section.panel{background:var(--sb-surface)!important;border:1px solid var(--sb-border)!important;border-radius:var(--sb-radius)!important;box-shadow:none!important;padding:20px!important;margin:16px 0!important}body>main .metric,body>main .card{border-radius:var(--sb-radius)!important;border-color:var(--sb-border)!important;box-shadow:none!important}body>main .muted,body>main .muted-note,body>main .topinfo{color:var(--sb-muted)!important}body>main input,body>main select,body>main button{font-family:var(--sb-font)!important;min-height:38px;max-width:100%}body>main a:focus-visible,body>main button:focus-visible,body>main select:focus-visible,body>main input:focus-visible{outline:2px solid var(--sb-accent);outline-offset:2px}
body>main table{font-variant-numeric:tabular-nums;line-height:1.45}body>main th{background:#edf3f7!important;color:#2d475b!important;font-weight:650!important}body>main td,body>main th{border-color:#e1e8ef!important}body>main img,body>main svg,body>main canvas{max-width:100%}body>main .scroll,body>main .tablewrap,body>main .table-wrap,body>main .table-scroll{max-width:100%;overflow-x:auto;-webkit-overflow-scrolling:touch}
.sb36-table-details{margin:12px 0!important;border:1px solid var(--sb-border);border-radius:7px;background:white;max-width:100%}.sb36-table-details>summary{font-size:14px;font-weight:650;color:var(--sb-accent);cursor:pointer;padding:11px 14px;list-style-position:inside}.sb36-table-details[open]>summary{border-bottom:1px solid var(--sb-border)}.sb36-table-body{max-height:460px;max-width:100%;overflow:auto;-webkit-overflow-scrolling:touch}.sb36-table-body table{min-width:100%}.sb36-source-note{border-left:3px solid #347f98;border-radius:4px;padding:12px 15px;background:#eef5f7;color:#36566b;margin:12px 0;font-size:13px;line-height:1.6}
#root .local-landing{min-height:calc(100vh - 115px)!important}#root header nav{display:none!important}
@media(max-width:720px){.sb36-top{display:block;padding:14px 16px 7px;min-height:0}.sb36-brand{display:inline-block;margin-bottom:12px;font-size:22px!important}header.sb36-shell nav.sb36-primary{gap:3px!important;justify-content:flex-start!important;flex-wrap:wrap!important}header.sb36-shell nav.sb36-primary a{font-size:13px!important;padding:9px 10px!important}.sb36-sub nav.sb36-tabs{padding:0 15px!important;flex-wrap:nowrap!important;overflow-x:auto!important;justify-content:flex-start!important;scrollbar-width:thin}.sb36-sub nav a{font-size:12px!important;padding:11px 10px!important}body>main{padding:24px 16px 36px!important}body>main .panel,body>main section.panel{padding:15px!important}body>main .metrics,body>main .metric-grid,body>main .cards{grid-template-columns:repeat(2,minmax(0,1fr))!important}body>main .top{flex-wrap:wrap!important}body>main h2{font-size:18px!important}.sb36-table-body{max-height:380px}}
@media(max-width:390px){header.sb36-shell nav.sb36-primary a{padding:8px 7px!important;font-size:12px!important}body>main .metrics,body>main .metric-grid,body>main .cards{grid-template-columns:1fr!important}}
</style>'''
JS=r'''<script id="sb36-tables">(()=>{const update=()=>{for(const t of document.querySelectorAll('body > main table')){if(t.closest('details')&&!t.closest('details.sb36-table-details'))continue;const n=Math.max(0,t.rows.length-(t.tHead?t.tHead.rows.length:0));let d=t.closest('details.sb36-table-details');if(!d&&n>12){d=document.createElement('details');d.className='sb36-table-details';d.open=location.pathname.endsWith('/news.html')&&t.id==='';const label=document.createElement('summary');label.textContent='상세 표 보기 ('+n+'행)';d.append(label);const area=document.createElement('div');area.className='sb36-table-body';t.parentNode.insertBefore(d,t);d.append(area);area.append(t);}else if(d){const label=d.querySelector('summary'),s='상세 표 보기 ('+n+'행)';if(label.textContent!==s)label.textContent=s;if(n<=12)d.open=true;}}};let scheduled=false;const run=()=>{if(scheduled)return;scheduled=true;requestAnimationFrame(()=>{scheduled=false;update()})};if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',run,{once:true});else run();new MutationObserver(m=>{if(m.some(x=>x.type==='childList'&&(x.target.closest?.('table')||[...x.addedNodes].some(n=>n.nodeType===1&&(n.matches?.('table')||n.querySelector?.('table'))))))run()}).observe(document.body,{childList:true,subtree:true});})();</script>'''
NEWS_NOTE='<p class="sb36-source-note">기사 목록은 수집 당시 관측한 검색 표본입니다. 관측 시각은 기사 발행 시각과 다를 수 있으며, 검색 결과에 기업 관련성이 낮거나 재배포된 기사가 포함될 수 있습니다. 투자 판단에 사용하기 전 원문과 최신 수집 상태를 확인하세요.</p>'

def transform(s,page):
    if 'data-sb36="v1"' in s:return s
    dom=Regions(s);changes=[];head=[(a,b) for tag,a,b in dom.regions if tag=='header'];
    # HTML5 permits omitted html/head/body tags; retain the generated fragment.
    if dom.body is None and not head:raise ValueError('no body or header '+page)
    if head:
        a,b=min(head);changes.append((a,b,header(page)))
    else:changes.append((dom.body,dom.body,header(page)))
    for tag,a,b in dom.regions:
        part=s[a:b]
        if tag=='section' and page=='index.html' and '참고 시세' in part and 'tradingview-widget-container' in part:
            changes.append((a,b,''))
        if tag=='aside' and 'Sprint' in part and len(re.findall(r'<a\b',part,re.I))==1 and any(re.search(r'href=["\']'+re.escape(p)+r'["\']',part) for p in PAGES):changes.append((a,b,''))
    style_at=dom.head_end if dom.head_end is not None else (min(head)[0] if head else dom.body)
    changes.append((style_at,style_at,CSS))
    if page!='research.html':
        end=dom.body_end if dom.body_end is not None else len(s)
        changes.append((end,end,JS))
    if page=='news.html':
        m=re.search(r'<main\b[^>]*>',s,re.I)
        if m:changes.append((m.end(),m.end(),NEWS_NOTE))
    for a,b,v in sorted(changes,key=lambda x:x[0],reverse=True):s=s[:a]+v+s[b:]
    return s

def validate(s,page):
    assert s.count('data-sb36="v1"')==1,page
    a=re.search(r'<nav class="sb36-primary"[^>]*>(.*?)</nav>',s,re.S);assert a and a[1].count('<a href=')==5,page
    a=re.search(r'<nav class="sb36-tabs"[^>]*>(.*?)</nav>',s,re.S);assert a and all('href="'+file+'"' in a[1] for file,_ in GROUPS[PAGES[page]][1]),page
    if page=='index.html':assert 'tradingview-widget-container' not in s and 's.tradingview.com' not in s,page
    if page=='research.html':assert "connect-src 'none'" in s,page

def run(out):
    root=Path(out);missing=[p for p in PAGES if not (root/p).is_file()]
    if missing:raise ValueError('missing pages '+str(missing))
    paths=list(root.glob('*.html'));unknown=[p.name for p in paths if p.name not in PAGES]
    if unknown:raise ValueError('unmapped pages '+str(unknown))
    for p in paths:
        old=p.read_text(encoding='utf8');new=transform(old,p.name);validate(new,p.name);p.write_text(new,encoding='utf8')
    for p in root.glob('*.json'):
        def bad(x):raise ValueError('invalid JSON '+p.name+' '+x)
        json.loads(p.read_text(encoding='utf8'),parse_constant=bad)
    print('Sprint36 checked',len(paths),'HTML pages and',len(list(root.glob('*.json'))),'JSON artifacts; five menus, scoped tabs, retained page paths, strict JSON, no TradingView widget.',flush=True)

def test():
    assert len(PAGES)==29 and len(GROUPS)==5
    ex='<html><head></head><body><header><nav>old</nav></header><main><section><h2>NVDA 참고 시세</h2><div class="tradingview-widget-container"><script src="https://s.tradingview.com/x"></script></div></section><section id="keep">keep</section></main><script>const x="<header>fake</header>"</script></body></html><aside><a href="rag30.html">Sprint 30</a></aside>'
    v=transform(ex,'index.html');validate(v,'index.html');assert 'id="keep"' in v and '<header>fake</header>' in v and 'Sprint 30</a>' not in v and transform(v,'index.html')==v
    x=transform('<html><head><meta content="connect-src \'none\'"></head><body><div id="root"></div></body></html>','research.html');validate(x,'research.html');assert 'id="root"' in x
    fragment='<!doctype html><meta charset="utf-8"><title>SHAP</title><style>body{color:black}</style><header>old</header><main>keep</main>'
    f=transform(fragment,'explain.html');validate(f,'explain.html');assert '<main>keep</main>' in f
    with tempfile.TemporaryDirectory() as tmp:
        p=Path(tmp)/'script.js';p.write_text(re.search(r'<script[^>]*>(.*)</script>',JS,re.S)[1]);subprocess.run(['node','--check',str(p)],check=True)
    print('Sprint36 nav, widget removal, root preservation, idempotence and JS syntax tests passed')

if __name__=='__main__':
    a=argparse.ArgumentParser();a.add_argument('command',choices=['test','build']);a.add_argument('--out',default='site');v=a.parse_args();test() if v.command=='test' else run(v.out)
