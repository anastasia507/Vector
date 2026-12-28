#!/usr/bin/env python3
"""Moscow Polytechnic University admissions parser, Python 3.10+, 2026. Dry run by default."""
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
SOURCE_URL = 'https://mospolytech.ru/'
CATALOG_URL = SOURCE_URL + 'postupayushchim/programmy-obucheniya/'
UNIVERSITY_NAME = 'Московский политехнический университет'
LOG = logging.getLogger('mospolytech')
CODE = re.compile(r'(?<!\d)\d{2}\.\d{2}\.\d{2}(?!\d)')
LEVELS = {'03':'Бакалавриат','05':'Специалитет'}
HOSTS = {'mospolytech.ru','www.mospolytech.ru'}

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
                with urlopen(Request(url,headers={'User-Agent':'Mozilla/5.0 (compatible; UniversityCatalogParser/1.0)','Accept':'text/html'}),timeout=30) as resp:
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


SUBJECTS={'математика (профильная)':'Математика','математика (профиль)':'Математика','информатика и икт':'Информатика'}
EGE={'Русский язык','Математика','Информатика','Физика','Химия','Биология','История','Обществознание','Литература','География','Иностранный язык'}
def canon(s):
    s=clean(s)
    return SUBJECTS.get(norm(s),next((v for v in EGE if norm(v)==norm(s)),s))
def canon_url(url):
    u=urlsplit(url)
    return SOURCE_URL.rstrip('/')+u.path.rstrip('/')+'/'
def lines(el):
    spans=el.xpath('./span')
    if spans and all(not clean(x.tail or '') for x in spans) and not clean(el.text or ''):
        return [txt(x) for x in spans if txt(x)]
    return [clean(s) for s in re.split(r'\n+',el.text_content()) if clean(s)]
def get_cols(block):
    for col in nodes(block,'program-tab__col'):
        name=one(col,'program-tab__name')
        contents=nodes(col,'program-tab__text')
        if name and contents:yield norm(name),lines(contents[0])

def card_rows(root):
    result=[]
    for c in nodes(root,'card-program'):
        links=nodes(c,'card-program__link','a')
        if not links:raise ValueError('У карточки нет ссылки')
        url=canon_url(urljoin(CATALOG_URL,links[0].get('href')))
        if not safe_url(urljoin(CATALOG_URL,links[0].get('href'))):raise ValueError('Внешняя ссылка')
        forms=nodes(c,'card-program__tabs-buttons')[0].xpath('.//a[@data-slide]')
        panels=nodes(c,'card-program__info-tab')
        if len(forms)!=len(panels):raise ValueError('Не совпадают вкладки каталога '+url)
        for form,panel in zip(forms,panels):
            f=form_of(txt(form))
            if not f:raise ValueError('Неизвестная форма '+txt(form))
            facts={}
            for fact in nodes(panel,'numerical-item'):
                label=norm(one(fact,'numerical-item__label'))
                nn=nodes(fact,'numerical-item__number')
                if not nn:continue
                value=nn[0].xpath('./span')
                sub=nn[0].xpath('./sub')
                raw=txt(value[0]) if value else ''
                unit=txt(sub[0]) if sub else ''
                num=numeric(raw)
                if label.startswith('стоимость') and re.fullmatch(r'\d+(?:[,.]\d+)?',raw):
                    num=round(float(raw.replace(',','.'))*(1000 if 'тыс' in unit else 1))
                facts[label]=(num,year_of(unit))
            result.append(dict(url=url,form=f,title=one(c,'card-program__title'),institute=one(c,'card-program__tag'),facts=facts))
    return result

def get_fact(row,label):
    return next((v for k,v in row['facts'].items() if k.startswith(label)),(None,None))
def parse_exam_line(s):
    m=re.fullmatch(r'(.+?)\s*[—–-]\s*(\d{1,3}(?:\s*/\s*\d{1,3})*)\s*(?:балл\w*)?\s*',s,re.I)
    if not m:
        return None
    subjects=[canon(x) for x in m[1].split('/')]
    scores=[int(x) for x in m[2].split('/')]
    if len(subjects)!=len(scores) or any(not 0<=x<=100 for x in scores):return None
    if len(set(subjects))!=len(subjects):return None
    return dict(zip(subjects,scores))

