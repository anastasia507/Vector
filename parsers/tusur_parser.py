#!/usr/bin/env python3
"""RTU TUSUR admissions parser, Python 3.10+, 2026. Dry run by default."""
from __future__ import annotations
import argparse
import dataclasses as dc
import hashlib
import json
import logging
import os
import re
import sys
import time
from collections import defaultdict, deque
from pathlib import Path
from urllib.parse import urljoin, urlsplit, parse_qs, quote, urldefrag
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from lxml import html

DRY_RUN = True
CATALOG_YEAR = 2026
SOURCE_URL = 'https://abiturient.tusur.ru/'
CATALOG_URL = SOURCE_URL + 'programs/'
UNIVERSITY_NAME = 'Томский государственный университет систем управления и радиоэлектроники'
LOG = logging.getLogger('tusur')
CODE = re.compile(r'(?<!\d)\d{2}\.\d{2}\.\d{2}(?!\d)')
LEVELS = {'03':'Бакалавриат','05':'Специалитет'}
HOSTS = {'abiturient.tusur.ru','fdo.tusur.ru'}

def clean(v):
    return re.sub(r'\s+', ' ', str(v or '')).strip()

def norm(v):
    return clean(v).lower().replace('ё','е').strip(' :')

def txt(el):
    return clean(el.text_content())

def nodes(el, cls, tag='*'):
    return el.xpath(f'.//{tag}[contains(concat(" ", normalize-space(@class), " "), $cls)]', cls=' '+cls+' ')

def one(el, cls):
    result = nodes(el,cls)
    return txt(result[0]) if result else None

def safe_url(u):
    p=urlsplit(u)
    return p.scheme=='https' and p.hostname in HOSTS and not p.username and not p.password

def numeric(value):
    s=clean(value)
    if not s or s in ('—','–','-'):
        return None
    m=re.match(r'^(\d+(?:\s+\d{3})*)(?:\s*(?:₽|руб\.?|мест\w*|балл\w*))?$',s,re.I)
    return int(m.group(1).replace(' ','')) if m else None

def year_of(s):
    years=set(re.findall(r'\b20\d{2}\b',s or ''))
    return int(next(iter(years))) if len(years)==1 else None

def form_of(s):
    n=norm(s)
    for x,y in [('очно-заоч','Очно-заочная'),('заоч','Заочная'),('очн','Очная')]:
        if n.startswith(x):return y
    return None

class Fetcher:
    def __init__(self,cache,local,offline):
        self.cache=Path(cache);self.cache.mkdir(parents=True,exist_ok=True)
        self.local=local; self.offline=offline;self.last=0

    def get(self,url):
        url=urldefrag(url)[0]
        if not safe_url(url): raise ValueError(f'Внешняя ссылка не разрешена: {url}')
        if url in self.local:
            data=Path(self.local[url]).read_bytes()
        else:
            if self.offline:raise ValueError(f'Нет локального HTML: {url}')
            time.sleep(max(0,0.8-(time.monotonic()-self.last)))
            try:
                with urlopen(Request(url,headers={'User-Agent':'TUSUR-Catalog-Parser/1.0','Accept':'text/html'}),timeout=30) as resp:
                    if not safe_url(resp.geturl()):raise ValueError('Переадресация на внешний сайт')
                    data=resp.read(20_000_001)
            finally:self.last=time.monotonic()
        if len(data)>20_000_000:raise ValueError('HTML слишком большой')
        path=self.cache/(hashlib.sha256(url.encode()).hexdigest()[:16]+'.html')
        path.write_bytes(data)
        root=html.fromstring(data,parser=html.HTMLParser(encoding='utf-8'),base_url=url)
        LOG.info('HTML: %s → %s',url,path)
        return root

@dc.dataclass
class Option:
    name:str
    min_score:int|None=None
    min_score_budget:int|None=None
    min_score_paid:int|None=None
@dc.dataclass
class Group:
    required_count:int
    options:list[Option]
@dc.dataclass
class Stat:
    year:int
    passing_score:int|None=None
    passing_score_paid:int|None=None
    average_score:float|None=None
