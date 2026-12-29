"""Collect public housing notices. Dates and month boundaries use Korean time."""
import os, re, json, html, subprocess, hashlib
from datetime import datetime, date, timedelta, timezone
from urllib.parse import unquote, urlencode, urlsplit, parse_qs
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

now = datetime.now(timezone(timedelta(hours=9)))
today = now.date()
raw_key = os.getenv('DATA_GO_KR_KEY','').strip()
key = re.sub(r'[\s\ufeff\u200b]', '', unquote(raw_key.strip('"\'')))
if key:
    if not re.fullmatch(r'[a-zA-Z0-9_+/=-]+', key):
        print('::warning::Invalid portal key format: check copied value')
        key = ''
    print('Portal key format check:', 'standard' if re.fullmatch(r'[a-fA-F0-9]{64}|[a-zA-Z0-9+/]{86}==',key) else 'check format')

target = Path('data.js')
prefix = 'window.feed='
previous = json.loads(target.read_text()[len(prefix):]) if target.exists() else {}
lhbase = 'https://apply.lh.or.kr/lhapply/apply/wt/wrtanc/'
ghbase = 'https://apply.gh.or.kr/sb/sr/'
sh = 'https://housing.seoul.go.kr/site/main/sh/publicLease/list'
ih = 'https://www.ih.co.kr/main/sale_lease/notice.jsp'

def get(url,post=None,header=False):
    args=['curl','-fsS','--connect-timeout','7','--max-time','20','--retry','1','--max-filesize','15000000']
    if post: args+=['-d',urlencode(post)]
    api=urlsplit(url).hostname in ('api.odcloud.kr','apis.data.go.kr')
    if urlsplit(url).hostname=='api.odcloud.kr':
        if header:
            args+=['-H','Authorization: Infuser '+key]
        else:
            url+='&'+urlencode({'serviceKey':key})
    if api:
        args+=['--http1.1']
    if not api:
        args+=['-L','--proto-redir','=https']
    if api:
        args[1]='-sS'
        args+=['-w','%{http_code}']
    body=subprocess.run(args+[url],capture_output=True,check=True,timeout=80).stdout.decode('utf-8-sig')
    if api:
        body,status=body[:-3],body[-3:]
        if status!='200' or not body.lstrip().startswith(('[','{')):
            reasons=['등록되지','인증키','승인','등록된','권한','트래픽','활용신청','인증 정보','필수','SERVICE_KEY_IS_NOT_REGISTERED','ACCESS_DENIED','LIMITED_NUMBER','Unauthorized','Forbidden','not found','Invalid','만료']
            reason=','.join(word for word in reasons if word.lower() in body.lower())
            print('API diagnostic',urlsplit(url).hostname,int(status),reason,flush=True)
            if status=='401' and not header and urlsplit(url).hostname=='api.odcloud.kr' and '/getAPTLttot' in url:
                return get(url.rsplit('&serviceKey=',1)[0],header=True)
            raise ValueError()
    return body

def clean(s):
    return ' '.join(html.unescape(re.sub(r'<[^>]*>',' ',s)).split())

def iso(s):
    m=re.search(r'(20\d\d)[.\-/]?(\d\d)[.\-/]?(\d\d)',s or '')
    return '-'.join(m.groups()) if m else ''

def notice(title,area,kind,url,posted='',start='',end='',state='',note=''):
    url=html.unescape(url)
    if urlsplit(url).scheme!='https': raise ValueError('link')
    params=parse_qs(urlsplit(url).query)
    ident=next((k+params[k][0] for k in ['panId','pblancNo'] if k in params),url)
    return dict(id=hashlib.sha256(ident.encode()).hexdigest()[:18],title=title,area=area or '지역 확인',
                kind=kind,url=url,posted=iso(posted),start=iso(start),end=iso(end),state=state,note=note)

def table(url):
    page=re.sub(r'<!--.*?-->|<em class="day">.*?</em>','',get(url),flags=re.S)
    for row in re.findall('<tr\\b.*?</tr>',page,re.S|re.I):
        cells=[clean(x) for x in re.findall('<td.*?>(.*?)</td>',row,re.S|re.I)]
        if cells: yield cells,row

def lh(mi,extra=''):
    for c,row in table(lhbase+'selectWrtancList.do?mi='+mi+extra):
        m=re.search(r'data-id1="(\d+)"\s+data-id2="(\d+)"\s+data-id3="(\d+)"\s+data-id4="(\d+)"',row)
        if not m or len(c)<8: continue
        url=lhbase+'selectWrtancInfo.do?mi='+mi+'&'+urlencode(dict(zip(['panId','ccrCnntSysDsCd','uppAisTpCd','aisTpCd'],m.groups())))
        area='전국' if '전세임대' in c[1] and ' 외' in c[3] else c[3]
        yield notice(c[2],area,c[1] if mi=='1026' else '분양 '+c[1],url,c[5],end=c[6],state=c[7])

