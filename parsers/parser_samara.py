"""Официальный каталог Самарского университета. Python 3.11+."""
import argparse, csv, json, os, re, sys, time
from pathlib import Path
from collections import defaultdict, Counter
from urllib.parse import urljoin,urlsplit
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import pandas as pd
import requests
import threading
THREAD=threading.local()
from bs4 import BeautifulSoup
from dotenv import load_dotenv

def ensure(ok,msg):
    if not ok:
        raise ValueError(msg)


def norm(s):
    return re.sub('[^0-9а-яa-z]','',s.lower().replace('ё','е'))


def txt(tag):
    return ' '.join(tag.get_text(' ',strip=True).split()) if tag else ''


def executor(db):
    cur=db.cursor()
    def execute(sql,params=None):
        cur.execute(sql,params)
        return cur
    return execute


def university(db,u):
    q=executor(db)
    q("LOCK TABLE universities IN SHARE ROW EXCLUSIVE MODE")
    hits=[]
    for uid,name,city,url in q("SELECT id,name,city,source_url FROM universities"):
        n=norm(name)
        host=urlsplit(url or '').hostname
        if (host or '').split('.')[-2:]==['ssau','ru'] or 'самарскийнациональныйисследовательскийуниверситет' in n or n in ('сгау','самарскийуниверситет') or ('самарск' in n and 'королев' in n):
            ensure('филиал' not in n and (not city or norm(city)=='самара'),f'Проверьте вуз {uid}')
            hits.append(uid)
    ensure(len(hits)<=1,'Несколько записей Самарского университета. Автоматический выбор отменён.')
    flags=(u['has_dormitory'],u['has_military_dept'])
    if hits:
        q("""UPDATE universities SET has_dormitory=coalesce(has_dormitory,%s),
             has_military_dept=coalesce(has_military_dept,%s),
             city=coalesce(city,%s),source_url=coalesce(source_url,%s) WHERE id=%s""",
          (*flags,u['city'],u['source_url'],hits[0]))
        return hits[0]
    return q("""INSERT INTO universities(name,city,has_dormitory,has_military_dept,source_url)
          VALUES (%s,%s,%s,%s,%s) ON CONFLICT(source_url) DO UPDATE SET
          city=coalesce(universities.city,excluded.city) RETURNING id""",
          (u['name'],u['city'],*flags,u['source_url'])).fetchone()[0]


