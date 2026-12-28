"""ННГУ, приём 2026. По умолчанию без подключения к БД."""
import argparse
import csv
from contextlib import closing
from dotenv import load_dotenv
import hashlib
import json
import os
import re
import sys
import time
from collections import defaultdict, Counter
from pathlib import Path
from urllib.parse import urljoin, urlsplit
import requests
import pymupdf
os.environ.setdefault('PYMUPDF_SUGGEST_LAYOUT_ANALYZER','0')
from bs4 import BeautifulSoup

DRY_RUN = True
ROOT = 'https://www.unn.ru/'
INDEX = ROOT+'site/abitur'
MIL = 'https://ivo.unn.ru/o-voennom-uchebnom-tsentre/'
YEAR = 2026
FORMS = ['Очная','Очно-заочная','Заочная']
CODE = re.compile(r'\d{2}\.0[35]\.\d{2}')
FAC = dict(zip(['ИББМ','ИКМ','ХФ','ИМОМИ','РФ','ФзФ','ИНЭК','ИИТММ','ИФиЖ','ЮФ','ФСН','ФКС'],
    ['Институт биологии и биомедицины','Институт клинической медицины','Химический факультет',
     'Институт международных отношений и мировой истории','Радиофизический факультет',
     'Физический факультет','Институт экономики','Институт информационных технологий, математики и механики',
     'Институт филологии и журналистики','Юридический факультет','Факультет социальных наук',
     'Факультет физической культуры и спорта']))
CARDS = {'05.03.06': 'https://ibbm.unn.ru/courses/informatsionnye-tehnologii-v-ekologii/', '06.03.01': 'https://ibbm.unn.ru/courses/biologiya-bakalavriat/', '30.05.02': 'https://ibbm.unn.ru/courses/meditsinskaya-biofizika/', '30.05.01': 'https://ibbm.unn.ru/courses/meditsinskaya-biohimiya/', '30.05.03': 'https://ibbm.unn.ru/courses/meditsinskaya-kibernetika/'}
PATTERNS = dict(catalog='Pril_1_Pravila_priema_2026', exams='Pril_2_Pravila_priema_2026',
    budget='Pril_1_Plan_priema_2026_bakspec',paid='Plan_vneb_bak_2026',
    price='Stoimost_VO_2026',dorm='2026/Info/Obshezhitie')


def ensure(condition, message):
    if not condition:
        raise ValueError(message)


def fetch(url, file, offline):
    if offline:
        return file.read_bytes()
    print('Загрузка',url,file=sys.stderr)
    for attempt in range(4):
        try:
            response=requests.get(url,timeout=(15,60))
            if response.status_code in (408,425,429,500,502,503,504) and attempt<3:
                delay=response.headers.get('Retry-After','')
                time.sleep(int(delay) if delay.isdigit() else 2**attempt)
                continue
            response.raise_for_status()
            ensure(urlsplit(response.url).hostname in ('www.unn.ru','unn.ru','arz.unn.ru'),response.url)
            content=response.content
            if file.suffix=='.pdf':
                ensure(content.startswith(b'%PDF'),url)
            file.write_bytes(content)
            return content
        except requests.HTTPError:
            raise
        except (requests.RequestException,ValueError):
            if attempt==3:
                raise
            time.sleep(2**attempt)