def exam_groups(tab,p):
    budget={};paid={};general={}
    for block in nodes(tab,'program-tab__item-block'):
        title=norm(one(block,'program-tab__title'))
        if not title.startswith('вступительные испытания') or 'спо' in title or 'колледж' in title:continue
        for label,ls in get_cols(block):
            dest=budget if 'бюджет' in label else paid if 'платн' in label else general
            for line in ls:
                group=parse_exam_line(line)
                if group is None:
                    if line not in ('—','-','–'):p.warnings.append('Не распознана строка ЕГЭ: '+line)
                    continue
                key=frozenset(group)
                if key in dest and dest[key]!=group:p.warnings.append('Разные баллы в одной группе: '+line)
                dest[key]=group
    if budget and paid and set(budget)!=set(paid):
        p.warnings.append('Состав групп на бюджет и платное отличается; требуется сверка.')
    keys=list(dict.fromkeys([*budget,*paid,*general]))
    groups=[]
    for key in keys:
        b=budget.get(key,{})
        c=paid.get(key,{})
        g=general.get(key,{})
        options=[]
        for name in sorted(key):
            bs,ps,gs=b.get(name),c.get(name),g.get(name)
            common=gs if gs is not None else bs if bs==ps else None
            options.append(Option(name,common,bs,ps))
        groups.append(Group(1,options))
    if not groups:p.warnings.append('Не распознаны вступительные экзамены ЕГЭ')
    p.has_additional_exams=any(o.name not in EGE for g in groups for o in g.options) if groups else None
    return groups

def detail_program(row,root,multiple):
    direction=None;code=None
    for col in nodes(root,'program-info__col'):
        if any(s in norm(one(col,'program-info__name')) for s in ('наименование направления','наименование специальности')):
            values=nodes(col,'program-info__value')
            if not values:continue
            val=values[0]
            m=CODE.search(txt(val))
            if m:
                code=m[0]
                direction=clean(CODE.sub('',txt(val))).strip(' —-:;,')
                break
    if not code or not direction or code.split('.')[1] not in LEVELS:
        raise ValueError('Не найдено направление бакалавриата/специалитета '+row['url'])
    profile=row['title']
    if not profile:raise ValueError('Нет названия профиля')
    if profile.endswith(' ('+direction+')'):profile=profile[:-len(direction)-3]
    form=row['form']
    tabs=nodes(root,'program-tabs__tab')
    panels=nodes(root,'program-tab__item')
    if len(tabs)!=len(panels):raise ValueError('Не совпадают вкладки карточки')
    matching=[t for a,t in zip(tabs,panels) if form_of(txt(a))==form]
    if len(matching)!=1:raise ValueError('Форма не найдена в карточке: '+form)
    url=row['url']
    if multiple:url+='#'+quote('-'.join((code,form,profile)).lower().replace(' ','-'),safe='.-')
    p=Program(code,direction,profile,row['institute'],form,LEVELS[code.split('.')[1]],url,source_url=row['url'])
    p.competition_group_key=url
    p.budget_places,by=get_fact(row,'бюджетных мест')
    p.paid_places,_=get_fact(row,'платных мест')
    p.price,py=get_fact(row,'стоимость')
    p.passing_score,p.passing_score_year=get_fact(row,'проходной балл')
    if by not in (None,CATALOG_YEAR):p.budget_places=None
    if py not in (None,CATALOG_YEAR):p.price=None
    tab=matching[0]
    stats={}
    for block in nodes(tab,'program-tab__item-block'):
        title=norm(one(block,'program-tab__title'))
        for label,ls in get_cols(block):
            if label=='количество мест':
                for line in ls:
                    m=re.fullmatch(r'на (бюджет|платное)\s*[—–-]\s*(\d+)',line,re.I)
                    if m:setattr(p,'budget_places' if m[1]=='бюджет' else 'paid_places',int(m[2]))
            if label.startswith('стоимость обучения за год'):
                t=' '.join(ls)
                m=re.search(r'(\d[\d ]*)\s*руб',t,re.I)
                if m and year_of(t) in (None,CATALOG_YEAR):p.price=int(m[1].replace(' ',''))
            if title.startswith('проходные баллы') and ('бюджет' in label or 'платн' in label):
                is_budget='бюджет' in label
                for line in ls:
                    m=re.fullmatch(r'(Проходной балл|Средний балл ЕГЭ)\s*[—–-]\s*(\d+(?:[,.]\d+)?)\s*\((20\d{2})\)',line,re.I)
                    if not m:continue
                    y=int(m[3]);v=float(m[2].replace(',','.'))
                    stat=stats.setdefault(y,Stat(y))
                    if norm(m[1])=='проходной балл':
                        attr='passing_score' if is_budget else 'passing_score_paid'
                        setattr(stat,attr,int(v))
                        if getattr(p,attr+'_year') is None or y>=getattr(p,attr+'_year'):
                            setattr(p,attr,int(v));setattr(p,attr+'_year',y)
                    elif is_budget:stat.average_score=v
    if p.passing_score is not None and p.passing_score_year is not None:
        stats.setdefault(p.passing_score_year,Stat(p.passing_score_year)).passing_score=p.passing_score
    p.statistics=sorted(stats.values(),key=lambda s:s.year)
    p.exam_groups=exam_groups(tab,p)
    return p