def save(data):
    import psycopg2
    load_dotenv(Path(__file__).with_name('.env'))
    dsn=os.getenv('DATABASE_URL')
    ensure(dsn,'Задайте DATABASE_URL в .env рядом со скриптом')
    ensure(not data['errors'] and data['programs'], 'Неполная загрузка')
    ps=data['programs']
    fields='code name program_name institute form education_level price budget_places paid_places catalog_year has_additional_exams passing_score_paid'.split()
    fields += [f'{k}_{y}' for y in range(2022,2026) for k in ('passing_score','average_score')]
    updates=[f'{k}=coalesce(excluded.{k}, programs.{k})' for k in fields]
    for k in ('passing_score','passing_score_year'):
        updates.append(f"""{k}=CASE WHEN excluded.passing_score IS NOT NULL AND
            excluded.passing_score_year >= coalesce(programs.passing_score_year,0)
            THEN excluded.{k} ELSE programs.{k} END""")
    fields+=['passing_score','passing_score_year','url']
    sql=f"""INSERT INTO programs(university_id,{','.join(fields)},updated_at)
        VALUES (%s,{','.join(['%s']*len(fields))},now())
        ON CONFLICT(url) DO UPDATE SET {','.join(updates)},updated_at=now()
        WHERE programs.university_id=excluded.university_id RETURNING id"""
    with closing(psycopg2.connect(dsn,connect_timeout=20)) as db, db:
        q=executor(db)
        q("SET LOCAL lock_timeout='8s'")
        uid=university(db,data['university'])
        urls={p['url'] for p in ps}
        old=q('SELECT id,url,code,form,institute,program_name FROM programs WHERE university_id=%s FOR UPDATE',(uid,)).fetchall()
        for pid,url,c,f,inst,title in old:
            if url in urls:
                current=next(p for p in ps if p['url']==url)
                ensure((not c or current['code']==c) and (not f or norm(f)==norm(current['form']))
                       and (not title or norm(title)==norm(current['program_name'])),f'URL уже занят другой программой {pid}')
            if url not in urls and any((not title or norm(title)==norm(p["program_name"])) and c==p['code'] and (not f or norm(f)==norm(p['form']))
                and (not inst or norm(inst)==norm(p['institute'] or '')) for p in ps):
                raise ValueError(f'Возможный дубль с другим URL, проверьте programs.id={pid}')
        cur=db.cursor()
        cur.executemany(sql,[(uid,*(p[k] for k in fields)) for p in ps])
        ids=dict(q('SELECT url,id FROM programs WHERE university_id=%s AND url=ANY(%s)',(uid,list(urls))).fetchall())
        ensure(ids.keys()==urls,'Конфликт URL другого университета')
        stats=[]
        groups=[]
        options=[]
        for p in ps:
            pid=ids[p['url']]
            for s in p['program_statistics']:
                stats.append((pid,s['year'],s['passing_score'],s['passing_score_paid'],s['average_score']))
            for g in p['exam_groups']:
                key=(pid,g['group_number'])
                groups.append((*key,g['required_count']))
                for o in g['options']:
                    options.append((key,o['name'],o['min_score']))
        cur.executemany("""INSERT INTO program_statistics(program_id,year,passing_score,passing_score_paid,average_score)
            VALUES(%s,%s,%s,%s,%s) ON CONFLICT(program_id,year) DO UPDATE SET
            passing_score=coalesce(excluded.passing_score,program_statistics.passing_score),
            passing_score_paid=coalesce(excluded.passing_score_paid,program_statistics.passing_score_paid),
            average_score=coalesce(excluded.average_score,program_statistics.average_score)""",stats)
        q("LOCK TABLE subjects IN SHARE ROW EXCLUSIVE MODE")
        subjects={norm(name):sid for sid,name in q('SELECT id,name FROM subjects ORDER BY id DESC')}
        for name in sorted({o[1] for o in options}):
            if norm(name) not in subjects:
                subjects[norm(name)]=q("INSERT INTO subjects(name) VALUES(%s) RETURNING id",(name,)).fetchone()[0]
        cur.executemany("""INSERT INTO exam_groups(program_id,group_number,required_count)
            VALUES(%s,%s,%s) ON CONFLICT(program_id,group_number) DO UPDATE SET
            required_count=excluded.required_count""",groups)
        gids={(pid,n):gid for gid,pid,n in q("SELECT id,program_id,group_number FROM exam_groups WHERE program_id=ANY(%s)",(list(ids.values()),))}
        ensure(len(gids)==len(groups),'Состав групп изменился, требуется сверка')
        opts=[(gids[k],subjects[norm(name)],minimum) for k,name,minimum in options]
        cur.executemany("""INSERT INTO exam_options(group_id,subject_id,min_score) VALUES (%s,%s,%s)
           ON CONFLICT(group_id,subject_id) DO UPDATE SET min_score=coalesce(excluded.min_score,exam_options.min_score)""",opts)
        actual=q("SELECT group_id,subject_id,min_score FROM exam_options WHERE group_id=ANY(%s)",(list(gids.values()),)).fetchall()
        db_options={(gid,sid):v for gid,sid,v in actual}
        ensure(len(actual)==len(opts) and all((gid,sid) in db_options and
                (v is None or db_options[gid,sid]==v) for gid,sid,v in opts),
                'Расхождение экзаменов, отмена записи')
        history_db={(i,y):b for i,y,b in q("SELECT program_id,year,passing_score FROM program_statistics WHERE program_id=ANY(%s)",(list(ids.values()),))}
        ensure(all((i,y) in history_db and (b is None or history_db[i,y]==b) for i,y,b,_,_ in stats),'Расхождение истории')
    return uid


import pymupdf
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
import hashlib

DRY_RUN = True
SITE='https://priemsamara.ru/'
ROOT='https://ssau.ru/'
BAL=ROOT+'priem/bachelor/regul/bal'
REG=ROOT+'priem/bachelor/regul/'
UNI=dict(name='Самарский национальный исследовательский университет имени академика С. П. Королёва',
         city='Самара',source_url=ROOT,has_dormitory=True,has_military_dept=True,
         sources=[ROOT+'priem',REG+'dormitory/','http://mil.ssau.ru/'])
