#!/usr/bin/env python3
"""NIU MPEI admissions parser, Python 3.10+, 2026. Dry run by default."""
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
from urllib.error import HTTPError, URLError
from lxml import html

DRY_RUN = True
CATALOG_YEAR = 2026
SOURCE_URL = 'https://pk.mpei.ru/'
CATALOG_URL = SOURCE_URL + 'info/speclist_pos.html'
UNIVERSITY_NAME = 'Национальный исследовательский университет «МЭИ»'
LOG = logging.getLogger('mpei')
CODE = re.compile(r'(?<!\d)\d{2}\.\d{2}\.\d{2}(?!\d)')
LEVELS = {'03':'Бакалавриат','05':'Специалитет'}
HOSTS = {'pk.mpei.ru','www.pk.mpei.ru'}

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
                for attempt in range(2):
                    try:
                        with urlopen(Request(url,headers={'User-Agent':'Mozilla/5.0','Accept':'text/html'}),timeout=45) as resp:
                            if not safe_url(resp.geturl()):raise ValueError('Переадресация на внешний сайт')
                            data=resp.read(20_000_001)
                        break
                    except (URLError,TimeoutError) as e:
                        if attempt or isinstance(e,HTTPError) and e.code not in (429,500,502,503,504):raise
                        LOG.warning('Повторная загрузка %s: %s',url,type(e).__name__)
                        time.sleep(2)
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


EGE={'Русский язык','Математика','Информатика','Физика','Химия','Биология','История','Обществознание','Литература','География','Иностранный язык'}
def tag_has(el,cls):return cls in (el.get('class') or '').split()

def tooltips(root):
    result={}
    for s in root.xpath('//script/text()'):
        if 'fillByClass' not in s:continue
        for key,value in re.findall(r'\b((?:ex_\d+|inst_\w+))\s*:\s*"((?:[^"\\]|\\.)*)"',s):
            try:value=json.loads('"'+value+'"')
            except json.JSONDecodeError:continue
            result[key]=value
    if not result:raise ValueError('Не найден словарь подсказок в HTML')
    return result

def tooltip_key(el,prefix):
    for sp in nodes(el,'tooltiptext'):
        for cl in (sp.get('class') or '').split():
            if cl.startswith(prefix):return cl
    return None

def parse_exams(direction,lookup):
    ege=[x for x in nodes(direction,'tabcontent') if tag_has(x,'ege')]
    if len(ege)!=1:raise ValueError('Нет единственной вкладки ЕГЭ')
    panel=ege[0];groups=[];connector=clean(panel.text)
    for el in panel:
        if tag_has(el,'mpei-exam'):
            key=tooltip_key(el,'ex_')
            if not key or key not in lookup:raise ValueError('Неизвестный предмет: '+txt(el))
            raw=lookup[key]
            title=clean(re.split(r'<br\s*/?>',raw,flags=re.I)[0])
            m=re.search(r'Минимальное количество баллов\s*[—–-]\s*(\d{1,3})',raw,re.I)
            score=int(m[1]) if m else None
            if score is not None and not 0<=score<=100:score=None
            title=re.sub(r'\s*\(творческое испытание\)\s*','',title,flags=re.I)
            if not title:raise ValueError('Пустой предмет')
            o=Option(title,score)
            if not groups:
                if connector.strip():raise ValueError('Неожиданный текст перед экзаменом '+connector)
                groups.append(Group(1,[o]))
            elif norm(connector)=='или':
                groups[-1].options.append(o)
            elif connector.strip()=='|':groups.append(Group(1,[o]))
            else:raise ValueError('Неизвестный разделитель экзаменов: '+repr(connector))
            connector=clean(el.tail)
        else:
            connector=clean(connector+' '+txt(el)+' '+(el.tail or ''))
    if len(groups)<3 or connector:raise ValueError('Не удалось полностью разобрать список экзаменов')
    return groups