@dc.dataclass
class Program:
    code:str
    name:str
    program_name:str
    institute:str|None
    form:str
    education_level:str
    url:str
    catalog_year:int=CATALOG_YEAR
    price:int|None=None
    budget_places:int|None=None
    paid_places:int|None=None
    passing_score:int|None=None
    passing_score_paid:int|None=None
    passing_score_year:int|None=None
    passing_score_paid_year:int|None=None
    has_additional_exams:bool|None=None
    exam_groups:list[Group]=dc.field(default_factory=list)
    statistics:list[Stat]=dc.field(default_factory=list)
    competition_group_key:str=''
    source_url:str=''
    shared_places:bool=False
    notes:list[str]=dc.field(default_factory=list)
    warnings:list[str]=dc.field(default_factory=list)

SUBJECT_ALIASES = {'математика (профиль)':'Математика','математика (профильная)':'Математика',
 'математика (профильный уровень)':'Математика','информатика и икт':'Информатика'}
DVI=re.compile(r'творческ|профессиональн|дополнительн\w*\s+(?:вступительн|испытани)|\bдви\b|\bрисунок\b|\bкомпозиция\b',re.I)

def parse_option(s):
    s=clean(s)
    m=re.fullmatch(r'(.+?)\s*(?:\(\s*(\d{1,3})\s*\)|[–—-]\s*(\d{1,3})\s*(?:балл\w*)?)',s,re.I)
    title=clean(m.group(1)) if m else s
    score=int(m.group(2) or m.group(3)) if m else None
    if not title:return None
    if score is not None and not 0<=score<=100:score=None
    return Option(SUBJECT_ALIASES.get(norm(title),title),score)

def groups_from_blocks(blocks):
    groups=[];warnings=[]
    for label,values in blocks:
        opts=[parse_option(x) for x in values if clean(x)]
        opts=[o for o in opts if o]
        if not opts:continue
        n=norm(label)
        if 'обязательн' in n:
            groups.extend(Group(1,[o]) for o in opts)
        elif 'выбор' in n or 'или' in n:
            m=re.search(r'(?:выбрать\s+|^)(\d+)\s+(?:из|предмет)',n)
            count=int(m.group(1)) if m else 1
            if count<=0 or count>len(opts):warnings.append('Неверное количество предметов выбора: '+label)
            else:groups.append(Group(count,opts))
        else:
            warnings.append('Неизвестный тип экзаменационной группы: '+label)
    if not groups:warnings.append('Экзамены не распознаны')
    return groups,warnings

def catalog_blocks(card):
    result=[]
    for b in nodes(card,'direction-card__exams-block'):
        spans=b.xpath('./span')
        if spans:result.append((txt(spans[0]),[txt(x) for x in spans[1:]]))
    return result

def catalog_data(card):
    data={'budget_places':None,'paid_places':None,'passing_score':None,'passing_score_paid':None,'price':None}
    scope=None
    for b in nodes(card,'direction-card__info-block'):
        spans=b.xpath('./span')
        if len(spans)!=2:continue
        label,value=map(txt,spans)
        n=norm(label)
        if n=='бюджет':
            scope='budget';data['budget_places']=numeric(value)
        elif n in ('пвз','коммерция','платное'):
            scope='paid';data['paid_places']=numeric(value)
        elif 'проходной' in n and scope:
            data['passing_score' if scope=='budget' else 'passing_score_paid']=numeric(value)
        elif 'стоимость' in n:
            data['price']=numeric(value)
    if data['budget_places'] is None and data['paid_places'] is not None:data['budget_places']=0
    if data['paid_places'] is None and data['budget_places'] is not None:data['paid_places']=0
    return data

def parse_catalog(root,url):
    result=[]
    for card in nodes(root,'direction-card','article'):
        tags=nodes(card,'tag')
        codes=[txt(t) for t in tags if CODE.fullmatch(txt(t))]
        if len(codes)!=1 or codes[0].split('.')[1] not in LEVELS:
            raise ValueError('Не распознано направление/уровень в карточке')
        code=codes[0]
        direction=one(card,'direction-card__title')
        form=None
        for el in nodes(card,'direction-card__additional'):
            spans=el.xpath('./span')
            if len(spans)==2 and 'форма обучения' in norm(txt(spans[0])):
                form=form_of(txt(spans[1]))
        institutes=list(dict.fromkeys(card.xpath('.//*[@data-tooltip-content]/@data-tooltip-content')))
        institute=' / '.join(clean(v) for v in institutes if clean(v)) or None
        if not direction or not form:raise ValueError('Не распознано название или форма для '+code)
        links=nodes(card,'direction-card__link','a')
        data=catalog_data(card)
        groups,warnings=groups_from_blocks(catalog_blocks(card))
        shared=len(links)>1
        key=code+'|'+form+'|'+direction
        if not links:
            links=[None]
        for a in links:
            profile=txt(a) if a is not None else direction
            target=urljoin(url,a.get('href')) if a is not None else CATALOG_URL+'#'+quote(key)
            p=Program(code,direction,profile,institute,form,LEVELS[code.split('.')[1]],target,
                      exam_groups=groups,competition_group_key=key,source_url=target,shared_places=shared,
                      warnings=list(warnings),**data)
            p.has_additional_exams=any(DVI.search(o.name) for g in groups for o in g.options) if groups else None
            if not safe_url(target):p.warnings.append('Нераспознанная ссылка на программу')
            if shared:p.notes.append('Места и баллы относятся к общей конкурсной группе; не суммировать по профилям.')
            result.append(p)
    return result

