"""Официальный каталог УрФУ. Python 3.11+."""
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

DRY_RUN = True
ROOT='https://urfu.ru/'
INDEX='https://programs.edu.urfu.ru/ru/'
YEAR=2026
FORMS=['Очная','Очно-заочная','Заочная']
UNIVERSITY=dict(name='Уральский федеральный университет имени первого Президента России Б. Н. Ельцина',
 city='Екатеринбург',source_url=ROOT,has_dormitory=True,has_military_dept=True,
 sources={'military':'https://vuc.urfu.ru/ru/','dormitory':'https://privet.urfu.ru/accommodation','catalog':INDEX})


def ensure(ok,msg):
    if not ok:
        raise ValueError(msg)


def norm(s):
    return re.sub('[^0-9а-яa-z]','',s.lower().replace('ё','е'))


def txt(tag):
    return ' '.join(tag.get_text(' ',strip=True).split()) if tag else ''


def num(s):
    s=re.sub(r'\s','',s)
    return int(s) if s.isdecimal() else None


def fetch(url,file,offline):
    if offline:
        return BeautifulSoup(file.read_bytes(),'html.parser',from_encoding='utf-8')
    for i in range(3):
        try:
            if not hasattr(THREAD,"session"): THREAD.session=requests.Session()
            time.sleep(0.6)
            r=THREAD.session.get(url,timeout=(75,120))
            if r.status_code==403:
                raise ValueError('HTTP 403')
            r.raise_for_status()
            ensure(urlsplit(r.url).hostname==urlsplit(url).hostname,r.url)
            soup=BeautifulSoup(r.content,'html.parser',from_encoding='utf-8')
            ensure('Подозрительная активность' not in txt(soup.title),'Защитная страница')
            file.write_bytes(r.content)
            return soup
        except requests.RequestException as e:
            if i==2 or (e.response is not None and e.response.status_code not in (408,429,500,502,503,504)):
                raise
            time.sleep(2**i)


def history(s,p,form_count,issues):
    found=defaultdict(set)
    keys={'проходнойбаллнабюджет':'passing_score','проходнойбаллнаконтракт':'passing_score_paid',
          'проходнойбаллнаплатное':'passing_score_paid','среднийбалл':'average_score'}
    for t in s.select('table'):
        lines=[[txt(c) for c in r.select('th,td')] for r in t.select('tr')]
        if not lines or not any('проходн' in x.lower() or 'средний балл' in x.lower() for x in lines[0]):
            continue
        header=[norm(x) for x in lines[0]]
        if 'год' not in header or form_count!=1 or not any(x in keys for x in header):
            issues.append(dict(url=p['url'],reason='Неоднозначная таблица баллов',rows=lines))
            continue
        for line in lines[1:]:
            if len(line)!=len(header):continue
            y=num(line[header.index('год')])
            if not y or not 2022<=y<=2026:continue
            for key,raw in zip(header,line):
                if key not in keys:continue
                val=raw.replace(',','.')
                if key=='среднийбалл' and re.fullmatch(r'\d+(?:\.\d+)?',val):
                    value=float(val)
                else:value=num(val)
                if value is not None:found[y,keys[key]].add(value)
    for year in sorted({k[0] for k in found}):
        row=dict(year=year)
        for k in ('passing_score','passing_score_paid','average_score'):
            values=found[year,k]
            if len(values)>1:issues.append(dict(url=p['url'],reason=k,year=year,values=sorted(values)))
            v=row[k]=next(iter(values)) if len(values)==1 else None
            if v is not None:
                p[k]=v
                p[k+'_year']=year
                if k!='passing_score_paid' and year<2026:p[f'{k}_{year}']=v
        if any(v is not None for k,v in row.items() if k!='year'):p['program_statistics'].append(row)