def parse_catalog(root):
    heading=' '.join(root.xpath('//h1//text()'))
    if not re.search(r'\b'+str(CATALOG_YEAR)+r'\b',heading):raise ValueError('Год каталога не совпадает с CATALOG_YEAR')
    lookup=tooltips(root)
    places=nodes(root,'place_m')
    if len(places)!=1:raise ValueError('Не найден московский раздел каталога')
    cards=nodes(places[0],'mpei-card')
    if not cards:raise ValueError('Не найдено ни одной карточки Москвы')
    result=[];allocations={};groups_data={}
    for c in cards:
        form=form_of(one(c,'item_form'))
        cg=one(c,'item_name')
        if not form or not cg:raise ValueError('Не распознана конкурсная группа')
        group_key=form+'|'+cg
        for d in nodes(c,'mpei-direction'):
            code=one(d,'mpei-code')
            name=one(d,'mpei-name')
            if code=='01.03.02' and name:
                name=re.sub(r'\s*\((?:ММ|МПОВМКС)\)$','',name)
            if not code or not CODE.fullmatch(code) or code.split('.')[1] not in LEVELS or not name:
                raise ValueError('Не распознано направление '+str(code))
            it=nodes(d,'mpei-inst')
            inst=lookup.get(tooltip_key(it[0],'inst_')) if it else None
            if not inst:raise ValueError('Не найден институт для '+code)
            b=d.xpath('.//*[contains(concat(" ",@class," ")," mpei-budget-card ")]//strong/text()')
            v=d.xpath('.//*[contains(concat(" ",@class," ")," mpei-contract-card ")]//strong/text()')
            budget=numeric(b[0]) if len(b)==1 else None
            paid=numeric(v[0]) if len(v)==1 else None
            details=nodes(d,'mpei-details')
            if len(details)!=1:raise ValueError('Не найдена детальная карточка '+name)
            detail=details[0]
            aid=detail.get('id')
            if not aid:raise ValueError('Нет идентификатора карточки')
            programs=nodes(detail,'mpei-programs')
            if not programs:raise ValueError('Нет блока образовательных программ')
            profiles=[txt(x) for x in programs[0].xpath('.//li') if txt(x)]
            if not profiles:raise ValueError('Нет профилей у '+name)
            price=None;score=None;score_year=None
            for metric in nodes(detail,'mpei-metric'):
                label=clean(' '.join(metric.xpath('.//b/text()')))
                value=one(metric,'mpei-metric-value')
                if not value:continue
                if norm(label).startswith('стоимость обучения'):
                    m=re.search(r'(\d+(?:[,.]\d+)?)\s*тыс\.',value,re.I)
                    if m and year_of(label)==CATALOG_YEAR:price=round(float(m[1].replace(',','.'))*1000)
                elif norm(label).startswith('проходной балл'):
                    score=numeric(value);score_year=year_of(label) if score is not None else None
            groups=parse_exams(d,lookup)
            alloc_key=group_key+'|'+code+'|'+inst+'|'+aid
            if alloc_key in allocations:raise ValueError('Дублируется строка мест: '+alloc_key)
            allocations[alloc_key]=(budget,paid)
            groups_data.setdefault(group_key,set()).add(code)
            for profile in profiles:
                frag=quote('-'.join((code,form,profile)).lower().replace(' ','-'),safe='.-')
                p=Program(code,name,profile,inst,form,LEVELS[code.split('.')[1]],CATALOG_URL+'#'+frag,
                  price=price,budget_places=budget,paid_places=paid,passing_score=score,passing_score_year=score_year,
                  has_additional_exams=any(o.name not in EGE for g in groups for o in g.options),
                  exam_groups=groups,competition_group_key=group_key,source_url=CATALOG_URL+'#'+quote(aid,safe='.-'),shared_places=len(profiles)>1)
                if len(profiles)>1:p.notes.append('Места общие для профилей данной строки каталога; не суммировать по профилям.')
                p.notes.append('Проходные баллы относятся к конкурсной группе. Места для иностранных граждан отдельно не прибавлены. average_score — средний балл ЕГЭ на бюджет.')
                if score is not None and score_year is not None:p.statistics.append(Stat(score_year,passing_score=score))
                if budget is None or paid is None or price is None:p.notes.append('Не все сведения о местах/цене опубликованы.')
                result.append(p)
    by_url=defaultdict(list)
    for p in result:by_url[p.url].append(p)
    for same in by_url.values():
        if len(same)>1:
            for p in same:
                suffix=hashlib.sha256((p.competition_group_key+'|'+(p.institute or '')+'|'+p.source_url).encode()).hexdigest()[:10]
                p.url+='-'+suffix
    if len({p.url for p in result})!=len(result):raise ValueError('Неуникальные ссылки программ')
    return result,allocations,groups_data

def group_norm(s):
    s=norm(s).replace('–','-').replace('—','-').replace('«','').replace('»','')
    return re.sub(r'\s*\((?:дистанционное обучение|специалитет)\)\s*$','',s).strip()