def pagination(root):
    urls=set()
    for a in root.xpath('//*[contains(concat(" ",normalize-space(@class)," ")," pagination ")]//a[@data-hx-get]'):
        u=urljoin(CATALOG_URL,a.get('data-hx-get'))
        parsed=urlsplit(u)
        q=parse_qs(parsed.query)
        if safe_url(u) and parsed.path.rstrip('/')=='/programs' and q.get('page',[''])[0].isdigit():
            num=int(q['page'][0])
            if not 1<=num<=100:raise ValueError('Слишком много страниц каталога')
            urls.add(CATALOG_URL if num==1 else CATALOG_URL+'?page='+str(num))
    return sorted(urls,key=lambda u:int(parse_qs(urlsplit(u).query).get('page',['1'])[0]))

def detail_blocks(root):
    for h in root.xpath('//h3'):
        if 'какие предметы нужны для поступления' not in norm(txt(h)):continue
        blocks=[]
        for sibling in h.itersiblings():
            if sibling.tag in ('h1','h2','h3'):break
            if sibling.tag=='h4':
                label=txt(sibling); ul=sibling.getnext()
                if ul is not None and ul.tag=='ul':
                    blocks.append((label,[txt(li) for li in ul.xpath('./li')]))
        return blocks
    return []

def detail_enrich(p,root):
    h=root.xpath('//h1[contains(concat(" ",normalize-space(@class)," ")," page-head__title ")]')
    if not h:
        p.warnings.append('Не найден заголовок детальной карточки');return
    head=h[0].getparent()
    if norm(txt(h[0]))!=norm(p.program_name) or p.code not in CODE.findall(txt(head)):
        p.warnings.append('Карточка не соответствует коду и профилю каталога');return
    tags=[txt(x) for x in nodes(head,'tag')]
    if p.form not in [form_of(t) for t in tags]:
        if '#' in p.url:
            p.notes.append('Общая ссылка открывает другую форму обучения; используются условия выбранной формы из каталога.')
        else:
            p.warnings.append('Форма обучения в карточке не совпадает с каталогом')
        return
    institute=head.xpath('.//*[@data-tooltip-content]/@data-tooltip-content')
    if institute:p.institute=' / '.join(dict.fromkeys(clean(x) for x in institute))
    for b in nodes(root,'aside-card__content'):
        heading=one(b,'aside-card__title')
        n=norm(heading)
        if n not in ('бюджет','коммерция','платное','пвз'):continue
        budget=n=='бюджет'
        for li in nodes(b,'aside-card__item'):
            label=one(li,'aside-card__item-label');value=one(li,'aside-card__item-text')
            if not label:continue
            val=numeric(value); l=norm(label)
            if 'мест' in l:
                field='budget_places' if budget else 'paid_places'
                old=getattr(p,field)
                if old is not None and val is not None and old!=val:
                    p.notes.append(f'{field}: каталог {old}, карточка {val}; сохранено значение каталога конкурсной группы.')
                elif old is None:setattr(p,field,val)
            elif 'проходной' in l:
                f='passing_score' if budget else 'passing_score_paid'
                yf=f+'_year'
                year=year_of(label)
                if val is not None:
                    if year is None:
                        p.notes.append(f'{f}: год не указан в карточке')
                    setattr(p,f,val);setattr(p,yf,year)
            elif not budget and 'стоимость' in l and val is not None:
                if p.price is not None and p.price!=val:
                    p.notes.append(f'Цена каталога {p.price}, карточки {val}; используется цена карточки.')
                p.price=val
    blocks=detail_blocks(root)
    if blocks:
        dg,warn=groups_from_blocks(blocks)
        def signature(gs):
            return sorted((g.required_count,tuple(sorted((o.name,o.min_score) for o in g.options))) for g in gs)
        if warn or signature(dg)!=signature(p.exam_groups):
            p.warnings.append('Экзамены каталога и карточки расходятся: проверь HTML')
            p.warnings.extend(warn)
        else:
            p.exam_groups=dg
            p.has_additional_exams=any(DVI.search(o.name) for g in dg for o in g.options)
    else:
        p.notes.append('Экзамены получены из полного блока каталога; детальное подтверждение отсутствует.')