REPORTS_URL=SOURCE_URL+'postupayushchim/priem-v-universitet/prohodnye-bally/'
def report_name(s):
    return norm(s).replace('«','').replace('»','').replace('–','-').replace('—','-').strip(' .;')
def report_rows(path,year):
    import pdfplumber
    rows=[]
    form=None;schema_ok=False
    with pdfplumber.open(path) as doc:
        for page in doc.pages:
            previous=0
            for table in sorted(page.find_tables(),key=lambda x:x.bbox[1]):
                top=table.bbox[1]
                heading=norm(page.crop((0,previous,page.width,top)).extract_text() or '') if top>previous else ''
                previous=table.bbox[3]
                if f'в {year} году (по москве)' in heading:
                    for part, f in [('очно-заочное отделение','Очно-заочная'),('заочное отделение','Заочная'),('очное отделение','Очная')]:
                        if part in heading:
                            form=f;schema_ok=False;break
                data=table.extract()
                for r in data:
                    if len(r)<10:continue
                    cells=[clean(c) for c in r]
                    if 'код направления' in norm(cells[0]):
                        schema_ok='проходной балл' in norm(cells[5]) and 'бюджет' in norm(cells[5]) and 'средний балл егэ' in norm(cells[8]) and 'бюджет' in norm(cells[8])
                    if not form or not schema_ok:continue
                    m=re.fullmatch(r'(\d{2}\.\d{2}\.\d{2})(?:\.\d{2})?',cells[0])
                    if not m or not cells[1]:continue
                    score=numeric(cells[5])
                    try:avg=float(cells[8].replace(',','.'))
                    except ValueError:avg=None
                    if score is not None and not 0<score<=500:score=None
                    if avg is not None and not 0<avg<=100:avg=None
                    if score is None and avg is None:continue
                    rows.append((form,m[1],report_name(cells[1]),score,avg))
    return rows

def same_report_program(p,title):
    names={report_name(p.program_name)}
    trailing=re.fullmatch(r'(.+) \(([^()]+)\)',p.program_name)
    if trailing and report_name(trailing[2])==report_name(p.name).split(' (')[0]:
        names.add(report_name(trailing[1]))
    direction=report_name(p.name)
    if title in names:return True
    for name in names:
        if title==direction+' ('+name+')':return True
        if title.startswith(direction+' (') and title.endswith(')'):
            inner=title[len(direction)+2:-1]
            if name in [x.strip() for x in re.split(r';',inner)]:return True
        if name in [x.strip() for x in re.split(r';',title)]:return True
    return False

def apply_report(programs,rows,year):
    count=0
    for p in programs:
        found={(sc,av) for form,code,title,sc,av in rows if form==p.form and code==p.code and same_report_program(p,title)}
        if len(found)!=1:continue
        sc,av=found.pop()
        stat=next((x for x in p.statistics if x.year==year),None)
        if stat is None:
            stat=Stat(year);p.statistics.append(stat)
        if stat.passing_score is None:stat.passing_score=sc
        if stat.average_score is None:stat.average_score=av
        if stat.passing_score is not None and (p.passing_score_year is None or year>p.passing_score_year):
            p.passing_score=stat.passing_score;p.passing_score_year=year
        p.statistics.sort(key=lambda x:x.year)
        count+=1
    return count

