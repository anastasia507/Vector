"""Приём НИУ ВШЭ, Москва. Python 3.10+."""
import argparse
import shutil
import subprocess
import json
import os
import re
import sys
import time
from collections import Counter
from urllib.parse import urljoin, quote, urlsplit

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from dotenv import load_dotenv
load_dotenv()
DRY_RUN = True
CATALOG = 'https://www.hse.ru/n/education/bachelor?campus=51999662'
BASE = 'https://ba.hse.ru/'
CODE = re.compile(r'\b(\d{2}\.(?:03|04|05)\.\d{2})\b')
LEVEL = {'03': 'Бакалавриат', '04': 'Магистратура', '05': 'Специалитет'}
session = requests.Session()
session.mount('https://', HTTPAdapter(max_retries=Retry(
    total=2, backoff_factor=1, status_forcelist=[429, 502, 503, 504])))


def get(url):
    print("Загрузка", url, file=sys.stderr)
    time.sleep(0.7)
    if shutil.which('curl'):
        result = subprocess.run(['curl', '-q', '-fsSL', '--max-time', '60',
                                 '--proto', '=https', '--', url], capture_output=True)
        if result.returncode == 0:
            return BeautifulSoup(result.stdout, 'html.parser', from_encoding='utf-8')
    response = session.get(url, timeout=(10, 40))
    response.raise_for_status()
    return BeautifulSoup(response.content, 'html.parser', from_encoding='utf-8')


def clean(tag):
    return ' '.join(tag.get_text(' ', strip=True).split()) if tag else ''


def key(name):
    return re.sub(r'[^а-яa-z0-9]', '', name.lower().replace('ё', 'е'))


def link(tag):
    a = tag.select_one('a[href]')
    if not a:
        return ''
    url = urljoin(BASE, a['href'].strip()).split('#')[0]
    return url.replace('http://', 'https://', 1)


def number(value, zero=False):
    value = value.strip(' *')
    if zero and value in ('-', '–', '—'):
        return 0
    return int(value) if value.isdecimal() else None


def rows(page):
    code = direction = form = None
    for tr in page.select('table tr'):
        cells = tr.find_all(['td', 'th'], recursive=False)
        values = list(map(clean, cells))
        if values and (len(values) == 1 or (not any(values[1:]) and CODE.search(values[0]))):
            heading = values[0]
            m = CODE.search(heading)
            if m:
                code, direction = m[1], heading[m.end():].strip(' –-')
            f = re.match(r'(очно-заочн|очн|заочн)', heading.lower())
            if f:
                form = f[1].capitalize() + 'ая'
            continue
        if code and values:
            yield code, direction, form, cells, values


def exams(page):
    programs = []
    for code, name, form, cells, v in rows(page):
        if len(v) == 6 and v[0].isdigit():
            p = dict(code=code, name=name, program_name=clean(cells[1].a) or v[1],
                     form=form, education_level=LEVEL[code[3:5]], url=link(cells[1]),
                     has_additional_exams=False, exam_groups=[])
            if not p['url'] or not form or not name:
                raise ValueError(v)
            programs.append(p)
        elif len(v) != 3:
            if 'Приоритетность' in v:
                continue
            raise ValueError(v)
        subject, priority, minimum = v[-3:]
        additional = bool(re.search('творческ|профессиональн|собеседован|дополнительн', subject, re.I))
        p['has_additional_exams'] |= additional
        choices = [subject] if additional else re.split(r'\s*/\s*', subject)
        groups = p['exam_groups']
        groups.append(dict(group_number=len(groups)+1, required_count=1,
                           options=[dict(name=x[0].upper()+x[1:], min_score=number(minimum))
                                    for x in choices]))
    if not programs:
        raise ValueError('Не найдены экзамены')
    return programs


def index(page, kind):
    result = {}
    for code, _, _, cells, v in rows(page):
        if len(v) < 2:
            continue
        if kind == 'places':
            if len(v) != 8:
                continue
            data = (number(v[2], True), number(v[6], True))
        elif kind == 'price':
            data = number(v[1].replace(' ', ''))
            if data is not None:
                data *= 1000
        else:
            data = (number(v[1]), number(v[2]) if len(v)>2 else None)
        for k in (key(clean(cells[0].a) or v[0]), link(cells[0]).rstrip('/')):
            if k:
                result[code, k] = data
    return result


def lookup(table, p, default=None):
    for k in (key(p['program_name']), p['url'].rstrip('/')):
        if (p['code'], k) in table:
            return table[p['code'], k]
    return default