def legacy_group_norm(s,form):
    n=group_norm(s)
    if form!='Очная':
        n=re.sub(r'\s+(?:о-з|з)$','',n)
    return n

def valid_score(v):
    if isinstance(v,bool):return None
    if isinstance(v,int):return v if 0<v<=500 else None
    v=numeric(v)
    return v if v is not None and 0<v<=500 else None

def valid_avg(v):
    try:v=float(str(v).replace(',','.'))
    except (ValueError,TypeError):return None
    return v if 0<v<=100 else None

def read_history(root,year):
    if year==2026:
        for s in root.xpath('//script/text()'):
            m=re.search(r'\bconst\s+PROGRAMS\s*=\s*',s)
            if not m:continue
            data,_=json.JSONDecoder().raw_decode(s[m.end():])
            rows=[]
            for r in data:
                form=form_of(r.get('form'))
                codes=set(CODE.findall(r.get('code','')))
                if not form or not codes or r.get('level') not in ('Бакалавриат','Специалитет'):continue
                b=r.get('budget') or {};p=r.get('paid') or {}
                rows.append((form,r['group'],codes,valid_score(b.get('score')),valid_score(p.get('score')),valid_avg(b.get('average'))))
            if rows:return rows
        raise ValueError('Не найден JSON статистики за 2026 год')
    rows=[]
    for table in root.xpath('//table'):
        lines=table.xpath('./tr|./tbody/tr|./thead/tr')
        if not lines:continue
        header=[norm(txt(x)) for x in lines[0].xpath('./td|./th')]
        if not any('проходной балл' in x for x in header):continue
        code_idx=1 if header[0]=='конкурсная группа' else None
        score_idx=next(i for i,x in enumerate(header) if 'проходной балл' in x)
        avg_idx=next((i for i,x in enumerate(header) if 'средний балл' in x),None)
        form=None;basis=None
        for line in lines[1:]:
            cells=[txt(x) for x in line.xpath('./td|./th')]
            if len(cells)==1:
                form=form_of(cells[0])
                basis='budget' if 'бюджет' in norm(cells[0]) else 'paid' if 'договор' in norm(cells[0]) else None
                continue
            if not form or not basis or len(cells)<=score_idx:continue
            codes=set(CODE.findall(cells[code_idx])) if code_idx is not None else set()
            score=valid_score(cells[score_idx]);avg=valid_avg(cells[avg_idx]) if avg_idx is not None and basis=='budget' else None
            if score is None and avg is None:continue
            rows.append((form,cells[0],codes,score if basis=='budget' else None,score if basis=='paid' else None,avg))
    if not rows:raise ValueError('Не распознана таблица статистики')
    return rows

RENAMES={
 'итно. информационные системы и технологии':{'инновационные технологии наукоемких отраслей (информационные системы и технологии)'},
 'итно. энергетика, атомные и водородные технологии, математическое моделирование, цифровые двойники':{
  'итно. энергетика, водородные технологии, математическое моделирование, цифровые двойники',
  'инновационные технологии наукоемких отраслей (теплоэнергетика, водородные технологии, цифровые двойники)'},
 'биотехнические системы и технологии':{'биотехнические системы и технологии, приборостроение'},
 'теплоэнергетика, теплотехника, автоматизация и проектирование':{'теплоэнергетика, теплотехника, автоматизация'},
 'экономика и управление на предприятиях энергетики':{'экономика и управление на предприятии теплоэнергетики'},
 'мехатроника, робототехника, машиностроение и автоматизация':{'мехатроника, робототехника и машиностроение'},
 'управление качеством процессов и продукции предприятия':{'управление качеством в производственно-технологических системах'}
}
def matches(p,form,title,codes,year):
    if p.form!=form or (codes and p.code not in codes):return False
    current=p.competition_group_key.split('|',1)[1]
    n=legacy_group_norm(title,form);c=legacy_group_norm(current,form)
    if n==c:return True
    if n in RENAMES.get(c,set()) and codes:return True
    if year<2026 and p.code=='01.03.02' and c=='прикладная математика, информатика, математическое моделирование':
        if n=='прикладная математика и информатика мм' and norm(p.program_name)=='математическое моделирование':return True
        if n=='прикладная математика и информатика мповмкс' and norm(p.program_name)=='математическое и программное обеспечение вычислительных машин и компьютерных сетей':return True
    if year==2025 and p.form=='Заочная' and p.code=='42.03.01' and n=='реклама и связи с общественностью (дизайн в рекламе)' and norm(p.program_name)=='дизайн в рекламе':return True
    return False