def enrich_history(programs,fetch,args):
    if args.no_history:return
    try:import pdfplumber
    except ImportError:
        LOG.warning('История из PDF пропущена: установи pdfplumber (pip install pdfplumber).')
        return
    try:
        index=fetch.get(REPORTS_URL)
        reports={}
        for a in index.xpath('//a[@href]'):
            m=re.search(r'за (202[2-6]) год \(бакалавриат, специалитет\)',txt(a),re.I)
            if m:
                url=urljoin(REPORTS_URL,a.get('href'))
                if safe_url(url) and url.lower().endswith('.pdf'):reports[int(m[1])]=url
        for year,url in sorted(reports.items()):
            try:
                path=fetch.cache/f'report_{year}.pdf'
                if args.offline:
                    if not path.exists():raise ValueError('нет локального PDF')
                else:
                    with urlopen(Request(quote(url,safe=':/%()'),headers={'User-Agent':'Mozilla/5.0'}),timeout=30) as resp:
                        if not safe_url(resp.geturl()):raise ValueError('Переадресация на внешний сервер')
                        data=resp.read(20_000_001)
                    if len(data)>20_000_000 or not data.startswith(b'%PDF'):raise ValueError('Некорректный PDF')
                    path.write_bytes(data)
                    time.sleep(.8)
                rows=report_rows(path,year)
                if not rows:raise ValueError('Нет распознанных строк отчета')
                n=apply_report(programs,rows,year)
                LOG.info('История %d: %d строк, %d точных соответствий программ',year,len(rows),n)
            except Exception as e:LOG.warning('Отчет %d пропущен: %s',year,e)
    except Exception as e:LOG.warning('История PDF недоступна: %s',e)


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
            uni = {'name': UNIVERSITY_NAME, 'source_url': SOURCE_URL, 'city': 'Москва', 'has_dormitory': True, 'has_military_dept': False}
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
    rows=[];seen=set();page=1
    while True:
        url=CATALOG_URL if page==1 else CATALOG_URL+f'?PAGEN_1={page}'
        root=fetch.get(url)
        batch=card_rows(root)
        if not batch:raise ValueError('Пустая страница каталога '+url)
        keys={(r['url'],r['form']) for r in batch}
        if len(keys)!=len(batch) or seen & keys:
            raise ValueError('Повторная строка каталога '+url)
        seen|=keys;rows.extend(batch)
        LOG.info('Каталог: страница %d, профили/формы %d',page,len(batch))
        if not root.xpath('//a[contains(@href,"PAGEN_1")]'):break
        page+=1
        if page>100:raise ValueError('Неожиданно много страниц каталога')
    LOG.info('Каталог: %d страниц, %d карточек, %d профилей/форм',page,len({r['url'] for r in rows}),len(rows))
    counts=defaultdict(int)
    for r in rows:counts[r['url']]+=1
    if args.limit is not None:rows=rows[:args.limit]
    if args.catalog_only:
        for r in rows:print(json.dumps(r,ensure_ascii=False,indent=2))
        return 0
    programs=[];failures=[];skipped=[];cache={}
    for row in rows:
        try:
            u=row['url']
            if 'набор не проводится' in norm(row['title']):
                skipped.append((u,row['form'],'набор не проводится'));continue
            if u not in cache:cache[u]=fetch.get(u)
            root=cache[u]
            if u.endswith('/strategicheskoe-upravlenie-chelovecheskimi-resursami-bak/') and row['form']=='Очная' and not any(k.startswith(('бюджетных','платных','стоимость')) for k in row['facts']) and not any(form_of(txt(t))=='Очная' for t in nodes(root,'program-tabs__tab')):
                skipped.append((u,row['form'],'пустая вкладка, нет условий приема'));continue
            if u.endswith('/bakalavr-menedzhment-eng/') and not any('наименование направления' in norm(one(x,'program-info__name')) or 'наименование специальности' in norm(one(x,'program-info__name')) for x in nodes(root,'program-info__col')):
                skipped.append((u,row['form'],'неполная англоязычная карточка: нет полного набора экзаменов'));continue
            p=detail_program(row,root,counts[u]>1)
            programs.append(p)
        except Exception as e:
            LOG.warning('Не удалось прочитать %s (%s): %s',row['url'],row['form'],e)
            failures.append(row['url']+' '+row['form'])
    enrich_history(programs,fetch,args)
    for p in programs:print(json.dumps(dc.asdict(p),ensure_ascii=False,indent=2))
    print('\n=== ИТОГ ===')
    print(f'Программ: {len(programs)}; групп экзаменов: {sum(len(p.exam_groups) for p in programs)}; ошибок страниц: {len(failures)}')
    for field in ('form','program_name','institute','price','budget_places','paid_places','passing_score','passing_score_paid','passing_score_year','passing_score_paid_year'):
        print(f'{field}: {sum(getattr(p,field) is not None for p in programs)}/{len(programs)}')
    print(f'Программ с ДВИ: {sum(p.has_additional_exams is True for p in programs)}')
    print(f'Групп с выбором предмета: {sum(len(g.options)>1 for p in programs for g in p.exam_groups)}')
    print(f'История: {sum(len(p.statistics) for p in programs)} записей')
    print(f'Пропущено неактивных/неполных вкладок: {len(skipped)}')
    for u,f,why in skipped:print(f'  {f}: {why}: {u}')
    print(f'Программы с предупреждениями: {sum(bool(p.warnings) for p in programs)}')
    print('Суммы мест по профилям не рассчитываются: конкурсные группы могут быть общими.')
    if args.dry_run:
        print('DRY_RUN=True: соединение с БД НЕ открывалось; данные НЕ записаны.')
        return 0 if not failures else 1
    validate(programs,failures)
    save_db(programs)
    return 0


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--limit',type=int)
    parser.add_argument('--catalog-only',action='store_true')
    parser.add_argument('--no-history',action='store_true',help='не загружать исторические PDF')
    parser.add_argument('--html',help='локальный HTML первой страницы')
    parser.add_argument('--page',action='append',default=[],metavar='URL=FILE')
    parser.add_argument('--offline',action='store_true')
    parser.add_argument('--cache',default='mospolytech_debug')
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