CODE=r'\d{2}\.(?:03|05)\.\d{2}'
def number(v):
    v=''.join(v.split())
    return int(v) if v.isdigit() else None

def get(url,key):
    path=args.cache/key
    if not args.offline:
        if not hasattr(THREAD,'session'):
            THREAD.session=requests.Session()
            THREAD.session.mount('https://',HTTPAdapter(max_retries=Retry(total=3,backoff_factor=1,status_forcelist=[429,500,502,503,504])))
        r=THREAD.session.get(url,timeout=(15,45))
        r.raise_for_status()
        b=r.content
        ensure(b.startswith(b'%PDF') if key.endswith('.pdf') else b'<' in b,'Неверный формат '+url)
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(b)
    b=path.read_bytes()
    if key.endswith('.pdf'):
        return pymupdf.open(stream=b,filetype='pdf')
    try:
        html=b.decode('utf-8-sig')
    except UnicodeDecodeError:
        html=b.decode('cp1251')
    return BeautifulSoup(html,'html.parser')


def catalog_pages(site):
    seen={SITE}
    queue=[(SITE,site)]
    while queue:
        url,page=queue.pop(0)
        yield page
        for a in page.select('a[rel~=next][href],link[rel~=next][href],.pagination a[href]'):
            target=urljoin(url,a['href']).split('#')[0]
            if target in seen or not target:
                continue
            ensure(urlsplit(target).netloc==urlsplit(SITE).netloc and target.startswith('https://')
                   and len(seen)<100,'Проверьте пагинацию каталога')
            seen.add(target)
            queue.append((target,get(target,'pages/'+hashlib.sha256(target.encode()).hexdigest())))

def tables(doc):
    for page in doc:
        for t in page.find_tables().tables:
            for row in t.extract():
                yield [' '.join((v or '').split()) for v in row]

def plan(doc):
    ensure('2026/27' in doc[0].get_text(),'Неверный год плана')
    groups=[]
    for row in tables(doc):
        if 'МАГИСТРАТУРА' in row[0]:break
        if len(row)!=9:continue
        c,n,title,form,b,*_,paid=row
        if not c and title and not form:
            groups[-1]['profiles'].append(title)
        elif re.fullmatch(CODE,c) or (not c and form and groups):
            groups.append(dict(code=c or groups[-1]['code'],name=n or groups[-1]['name'],
                               profiles=[title],form=form.capitalize(),budget_places=number(b),paid_places=number(paid)))
    ensure(groups,'План не разобран')
    return groups

def card(path):
    url=urljoin(SITE,path)
    s=get(url,'cards/'+path.split('/')[-1])
    h=s.select_one('.title-program h3')
    titles=[' '.join(x.split()) for x in h.stripped_strings]
    code=re.search(CODE,txt(s.select_one('.title-program'))).group()
    info={txt(t.find_next_sibling()):txt(t) for t in s.select('.info .numb')}
    form=info['Форма обучения'].capitalize()
    n=txt(s.select_one('.title-program h6'))
    if 'Код' in n:n=titles[0]
    inst=txt(s.select_one('.program-title h6'))
    exams=[]
    section=next((x for x in s.select('.block-info-title') if 'ЕГЭ' in txt(x)),None)
    if section:
        for e in section.find_next_sibling().select('.exam-name'):
            if not txt(e):continue
            names=re.split('[/,]',txt(e.select_one('.col-9')))
            marks=txt(e.select_one('.col-3')).split('/')
            ensure(len(names)==len(marks) or marks==[''],'Порядок минимумов')
            ensure(all(re.fullmatch('[А-ЯЁа-яё -]+',x.strip()) and ' или ' not in x.lower() for x in names)
                   and len(set(map(norm,names)))==len(names),'Неизвестная структура испытаний')
            opts=[dict(name=x.strip().capitalize(),min_score=number(marks[i]) if i<len(marks) else None) for i,x in enumerate(names)]
            exams.append(dict(group_number=len(exams)+1,required_count=1,options=opts))
    scores={}
    paid_scores={}
    for e in s.select('.enter-score'):
        match=re.search(r'Проходной балл на бюджет в (202[2-6])',txt(e))
        v=number(txt(e.select_one('.score')))
        paid=re.search(r'Проходной балл на (?:платное обучение|контракт) в (202[2-6])',txt(e),re.I)
        for label,target in ((match,scores),(paid,paid_scores)):
            if label and v is not None:
                year=int(label[1])
                ensure(target.get(year,v)==v,'Разные баллы за один год')
                target[year]=v
    return dict(code=code,name=n,profiles=titles,institute=inst or None,form=form,
        education_level='Бакалавриат' if '.03.' in code else 'Специалитет',
        url=url,source_url=SITE,catalog_year=2026,price=number(info.get('Стоимость 2026/2027, руб','')),
        budget_places=number(info['Бюджетные места']),paid_places=number(info['Платные места']),
        exam_groups=exams,has_additional_exams=True if 'ТВОРЧЕСКОЕ ИСПЫТАНИЕ' in txt(section.find_next_sibling() if section else None) else None,
        scores=scores,paid_scores=paid_scores,program_statistics=[])