def card(s,url,issues,branch=None,fallback=None):
    fields={txt(div.select_one('.feature-item-header')).strip(':'):
            [txt(x) for x in div.select('.feature-item-description')] for div in s.select('.feature-item')}
    def field(name):
        return ' '.join(fields.get(name,[]))
    title=txt(s.h1)
    direction=field('Направление подготовки') or field('Специальность')
    level=field('Уровень образования')
    inst=field('Институт')
    years=field('Год(ы) набора')
    if level in ('Магистратура','Аспирантура','Специализированное высшее образование','Ординатура'):
        return []
    if branch:
        inst=txt(s.h2)
        ensure(norm(inst)==norm(branch['institute']) and norm(title)==norm(branch['program_name']),inst)
        direction=branch['direction']
        level=branch['education_level']
    m=re.fullmatch(r'(\d\d\.0[35]\.\d\d)\s+(.+)',direction)
    ensure(m and inst and title and level and years,(title,direction,inst,level,years))
    code,name=m.groups()
    if YEAR not in map(int,re.findall(r'20\d\d',years)):
        issues.append(dict(url=url,reason='Иной год набора',years=years,title=title))
        return []
    ensure(level in ('Бакалавриат','Специалитет','Базовое высшее образование'),level)
    forms=[f for f in FORMS if re.search(r'(?<![-а-я])'+f+r'\b',field('Форма и срок обучения'),re.I)]
    declared=[txt(a).split(' форма')[0].capitalize() for a in s.select('.actual-item-txt') if ' форма' in txt(a)]
    if not forms:
        forms=[f for f in FORMS if f in declared]
    if not forms and fallback:
        forms=list(fallback)
    if not forms:
        issues.append(dict(url=url,reason='Форма не опубликована',fields=fields,title=title))
        return []
    values=defaultdict(list)
    groups=[]
    for box in s.select('.actual-item'):
        label=txt(box.select_one('.actual-item-footer'))
        for table in box.select('table'):
            head=txt(table.find_previous('span',class_='actual-item-txt'))
            exam='Минимальные баллы' in head
            if exam and str(YEAR) not in head:
                issues.append(dict(url=url,reason=head))
                continue
            choice=None
            for tr in table.select('tr'):
                cells=[txt(td) for td in tr.select('td')]
                if not cells: continue
                key=cells[0]
                if exam:
                    if 'выбор' in key.lower():
                        choice=dict(group_number=len(groups)+1,required_count=1,options=[])
                        groups.append(choice)
                        continue
                    if not tr.select_one('.discipline'):continue
                    opt=dict(name='Математика профильная' if key=='Математика' else key,min_score=num(cells[-1]))
                    if choice is None:
                        groups.append(dict(group_number=len(groups)+1,required_count=1,options=[opt]))
                    else:choice['options'].append(opt)
                else:
                    k={'Полная':'price','Бюджетных':'budget_places','Внебюджетных':'paid_places'}.get(key)
                    if not k: continue
                    form=head.split(' форма')[0].capitalize()
                    if form not in forms:
                        issues.append(dict(url=url,reason='Неизвестная форма',header=head,cells=cells))
                    else:values[form,k].append(cells[-1])
    out=[]
    for f in forms:
        p=dict(code=code,name=name,program_name=title,institute=inst,form=f,education_level=level,
               catalog_year=YEAR,source_url=INDEX,program_url=url,url=url+'#'+{'Очная':'full','Заочная':'part','Очно-заочная':'mixed'}[f],
               exam_groups=groups,program_statistics=[],passing_score=None,passing_score_year=None,
               passing_score_paid=None,passing_score_paid_year=None,average_score=None,has_additional_exams=None)
        for y in range(2022,2026):
            p[f'average_score_{y}']=p[f'passing_score_{y}']=None
        for k in ('price','budget_places','paid_places'):
            v=values[f,k]
            p[k]=num(v[0]) if len(v)==1 else None
            if v and p[k] is None:issues.append(dict(url=url,form=f,reason=k,values=v))
        if fallback:p['form_source']=fallback[f]
        if any('творческой и (или) профессиональной' in o['name'] for g in groups for o in g['options']):
            p['has_additional_exams']=True
        history(s,p,len(forms),issues)
        out.append(p)
    return out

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
        if host in ('urfu.ru','www.urfu.ru') or n.startswith('урфу') or 'уральскийфедеральныйуниверситет' in n:
            ensure('филиал' not in n and (not city or norm(city)=='екатеринбург'),f'Проверьте вуз {uid}')
            hits.append(uid)
    ensure(len(hits)<=1,'Несколько записей УрФУ. Автоматический выбор отменён.')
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
            if url not in urls and any((not title or norm(title)==norm(p["program_name"])) and c==p['code'] and (not f or norm(f)==norm(p['form']))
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



UNITS='i4 i17 i7 i12 i9 i10 i20 i18 i21 i19 i13 i14 i15 b10 b9 b2 b11'.split()
FILTER=INDEX+'?year=2026&lvl=bac&lvl=spc&lvl=bas&frm=ft&frm=pt&frm=ex&inst='


BRANCHES={'10034':'2','10117':'9','9812':'9'}
INFO='https://priem-info.urfu.ru/'


def parent_missing(entries,branch_rows):
    return not any(b[0] in entries for b in branch_rows.values())


def collect(cache,offline,limit=None):
    issues,errors=[],[]
    cards=defaultdict(list)
    for folder in ('i','p'):
        (cache/folder).mkdir(exist_ok=True,parents=True)
    def load(job):
        url,path=job
        try:
            return fetch(url,path,offline)
        except Exception as exc:
            errors.append(dict(url=url,reason=str(exc)))
            return None
    with ThreadPoolExecutor(5) as pool:
        for unit,s in zip(UNITS,pool.map(load,[(FILTER+i,cache/'i'/i) for i in UNITS])):
            if not s:continue
            if not s.select_one('#id_year option[selected][value="2026"]') or not s.select_one(f'#id_inst option[selected][value="{unit}"]'):
                errors.append(dict(url=FILTER+unit,reason='Фильтр не применён'))
                continue
            for block in s.select('.institute-block'):
                inst=txt(block.h3)
                for row in block.select('table.edu-programs-list tbody tr'):
                    a=row.select_one('a[href]')
                    c=[txt(x) for x in row.select('td')]
                    if not a or len(c)!=5 or not re.fullmatch(r'/ru/\d+/',a['href']):
                        issues.append(dict(reason='Строка каталога',cells=c))
                        continue
                    cards[urljoin(INDEX,a['href'])].append(dict(institute=inst,program_name=txt(a),
                          direction=c[2],education_level=c[4].capitalize(),source_url=FILTER+unit))
        jobs=[(url,cache/'p'/url.split('/')[-2]) for url in sorted(cards)
              if any(r['education_level'] in ('Бакалавриат','Специалитет') for r in cards[url])]
        branch_rows={}
        for parent,entries in cards.items():
            n=parent.split('/')[-2]
            if n in BRANCHES and len(entries)>1:
                b=BRANCHES[n]
                entry=[v for v in entries if v['source_url'].endswith('=b'+b)]
                if len(entry)==1:
                    link=parent+'branches/'+b+'/'
                    jobs.append((link,cache/'p'/(n+'-'+b)))
                    branch_rows[link]=entry
        
        jobs=jobs[:limit]
        extra=defaultdict(dict)
        (cache/'forms').mkdir(exist_ok=True)
        queries=[(unit,form,code,INDEX+'?year=2026&lvl=bac&frm='+code+'&inst='+unit)
                 for unit in ('i13','i17') for form,code in zip(FORMS,('ft','pt','ex'))]
        for (unit,form,code,link),page in zip(queries,pool.map(load,[(q,cache/'forms'/(u+c)) for u,_,c,q in queries])):
            if not page:continue
            for a in page.select('table.edu-programs-list a[href]'):
                extra[urljoin(INDEX,a['href'])][form]=link
        ps=[]
        for (url,_),s in zip(jobs,pool.map(load,jobs)):
            if not s:continue
            try:
                entries=branch_rows.get(url) or cards[url]
                parsed=card(s,url,issues,entries[0] if url in branch_rows else None,extra.get(url) if url.split('/')[-2] in ('10220','10255') else None)
                for p in parsed:
                    same=[r for r in entries if norm(r['institute'])==norm(p['institute'])
                          and norm(r['program_name'])==norm(p['program_name'])
                          and norm(r['direction'])==norm(p['code']+p['name'])
                          and r['education_level']==p['education_level']]
                    if len(same)!=1:
                        issues.append(dict(url=url,reason='Требуется сверка с каталогом',catalog=entries,card=p))
                        continue
                    p['source_url']=same[0]['source_url']
                    if not p['exam_groups'] or any(not g['options'] for g in p['exam_groups']):
                        issues.append(dict(url=url,reason='Нет однозначной таблицы экзаменов'))
                        p['exam_groups']=[]
                    ps.append(p)
                if len(entries)>1 and parent_missing(entries,branch_rows):
                    issues.append(dict(url=url,reason='Общая карточка института и филиала',catalog=entries,
                         branch_url=urljoin(url,s.select_one('a[href$="/branches/"]')['href']) if s.select_one('a[href$="/branches/"]') else None))
            except Exception as exc:
                errors.append(dict(url=url,reason=str(exc)))
    try:
        extra_text=txt(fetch(INFO,cache/'info',offline))
        candidates=re.findall(r'Код:\s*20\.03\.01\s*\(Бакалавриат\)\s*Техносферная безопасность\s*Проходной балл:\s*(\d+)\s*\(за (20\d\d) год\)\s*Срок обучения:\s*([\d.,]+)',extra_text)
        for score,y,length in sorted(set(candidates)):
            issues.append(dict(reason='Не указан вид финансирования. Требуется сверить форму и срок',
                code='20.03.01',source=INFO,year=int(y),duration=length,unassigned_score=int(score)))
    except Exception as exc:
        issues.append(dict(source=INFO,reason=str(exc)))
    for p in ps:
        missing=[k for k in ('price','budget_places','paid_places') if p[k] is None]
        if missing:issues.append(dict(url=p['url'],reason='Нет однозначного значения в таблице',fields=missing))
    unique=Counter(p['url'] for p in ps)
    if any(n>1 for n in unique.values()):errors.append(dict(reason='Повтор URL'))
    if not jobs or len({p['program_url'] for p in ps})!=len(jobs) or (not limit and len(jobs)!=sum(1 for rows in cards.values() for r in rows if r['education_level'] in ('Бакалавриат','Специалитет'))):
        errors.append(dict(reason='Не все карточки сопоставлены. Проверьте фильтры и филиалы.'))
    return dict(sample=limit,requested=len(jobs),university=UNIVERSITY,programs=[p for p in ps if p['education_level']!='Базовое высшее образование'],
                basic=[dict(program_url=url,**entry) for url,entries in cards.items() for entry in entries if entry['education_level']=='Базовое высшее образование'],
                errors=errors,ambiguities=issues,catalog=dict(cards))


def export(data,out):
    out.mkdir(parents=True,exist_ok=True)
    ps=data['programs']
    summary=dict(catalog_urls=len(data['catalog']),total=len(ps),basic=len(data['basic']),
                 errors=len(data['errors']),ambiguities=len(data['ambiguities']))
    for k in ('code','name','program_name','institute','form','url','budget_places','paid_places','price',
              'passing_score','passing_score_paid','program_statistics','exam_groups'):
        summary[k]=sum(p[k] not in (None,[], '') for p in ps)
    df=pd.DataFrame(ps,dtype=object)
    counts=defaultdict(list)
    for p in ps:
        counts[tuple(norm(p[k]) for k in ('code','program_name','institute','form','education_level'))].append(p['url'])
    duplicates=[v for v in counts.values() if len(v)>1]
    paid_years=[dict(url=p['url'],passing_score_year=p['passing_score_year'],
                    passing_score_paid_year=p['passing_score_paid_year'],passing_score_paid=p['passing_score_paid'],
                    reason='В programs нет поля года платного балла. Год сохранён в program_statistics.')
                for p in ps if p['passing_score_paid'] is not None and
                p['passing_score_paid_year']!=p['passing_score_year']]
    years={}
    for y in range(2022,2027):
        rows=[r for p in ps for r in p['program_statistics'] if r['year']==y]
        years[y]=dict(rows=len(rows),**{k:sum(r.get(k) is not None for r in rows)
                     for k in ('passing_score','passing_score_paid','average_score')})
    summary.update(sample_limit=data.get('sample'),requested_cards=data['requested'],
        program_pages=len(set(p['program_url'] for p in ps)),
        direction_codes=int(df['code'].nunique()) if ps else 0,
        missing_urls=len(ps)-summary['url'],potential_duplicates=len(duplicates),
        unrecognized=sum(i['reason'] in ('Строка каталога','Форма не опубликована','Требуется сверка с каталогом')
                         for i in data['ambiguities']),
        paid_year_conflicts=len(paid_years),history_by_year=years,
        exam_group_count=sum(len(p['exam_groups']) for p in ps),
        exam_option_count=sum(len(g['options']) for p in ps for g in p['exam_groups']))
    for k in ('budget_places','paid_places'):
        summary[k+'_total']=int(df[k].sum()) if summary[k] else None
    data['duplicates']=duplicates
    data['paid_score_years']=paid_years
    data['report']=summary
    for k in ('errors','ambiguities','basic','catalog','duplicates','paid_score_years','report'):
        (out/(k+'.json')).write_text(json.dumps(data[k],ensure_ascii=False,indent=2),encoding='utf-8')
    result=dict(university=data['university'],summary=summary,programs=ps)
    (out/'urfu.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    with (out/'urfu.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for p in ps for k in p)),delimiter=';')
        writer.writeheader()
        for p in ps:writer.writerow({k:json.dumps(v,ensure_ascii=False) if isinstance(v,(dict,list)) else v for k,v in p.items()})
    print(json.dumps(summary,ensure_ascii=False,indent=2))
    for p in ps[:3]:print(p['code'],p['program_name'],p['form'],p['price'])


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache',type=Path,default=Path('urfu-cache'))
    parser.add_argument('--out',type=Path,default=Path('results'))
    parser.add_argument('--limit',type=int,help='Число карточек для проверки без записи')
    parser.add_argument('--offline',action='store_true')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--write', dest='dry_run', action='store_false',
                      help='Записать проверенные данные в Neon')
    mode.add_argument('--dry-run', dest='dry_run', action='store_true',
                      help='Только проверка, без записи в БД')
    parser.set_defaults(dry_run=DRY_RUN)
    args = parser.parse_args()
    if args.limit is not None and args.limit<1:parser.error('Укажите положительный лимит')
    if not args.dry_run and (args.offline or args.limit is not None):
        parser.error('--write требует полной онлайн-загрузки без --limit и --offline')
    dry=args.dry_run
    print('DRY_RUN =',dry)
    data=collect(args.cache,args.offline,args.limit)
    export(data,args.out)
    if data['errors'] or not data['programs']:
        sys.exit('Загрузка неполная. Проверьте errors.json')
    if not dry:
        ensure(not data['duplicates'] and not data['report']['unrecognized'],'Проверьте дубли и нераспознанные строки')
        print('university_id',save(data))