def finalize(p):
    stats={}
    for f,yf in [('passing_score','passing_score_year'),('passing_score_paid','passing_score_paid_year')]:
        score,year=getattr(p,f),getattr(p,yf)
        if score is not None and year is not None:
            stat=stats.setdefault(year,Stat(year));setattr(stat,f,score)
        elif score is not None:
            p.notes.append(f'{f}: год не указан источником; в историю не включён.')
    p.statistics=sorted(stats.values(),key=lambda x:x.year)
    if not p.exam_groups:p.warnings.append('Не распознаны экзамены')


def validate(programs, failures):
    if failures:
        raise ValueError('Есть ошибки загрузки/разбора страниц. Запись отменена; проверь журнал.')
    if not programs:
        raise ValueError('Нет распознанных программ; запись отменена')
    bad = [p for p in programs if not p.form or not p.name or not p.exam_groups or p.warnings]
    if bad:
        raise ValueError(f'{len(bad)} программ с неопределённой формой, экзаменами или предупреждениями. Запись отменена; исправь HTML-парсер.')


def save_db(programs):
    import psycopg
    from psycopg import sql
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass
    dsn = os.environ.get('DATABASE_URL')
    if not dsn:
        raise ValueError('Задай DATABASE_URL в окружении. Не вставляй пароль в код.')
    if 'sslmode=require' not in dsn and 'sslmode=verify-full' not in dsn and 'sslmode=verify-ca' not in dsn:
        raise ValueError('DATABASE_URL должен требовать TLS (sslmode=require или verify-full).')
    fields = ['code', 'name', 'program_name', 'institute', 'form', 'education_level', 'price', 'budget_places', 'paid_places', 'passing_score', 'passing_score_paid', 'catalog_year', 'url', 'passing_score_year', 'passing_score_paid_year', 'has_additional_exams']
    with psycopg.connect(dsn, connect_timeout=15) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='universities'")
            cols = {r[0] for r in cur.fetchall()}
            if not {'name', 'source_url'} <= cols:
                raise ValueError('В universities необходимы name и source_url; проверь схему')
            uni = {'name': UNIVERSITY_NAME, 'source_url': SOURCE_URL, 'city': 'Томск', 'has_dormitory': True, 'has_military_dept': None}
            uni = {k:v for k,v in uni.items() if k in cols}
            ukeys = list(uni)
            uupdates = [sql.SQL('{}=COALESCE(EXCLUDED.{}, universities.{})').format(sql.Identifier(k),sql.Identifier(k),sql.Identifier(k)) for k in ukeys if k != 'source_url']
            uquery = sql.SQL('INSERT INTO universities ({}) VALUES ({}) ON CONFLICT (source_url) DO UPDATE SET {} RETURNING id').format(sql.SQL(',').join(map(sql.Identifier, ukeys)), sql.SQL(',').join(sql.Placeholder() for _ in ukeys),sql.SQL(',').join(uupdates))
            cur.execute(uquery, list(uni.values()))
            university_id = cur.fetchone()[0]
            keys = ['university_id'] + fields
            update = []
            special = {'url', 'passing_score', 'passing_score_year', 'passing_score_paid', 'passing_score_paid_year'}
            for key in keys:
                if key not in special:
                    i = sql.Identifier(key)
                    update.append(sql.SQL('{}=COALESCE(EXCLUDED.{}, programs.{})').format(i,i,i))
            for score, year in [('passing_score','passing_score_year'),('passing_score_paid','passing_score_paid_year')]:
                s,y = sql.Identifier(score),sql.Identifier(year)
                cond = sql.SQL('EXCLUDED.{} IS NOT NULL AND (programs.{} IS NULL OR (EXCLUDED.{} IS NOT NULL AND (programs.{} IS NULL OR EXCLUDED.{} >= programs.{})))').format(s,s,y,y,y,y)
                for f in (s,y):
                    update.append(sql.SQL('{}=CASE WHEN {} THEN EXCLUDED.{} ELSE programs.{} END').format(f,cond,f,f))
            update.append(sql.SQL('updated_at=NOW()'))
            query = sql.SQL('INSERT INTO programs ({},updated_at) VALUES ({},NOW()) ON CONFLICT (url) DO UPDATE SET {} RETURNING id').format(sql.SQL(',').join(map(sql.Identifier, keys)), sql.SQL(',').join(sql.Placeholder() for _ in keys), sql.SQL(',').join(update))
            for p in programs:
                cur.execute(query, [university_id] + [getattr(p,k) for k in fields])
                pid = cur.fetchone()[0]
                for stat in p.statistics:
                    cur.execute('''INSERT INTO program_statistics (program_id,year,passing_score,passing_score_paid,average_score) VALUES (%s,%s,%s,%s,%s)
                    ON CONFLICT (program_id,year) DO UPDATE SET passing_score=COALESCE(EXCLUDED.passing_score,program_statistics.passing_score), passing_score_paid=COALESCE(EXCLUDED.passing_score_paid,program_statistics.passing_score_paid), average_score=COALESCE(EXCLUDED.average_score,program_statistics.average_score)''', (pid,stat.year,stat.passing_score,stat.passing_score_paid,stat.average_score))
                for i, g in enumerate(p.exam_groups, 1):
                    cur.execute('''INSERT INTO exam_groups (program_id,group_number,required_count) VALUES (%s,%s,%s) ON CONFLICT (program_id,group_number) DO UPDATE SET required_count=EXCLUDED.required_count RETURNING id''', (pid,i,g.required_count))
                    gid = cur.fetchone()[0]
                    subject_ids = []
                    for o in g.options:
                        cur.execute('INSERT INTO subjects (name) VALUES (%s) ON CONFLICT (name) DO NOTHING', (o.name,))
                        cur.execute('SELECT id FROM subjects WHERE name=%s', (o.name,))
                        sid = cur.fetchone()[0]
                        subject_ids.append(sid)
                        cur.execute('''INSERT INTO exam_options (group_id,subject_id,min_score,min_score_budget,min_score_paid) VALUES (%s,%s,%s,%s,%s)
                        ON CONFLICT (group_id,subject_id) DO UPDATE SET min_score=COALESCE(EXCLUDED.min_score,exam_options.min_score), min_score_budget=COALESCE(EXCLUDED.min_score_budget,exam_options.min_score_budget), min_score_paid=COALESCE(EXCLUDED.min_score_paid,exam_options.min_score_paid)''', (gid,sid,o.min_score,o.min_score_budget,o.min_score_paid))
                    cur.execute('SELECT subject_id FROM exam_options WHERE group_id=%s', (gid,))
                    if {r[0] for r in cur.fetchall()} - set(subject_ids):
                        raise ValueError(f'У программы {p.url} есть устаревшие exam_options; требуется ручная сверка, транзакция отменена')
                cur.execute('SELECT group_number FROM exam_groups WHERE program_id=%s', (pid,))
                if {r[0] for r in cur.fetchall()} - set(range(1,len(p.exam_groups)+1)):
                    raise ValueError(f'У программы {p.url} есть устаревшие exam_groups; требуется ручная сверка')
    LOG.info('В БД сохранено программ: %d', len(programs))