def sources(folder,offline):
    folder.mkdir(parents=True,exist_ok=True)
    pages=[]
    seen=set()
    url=INDEX
    while url:
        ensure(url.startswith(ROOT) and url not in seen and len(seen)<30,'Ошибка пагинации')
        seen.add(url)
        file=folder/('index.html' if not pages else f'index-{len(pages)+1}.html')
        raw=fetch(url,file,offline)
        try:
            html=BeautifulSoup(raw.decode('utf-8-sig'),'html.parser')
        except UnicodeDecodeError:
            html=BeautifulSoup(raw,'html.parser')
        pages.append((url,html))
        nxt=html.select_one('a[rel~=next][href], .pagination li.next a[href]')
        url=urljoin(url,nxt['href']) if nxt else None
    links=[urljoin(url,a['href']) for url,html in pages for a in html.select('a[href]')]
    ensure(any('Pravila_priema_2026' in u for u in links),
           'Документы отсутствуют в HTML. Проверьте динамическую загрузку и год.')
    urls={}
    for k,pattern in PATTERNS.items():
        matches=set(u for u in links if pattern.lower() in u.lower() and '_ord' not in u.lower() and u.lower().endswith('.pdf'))
        ensure(len(matches)==1, f'Проверьте ссылки {k}: {matches}')
        urls[k]=matches.pop()
    for year in range(2022,YEAR+1):
        blocks=[h.find(id='4703-prokhodnye-bally') or h for _,h in pages]
        hits={urljoin(INDEX,a['href']) for block in blocks for a in block.select('a[href]') if a.get_text(strip=True)==str(year)
              and a['href'].lower().endswith('.pdf')}
        ensure(len(hits)==1,f'Не найден однозначный источник за {year}: {hits}')
        urls[str(year)]=hits.pop()
    urls.update(arz='https://arz.unn.ru/sveden/files/eif/202605_st_vo.pdf',
                dz='https://www.unn.ru/sveden/files/docs/platnie-uslugi/2026/pr_843-op_26_pril-2.pdf',
                bal='https://www.unn.ru/sveden/files/docs/platnie-uslugi/2026/pr_843-op_26_pril-1.pdf')
    for k,url in urls.items():
        ensure(url.startswith((ROOT,'https://arz.unn.ru/')),url)
        fetch(url,folder/(k+'.pdf'),offline)
    return urls


def norm(s):
    return re.sub('[^0-9а-яa-z]','',s.lower().replace('ё','е'))


def clean(s):
    return re.sub(r'- +','-',' '.join((s or '').split()))


def rows(folder,k):
    with pymupdf.open(folder/(k+'.pdf')) as doc:
        for page in doc:
            for table in page.find_tables().tables:
                for r in table.extract():
                    yield page.number+1,[clean(x) for x in r]


def number(v):
    v=v.replace(' ','')
    return int(v) if v.isdecimal() else None


def variant(c,title):
    t=norm(title)
    if c=='02.03.02' and 'неймарк' in t:
        return 'neimark'
    if c in ('31.05.01','02.03.02'):
        for token in ('китайск','египетск','английском'):
            if token in t:
                return token
    if c in ('44.03.05','44.03.02') and '«' in title:
        return norm(title.split('«')[-1])
    return ''


def split_title(title):
    parts=re.split(r'\s*\(\s*(?=(?:профил[ьи]|специализаци[яи]|«|"))',title,maxsplit=1,flags=re.I)
    if len(parts)==1:
        return title,None
    profile=re.sub(r'^(?:профил[ьи]|специализаци[яи])\s*','',parts[1].removesuffix(')').strip(),flags=re.I)
    return parts[0].strip(),profile


def plans(folder,urls):
    programs={}
    for k,cols in [('budget',[3,7]),('paid',[3,4,5])]:
        fac=previous=''
        for page,r in rows(folder,k):
            if len(r) != (11 if k=='budget' else 6):
                continue
            unit,title,c=r[:3]
            if unit:
                fac=unit
            if not c and previous=='44.03.02' and title.startswith('Психолого-педагогическое образование'):
                c=previous
            if not CODE.fullmatch(c):
                continue
            previous=c
            name,profile=split_title(title)
            for form,col in zip(FORMS,cols):
                if not r[col]:
                    continue
                count=number(r[col])
                ensure(count is not None,r)
                key=(norm(fac),c,form,variant(c,title))
                if key not in programs:
                    programs[key]=dict(code=c,name=name,institute=fac,form=form,
                        catalog_year=YEAR,education_level='Бакалавриат' if c[3:5]=='03' else 'Специалитет',
                        program_name=profile,price=None,budget_places=None,paid_places=None,
                        source_url=INDEX,profiles={},sources={'catalog':urls['catalog']})
                p=programs[key]
                ensure(k not in p['profiles'],('Повтор группы',r))
                p[k+'_places']=count
                p['profiles'][k]=title
                p['sources'][k]=urls[k]+'#page='+str(page)
                if k=='paid' and profile and (not p['program_name'] or len(profile)>len(p['program_name'])):
                    p['program_name']=profile
    for form,total in zip(FORMS,[2340,90]):
        ensure(sum(p['budget_places'] or 0 for p in programs.values() if p['form']==form)==total,
               f'Изменился контрольный итог плана: {form}')
    return programs