def align(cards,groups,issues):
    used=set()
    for p in cards:
        choices=[g for g in groups if g['code']==p['code'] and g['form']==p['form']]
        matches=[g for g in choices if norm(p['name'])==norm(g['name']) or
                 set(map(norm,p['profiles'])) & set(map(norm,g['profiles']))]
        if len(matches)>1:
            exact=[g for g in matches if set(map(norm,p['profiles'])) & set(map(norm,g['profiles']))]
            matches=exact or [g for g in matches if all(g[k]==p[k] for k in ('budget_places','paid_places'))
                and ('для иностранных' in ' '.join(g['profiles']))==('для иностранных' in ' '.join(p['profiles']))]
        if len(matches)!=1 or id(matches[0]) in used:
            issues.append(dict(reason='План',url=p['url'],titles=p['profiles'],name=p['name'],code=p['code']))
            continue
        g=matches[0]
        used.add(id(g))
        g['url']=p['url']
        p['name']=g['name'].rstrip('*')
        p['profiles']=g['profiles']
        for k in ['budget_places','paid_places']:
            if p[k] is None:p[k]=g[k]
            elif g[k]!=None and p[k]!=g[k]:
                issues.append(dict(reason=k,url=p['url'],card=p[k],plan=g[k]))
                p[k]=None
    issues.extend(dict(reason='Без карточки',group=g) for g in groups if 'url' not in g)

def history(cards,docs,issues):
    for y,doc in docs.items():
        rows=list(tables(doc))
        ensure(rows and 'роходной' in str(rows[0]) and (y==2022 or str(y) in str(rows[0])),f'Шапка PDF {y}')
        pending=defaultdict(list)
        for r in rows:
            if r[0]=='44.03 02' and 'психологопедагогическоеобразование' in norm(r[1]):
                r[0]='44.03.02'
            if not re.fullmatch(CODE,r[0]):
                if any(r) and 'Код' not in r[0]:issues.append(dict(year=y,row=r,reason='Строка PDF'))
                continue
            c,title=r[:2]
            if args.limit and not any(p['code']==c for p in cards):continue
            form=r[2].capitalize() if len(r)==5 else None
            m=re.search(r'\s*\(((?:очно-)?заочная|очная) форма обучения\)',title,re.I)
            if m:
                form=m[1].capitalize()
                title=title[:m.start()]+title[m.end():]
            budget=number(r[-2])
            avg=r[-1].replace(',','.')
            avg=float(avg) if re.fullmatch(r'\d+(?:\.\d+)?',avg) else None
            possible=[p for p in cards if p['code']==c and (not form or p['form']==form)]
            matches=[]
            for p in possible:
                n=norm(p['name'])
                variants={n,n+''.join(map(norm,p['profiles']))}
                if y==2026 and c=='02.03.02' and n=='фундаментальнаяинформатикаиинформационныетехнологии':
                    variants.add('фундаментальныеинформатикаиинформационныетехнологии')
                if y==2026 and c=='45.03.01' and all('Зарубежная филология' in t for t in p['profiles']):
                    variants.add('филологиязарубежнаяфилология')
                if norm(title) in variants:matches.append(p)
            if y==2026:
                matches=[p for p in matches if p['scores'].get(y)==budget and budget is not None]
            if len(matches)!=1 or budget is None:
                issues.append(dict(reason='История',year=y,row=r,candidates=[p['url'] for p in possible]))
            else:pending[matches[0]['url']].append((budget,avg,r))
        for p in cards:
            hits=pending[p['url']]
            b=p['scores'].get(y)
            avg=None
            if len(hits)==1:
                b,avg,_=hits[0]
            elif hits:issues.append(dict(reason='Несколько строк',year=y,rows=hits))
            paid=p.get('paid_scores',{}).get(y)
            if b is not None or paid is not None:
                p['program_statistics'].append(dict(year=y,passing_score=b,average_score=avg,passing_score_paid=paid))
    for p in cards:
        p.pop('scores')
        p.pop('paid_scores',None)
        p['passing_score_paid_year']=None
        p.update(passing_score=None,passing_score_year=None,passing_score_paid=None)
        for year in range(2022,2026):
            for k in ('passing_score','average_score'):p[f'{k}_{year}']=None
        for row in p['program_statistics']:
            y=row['year']
            if row['passing_score_paid'] is not None:
                p.update(passing_score_paid=row['passing_score_paid'],passing_score_paid_year=y)
            if row['passing_score'] is not None:
                p.update(passing_score=row['passing_score'],passing_score_year=y)
            if y<2026:
                for k in ('passing_score','average_score'):p[f'{k}_{y}']=row[k]