def gh(code):
    base=ghbase+'sr'+code+'/'
    for c,row in table(base+'selectPbancRentHouseList.do'):
        m=re.search(r'data-pbancNo="(\d+)"',row,re.I)
        if m and len(c)>5:
            yield notice(c[2],c[3],c[1],base+'selectPbancDetailView.do?pbancNo='+m[1],c[4],end=c[5],state=clean(re.sub(r'^[0-9 -]+','',c[5].split('확인')[0])))

def seoul():
    for c,row in table(sh):
        link=re.search('href="(https://www.i-sh.co.kr/[^"]+)"',row)
        if link and len(c)>=6 and '발표' not in c[2]:
            yield notice(c[2],'서울',c[1],link[1],c[3],state=c[5])

def incheon(url):
    page=get(url)
    if 'bbsMsgDetail.do' not in page: raise ValueError()
    for link,t,posted in re.findall('<a href="(/main/bbs/bbsMsgDetail.do[^"]*cate1=[^"]*)"[^>]*>(.*?)</a>.*?title="작성일">([^<]+)',page,re.S):
        t=clean(t)
        if '모집' in t and not re.search('상가|발표|결과|서류제출|사이트 안내',t):
            yield notice(t,'인천','임대' if re.search('임대|임차|전세',t) else '분양','https://www.ih.co.kr'+link,posted)

def chungnam():
    base='https://apply.cndc.kr/sr2010/'
    page=get(base+'list.do?key=2404080070')
    if 'aptSeqNo' not in page: raise ValueError()
    for card in page.split('<strong class="ti">')[1:]:
        name=clean(card.split('</strong>')[0])
        if re.search('상가|입점|상업시설|토지|근린생활시설',name): continue
        args=re.search(r"goView\('(\d+)',\s*'(\d+)',\s*'(\d+)'",card)
        if not args: raise ValueError()
        data=dict(re.findall(r'<em class="bottom-tit">([^<]+)</em>\s*<span>([^<]*)</span>',card.split('</li>')[0]))
        link=base+'view.do?key=2404080070&'+urlencode(dict(zip(['projectCd','aptSeqNo','regionAptCd'],args.groups())))
        yield notice(name,data.get('지역','충남'),'충남개발공사 주택',link,data.get('게시일'),data.get('접수시작'),data.get('접수마감'))

def youth():
    for page in range(1,4):
        form=dict(bbsId='BMSR00015',pageIndex=page,searchAdresGu='',searchCondition='',searchKeyword='',optn2='',optn5='')
        items=json.loads(get('https://soco.seoul.go.kr/youth/pgm/home/yohome/bbsListJson.json',form))['resultList']
        for x in items:
            url='https://soco.seoul.go.kr/youth/bbs/BMSR00015/view.do?'+urlencode(dict(menuNo=400008,boardId=x['boardId'],optn1=x['optn1']))
            yield notice(clean(x['nttSj']),'서울','민간임대' if x['optn2']=='2' else '공공임대',url,x['optn1'])
        if not items: break

def schedule(month):
    page=get('https://zipdal.com/schedule/'+month)
    cards=re.split(r'<h3\b',page)[1:]
    if not cards: raise ValueError()
    for card in cards:
        title=re.search(r'href="/(apt|rental)/[^"]+">(.*?)</a>',card,re.S)
        desc=re.search(r'<p class="mt-2 leading-relaxed">(.*?)</p>',card,re.S)
        links=re.findall('href="(https://[^"]+)"',card.split('</li>')[0])
        if not title or not desc: continue
        text=clean(desc[1])
        info=[clean(x) for x in re.findall(r'<p[^>]*>(.*?)</p>',card[:desc.start()],re.S)]
        area=info[0] if info else ''
        name=clean(title[2])
        kind='공공임대' if title[1]=='rental' else '아파트 청약'
        for k in ['민간임대','무순위','임의공급','취소후재공급','오피스텔','청년매입임대','매입임대','전세임대','행복주택','국민임대','통합공공임대','영구임대','공공분양','장기전세','선착순']:
            if k in text or k in name:
                kind=k
                break
        dates=[]
        for part in text.split(', '):
            if '접수' not in part or re.search('서류|계약기간|당첨자 발표',part): continue
            m=re.search(r'(20\d\d)년 (\d+)월 (\d+)일(?:~(?:(20\d\d)년 )?(?:(\d+)월 )?(\d+)일)?',part)
            if not m: continue
            y,b,d,Y,B,D=m.groups()
            dates.extend([date(int(y),int(b),int(d)),date(int(Y or y),int(B or b),int(D or d))])
        if not dates: continue
        link=links[0] if links else 'https://zipdal.com'+re.search(r'href="([^"]+)"',title[0])[1]
        yield notice(name,area,kind,link,start=str(min(dates)),end=str(max(dates)),note=re.sub(r'^.*?\)[은는] ','',text))