def exam_table(folder):
    fac=''
    result={}
    active=None
    for page,r in rows(folder,'exams'):
        if len(r)==9 and page==16:
            r.insert(0,'')
        if len(r)!=10:
            continue
        if r[0]:
            fac=r[0]
        if r[3]=='СПО' or (not r[3] and r[4]=='основы педагогики'):
            active=None
        if CODE.fullmatch(r[2]):
            active=None
            if r[3] not in ('СОО','ССО'):
                continue
            key=(norm(fac),r[2])
            ensure(key not in result,key)
            active=[[],[],[]]
            result[key]=(page,active)
        if active is None:
            continue
        for j in range(3):
            sub,score=r[4+j*2:6+j*2]
            if not sub or 'по выбору' in sub:
                continue
            if sub=='математика (профильная)':
                sub='математика профильная'
            if page==12 and r[2] in ('31.05.01','31.05.03') and sub=='русский язык' and score in ('40 40',''):
                score='40'
            active[j].append(dict(name=sub.capitalize(),min_score=number(score)))
    return result


def fees(folder):
    out=defaultdict(list)
    for page,r in rows(folder,'price'):
        if len(r)!=10:
            continue
        if r[0]:
            fac=FAC.get(r[0],'')
        c=r[1]
        if not CODE.fullmatch(c):
            continue
        if c=='54.03.01' and r[3]=='Литературное творчество':
            continue
        for form,v in zip(FORMS,r[4:7]):
            if number(v) is not None:
                out[norm(fac),c,form,variant(c,r[3])].append((number(v),r[3],page))
    for branch in ('arz','dz','bal'):
        fac=''
        for page,r in rows(folder,branch):
            if branch=='arz':
                if r[0]:
                    fac='Арзамасский филиал, '+('Факультет '+r[0].lower() if r[0].startswith('Естественных') else r[0]+' факультет')
                c,title,amounts=r[1],r[3],r[4:6]
            else:
                fac='Дзержинский филиал' if branch=='dz' else 'Балахнинский филиал'
                c,title,amounts=r[0],r[1],r[2:]
            if CODE.fullmatch(c):
                for f,amount in zip(FORMS,amounts):
                    value=number(amount.replace(',',''))
                    if value is not None:
                        out[norm(fac),c,f,''].append((value,title,page))
    return out


def history(folder):
    out=defaultdict(list)
    for y in range(2022,2027):
        fac=''
        forms=[]
        for page,r in rows(folder,str(y)):
            if len(r)<3:
                continue
            if r[2].lower()=='очная':
                forms=[v.capitalize() for v in r[2:]]
                continue
            if r[0]:
                fac=r[0].replace('прикл. физики','прикладной физики')
                if fac in ('Химический','Физический','Радиофизический','Юридический'):
                    fac+=' факультет'
                if fac in ('Социальных наук','Физической культуры и спорта'):
                    fac='Факультет '+fac.lower()
            for f,v in zip(forms,r[2:]):
                score=number(v)
                if score is not None:
                    title=r[1]
                    if title=='Фундаментальная математика и механика' and fac==FAC['ИИТММ']:
                        title='Фундаментальные математика и механика'
                    spec='neimark' if 'неймарк' in norm(title) else ''
                    if spec:
                        title=title.split('(')[0]
                    out[norm(fac),norm(title),f,spec,y].append((score,page))
    return out