def run(args):
    if (args.limit is not None or args.catalog_only) and not args.dry_run:
        raise ValueError('--limit и --catalog-only разрешены только при DRY_RUN')
    if args.limit is not None and args.limit<1:raise ValueError('--limit должен быть положительным')
    local=dict(x.rsplit('=',1) for x in args.page)
    if args.html:local[CATALOG_URL]=args.html
    fetch=Fetcher(args.cache,local,args.offline)
    pending=deque([CATALOG_URL]);seen=set();programs=[];failures=[];signatures=set()
    while pending:
        url=pending.popleft()
        if url in seen:continue
        seen.add(url)
        root=fetch.get(url)
        page=parse_catalog(root,url)
        if not page:raise ValueError('Пустая страница каталога '+url)
        signature=tuple(p.url for p in page)
        if signature in signatures:raise ValueError('Повторная страница каталога '+url)
        signatures.add(signature)
        LOG.info('Каталог: %s, профилей %d',url,len(page))
        programs.extend(page)
        pending.extend(u for u in pagination(root) if u not in seen and u not in pending)
    by_source=defaultdict(list)
    for p in programs:by_source[p.url].append(p)
    by_url={}
    for source,items in by_source.items():
        identities={(p.code,p.form,p.program_name) for p in items}
        for p in items:
            if len(identities)>1:
                p.url=urldefrag(source)[0]+'#'+quote('-'.join((p.code,p.form,p.program_name)).lower().replace(' ','-'),safe='.-')
            if p.url in by_url:
                continue
            by_url[p.url]=p
    programs=list(by_url.values())
    LOG.info('Каталог: %d страниц, %d профилей, %d конкурсных групп',len(seen),len(programs),len({p.competition_group_key for p in programs}))
    if args.limit is not None:programs=programs[:args.limit]
    detail_cache={}
    for p in programs:
        parsed=urlsplit(p.source_url)
        if not args.catalog_only and parsed.hostname=='abiturient.tusur.ru' and parsed.path.rstrip('/')!='/programs':
            try:
                if p.source_url not in detail_cache:detail_cache[p.source_url]=fetch.get(p.source_url)
                detail_enrich(p,detail_cache[p.source_url])
            except HTTPError as e:
                if e.code in (404,410) and p.exam_groups and p.form and p.budget_places is not None and p.paid_places is not None:
                    p.notes.append(f'Карточка HTTP {e.code}; сохранены проверенные данные официального каталога. Год балла не предполагается.')
                    LOG.warning('Карточка HTTP %s, данные из каталога: %s',e.code,p.source_url)
                else:
                    LOG.warning('Не удалось прочитать карточку %s: HTTP %s',p.source_url,e.code)
                    failures.append(p.source_url)
            except Exception as e:
                LOG.warning('Не удалось прочитать карточку %s: %s',p.source_url,e)
                failures.append(p.source_url)
        elif parsed.hostname=='fdo.tusur.ru':
            p.notes.append('Профиль ФДО: условия взяты из общего официального каталога.')
        finalize(p)
        print(json.dumps(dc.asdict(p),ensure_ascii=False,indent=2))
    print('\n=== ИТОГ ===')
    print(f'Программ: {len(programs)}; групп экзаменов: {sum(len(p.exam_groups) for p in programs)}; ошибок страниц: {len(failures)}')
    for field in ('form','program_name','institute','price','budget_places','paid_places','passing_score','passing_score_paid','passing_score_year','passing_score_paid_year'):
        print(f'{field}: {sum(getattr(p,field) is not None for p in programs)}/{len(programs)}')
    group_rows={}
    for p in programs:group_rows.setdefault(p.competition_group_key,p)
    print(f'Конкурсных групп: {len(group_rows)}; профилей с общими местами: {sum(p.shared_places for p in programs)}')
    print(f'Всего бюджетных мест (по конкурсным группам): {sum(p.budget_places or 0 for p in group_rows.values())}')
    print(f'Всего платных мест (по конкурсным группам): {sum(p.paid_places or 0 for p in group_rows.values())}')
    print(f'История: {sum(len(p.statistics) for p in programs)} записей')
    print(f'Недоступные детальные карточки (данные из каталога): {sum(any("Карточка HTTP" in n for n in p.notes) for p in programs)}')
    print(f'Программы с предупреждениями: {sum(bool(p.warnings) for p in programs)}')
    if args.dry_run:
        print('DRY_RUN=True: соединение с БД НЕ открывалось; данные НЕ записаны.')
        return 0
    validate(programs,failures)
    save_db(programs)
    return 0

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--limit',type=int)
    parser.add_argument('--catalog-only',action='store_true')
    parser.add_argument('--html',help='локальный HTML первой страницы')
    parser.add_argument('--page',action='append',default=[],metavar='URL=FILE')
    parser.add_argument('--offline',action='store_true')
    parser.add_argument('--cache',default='tusur_debug')
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument('--dry-run',dest='dry_run',action='store_true')
    mode.add_argument('--write',dest='dry_run',action='store_false')
    parser.set_defaults(dry_run=DRY_RUN)
    args=parser.parse_args()
    logging.basicConfig(level=logging.INFO,format='%(levelname)s: %(message)s')
    try:return run(args)
    except Exception as e:
        if not args.dry_run and not isinstance(e,ValueError):
            LOG.error('Ошибка (%s); проверь подключение и схему. Транзакция не завершена.',type(e).__name__)
        else:LOG.error('%s: %s',type(e).__name__,e)
        return 1
if __name__=='__main__':sys.exit(main())
