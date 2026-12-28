#!/usr/bin/env python3
"""MAI 2026: repeatable, standalone parser. Dry run by default.
Updates existing programs by canonical URL; never deletes programs or touches other universities.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import logging
import os
import re
import ssl
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen, HTTPRedirectHandler, build_opener, HTTPSHandler
from urllib.error import URLError, HTTPError
from lxml import html

DRY_RUN = True
CATALOG_YEAR = 2026
BASE = 'https://priem.mai.ru'
LIST_URL = BASE + '/base/programs/'
ORDERS_URL = BASE + '/orders/programs/'
SCORE_URL = BASE + '/base/score/'
CODE = re.compile(r'(?<!\d)\d{2}\.\d{2}\.\d{2}(?!\d)')
LEVELS = {'03':'Бакалавриат','05':'Специалитет'}
LOG = logging.getLogger('mai')
SUBJECTS = {
 'математика':'Математика','математика профильного уровня':'Математика','математика (профильная)':'Математика',
 'профильная математика':'Математика','русский язык':'Русский язык','информатика':'Информатика',
 'информатика и икт':'Информатика','информатика и информационно-коммуникационные технологии':'Информатика',
 'физика':'Физика','обществознание':'Обществознание','английский язык':'Английский язык',
 'иностранный язык':'Иностранный язык','история':'История','география':'География','биология':'Биология',
 'химия':'Химия','литература':'Литература',
}
EGE=set(SUBJECTS.values())
DVI=re.compile(r'рисунок|композиция|портфолио|творческ|профессиональн|черчение|живопись|дополнительн',re.I)

def clean(s):return re.sub(r'\s+',' ',str(s or '')).strip()
def norm(s):return clean(s).lower().replace('ё','е').replace('–','-').replace('—','-').strip(' :;')
def txt(e):return clean(e.text_content())
def cls(e,c):return e.xpath('.//*[contains(concat(" ",normalize-space(@class)," "),$c)]',c=' '+c+' ')
def first(e,c):
    a=cls(e,c);return a[0] if a else None
def num(s):
    s=clean(s)
    m=re.fullmatch(r'(\d+(?:\s+\d{3})*)\s*(?:₽|руб\.?|балл\w*)?',s,re.I)
    return int(m[1].replace(' ','')) if m else None
def form(s):
    n=norm(s)
    if 'очно-заоч' in n or 'очно заоч' in n:return 'Очно-заочная'
    if 'заоч' in n:return 'Заочная'
    if 'очн' in n:return 'Очная'
    return None

def safe(u):
    p=urlsplit(u)
    return p.scheme=='https' and p.hostname=='priem.mai.ru' and not p.username and not p.password
def canonical(u):
    p=urlsplit(urljoin(BASE,u))
    if p.hostname!='priem.mai.ru' or p.scheme not in ('http','https'):return None
    return BASE+p.path.rstrip('/')+'/'
class SafeRedirect(HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        if not safe(newurl):raise ValueError('Переадресация на внешний/не HTTPS сайт запрещена')
        return super().redirect_request(req,fp,code,msg,headers,newurl)

class Fetcher:
    def __init__(self,args):
        self.cache=Path(args.cache);self.cache.mkdir(parents=True,exist_ok=True)
        self.local=dict(x.rsplit('=',1) for x in args.page)
        self.offline=args.offline;self.allow_insecure=not args.strict_tls
        self.last=0;self.warned=False
        self.secure=build_opener(SafeRedirect(),HTTPSHandler(context=ssl.create_default_context()))
        self.insecure=build_opener(SafeRedirect(),HTTPSHandler(context=ssl._create_unverified_context()))
    def get(self,u):
        if not safe(u):raise ValueError('Недопустимый URL')
        target=self.cache/(hashlib.sha256(u.encode()).hexdigest()[:16]+'.html')
        if u in self.local:data=Path(self.local[u]).read_bytes()
        elif self.offline:data=target.read_bytes()
        else:
            time.sleep(max(0,.5-(time.monotonic()-self.last)))
            req=Request(u,headers={'User-Agent':'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36','Accept-Language':'ru-RU,ru;q=0.9','Accept':'text/html'})
            try:
                try:
                    with self.secure.open(req,timeout=60) as r:data=r.read(15_000_001)
                except (URLError,ssl.SSLError) as exc:
                    cause=getattr(exc,'reason',exc)
                    if not self.allow_insecure or not isinstance(cause,ssl.SSLCertVerificationError):raise
                    if not self.warned:
                        LOG.warning('Сертификат priem.mai.ru не проверен: для этого сайта разрешён обход. Для строгого TLS: --strict-tls.')
                        self.warned=True
                    with self.insecure.open(req,timeout=60) as r:data=r.read(15_000_001)
            finally:self.last=time.monotonic()
        if len(data)>15_000_000:raise ValueError('HTML слишком большой')
        target.write_bytes(data)
        LOG.info('HTML: %s → %s',u,target)
        return html.fromstring(data,parser=html.HTMLParser(encoding='utf-8'),base_url=u)

def expand_table(table):
    """Expand actual HTML rowspan/colspan. Each cell retains its original element."""
    pending={};out=[]
    for tr in table.xpath('./tr|./tbody/tr|./thead/tr|./tfoot/tr'):
        row={i:v[0] for i,v in pending.items()}
        pending={i:(v[0],v[1]-1) for i,v in pending.items() if v[1]>1}
        i=0
        for cell in tr.xpath('./td|./th'):
            while i in row:i+=1
            w=int(cell.get('colspan','1'));h=int(cell.get('rowspan','1'))
            for j in range(i,i+w):
                row[j]=cell
                if h>1:pending[j]=(cell,h-1)
            i+=w
        if row:out.append([row.get(i) for i in range(max(row)+1)])
    return out

def branch(s):
    n=norm(s)
    for k in ('восход','стрела','взлет','ступин','жуковск','байконур','ахтубинск'):
        if k in n:
            return {'жуковск':'стрела','байконур':'восход','ахтубинск':'взлет'}.get(k,k)
    return 'main' if 'филиал' not in n else None

def subject(s):
    n=norm(s).strip('()* .;')
    if n in SUBJECTS:return SUBJECTS[n]
    if DVI.search(n):return clean(s).strip('()* .;')
    return None

def exam_parts(cell):
    def visit(e):
        bits=[e.text or '']
        for child in e:
            if child.tag in ('br','p','li','div'):bits.append('\n')
            bits.append(visit(child))
            if child.tag in ('p','li','div'):bits.append('\n')
            bits.append(child.tail or '')
        return ''.join(bits)
    raw=visit(cell)
    full=clean(raw)
    marker=r'(?<!\d)\b[1-9]\d?\s*[.)]\s*'
    if re.search(marker,raw):parts=re.split(marker,raw)[1:]
    else:parts=[x for x in re.split(r'\n+|;',raw) if clean(x)]
    result=[]
    for part in parts:
        part=clean(part).strip(' *.;')
        part=re.sub(r'^по выбору(?: поступающего| абитуриента)?\s*:\s*','',part,flags=re.I)
        part=part.strip('() *')
        choices=[subject(x) for x in re.split(r'\s*/\s*|\s+или\s+',part,flags=re.I)]
        if not choices or any(x is None for x in choices):
            raise ValueError('Не распознана группа испытаний: '+part)
        if len(set(choices))!=len(choices):raise ValueError('Дублируется предмет: '+part)
        result.append(tuple(choices))
    if len(result)<2 or len(result)>6:raise ValueError('Необычное число групп: '+full)
    return tuple(result)

def parse_orders(root):
    if '2026' not in txt(root):raise ValueError('Не подтверждён год перечня экзаменов')
    rules=[];bad=[]
    for table in root.xpath('//table'):
        rows=expand_table(table)
        if not rows:continue
        indexes=None;scope='main'
        prev=table.xpath('preceding::*[self::h2 or self::h3 or self::h4 or self::h5][1]')
        if prev and 'филиал' in norm(txt(prev[0])):scope=branch(txt(prev[0]))
        for row in rows:
            vals=[txt(x) if x is not None else '' for x in row]
            ns=[norm(v) for v in vals]
            if any('вступительные испытания' in v for v in ns) and any('форм' in v and 'обучения' in v for v in ns):
                def locate(pred):return next((i for i,v in enumerate(ns) if pred(v)),None)
                indexes=(locate(lambda v:'код' in v),locate(lambda v:'конкурсной группы' in v or 'наименование специальности' in v or 'наименование направления' in v),
                         locate(lambda v:'форма обучения' in v),locate(lambda v:'основа обучения' in v),locate(lambda v:'вступительные испытания' in v))
                if None in indexes:indexes=None
                continue
            if len(set(vals))==1 and vals and 'филиал' in norm(vals[0]):
                scope=branch(vals[0]);continue
            if indexes is None or max(indexes)>=len(vals):continue
            ci,ni,fi,bi,ei=indexes
            codes={c for c in CODE.findall(vals[ci]) if c.split('.')[1] in LEVELS}
            raw_forms=norm(vals[fi])
            fs=[]
            for pat,label in [(r'очно[- ]заоч\w*','Очно-заочная'),(r'(?<![-\w])заоч\w*','Заочная'),(r'(?<!\w)очн\w*(?![-\w])','Очная')]:
                check=raw_forms if label=='Очно-заочная' else re.sub(r'очно[- ]заоч\w*','',raw_forms)
                if re.search(pat,check):fs.append(label)
            if not fs and form(vals[fi]):fs=[form(vals[fi])]
            name=vals[ni]
            if not codes or not name or not fs or not scope:continue
            try:groups=exam_parts(row[ei])
            except Exception as e:
                bad.append((name,sorted(codes),fs,str(e)));continue
            basis=norm(vals[bi])
            for f in fs:
                rules.append(dict(branch=scope,codes=codes,group=name,form=f,budget='бюджет' in basis,paid='платн' in basis,groups=groups))
    if not rules:raise ValueError('Не найдено ни одной строки перечня экзаменов')
    LOG.info('Перечень: %d правил; нераспознанных строк %d',len(rules),len(bad))
    for b in bad:LOG.warning('Строка перечня пропущена: %s',b)
    return rules

def parse_minima(root):
    if '2026' not in txt(root):raise ValueError('Не подтверждён год минимальных баллов')
    found=[]
    for table in root.xpath('//table'):
        rows=expand_table(table)
        if not rows:continue
        header=[norm(txt(c)) if c is not None else '' for c in rows[0]]
        if not any('минимальный балл' in s for s in header) or not any('общеобразовательный предмет' in s for s in header):continue
        a=next(i for i,s in enumerate(header) if 'общеобразовательный предмет' in s)
        b=next(i for i,s in enumerate(header) if 'минимальный балл' in s)
        d={}
        for row in rows[1:]:
            if len(row)<=max(a,b) or row[a] is None or row[b] is None:continue
            name=subject(txt(row[a]));n=num(txt(row[b]))
            if name and n is not None and 0<=n<=100:d[name]=n
        if d:found.append(d)
    if len(found)!=3 or any('Русский язык' not in x or 'Математика' not in x for x in found):
        raise ValueError('Не распознаны три таблицы минимальных баллов (бюджет, платное, филиалы)')
    if found[0]['Русский язык']<found[1]['Русский язык'] or found[2]['Русский язык']!=found[1]['Русский язык']:
        raise ValueError('Изменился порядок таблиц минимальных баллов')
    return tuple(found)

def program_links(root):
    urls=[]
    for a in root.xpath('//a[@href]'):
        u=canonical(a.get('href'))
        if not u or not u.startswith(LIST_URL) or u==LIST_URL:continue
        tail=u[len(LIST_URL):].strip('/')
        if not tail or '/' in tail or tail in ('calculator', 'compare'):continue
        if u not in urls:urls.append(u)
    if not urls:raise ValueError('Не найдены ссылки на программы')
    return urls

def after_label(root,pattern):
    for e in root.xpath('//*[self::p or self::span or self::div or self::small or self::dt or self::label or self::h3 or self::h4 or self::h5]'):
        if not re.fullmatch(pattern,norm(txt(e))):continue
        for parent in (e,e.getparent(),e.getparent().getparent() if e.getparent() is not None else None):
            if parent is None:continue
            candidates=parent.xpath('./following-sibling::*[1] | .//h2')
            for c in candidates:
                h=[c] if c.tag=='h2' else c.xpath('.//h2')
                if h and txt(h[0]):return txt(h[0])
        h=e.xpath('following::h2[1]')
        if h:return txt(h[0])
    return None

def pair(e):
    spans=e.xpath('./span')
    if not spans:spans=e.xpath('.//span[1]')
    if spans:
        left=txt(spans[0]);full=txt(e)
        if full.startswith(left):return left,clean(full[len(left):])
    return txt(e),''

def read_card(root,url):
    title=root.xpath('//h1[1]')
    if not title:raise ValueError('Нет H1')
    profile=txt(title[0])
    direction=after_label(root,r'направ\.?\s*подготовки|направление подготовки')
    cg=after_label(root,r'конкурсная группа')
    inst=after_label(root,r'институт|филиал')
    codes=CODE.findall(direction or '') or CODE.findall(' '.join(root.xpath('//title/text()'))) or CODE.findall(txt(root))
    code=codes[0] if codes else None
    if not code or code.split('.')[1] not in LEVELS:raise ValueError('Не найден код направления')
    name=clean(CODE.sub('',direction or '')).strip(' -:') or profile
    if not inst:raise ValueError('Не найден институт/филиал; невозможно выбрать правильные правила экзаменов')
    scope=branch(inst)
    if not scope:raise ValueError('Неизвестный филиал: '+inst)
    table=first(root,'info-table')
    if table is None:raise ValueError('Нет таблицы программы')
    left=first(table,'col-lg-3');right=first(table,'col-lg-9')
    if left is None or right is None:raise ValueError('Не найдены колонки таблицы')
    labels=[txt(p) for p in left.xpath('./p')]
    panes=cls(right,'tab-pane')
    pane=next((x for x in panes if 'active' in (x.get('class') or '').split()),panes[0] if panes else None)
    if pane is None:raise ValueError('Не найдена активная вкладка')
    content=first(pane,'px-lg-3')
    if content is None:content=pane
    values=content.xpath('./p')
    if len(labels)!=len(values):raise ValueError('Не совпадает количество меток и значений таблицы')
    p=dict(code=code,name=name,program_name=profile,institute=inst,form=None,education_level=LEVELS[code.split('.')[1]],url=url,catalog_year=CATALOG_YEAR,price=None,budget_places=None,paid_places=None,passing_score=None,passing_score_paid=None,passing_score_year=None,passing_score_paid_year=None,has_additional_exams=None,exam_groups=[],statistics=[],notes=[],warnings=[],competition_group=cg,branch=scope)
    stats={}
    for l,e in zip(labels,values):
        a,b=pair(e);n=norm(l)
        if 'форма обучения' in n:
            fa,fb=form(a),form(b)
            if fa and fb and fa!=fb:raise ValueError('Разные формы бюджета и платного: требуется отдельное сопоставление')
            p['form']=fa or fb
        elif 'стоимость обучения' in n:p['price']=num(b)
        elif 'количество мест' in n:p['budget_places']=num(a);p['paid_places']=num(b)
        elif 'проходной балл' in n:
            y=re.search(r'20\d{2}',l)
            if y:
                y=int(y[0]);bs,ps=num(a),num(b)
                if bs is not None or ps is not None:stats[y]=dict(year=y,passing_score=bs,passing_score_paid=ps,average_score=None)
    p['statistics']=list(sorted(stats.values(),key=lambda x:x['year']))
    for f in ('passing_score','passing_score_paid'):
        known=[x for x in p['statistics'] if x[f] is not None]
        if known:p[f]=known[-1][f];p[f+'_year']=known[-1]['year']
    if not p['form']:raise ValueError('Не распознана форма обучения')
    if len(panes)>1:p['notes'].append('Сохранена активная вкладка, как в прежнем парсере; дополнительные формы не создаются.')
    return p

def group_key(s):return norm(CODE.sub('',s or '')).strip(' -:').replace('«','').replace('»','')
def enrich(p,rules,minima):
    candidates=[r for r in rules if p['code'] in r['codes'] and r['form']==p['form'] and r['branch']==p['branch']]
    exact=[r for r in candidates if group_key(r['group'])==group_key(p['competition_group'])]
    if exact:candidates=exact
    if not candidates:raise ValueError('Нет правила для кода, формы и кампуса')
    sig={tuple(frozenset(g) for g in r['groups']) for r in candidates}
    if len(sig)!=1:raise ValueError('Разные группы экзаменов, требуется точное совпадение конкурсной группы')
    g=candidates[0]['groups'];b=any(r['budget'] for r in candidates);v=any(r['paid'] for r in candidates)
    budget,paid,branches=minima
    if p['branch']!='main':budget=paid=branches
    out=[]
    for opts in g:
        options=[]
        for subject_name in opts:
            bs=budget.get(subject_name) if b else None;ps=paid.get(subject_name) if v else None
            common=bs if bs==ps else None
            if b and not v:common=bs
            elif v and not b:common=ps
            options.append(dict(name=subject_name,min_score=common,min_score_budget=bs,min_score_paid=ps))
        out.append(dict(required_count=1,options=options))
    p['exam_groups']=out
    p['has_additional_exams']=any(o['name'] not in EGE for g in out for o in g['options'])
    if not exact:p['notes'].append('Экзамены сопоставлены по коду, форме и кампусу: перечни совпадают.')
    return p

def save_db(rows):
    import psycopg
    from dotenv import load_dotenv
    load_dotenv()
    dsn=os.environ.get('DATABASE_URL')
    if not dsn:raise ValueError('Не задан DATABASE_URL в .env')
    if not any('sslmode='+v in dsn for v in ('require','verify-ca','verify-full')):
        raise ValueError('DATABASE_URL должен требовать TLS')
    with psycopg.connect(dsn,connect_timeout=15) as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT p.id,p.university_id,p.url,u.name FROM programs p JOIN universities u ON u.id=p.university_id
                WHERE p.url LIKE %s OR p.url LIKE %s""",(LIST_URL+'%',LIST_URL.replace('https:','http:')+'%'))
            existing={}
            for pid,uid,url,name in cur.fetchall():
                if 'московский авиационный институт' not in norm(name) and not re.search(r'\bмаи\b',norm(name)):
                    raise ValueError('Найден URL МАИ у другого вуза: '+str(name))
                k=canonical(url)
                if k in existing:raise ValueError('В базе уже есть дубли URL МАИ: '+str(k))
                existing[k]=(pid,uid)
            if not existing:raise ValueError('Не найдено существующих программ МАИ. Вставка новых программ отключена.')
            if len({v[1] for v in existing.values()})!=1:raise ValueError('В базе несколько university_id для МАИ; запись отменена')
            missing=[p['url'] for p in rows if p['url'] not in existing]
            if missing:raise ValueError('Программы не найдены в БД по URL: '+', '.join(missing[:8])+'; запись отменена')
            for p in rows:
                pid=existing[p['url']][0]
                cur.execute("""UPDATE programs SET institute=COALESCE(%s,institute),
                    has_additional_exams=%s, updated_at=NOW() WHERE id=%s""",
                    (p['institute'],p['has_additional_exams'],pid))
                for i,g in enumerate(p['exam_groups'],1):
                    cur.execute("""INSERT INTO exam_groups (program_id,group_number,required_count)
                       VALUES (%s,%s,%s) ON CONFLICT (program_id,group_number)
                       DO UPDATE SET required_count=EXCLUDED.required_count RETURNING id""",(pid,i,g['required_count']))
                    gid=cur.fetchone()[0];ids=[]
                    for o in g['options']:
                        cur.execute("INSERT INTO subjects (name) VALUES (%s) ON CONFLICT (name) DO NOTHING",(o['name'],))
                        cur.execute("SELECT id FROM subjects WHERE name=%s",(o['name'],))
                        sid=cur.fetchone()[0];ids.append(sid)
                        cur.execute("""INSERT INTO exam_options (group_id,subject_id,min_score,min_score_budget,min_score_paid)
                          VALUES (%s,%s,%s,%s,%s) ON CONFLICT (group_id,subject_id) DO UPDATE SET
                          min_score=EXCLUDED.min_score,min_score_budget=EXCLUDED.min_score_budget,min_score_paid=EXCLUDED.min_score_paid""",
                          (gid,sid,o['min_score'],o['min_score_budget'],o['min_score_paid']))
                    cur.execute(
                        "DELETE FROM exam_options WHERE group_id=%s AND NOT (subject_id = ANY(%s))",
                        (gid, ids)
                    )
                cur.execute('SELECT group_number FROM exam_groups WHERE program_id=%s',(pid,))
                if {r[0] for r in cur.fetchall()}-set(range(1,len(p['exam_groups'])+1)):
                    raise ValueError('Устаревшие группы; ручная сверка: '+p['url'])
            remaining=set(existing)-{p['url'] for p in rows}
            if remaining:LOG.warning('В БД %d старых URL вне нынешнего каталога; не изменены.',len(remaining))
    LOG.info('В БД обновлено программ МАИ: %d; ID сохранены.',len(rows))

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--limit',type=int)
    parser.add_argument('--cache',default='mai_debug')
    parser.add_argument('--page',action='append',default=[],metavar='URL=FILE')
    parser.add_argument('--offline',action='store_true')
    parser.add_argument('--strict-tls',action='store_true',help='не обходить ошибки сертификата')
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument('--dry-run',dest='dry_run',action='store_true')
    mode.add_argument('--write',dest='dry_run',action='store_false')
    parser.set_defaults(dry_run=DRY_RUN)
    args=parser.parse_args()
    logging.basicConfig(level=logging.INFO,format='%(levelname)s: %(message)s')
    if args.limit is not None and (args.limit<1 or not args.dry_run):parser.error('--limit разрешён только при DRY_RUN и должен быть положительным')
    try:
        fetch=Fetcher(args)
        rules=parse_orders(fetch.get(ORDERS_URL))
        minima=parse_minima(fetch.get(SCORE_URL))
        urls=program_links(fetch.get(LIST_URL))
        LOG.info('Ссылок на программы: %d',len(urls))
        if args.limit:urls=urls[:args.limit]
        rows=[];errors=[]
        for u in urls:
            try:
                p=read_card(fetch.get(u),u)
                try:enrich(p,rules,minima)
                except ValueError as e:
                    p['warnings'].append(str(e))
                    LOG.warning('Экзамены: %s: %s',u,e)
                rows.append(p)
                print(json.dumps(p,ensure_ascii=False,indent=2))
            except Exception as e:
                errors.append({'url':u,'error':str(e)})
                LOG.warning('Карточка %s: %s',u,e)
        Path('mai_parser_review.json').write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding='utf-8')
        Path('mai_parser_errors.json').write_text(json.dumps(errors,ensure_ascii=False,indent=2),encoding='utf-8')
        print('\n=== ИТОГ ===')
        print(f'Программ: {len(rows)}; групп экзаменов: {sum(len(p["exam_groups"]) for p in rows)}; ошибок страниц: {len(errors)}')
        for field in ('name','program_name','institute','form','education_level','price','budget_places','paid_places','passing_score','passing_score_paid','passing_score_year','passing_score_paid_year','exam_groups','statistics'):
            print(f'{field}: {sum(p.get(field) is not None and p.get(field)!=[] for p in rows)}/{len(rows)}')
        print(f'Программ с ДВИ: {sum(p["has_additional_exams"] is True for p in rows)}')
        print(f'Групп с выбором предмета: {sum(len(g["options"])>1 for p in rows for g in p["exam_groups"])}')
        print(f'Программ с предупреждениями: {sum(bool(p["warnings"]) for p in rows)}')
        if args.dry_run:
            print('DRY_RUN=True: соединение с БД НЕ открывалось; данные НЕ записаны.')
            return 0
        if not rows or errors or any(not p['exam_groups'] or p['warnings'] for p in rows):
            raise ValueError('Обнаружены ошибки/неполные экзамены. Запись отменена; пришли mai_parser_review.json и mai_parser_errors.json.')
        save_db(rows)
        return 0
    except Exception as e:
        if not args.dry_run and not isinstance(e,ValueError):
            LOG.error('Ошибка (%s), транзакция не завершена.',type(e).__name__)
        else:LOG.error('%s: %s',type(e).__name__,e)
        return 1
if __name__=='__main__':raise SystemExit(main())