def faculty(page):
    units = []
    for a in page.select('.header_breadcrumb__link, .breadcrumb a, .dpo-panel__crumb, a.breadcrumbs__item'):
        label = clean(a)
        if re.search(r'факультет|институт|высшая школа (?!экономики)|школа дизайна|школа инноватики', label, re.I):
            if label not in units:
                units.append(label)
    if units:
        return ' / '.join(units)
    if clean(page.h1).startswith('Институт '):
        return clean(page.h1)
    if re.search('Школ[аы] дизайна НИУ ВШЭ', clean(page.title), re.I):
        return 'Школа дизайна НИУ ВШЭ'
    return None


def collect(limit=0):
    try:
        catalog = get(CATALOG)
        links = {urljoin(CATALOG, a['href']).rstrip('/') for a in catalog.select('a[href*="/ba/"]')}
    except requests.RequestException as e:
        print(e, file=sys.stderr)
        links = set()
    main = get(BASE+'minkrit')
    year = int(re.search(r'20\d\d', clean(main.h1))[0])
    programs = exams(main)
    counts = Counter(p['url'].rstrip('/') for p in programs)
    print('Записей в таблицах экзаменов:', len(programs), file=sys.stderr)
    tables = {}
    for kind, path in [('places','kolmest'), ('price','price')]:
        page = get(BASE+path)
        if str(year) not in clean(page.h1) or (kind=='price' and 'тыс' not in clean(page.tr)):
            raise ValueError(clean(page.h1))
        tables[kind] = index(page, kind)
    history = {}
    for y in range(2022, year+1):
        try:
            page = get(BASE+'result'+str(y))
            if str(y) not in clean(page.h1):
                raise ValueError('Нет таблицы за '+str(y))
            history[y] = index(page, 'scores')
        except (requests.RequestException, ValueError) as e:
            print(e, file=sys.stderr)
    cache = {}
    for p in programs[:limit or None]:
        url = p['url']
        p['catalog_year'] = year
        p['price'] = lookup(tables['price'], p)
        p['budget_places'], p['paid_places'] = lookup(tables['places'], p, (None,None))
        stats = []
        for y, table in history.items():
            b, paid = lookup(table, p, (None,None))
            if b is not None or paid is not None:
                stats.append(dict(year=y, passing_score=b, passing_score_paid=paid, average_score=None))
        p['program_statistics'] = stats
        for field in ('passing_score','passing_score_paid'):
            last = next((s for s in reversed(stats) if s[field] is not None), {})
            p[field] = last.get(field)
            p[field+'_year'] = last.get('year')
        if url not in cache:
            cache[url] = None
            if (urlsplit(url).hostname or '').endswith('.hse.ru'):
                try:
                    cache[url] = faculty(get(url))
                except requests.RequestException as e:
                    print(e, file=sys.stderr)
        p['institute'] = cache[url]
        p['on_first_catalog_page'] = url.rstrip('/') in links
        if counts[url.rstrip('/')] > 1:
            p['url'] += '#' + quote('-'.join(p[k] for k in ('code','form','program_name')))
        yield p