def apply_history(programs,rows,year):
    count=0
    for p in programs:
        found=[(b,v,a) for f,n,c,b,v,a in rows if matches(p,f,n,c,year)]
        if not found:continue
        vals=[{x[i] for x in found if x[i] is not None} for i in range(3)]
        if any(len(x)>1 for x in vals):
            p.notes.append(f'История {year}: неоднозначное соответствие, пропущено.');continue
        b,v,a=[next(iter(x),None) for x in vals]
        if b is None and v is None and a is None:continue
        stat=next((s for s in p.statistics if s.year==year),None)
        if stat is None:
            stat=Stat(year);p.statistics.append(stat)
        if b is not None:
            if stat.passing_score is not None and stat.passing_score!=b:p.notes.append(f'История {year}: отчет уточняет балл каталога.')
            stat.passing_score=b
            if p.passing_score_year is None or year>=p.passing_score_year:p.passing_score=b;p.passing_score_year=year
        if v is not None:
            stat.passing_score_paid=v
            if p.passing_score_paid_year is None or year>=p.passing_score_paid_year:p.passing_score_paid=v;p.passing_score_paid_year=year
        if a is not None:stat.average_score=a
        p.statistics.sort(key=lambda s:s.year)
        count+=1
    return count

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
            uni = {'name': UNIVERSITY_NAME, 'source_url': SOURCE_URL, 'city': 'Москва', 'has_dormitory': True, 'has_military_dept': True}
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
    programs,allocations,groups= parse_catalog(fetch.get(CATALOG_URL))
    LOG.info('Каталог Москвы: %d профилей, %d строк мест, %d конкурсных групп',len(programs),len(allocations),len(groups))
    if args.limit is not None:programs=programs[:args.limit]
    failures=[]
    if not args.catalog_only:
        for year in range(2022,2027):
            url=SOURCE_URL+f'info/statlastyear{year%100:02d}.html'
            try:
                rows=read_history(fetch.get(url),year)
                n=apply_history(programs,rows,year)
                LOG.info('История %d: %d строк, %d совпадений профилей',year,len(rows),n)
                if year==2026:
                    for p in programs:
                        name=p.competition_group_key.split('|',1)[1]
                        if any(f==p.form and group_norm(n)==group_norm(name) and c and p.code not in c for f,n,c,*_ in rows):
                            p.notes.append('Статистика 2026: код одноименной конкурсной группы отличается от каталога; баллы не перенесены.')
            except Exception as e:
                failures.append(url)
                LOG.warning('История %d недоступна: %s',year,e)
    for p in programs:print(json.dumps(dc.asdict(p),ensure_ascii=False,indent=2))
    print('\n=== ИТОГ ===')
    print(f'Программ: {len(programs)}; групп экзаменов: {sum(len(p.exam_groups) for p in programs)}; ошибок страниц: {len(failures)}')
    for field in ('form','program_name','institute','price','budget_places','paid_places','passing_score','passing_score_paid','passing_score_year','passing_score_paid_year'):
        print(f'{field}: {sum(getattr(p,field) is not None for p in programs)}/{len(programs)}')
    print(f'Программ с ДВИ: {sum(p.has_additional_exams is True for p in programs)}')
    print(f'Групп с выбором предмета: {sum(len(g.options)>1 for p in programs for g in p.exam_groups)}')
    print(f'История: {sum(len(p.statistics) for p in programs)} записей')
    print(f'Конкурсных групп в полном каталоге: {len(groups)}; строк с распределением мест: {len(allocations)}')
    print(f'Всего бюджетных мест (по строкам каталога, не по профилям): {sum(x[0] or 0 for x in allocations.values())}')
    print(f'Всего платных мест (по строкам каталога, не по профилям): {sum(x[1] or 0 for x in allocations.values())}')
    print(f'Программ с предупреждениями: {sum(bool(p.warnings) for p in programs)}')
    if args.dry_run:
        print('DRY_RUN=True: соединение с БД НЕ открывалось; данные НЕ записаны.')
        return 0 if not failures else 1
    validate(programs,failures)
    save_db(programs)
    return 0


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--limit',type=int)
    parser.add_argument('--catalog-only',action='store_true',help='не загружать исторические страницы')
    parser.add_argument('--html',help='локальный HTML первой страницы')
    parser.add_argument('--page',action='append',default=[],metavar='URL=FILE')
    parser.add_argument('--offline',action='store_true')
    parser.add_argument('--cache',default='mpei_debug')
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