def collect(folder,offline):
    urls=sources(folder,offline)
    programs=plans(folder,urls)
    with pymupdf.open(folder/'catalog.pdf') as catalog:
        pages={page.number+1:page.get_text() for page in catalog}
    for p in programs.values():
        hits=[i for i,t in pages.items() if p['code'] in t]
        ensure(hits, 'Код не найден в перечне: '+p['code'])
        p['catalog_pages']=hits
    exams=exam_table(folder)
    prices=fees(folder)
    scores=history(folder)
    matches=Counter()
    for (unit,c,f,v),p in programs.items():
        if p['budget_places']:
            matches[unit,norm(p['name']),f,v if v=='neimark' else '']+=1
    for key,p in programs.items():
        unit,c,f,v=key
        src=p['sources']
        token=hashlib.sha256('|'.join(key).encode()).hexdigest()[:16]
        p['program_url']=None
        if p['institute']==FAC['ИББМ']:
            p['program_url']=CARDS.get(c)
        p['url']=p['program_url'] or (src.get('budget') or src['paid'])+'&group='+c+'-'+token
        page,groups=exams.get((unit,c),(None,[]))
        p['exam_groups']=[]
        p['has_additional_exams']=None
        if groups and all(groups):
            src['exams']=urls['exams']+'#page='+str(page)
            p['exam_groups']=[dict(group_number=i,required_count=1,options=g) for i,g in enumerate(groups,1)]
            p['has_additional_exams']=any(o['name'] in ('Композиция','Физическая подготовленность','Теория физической культуры') for g in groups for o in g)
        offers=prices.get((unit,c,f,'' if c in ('44.03.02','44.03.05') else v),[])
        offers=[x for x in offers if 'ташкент' not in norm(x[1])]
        if offers:
            branch=next((k for label,k in [('Арзамасский','arz'),('Балахнинский','bal'),('Дзержинский','dz')] if p['institute'].startswith(label)),'price')
            src['price']=urls[branch]+'#page='+str(offers[0][2])
            p['price_options']=[{'amount':a,'label':b} for a,b,_ in offers]
            if len(set(a for a,_,_ in offers))==1:
                p['price']=offers[0][0]
        if c=='52.05.04':
            p['warning']='В прайсе 325000 для литературного творчества указано с кодом 54.03.01. Цена не перенесена.'
            src['price_conflict']=urls['price']+'#page=3'
        stats=[]
        sk=(unit,norm(p['name']),f,v if v=='neimark' else '')
        for y in range(2022,2027):
            found=scores.get((*sk,y),[])
            s=None
            if p['budget_places'] and matches[sk]==1 and len(found)==1:
                s,page=found[0]
                stats.append(dict(year=y,passing_score=s,passing_score_paid=None,average_score=None))
                src[str(y)]=urls[str(y)]+'#page='+str(page)
            if y<2026:
                p[f'passing_score_{y}']=s
                p[f'average_score_{y}']=None
        p['program_statistics']=stats
        p['passing_score']=stats[-1]['passing_score'] if stats else None
        p['passing_score_year']=stats[-1]['year'] if stats else None
        p['passing_score_paid']=None
    with pymupdf.open(folder/'dorm.pdf') as doc:
        dorm=True if 'адресаобщежитий' in norm(doc[0].get_text()) else None
    uni=dict(name='Нижегородский государственный университет им. Н. И. Лобачевского',
             city='Нижний Новгород',has_dormitory=dorm,has_military_dept=True,source_url=ROOT,
             sources={**urls,'military':MIL,'index':INDEX})
    return dict(university=uni,programs=list(programs.values()))


def validate(data):
    ps=data['programs']
    ensure(len(ps)==119 and len({p['url'] for p in ps})==119,
           'Состав плана 2026 изменился. Проверьте конкурсные группы.')
    for p in ps:
        ensure(len(p['exam_groups'])==3,p['url'])
        for g in p['exam_groups']:
            names=[o['name'] for o in g['options']]
            ensure(len(set(names))==len(names)>=g['required_count'],g)
            ensure(not any(n.startswith('Основы ') for n in names),g)
        stats=p['program_statistics']
        years=[s['year'] for s in stats]
        ensure(years==sorted(set(years)) and all(2022<=y<=YEAR for y in years),years)
        ensure(p['passing_score_year']==(years[-1] if years else None),p['url'])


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
        if host in ('unn.ru','www.unn.ru') or n.startswith('ннгу') or (
                'лобачевск' in n and ('нижегородск' in n or 'ннгу' in n)):
            ensure('филиал' not in n, f'Возможный филиал {uid}, проверьте запись')
            ensure(not city or norm(city)=='нижнийновгород',f'Проверьте филиал {uid}')
            hits.append(uid)
    ensure(len(hits)<=1,'Несколько записей ННГУ. Автоматический выбор отменён.')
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
    validate(data)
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
            if url not in urls and any(c==p['code'] and (not f or norm(f)==norm(p['form']))
                and (not inst or norm(inst)==norm(p['institute'])) for p in ps):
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
        ensure(all(history_db.get((i,y))==b for i,y,b,_,_ in stats),'Расхождение истории')
    return uid