def save(programs, verify=None):
    import psycopg
    if not programs or len({p['url'] for p in programs}) != len(programs):
        raise ValueError('Пустой набор или повтор URL')
    if any(not p['exam_groups'] or p['price'] is None or
           p['budget_places'] is None or p['paid_places'] is None for p in programs):
        raise ValueError('Неполные данные приёма. Проверьте таблицы перед записью.')
    with psycopg.connect(os.environ['DATABASE_URL']) as db:
        q = db.execute
        if not q("SELECT 1 FROM information_schema.columns WHERE table_schema='public' AND table_name='programs' AND column_name='has_additional_exams'").fetchone():
            q('ALTER TABLE programs ADD COLUMN IF NOT EXISTS has_additional_exams BOOLEAN')
        uid = q("""INSERT INTO universities(name,city,source_url,has_dormitory,has_military_dept)
                   VALUES (%s,%s,%s,%s,%s)
                   ON CONFLICT (source_url) DO UPDATE SET name=EXCLUDED.name RETURNING id""",
                ('Национальный исследовательский университет «Высшая школа экономики»',
                 'Москва', 'https://www.hse.ru/', None, None)).fetchone()[0]
        fields = ('university_id code name program_name institute form education_level price '
                  'budget_places paid_places passing_score passing_score_paid catalog_year '
                  'has_additional_exams passing_score_year passing_score_2022 passing_score_2023 passing_score_2024 passing_score_2025 url').split()
        updates = ','.join(f'{k}=COALESCE(EXCLUDED.{k}, programs.{k})' for k in fields[:-1])
        sql = (f"INSERT INTO programs ({','.join(fields)}) VALUES "
               f"({','.join(['%s']*len(fields))}) ON CONFLICT (url) DO UPDATE SET "
               f"{updates} RETURNING id")
        rows = []
        for p in programs:
            values = dict(p)
            for year in range(2022, 2026):
                values[f'passing_score_{year}'] = next((s['passing_score'] for s in p['program_statistics']
                                                       if s['year'] == year), None)
            rows.append([uid]+[values[k] for k in fields[1:]])
        cur = db.cursor()
        cur.executemany(sql, rows)
        ids = dict(q('SELECT url,id FROM programs WHERE university_id=%s AND url=ANY(%s)',
                     (uid,[p['url'] for p in programs])).fetchall())
        assert len(ids) == len(programs)
        stats, groups, options = [], [], []
        for p in programs:
            pid = ids[p['url']]
            for s in p['program_statistics']:
                stats.append((pid,s['year'],s['passing_score'],s['passing_score_paid'],s['average_score']))
            for g in p['exam_groups']:
                key = (pid,g['group_number'])
                groups.append((*key,g['required_count']))
                for opt in g['options']:
                    name = 'Математика профильная' if opt['name']=='Математика' else opt['name']
                    options.append((key,name,opt['min_score']))
        cur.executemany("""INSERT INTO program_statistics
                    (program_id,year,passing_score,passing_score_paid,average_score)
                    VALUES (%s,%s,%s,%s,%s) ON CONFLICT (program_id,year) DO UPDATE SET
                    passing_score=COALESCE(EXCLUDED.passing_score,program_statistics.passing_score),
                    passing_score_paid=COALESCE(EXCLUDED.passing_score_paid,program_statistics.passing_score_paid),
                    average_score=COALESCE(EXCLUDED.average_score,program_statistics.average_score)""",stats)
        subjects = {name.lower():sid for name,sid in q('SELECT name,id FROM subjects')}
        for name in sorted({o[1] for o in options}):
            if name.lower() not in subjects:
                subjects[name.lower()] = q("""INSERT INTO subjects(name) VALUES (%s)
                    ON CONFLICT(name) DO UPDATE SET name=EXCLUDED.name RETURNING id""",(name,)).fetchone()[0]
        cur.executemany("""INSERT INTO exam_groups(program_id,group_number,required_count)
                        VALUES (%s,%s,%s) ON CONFLICT(program_id,group_number)
                        DO UPDATE SET required_count=EXCLUDED.required_count""",groups)
        gids = {(pid,n):gid for pid,n,gid in q(
            'SELECT program_id,group_number,id FROM exam_groups WHERE program_id=ANY(%s)',
            (list(ids.values()),))}
        wanted = {(pid,n) for pid,n,_ in groups}
        if set(gids) != wanted:
            raise ValueError('Изменился состав групп экзаменов ВШЭ: требуется сверка')
        rows_options = [(gids[k],subjects[name.lower()],score) for k,name,score in options]
        wanted_options = {(gid,sid) for gid,sid,_ in rows_options}
        if len(wanted_options) != len(rows_options):
            raise ValueError('Повтор предмета в группе экзаменов ВШЭ')
        old_options = set(q('SELECT group_id,subject_id FROM exam_options WHERE group_id=ANY(%s)',
                            (list(gids.values()),)).fetchall())
        if old_options - wanted_options:
            raise ValueError('Изменился состав предметов ВШЭ: требуется сверка')
        cur.executemany("""INSERT INTO exam_options(group_id,subject_id,min_score) VALUES (%s,%s,%s)
                        ON CONFLICT(group_id,subject_id) DO UPDATE SET
                        min_score=COALESCE(EXCLUDED.min_score,exam_options.min_score)""", rows_options)
        if verify:
            verify(db, programs)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--limit', type=int, default=0, help='0 — все программы')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--write', dest='dry_run', action='store_false',
                      help='Записать проверенные данные в Neon')
    mode.add_argument('--dry-run', dest='dry_run', action='store_true',
                      help='Только проверка, без записи в БД')
    parser.set_defaults(dry_run=DRY_RUN)
    args = parser.parse_args()
    DRY_RUN = args.dry_run
    if not DRY_RUN and args.limit != 0:
        parser.error('--write нельзя использовать с неполной выборкой (--limit)')
    if not DRY_RUN and not os.getenv('DATABASE_URL'):
        sys.exit('Задайте DATABASE_URL для Neon')
    data = []
    for program in collect(args.limit):
        print(json.dumps(program, ensure_ascii=False, indent=2), flush=True)
        data.append(program)
    if not DRY_RUN:
        save(data)
    print('Проверено без записи:' if DRY_RUN else 'Записано:', len(data), file=sys.stderr)