def applyhome(code,kind):
    for page in range(1,31):
        query=urlencode({'page':page,'perPage':100,'cond[RCRIT_PBLANC_DE::GTE]':str(today-timedelta(days=120))})
        data=json.loads(get('https://api.odcloud.kr/api/ApplyhomeInfoDetailSvc/v1/get'+code+'LttotPblancDetail?'+query))['data']
        for x in data:
            link=x.get('PBLANC_URL') or 'https://www.applyhome.co.kr/ai/aia/selectAPTLttotPblancDetail.do?'+urlencode({'houseManageNo':x['HOUSE_MANAGE_NO'],'pblancNo':x['PBLANC_NO']})
            starts=[iso(v) for k,v in x.items() if 'RCEPT' in k and 'BGNDE' in k and v]
            ends=[iso(v) for k,v in x.items() if 'RCEPT' in k and 'ENDDE' in k and v]
            yield notice(x['HOUSE_NM'],x.get('HSSPLY_ADRES') or x.get('SUBSCRPT_AREA_CODE_NM'),x.get('HOUSE_DTL_SECD_NM') or kind,link,x.get('RCRIT_PBLANC_DE'),min(starts,default=''),max(ends,default=''),note=kind+' · 특별공급과 순위별 일정을 원문에서 확인하세요.')
        if len(data)<100: break

def lhapi():
    for page in range(1,21):
        q=urlencode(dict(ServiceKey=key,PG_SZ=100,PAGE=page,PAN_NT_ST_DT=(today-timedelta(days=90)).strftime('%Y.%m.%d'),CLSG_DT=(today+timedelta(days=365)).strftime('%Y.%m.%d')))
        data=json.loads(get('https://apis.data.go.kr/B552555/lhLeaseNoticeInfo1/lhLeaseNoticeInfo1?'+q))
        values=data[1]['dsList']
        for x in values:
            if not re.search('주택|임대|분양',x.get('UPP_AIS_TP_NM','')) or re.search('상가|토지',x['PAN_NM']): continue
            yield notice(x['PAN_NM'],x.get('CNP_CD_NM'),x.get('AIS_TP_CD_NM') or '임대',x['DTL_URL'],x.get('PAN_NT_ST_DT'),end=x.get('CLSG_DT'),state=x.get('PAN_SS',''))
        if len(values)<100: break

sources={'충남개발공사':chungnam,'LH 임대':lambda:lh('1026'),'LH 분양':lambda:lh('1027'),
         'LH 전세':lambda:lh('1026','&srchAisTpCd=17&srchUppAisTpCd=13&startDt='+str(today.year)+'0101&endDt='+str(today.year)+'1231'),
         'GH 임대':lambda:gh('7150'),'GH 매입':lambda:gh('7155'),'서울 청년안심주택':youth,'SH':seoul,'iH':lambda:incheon(ih),'iH 주택':lambda:incheon('https://www.ih.co.kr/main/sale_lease/board/house_notice.jsp')}
for dt in [today,today.replace(day=1)+timedelta(days=32)]:
    month=str(dt)[:7]
    sources['집달력 '+month]=lambda m=month:schedule(m)
if key:
    sources['LH API']=lhapi
    for code,kind in [('APT','아파트 청약'),('Remndr','무순위'),('UrbtyOfctl','오피스텔·민간임대'),('PblPvtRent','공공지원 민간임대'),('OPT','임의공급')]:
        sources['청약홈 '+kind]=lambda c=code,k=kind:applyhome(c,k)

def run(name):
    try:
        rows=list(sources[name]())
        if not rows and name.startswith(('LH','SH','GH')): raise ValueError()
        print(name,len(rows),flush=True)
        return dict(ok=True,time=now.isoformat(timespec='minutes'),rows=rows)
    except Exception as e:
        print('::warning::'+name+' '+type(e).__name__+' '+str(getattr(e,'returncode','')),flush=True)
        return dict(previous.get('sources',{}).get(name,dict(rows=[])),ok=False)

with ThreadPoolExecutor(4) as pool:
    results=dict(zip(sources,pool.map(run,sources)))
if not any(v['ok'] and v['rows'] for v in results.values()): raise SystemExit('No fresh results')
payload=json.dumps(dict(time=now.isoformat(timespec='minutes'),api=bool(key),sources=results),ensure_ascii=False,separators=(',',':'))
if key and (key in payload or urlencode({'k':key})[2:] in payload): raise SystemExit('Invalid payload')
target.write_text(prefix+payload)