LABELS={
    'code':'Код', 'name':'Название направления','program_name':'Профиль',
    'url':'URL записи','program_url':'Отдельная карточка','price':'Цена',
    'budget_places':'Бюджетные места','paid_places':'Платные места',
    'passing_score':'Бюджетный балл','passing_score_paid':'Платный балл',
    'program_statistics':'История за 2022–2026','exam_groups':'Вступительные испытания'
}


def export(data,folder):
    ps=data['programs']
    stats={'total':len(ps),'parse_errors':0}
    for key in LABELS:
        stats[key]=sum(p.get(key) not in (None,'',[]) for p in ps)
    stats['history_before_2026']=sum(any(s['year']<YEAR for s in p['program_statistics']) for p in ps)
    stats['warnings']=sum(bool(p.get('warning')) for p in ps)
    stats['history_rows']=sum(len(p['program_statistics']) for p in ps)
    stats['groups']=sum(len(p['exam_groups']) for p in ps)
    stats['options']=sum(len(g['options']) for p in ps for g in p['exam_groups'])
    data['summary']=stats
    folder.mkdir(parents=True,exist_ok=True)
    (folder/'nngu.json').write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    fields=list(dict.fromkeys(k for p in ps for k in p))
    uni={k:v for k,v in data['university'].items() if k!='sources'}
    with (folder/'nngu.csv').open('w',encoding='utf-8-sig',newline='') as file:
        writer=csv.DictWriter(file,fieldnames=fields+['university_'+k for k in uni],delimiter=';')
        writer.writeheader()
        for p in ps:
            row={k:json.dumps(v,ensure_ascii=False) if isinstance(v,(list,dict)) else v for k,v in p.items()}
            row.update({'university_'+k:v for k,v in uni.items()})
            writer.writerow(row)
    print('Найдено программ',len(ps))
    for k,label in LABELS.items():
        print(f'{label:<29} {stats[k]}/{len(ps)}')
    print('С баллами до 2026 года',stats['history_before_2026'])
    print('Строк истории',stats['history_rows'],'групп',stats['groups'],'вариантов',stats['options'])
    print('Ошибок парсинга',stats['parse_errors'],'предупреждений',stats['warnings'])
    for p in ps:
        if p.get('warning'):
            print(p['code'],p['warning'])
    print('Примеры программ')
    for p in (ps[0],ps[len(ps)//2],ps[-1]):
        print(json.dumps({k:p[k] for k in ('code','name','form','program_name','price','budget_places',
              'paid_places','passing_score','passing_score_year','exam_groups')},ensure_ascii=False))
    print('Результаты',folder.resolve())


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache',type=Path,default=Path('unn-cache'))
    parser.add_argument('--offline',action='store_true')
    parser.add_argument('--out',type=Path,default=Path('results'))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--write', dest='dry_run', action='store_false',
                      help='Записать проверенные данные в Neon')
    mode.add_argument('--dry-run', dest='dry_run', action='store_true',
                      help='Только проверка, без записи в БД')
    parser.set_defaults(dry_run=DRY_RUN)
    args = parser.parse_args()
    if not args.dry_run and args.offline:
        parser.error('--write нельзя использовать со старым кэшем (--offline)')
    dry=args.dry_run
    print('DRY_RUN =',dry,flush=True)
    try:
        data=collect(args.cache,args.offline)
        validate(data)
    except Exception as exc:
        print('Ошибок парсинга 1. Остановка на первой критической ошибке.',exc,file=sys.stderr)
        return 1
    export(data,args.out)
    if not dry:
        print('Сохранено, university_id =',save(data))
    return 0


if __name__=='__main__':
    sys.exit(main())