def anchor(text):
    return hashlib.sha256(norm(text).encode()).hexdigest()[:16]

def split(cards):
    for p in cards:
        for name in p['profiles']:
            row=dict(p,program_name=name,group_url=p['url'])
            if len(p['profiles'])>1:
                row.update(url=p['url']+'#profile-'+anchor(name),budget_places=None,paid_places=None)
                row['program_statistics']=[]
                for k in row:
                    if k.startswith(('passing_score','average_score')):
                        row[k]=None
            yield row

def main():
    errors=[]
    issues=[]
    sources=dict(catalog=SITE,statistics=BAL,regulations=REG)
    def link(page,label):
        return urljoin(ROOT,next(a['href'] for a in page.select('a[href]') if label in txt(a)))
    site=get(SITE,'site')
    reg=get(REG,'reg')
    bal=get(BAL,'bal')
    sources['plan']=link(reg,'Количество мест для приема на программы')
    sources['minimum']=link(bal,'минимальные баллы').replace('ru//','ru/')
    minimum=get(sources['minimum'],'минимальные баллы.pdf')
    ensure('2026/27' in minimum[0].get_text(),'Год минимальных баллов')
    minima={}
    for r in tables(minimum):
        code=re.search(CODE,r[0])
        if number(r[-1]) is not None:
            minima[code.group() if code else r[0]]=number(r[-1])
    groups=plan(get(sources['plan'],'plan.pdf'))
    for y in range(2022,2027):
        sources[str(y)]=urljoin(ROOT,next(a['href'] for a in bal.select('a[href]') if txt(a)==str(y)))
    paths=list(dict.fromkeys(t['data-href'] for page in catalog_pages(site) for t in page.select('[data-href^="/get_program/"]') if re.fullmatch('/get_program/[0-9]+',t['data-href'])))
    ensure(paths,'Каталог пуст')
    def guarded(path):
        try:return card(path)
        except Exception as exc:
            errors.append(dict(path=path,error=str(exc)))
    with ThreadPoolExecutor(4) as pool:
        cards=list(filter(None,pool.map(guarded,paths[:args.limit])))
    align(cards,groups,issues)
    for p in cards:
        for g in p['exam_groups']:
            for opt in g['options']:
                key=p['code'] if opt['name']=='Творческое испытание' else opt['name']
                if key in minima:
                    ensure(opt['min_score'] in (None,minima[key]),'Расхождение минимума '+p['url'])
                    opt['min_score']=minima[key]
    
    if args.limit:
        issues=[i for i in issues if 'group' not in i]
    elif not errors:
        for g in groups:
            if 'url' not in g and g['code']=='24.03.05' and g['profiles'][0].startswith('Design and Maintenance') and 'иностранных' not in g['profiles'][0]:
                g['url']=sources['plan']+'#group-'+anchor(str(g['profiles'])+g['form'])
                cards.append(dict(g,program_statistics=[],institute=None,price=None,exam_groups=[],scores={},education_level='Бакалавриат',
                                  has_additional_exams=None,catalog_year=2026,source_url=REG))
    docs={y:get(sources[str(y)],str(y)+'.pdf') for y in range(2022,2027)}
    history(cards,docs,issues)
    for p in cards:
        if len(p['profiles'])>1 and p['program_statistics']:
            issues.append(dict(reason='Общий конкурс без индивидуальных баллов',url=p['url'],
                               profiles=p['profiles'],statistics=p['program_statistics']))
    ps=list(split(cards))
    identities=defaultdict(list)
    for p in ps:
        identities[tuple(norm(p[k] or '') for k in ('code','form','program_name','institute'))].append(p['url'])
    candidates=[v for v in identities.values() if len(v)>1]
    paid_years=[dict(url=p['url'],budget=p['passing_score_year'],paid=p['passing_score_paid_year'])
                for p in cards if p['passing_score_paid_year'] is not None and
                p['passing_score_paid_year']!=p['passing_score_year']]
    duplicates=[k for k,v in Counter(p['url'] for p in ps).items() if v>1]
    data=dict(university=UNI,sources=sources,programs=ps,errors=errors)
    stats=dict(cards_found=len(paths),groups=len(cards),profiles=len(ps),codes=len(set(p['code'] for p in ps)),
               levels=dict(Counter(p['education_level'] for p in ps)),errors=len(errors),duplicates=duplicates,
               issues=len(issues),issue_types=dict(Counter(i['reason'] for i in issues)),
               potential_duplicates=len(candidates)+len(duplicates),paid_year_conflicts=len(paid_years),
               profile_history={y:sum(r['year']==y for p in ps for r in p['program_statistics']) for y in docs},
               without_url=sum(not p['url'] for p in ps),
               group_history={y:sum(r['year']==y for p in cards for r in p['program_statistics']) for y in docs},
               averages={y:sum(r['year']==y and r['average_score'] is not None for p in cards for r in p['program_statistics']) for y in docs},
               exam_group_count=sum(len(p['exam_groups']) for p in cards),
               missing_minimum=sum(o['min_score'] is None for p in cards for g in p['exam_groups'] for o in g['options']))
    for k in ['code','name','institute','price','budget_places','paid_places','passing_score','passing_score_paid','exam_groups']:
        stats[k]=sum(p[k] is not None and p[k]!=[] for p in ps)
    for k in ['budget_places','paid_places']:
        stats[k+'_total']=sum(p[k] for p in cards if p[k] is not None)
    for key,value in dict(samara=data,duplicates=candidates,paid_score_years=paid_years,groups=cards,plan=groups,ambiguities=issues,errors=errors,report=stats).items():
        (args.out/(key+'.json')).write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf8')
    pd.DataFrame([{k:json.dumps(v,ensure_ascii=False) if isinstance(v,list) else v for k,v in p.items()} for p in ps],dtype=object).to_csv(args.out/'samara.csv',sep=';',encoding='utf-8-sig',index=False)
    print(json.dumps(stats,ensure_ascii=False,indent=2))
    for err in errors:print(err,file=sys.stderr)
    for p in ps[:3]:print(p['code'],p['program_name'],p['form'],p['price'],p['passing_score'])
    ensure(ps and not errors and not duplicates,'Проверить errors.json и report.json')
    if args.write or not DRY_RUN:
        ensure(not candidates and not any(i['reason'] in ('План','budget_places','paid_places') for i in issues),'Сверьте план и дубли')
        ensure(all(p['exam_groups'] and p['institute'] for p in cards if p['url'].startswith(SITE)), 'Проверить карточки')
        ensure(not args.limit and not args.offline and all('url' in g for g in groups) and len(groups)==len(cards),'Неполный каталог')
        print('university_id',save(data))

if __name__=='__main__':
    cli=argparse.ArgumentParser()
    cli.add_argument('--cache',type=Path,default=Path('samara_cache'))
    cli.add_argument('--out',type=Path,default=Path('results'))
    cli.add_argument('--limit',type=int)
    cli.add_argument('--offline',action='store_true')
    cli.add_argument('--write',action='store_true')
    cli.add_argument('--dry-run',action='store_true')
    args=cli.parse_args()
    if args.dry_run:
        ensure(not args.write,'Несовместимые режимы')
        DRY_RUN=True
    args.out.mkdir(exist_ok=True,parents=True)
    try:
        main()
        (args.out/'failure.json').unlink(missing_ok=True)
    except Exception as exc:
        (args.out/'failure.json').write_text(json.dumps(str(exc),ensure_ascii=False),encoding='utf8')
        raise
