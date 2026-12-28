#!/usr/bin/env python3
"""Conservative RTU MIREA catalog importer. See README before write mode."""
from __future__ import annotations

import argparse
import dataclasses as dc
import io
import json
import logging
import os
import re
import sys
import time
import unicodedata
from collections import defaultdict
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, urljoin, urlsplit, urldefrag
from urllib.request import Request, urlopen

from lxml import html
from dotenv import load_dotenv
load_dotenv()
DRY_RUN = True
CATALOG_YEAR = 2026
SOURCE_URL = 'https://priem.mirea.ru/'
CATALOG_URL = SOURCE_URL + 'first-degree/list/head'
UNIVERSITY_NAME = 'РТУ МИРЭА (МИРЭА — Российский технологический университет)'
CODE = re.compile(r'(?<!\d)\d{2}\.\d{2}\.\d{2}(?!\d)')
LEVELS = {'03': 'Бакалавриат', '04': 'Магистратура', '05': 'Специалитет'}
LOG = logging.getLogger('mirea')


def clean(s):
    return re.sub(r'\s+', ' ', unicodedata.normalize('NFKC', s or '')).strip()


def norm(s):
    return clean(s).casefold().replace('ё', 'е').strip(' :–—')


def txt(el):
    return clean(' '.join(el.itertext()))


def lines(el):
    def walk(n):
        if n.tag in ('script', 'style'):
            return ''
        sep = '\n' if n.tag in ('br', 'li', 'p', 'div', 'tr') else ''
        return sep + (n.text or '') + ''.join(walk(c) + (c.tail or '') for c in n) + sep
    return '\n'.join(clean(s) for s in walk(el).splitlines() if clean(s))


def number(s, maximum=None, decimal=False):
    s = clean(s)
    if not s or norm(s) in ('-', '—', '–', 'нет данных', 'н/д', 'не установлено'):
        return None
    if re.search(r'\d\s*[-–—/]\s*\d', s):
        return None
    m = re.findall(r'(?<!\d)\d+(?:[ \u00a0]\d{3})*(?:[,.]\d+)?', s)
    if len(m) != 1:
        return None
    value = float(m[0].replace(' ', '').replace(',', '.'))
    if value < 0 or (maximum is not None and value > maximum):
        return None
    return value if decimal else int(value) if value.is_integer() else None


def form_of(s):
    n = norm(s)
    found = []
    for pattern, value in [(r'очно\s*[-–—]\s*заочн\w*', 'Очно-заочная'), (r'\bзаочн\w*', 'Заочная'), (r'\bочн\w*', 'Очная')]:
        if re.search(pattern, n):
            found.append(value)
            n = re.sub(pattern, '', n)
    return found[0] if len(found) == 1 else None


def year_of(s):
    years = set(re.findall(r'\b20(?:2[0-9]|3[0-9])\b', s or ''))
    return int(next(iter(years))) if len(years) == 1 else None


def safe_url(url):
    p = urlsplit(url)
    return p.scheme == 'https' and (p.hostname == 'mirea.ru' or (p.hostname or '').endswith('.mirea.ru'))


class SourceError(RuntimeError):
    pass


def embedded_guide_data(root, url):
    """Read Next.js Flight JSON strings without executing JS; select exact profile ID."""
    from urllib.parse import parse_qs
    if not is_guide_url(url):
        return None
    target = int(parse_qs(urlsplit(url).query)['direction_id'][0])
    chunks = []
    for script in root.xpath('//script[not(@src)]'):
        raw = (script.text or '').strip()
        match = re.fullmatch(r'self\.__next_f\.push\((.*)\);?', raw, re.S)
        if not match:
            continue
        try:
            event = json.loads(match.group(1))
        except (ValueError, TypeError):
            continue
        if isinstance(event, list) and len(event) >= 2 and event[0] == 1 and isinstance(event[1], str):
            chunks.append(event[1])
    payload = ''.join(chunks)
    decoder = json.JSONDecoder()
    for m in re.finditer(r'"initialData"\s*:\s*(?=\{)', payload):
        try:
            data, _ = decoder.raw_decode(payload, m.end())
        except ValueError:
            continue
        if isinstance(data, dict) and str(data.get('id')) == str(target) and isinstance(data.get('direction'), dict):
            return {k: data.get(k) for k in ('id', 'name', 'direction', 'prices', 'places', 'exams', 'scores', 'last_year_threshold_score')}
    return None


class Fetcher:
    def __init__(self, cache, local_pages, offline=False):
        self.cache = Path(cache)
        self.cache.mkdir(parents=True, exist_ok=True)
        self.local_pages = local_pages
        self.offline = offline
        self.last = 0.0

    def get(self, url, pdf=False):
        import hashlib
        url = urldefrag(url)[0]
        if not safe_url(url):
            raise SourceError(f'Внешний URL не разрешён: {url}')
        if url in self.local_pages:
            data = Path(self.local_pages[url]).read_bytes()
        else:
            if self.offline:
                raise SourceError(f'Нет локального файла для {url}')
            time.sleep(max(0, 0.8 - (time.monotonic() - self.last)))
            try:
                req = Request(url, headers={'User-Agent': 'MIREA-Catalog-Parser/1.0', 'Accept': '*/*'})
                with urlopen(req, timeout=30) as resp:
                    if not safe_url(resp.geturl()):
                        raise SourceError('Переадресация на внешний сайт')
                    data = resp.read(45_000_001)
            except HTTPError as e:
                raise SourceError(f'HTTP {e.code}: {url}. Если доступ ограничен, сохрани HTML/PDF вручную.') from e
            finally:
                self.last = time.monotonic()
        if len(data) > 45_000_000:
            raise SourceError('Файл превышает лимит 45 МБ')
        path = self.cache / (hashlib.sha256(url.encode()).hexdigest()[:16] + ('.pdf' if pdf else '.html'))
        path.write_bytes(data)
        if pdf:
            if not data.startswith(b'%PDF'):
                raise SourceError(f'Не PDF: {url}')
            return data
        root = html.fromstring(data, base_url=url, parser=html.HTMLParser(encoding='utf-8'))
        title = ' '.join(root.xpath('//title/text()'))
        if re.search(r'ddos.guard|access denied|captcha', title, re.I):
            raise SourceError(f'Страница защиты вместо каталога: {url}; файл {path}')
        guide_data = embedded_guide_data(root, url)
        if guide_data is not None:
            root.set('data-mirea-guide-json', json.dumps(guide_data, ensure_ascii=False))
        for el in root.xpath('//script|//style|//noscript|//nav|//footer|//header'):
            el.drop_tree()
        LOG.info('HTML: %s → %s', url, path)
        return root


@dc.dataclass
class Option:
    name: str
    min_score: int | None = None
    min_score_budget: int | None = None
    min_score_paid: int | None = None


@dc.dataclass
class Group:
    required_count: int
    options: list[Option]


@dc.dataclass
class Stat:
    year: int
    passing_score: int | None = None
    passing_score_paid: int | None = None
    average_score: float | None = None


@dc.dataclass
class Program:
    code: str
    name: str
    program_name: str | None
    institute: str | None
    form: str | None
    education_level: str
    url: str
    catalog_year: int = CATALOG_YEAR
    price: int | None = None
    budget_places: int | None = None
    paid_places: int | None = None
    passing_score: int | None = None
    passing_score_paid: int | None = None
    has_additional_exams: bool | None = None
    passing_score_year: int | None = None
    passing_score_paid_year: int | None = None
    exam_groups: list[Group] = dc.field(default_factory=list)
    statistics: list[Stat] = dc.field(default_factory=list)
    direction_statistics: list[Stat] = dc.field(default_factory=list)
    warnings: list[str] = dc.field(default_factory=list)
    source_url: str = ''


SUBJECTS = {
    'Русский язык': r'русск(?:ий|ого)\s+язык(?:а)?',
    'Математика': r'математик[аи](?:\s*\(профильн[^)]*\)|\s+профильн\w*(?:\s+уровень)?)?',
    'Информатика': r'информатик[аи](?:\s+и\s+икт)?',
    'Физика': r'физик[аи]', 'Химия': r'хими[яи]', 'Биология': r'биологи[яи]',
    'История': r'истори[яи]', 'Обществознание': r'обществознани[ея]',
    'Иностранный язык': r'иностранн\w+\s+язык\w*', 'Английский язык': r'английск\w+\s+язык\w*',
    'География': r'географи[яи]', 'Литература': r'литератур[аы]',
    'Дополнительное вступительное испытание (творческое)': r'(?:дополнительн\w+\s+вступительн\w+\s+испытани\w*\s*(?:\([^)]*творческ[^)]*\)|творческ\w+(?:\s+направленности)?)|творческ\w+\s+(?:конкурс|испытани\w*))',
    'Дополнительное вступительное испытание (профессиональное)': r'(?:дополнительн\w+\s+вступительн\w+\s+испытани\w*\s*(?:\([^)]*профессиональн[^)]*\)|профессиональн\w+(?:\s+направленности)?)|профессиональн\w+\s+(?:конкурс|испытани\w*))',
}
SUB_RE = re.compile('|'.join(f'(?P<s{i}>\\b(?:{p})\\b)' for i, p in enumerate(SUBJECTS.values())), re.I)
SUB_NAMES = list(SUBJECTS)


def subject_options(s):
    matches = list(SUB_RE.finditer(s))
    options = []
    for i, m in enumerate(matches):
        name = SUB_NAMES[int(m.lastgroup[1:])]
        tail = s[m.end():matches[i+1].start() if i+1 < len(matches) else len(s)]
        pat = r'^\s*[:–—-]?\s*(?:от\s+|минимальн\w*\s+(?:балл\w*\s*)?[:–—-]?\s*)?\(?([0-9]{1,3})(?![0-9])(?:\s*балл\w*)?\)?'
        score = re.match(pat, tail, re.I)
        budget = re.search(r'бюджет\w*\s*[:–—-]?\s*(\d{1,3})\b', tail, re.I)
        paid = re.search(r'(?:платн\w*|договор\w*)\s*[:–—-]?\s*(\d{1,3})\b', tail, re.I)
        def val(x):
            return int(x.group(1)) if x and int(x.group(1)) <= 100 else None
        if name not in [o.name for o in options]:
            options.append(Option(name, val(score), val(budget), val(paid)))
    return options


CHOICE = re.compile(r'\bили\b|\bпо\s+выбору\b|\bна\s+выбор\b|\bвыбрать\b|\bодин\s+из\b|\bдва\s+из\b|\b\d+\s+из\s+\d+\b', re.I)
REQUIRED = re.compile(r'обязательн\w*', re.I)


def exam_groups(text):
    """Use explicit choice boundaries; leave inseparable groups unresolved."""
    groups, warnings = [], []
    mode, pending, count = None, [], None
    def flush():
        nonlocal pending, count
        if pending:
            unique = {o.name: o for o in pending}
            if count and count <= len(unique):
                groups.append(Group(count, list(unique.values())))
            else:
                warnings.append('Не определено число предметов в группе выбора')
        elif mode == 'choice':
            warnings.append('Группа выбора без распознанных предметов')
        pending, count = [], None
    for line in text.splitlines():
        line = clean(line)
        if not line:
            continue
        choice = bool(CHOICE.search(line))
        mandatory = bool(REQUIRED.search(line))
        opts = subject_options(line)
        if mandatory:
            if mode == 'choice':
                flush()
            mode = 'required'
        if choice:
            if mode == 'choice' and pending and re.match(r'^\s*\d+[.)]', line):
                flush()
            mode = 'choice'
            m = re.search(r'(?:выбрать\s*|необходимо\s*|)(\d+)\s*(?:предмет\w*\s*)?из\s+\d+|выбрать\s+(\d+)', line, re.I)
            if m:
                count = int(next(g for g in m.groups() if g))
            elif re.search(r'\b(?:два|две)\s+(?:предмет\w*\s+)?из\b', line, re.I):
                count = 2
            elif re.search(r'\bили\b|\bодин\s+из\b|(?:^|\D)1\s+предмет', line, re.I):
                count = 1
            if opts:
                pending.extend(opts)
                if re.search(r'\bили\b', line, re.I) and not re.search(r'по выбору|выбрать', line, re.I):
                    flush()
                    mode = None
            continue
        if not opts:
            if re.search(r'испытани|егэ|предмет|балл', line, re.I) and re.search(r'дополнительн|профессиональн|творческ', line, re.I):
                warnings.append('Нераспознанное дополнительное испытание: ' + line)
            continue
        if mode == 'choice':
            if pending and re.match(r'^\d+[.)]\s', line):
                flush()
                mode = None
            else:
                pending.extend(opts)
                continue
        if len(opts) == 1 or mode == 'required':
            groups.extend(Group(1, [o]) for o in opts)
        else:
            warnings.append('Неясно, обязательны ли все предметы: ' + line)
    if mode == 'choice':
        flush()
    seen = set()
    unique = []
    for g in groups:
        key = (g.required_count, tuple(sorted(o.name for o in g.options)))
        if key not in seen:
            seen.add(key)
            unique.append(g)
    return unique, warnings

def field(label):
    n = norm(label)
    if re.search(r'проходн\w*\s+балл|балл\s+последн', n):
        return 'passing_score_paid' if re.search(r'плат|договор|контракт', n) else 'passing_score' if 'бюдж' in n else None
    if re.search(r'средн\w*\s+балл', n):
        return 'average_score'
    if re.search(r'мест.*(?:с оплатой|платн|договор)', n):
        return 'paid_places'
    if re.search(r'стоимост|цена|оплата\s+обучения', n):
        return 'price' if not re.search(r'семестр|месяц|весь период', n) else None
    if re.search(r'бюджет|\bкцп\b', n) and not re.search(r'балл|квот', n):
        return 'budget_places' if re.search(r'мест|\bкцп\b|^бюджет$', n) else None
    if re.search(r'платн|договор|контракт', n) and not re.search(r'балл|стоимост', n):
        return 'paid_places' if re.search(r'мест|^платно$|^договор$', n) else None
    if re.search(r'вступительн\w*\s+испытани|предмет\w*\s+егэ|^егэ$', n):
        return 'exam_text' if not re.search(r'спо|вви|колледж|инвалид', n) else None
    if re.search(r'форма\s+обучения|^форма$', n):
        return 'form'
    if re.search(r'институт|факультет', n) and len(n) < 70:
        return 'institute'
    if re.search(r'профиль|направленность|название\s+программы|образовательная\s+программа|^программа$', n):
        return 'program_name'
    if re.search(r'код.*(?:направлен|специальност)|^код$|^шифр$', n):
        return 'code_name' if re.search(r'наименование|название|код\s+и\s+направлен', n) else 'code'
    if re.search(r'направление\s+подготовки|специальность|название\s+направления|наименование\s+направления|^направление$', n):
        return 'name'
    return None


def table_rows(table):
    """Expand rowspan/colspan and join multirow headers deterministically."""
    grid, spans = [], {}
    for tr in table.xpath('./tr|./thead/tr|./tbody/tr|./tfoot/tr'):
        row, c = {}, 0
        for i, (n, cell) in list(spans.items()):
            row[i] = cell
            if n == 1:
                del spans[i]
            else:
                spans[i] = (n-1, cell)
        cells = tr.xpath('./td|./th')
        for cell in cells:
            while c in row:
                c += 1
            width = min(max(int(cell.get('colspan', '1')), 1), 100)
            height = min(max(int(cell.get('rowspan', '1')), 1), 500)
            for i in range(c, c+width):
                row[i] = cell
                if height > 1:
                    spans[i] = (height-1, cell)
            c += width
        if row:
            grid.append((row, bool(cells) and all(x.tag == 'th' for x in cells)))
    return grid


def mapped_rows(table):
    grid = table_rows(table)
    if not grid:
        return
    header_rows = []
    for row, is_header in grid:
        if is_header or (not header_rows and any(field(txt(c)) for c in row.values()) and not any(CODE.search(txt(c)) for c in row.values())):
            header_rows.append(row)
        else:
            break
    if not header_rows:
        return
    columns = {}
    for idx in set().union(*(r.keys() for r in header_rows)):
        labels = list(dict.fromkeys(txt(row[idx]) for row in header_rows if idx in row))
        label = ' '.join(labels)
        f = field(label)
        if f:
            columns[idx] = (f, label)
    for row, _ in grid[len(header_rows):]:
        yield [(f, label, lines(row[i]), row[i]) for i, (f, label) in columns.items() if i in row]


def label_pairs(root):
    pairs = []
    for el in root.xpath('.//dt'):
        next_el = el.getnext()
        if next_el is not None and next_el.tag == 'dd' and field(txt(el)):
            pairs.append((field(txt(el)), txt(el), lines(next_el), next_el))
    for tr in root.xpath('.//tr'):
        cells = tr.xpath('./td|./th')
        if len(cells) == 2 and field(txt(cells[0])) and not CODE.search(txt(cells[0])):
            pairs.append((field(txt(cells[0])), txt(cells[0]), lines(cells[1]), cells[1]))
    for el in root.xpath('.//p|.//li|.//div[not(div) and not(table)]'):
        s = txt(el)
        if ':' in s and len(s.split(':', 1)[0]) < 90:
            k, v = s.split(':', 1)
            if field(k) and clean(v):
                pairs.append((field(k), k, clean(v), el))
    return pairs


def stat_add(p, year, f, value):
    if year is None or value is None or not 2022 <= year <= p.catalog_year:
        return
    stat = next((s for s in p.statistics if s.year == year), None)
    if stat is None:
        stat = Stat(year)
        p.statistics.append(stat)
    old = getattr(stat, f)
    if old is not None and old != value:
        p.warnings.append(f'Конфликт статистики {year} {f}: {old} / {value}')
        return
    setattr(stat, f, value)


def update_latest(p):
    for f, yr in [('passing_score', 'passing_score_year'), ('passing_score_paid', 'passing_score_paid_year')]:
        candidates = [s for s in p.statistics if getattr(s, f) is not None]
        if candidates:
            latest = max(candidates, key=lambda s: s.year)
            setattr(p, f, getattr(latest, f))
            setattr(p, yr, latest.year)
    p.statistics.sort(key=lambda s: s.year)


def program_from_pairs(pairs, url, year, context=None):
    vals = defaultdict(list)
    for f, label, value, el in pairs:
        if clean(value):
            vals[f].append((label, value, el))
    def one(f):
        items = list(dict.fromkeys(clean(x[1]) for x in vals[f]))
        return items[0] if len(items) == 1 else None
    head = context or ''
    code_text = ' '.join(filter(None, [one('code'), one('code_name'), one('name'), head]))
    codes = set(CODE.findall(code_text))
    if len(codes) != 1:
        return None
    code = next(iter(codes))
    level = LEVELS.get(code.split('.')[1])
    if not level:
        return None
    name = one('name') or one('code_name') or head
    name = clean(CODE.sub('', name)).strip(' –—:')
    if not name or len(name) > 250:
        return None
    p = Program(code, name, one('program_name'), one('institute'), form_of(one('form') or ''), level, url, year, source_url=url)
    for f in ('price', 'budget_places', 'paid_places'):
        data = vals[f]
        if len(data) == 1:
            label, value, _ = data[0]
            if f == 'price' and (re.search(r'семестр|месяц|весь период', norm(label + ' ' + value)) or not re.search(r'год|годов', norm(label + ' ' + value))):
                continue
            if f == 'price' and year_of(label) not in (None, year):
                continue
            pval = number(value)
            if f == 'price' and pval is not None and pval < 1000:
                pval = None
            setattr(p, f, pval)
    for f in ('passing_score', 'passing_score_paid', 'average_score'):
        for label, value, _ in vals[f]:
            y = year_of(label)
            v = number(value, 600, f == 'average_score')
            if y:
                stat_add(p, y, f, v)
            elif f != 'average_score' and len(vals[f]) == 1:
                setattr(p, f, v)
    if vals['exam_text']:
        raw = '\n'.join(x[1] for x in vals['exam_text'])
        p.exam_groups, warn = exam_groups(raw)
        p.warnings.extend(warn)
        p.has_additional_exams = bool(re.search(r'творческ\w*|профессиональн\w*\s+(?:испытани|конкурс)|\bдви\b|дополнительн\w+\s+вступительн', raw, re.I)) if p.exam_groups else None
    update_latest(p)
    return p


def exam_table_text(table):
    """Preserve minimum-score column labels and explicit group boundaries."""
    grid = table_rows(table)
    if not grid:
        return ''
    headers = {i: norm(txt(c)) for i, c in grid[0][0].items()}
    subject_cols = [i for i, h in headers.items() if re.search(r'предмет|наименование.*испытани|^испытание$', h) and not re.search(r'количество|число', h)]
    if len(subject_cols) != 1:
        return '\n'.join(' '.join(txt(c) for c in tr.xpath('./td|./th')) for tr in table.xpath('.//tr') if tr.xpath('./td'))
    si = subject_cols[0]
    score_cols = {}
    groups = [i for i, h in headers.items() if re.search(r'группа|номер.*испытани', h)]
    counts = [i for i, h in headers.items() if re.search(r'сколько|количество.*выб|число.*выб|required_count', h)]
    for i, h in headers.items():
        if re.search(r'балл|минимум', h) and not re.search(r'проходн|средн|максим', h):
            score_cols[i] = 'бюджет' if 'бюдж' in h else 'платно' if re.search(r'плат|договор', h) else ''
    buckets = defaultdict(list)
    for row, _ in grid[1:]:
        if si not in row:
            continue
        subject = txt(row[si])
        if not subject_options(subject):
            continue
        parts = [subject]
        for i, label in sorted(score_cols.items(), key=lambda item: bool(item[1])):
            v = number(txt(row[i]), 100) if i in row else None
            if v is not None:
                parts.append(f'{label}: {v}' if label else f'— {v}')
        group_key = txt(row[groups[0]]) if groups and groups[0] in row else ''
        count = number(txt(row[counts[0]]), 20) if counts and counts[0] in row else None
        buckets[(group_key, count)].append(' '.join(parts))
    result = []
    for (group_key, count), options in buckets.items():
        if group_key and len(options) > 1:
            if count is not None:
                result.append(f'Выбрать {count} из {len(options)}')
            else:
                result.append('Предметы по выбору')
            result.extend(options)
            result.append('Обязательные предметы:')
        else:
            result.extend(options)
    return '\n'.join(result)


def exam_section(root):
    for h in root.xpath('.//h2|.//h3|.//h4|.//h5'):
        title = norm(txt(h))
        if not re.search(r'вступительн\w*\s+испытани|предмет\w*\s+егэ|^егэ$', title) or re.search(r'спо|вви|колледж', title):
            continue
        content = []
        for sib in h.itersiblings():
            if sib.tag in ('h1', 'h2', 'h3', 'h4', 'h5'):
                if re.fullmatch(r'h[1-5]', sib.tag) and int(sib.tag[1]) <= int(h.tag[1]):
                    break
            if sib.tag == 'table':
                content.append(exam_table_text(sib))
            else:
                content.append(lines(sib))
        if content:
            return '\n'.join(content)
    return ''


def history(root, p):
    for table in root.xpath('.//table'):
        grid = table_rows(table)
        if not grid:
            continue
        header = grid[0][0]
        labels = {i: txt(c) for i, c in header.items()}
        yrs = [i for i, s in labels.items() if norm(s) in ('год', 'год приема', 'год поступления')]
        if len(yrs) == 1:
            for row, _ in grid[1:]:
                y = year_of(txt(row[yrs[0]])) if yrs[0] in row else None
                for i, s in labels.items():
                    f = field(s)
                    if y and i in row and f in ('passing_score', 'passing_score_paid', 'average_score'):
                        stat_add(p, y, f, number(txt(row[i]), 600, f == 'average_score'))
        else:
            year_cols = {i: year_of(s) for i, s in labels.items() if year_of(s)}
            for row, _ in grid[1:]:
                f = field(txt(row[min(row)]))
                if f in ('passing_score', 'passing_score_paid', 'average_score'):
                    for i, y in year_cols.items():
                        if i in row:
                            stat_add(p, y, f, number(txt(row[i]), 600, f == 'average_score'))
    update_latest(p)


def links_in(elements, url):
    result = []
    for el in elements:
        for a in el.xpath('.//a[@href]|self::a[@href]'):
            href = urldefrag(urljoin(url, a.get('href')))[0]
            if safe_url(href) and href != urldefrag(url)[0] and not urlsplit(href).path.lower().endswith(('.pdf', '.doc', '.docx', '.xlsx')):
                if href not in result:
                    result.append(href)
    return result


def identity(p):
    return p.code, norm(p.form), norm(p.program_name)


def is_guide_url(url):
    from urllib.parse import parse_qs
    parsed = urlsplit(url)
    return (safe_url(url) and parsed.path.rstrip('/') == '/guide-direction'
            and len(parse_qs(parsed.query).get('direction_id', [])) == 1
            and parse_qs(parsed.query)['direction_id'][0].isdigit())


def mirea_catalog(root, url, year):
    """RTU MIREA 2026/27 actual catalog layout: per-form table, institute group rows."""
    result = []
    recognized = False
    for table in root.xpath('//table'):
        headers = table.xpath('./thead/tr[1]/*[self::th or self::td]')
        if not headers:
            headers = table.xpath('./tbody/tr[1]/th|./tr[1]/th')
        labels = [norm(txt(x)) for x in headers]
        wanted = {
            'code': 'шифр', 'name': 'направление подготовки/специальность',
            'program_name': 'образовательная программа', 'budget_places': 'число бюджетных мест',
            'paid_places': 'места с оплатой стоимости обучения',
        }
        if not all(label in labels for label in wanted.values()):
            continue
        recognized = True
        idx = {key: labels.index(label) for key, label in wanted.items()}
        form_headers = table.xpath('preceding::h3[1]')
        form = form_of(txt(form_headers[0])) if form_headers else None
        institute = None
        for tr in table.xpath('./tbody/tr|./tr'):
            cells = tr.xpath('./td|./th')
            if len(cells) == 1 and cells[0].get('scope') == 'rowgroup':
                institute = txt(cells[0])
                continue
            if len(cells) != len(labels):
                continue
            code = txt(cells[idx['code']])
            if not CODE.fullmatch(code):
                continue
            level = LEVELS.get(code.split('.')[1])
            if not level:
                raise SourceError(f'Неизвестный уровень образования: {code}')
            name = txt(cells[idx['name']])
            profile = txt(cells[idx['program_name']])
            links = [urljoin(url, a.get('href')) for a in cells[idx['code']].xpath('.//a[@href]')]
            links = list(dict.fromkeys(l for l in links if is_guide_url(l)))
            purl = links[0] if len(links) == 1 else url
            p = Program(code, name, profile or None, institute, form, level, purl, year, source_url=purl)
            for key in ('budget_places', 'paid_places'):
                raw = txt(cells[idx[key]])
                v = 0 if raw.strip() in ('—', '–', '-') else number(raw)
                setattr(p, key, v)
                if v is None:
                    p.warnings.append(f'Не распознано количество мест: {key} {raw}')
            if not institute or not form or not name or not profile or len(links) != 1:
                p.warnings.append('Неполная строка каталога: проверь форму, институт, профиль и ссылку')
            result.append((p, links))
    if recognized:
        title = ' '.join(root.xpath('//h1//text()'))
        match = re.search(r'(20\d{2})\s*/\s*20\d{2}', title)
        if match and int(match.group(1)) != year:
            raise SourceError(f'Каталог относится к {match.group(1)}, а задан год {year}')
    return result


EXAM_SLUGS = {
    'mathematics': 'Математика', 'informatics': 'Информатика', 'russian': 'Русский язык',
    'physics': 'Физика', 'chemistry': 'Химия', 'biology': 'Биология',
    'history': 'История', 'social_science': 'Обществознание', 'social-studies': 'Обществознание',
    'foreign_language': 'Иностранный язык', 'english': 'Английский язык',
    'geography': 'География', 'literature': 'Литература',
}


def safe_int(v, limit=None):
    if type(v) is int and v >= 0 and (limit is None or v <= limit):
        return v
    return None


def guide_exam_groups(exams, block, p):
    if not isinstance(exams, list) or not exams:
        p.warnings.append('В JSON карточки нет вступительных испытаний')
        return
    by_priority = defaultdict(list)
    additional = False
    skipped_spo = 0
    for exam in exams:
        if not isinstance(exam, dict):
            p.warnings.append('Неизвестный формат экзамена')
            continue
        title = clean(exam.get('title'))
        kind = clean(exam.get('type'))
        if re.search(r'\bспо\b', norm(kind)):
            skipped_spo += 1
            continue
        priority = safe_int(exam.get('priority'))
        if priority is None or priority == 0 or not title:
            p.warnings.append(f'Экзамен без корректного приоритета/названия: {title}')
            continue
        dvi = bool(re.search(r'творческ|профессиональн|\bдви\b|дополнительн\w+\s+вступительн', title+' '+kind, re.I))
        additional = additional or dvi
        known = subject_options(title)
        name = EXAM_SLUGS.get(exam.get('subject_slug')) or (known[0].name if len(known) == 1 else title)
        if dvi and len(known) != 1:
            name = title
        if not dvi and norm(kind) not in ('экзамен', 'егэ'):
            p.warnings.append(f'Неизвестный тип экзамена {kind!r}: {title}')
        option = Option(name, safe_int(exam.get('min_score'), 100), safe_int(exam.get('min_score_budget'), 100), safe_int(exam.get('min_score_paid'), 100))
        by_priority[priority].append((title, option))
    if skipped_spo:
        LOG.info('Отдельные испытания СПО исключены из ЕГЭ: %d (%s)', skipped_spo, p.program_name)
    if by_priority and sorted(by_priority) != list(range(1, max(by_priority)+1)):
        p.warnings.append('Пропущен приоритет экзамена: требуется сверка карточки')
    p.has_additional_exams = additional if by_priority else None
    headings = [h for h in block.xpath('.//h3') if norm(txt(h)) == 'вступительные испытания и минимальные баллы для подачи документов']
    box = headings[0].getparent().getparent() if headings else None
    for priority, items in sorted(by_priority.items()):
        unique = {}
        for _, option in items:
            if option.name in unique and unique[option.name] != option:
                p.warnings.append(f'Разные минимальные баллы одного предмета: {option.name}')
            unique[option.name] = option
        count = 1
        if len(unique) > 1:
            rows = box.xpath('.//li[.//*[@aria-label=$label]]', label=f'Приоритет {priority}') if box is not None else []
            row_text = [norm(txt(x)) for x in rows]
            confirmed = len(rows) == 1 and all(norm(t) in row_text[0] for t,_ in items)
            if not confirmed:
                p.warnings.append(f'Приоритет {priority}: несколько предметов; нужна проверка HTML группы выбора')
                continue
            if not CHOICE.search(row_text[0]):
                p.warnings.append(f'Приоритет {priority}: не найдено обозначение выбора')
                continue
            m = re.search(r'выбрать\s+(\d+)|\b(\d+)\s+из\s+\d+', row_text[0])
            if m:
                count = int(next(x for x in m.groups() if x))
            if not 1 <= count <= len(unique):
                p.warnings.append(f'Неверное количество предметов выбора: {priority}')
                continue
        p.exam_groups.append(Group(count, list(unique.values())))
    if not p.exam_groups:
        p.warnings.append('Группы экзаменов не распознаны')


def enrich_embedded(base, data, root, url, year):
    direction = data['direction']
    if direction.get('code') != base.code or norm(data.get('name')) != norm(base.program_name):
        raise SourceError(f'Карточка не соответствует коду/профилю каталога: {url}')
    p = dc.replace(base, warnings=[], exam_groups=[], statistics=[], direction_statistics=[], source_url=url, url=url)
    detail_form = form_of((direction.get('education_form') or {}).get('name') or '')
    if detail_form and detail_form != base.form:
        p.warnings.append('Форма в карточке не совпадает с каталогом')
    prices = data.get('prices') or []
    base_prices = {safe_int(x.get('price')) for x in prices if isinstance(x,dict) and safe_int(x.get('year')) == year and norm(x.get('type_label')) in ('базовая', 'базовая стоимость')}
    base_prices.discard(None)
    if len(base_prices) == 1:
        p.price = next(iter(base_prices))
    elif len(base_prices) > 1:
        p.warnings.append('Несколько разных базовых цен за год')
    places = data.get('places') or {}
    if places.get('year') == year:
        for field, key in [('budget_places','budget'),('paid_places','paid')]:
            v = safe_int(places.get(key))
            if v is not None and getattr(p, field) != v:
                p.warnings.append(f'Расхождение мест: каталог {getattr(p, field)}, карточка {v} ({field})')
    scores = data.get('scores') or []
    for row in scores:
        if not isinstance(row, dict):
            continue
        y = safe_int(row.get('year'))
        if y is None or not 2022 <= y <= year:
            continue
        budget = safe_int(row.get('threshold_budget'), 600)
        paid = safe_int(row.get('threshold_paid'), 600)
        avg = row.get('avg_budget')
        if type(avg) not in (int,float) or not 0 <= avg <= 600:
            avg = None
        if budget is None and paid is None and avg is None:
            continue
        if y < 2024:
            p.direction_statistics.append(Stat(y,budget,paid,avg))
        else:
            stat_add(p,y,'passing_score',budget)
            stat_add(p,y,'passing_score_paid',paid)
            stat_add(p,y,'average_score',avg)
    latest = data.get('last_year_threshold_score') or {}
    y = safe_int(latest.get('year'))
    if y is not None and 2024 <= y <= year:
        stat_add(p,y,'passing_score',safe_int(latest.get('threshold_budget'),600))
        stat_add(p,y,'passing_score_paid',safe_int(latest.get('threshold_paid'),600))
    update_latest(p)
    scope = root.xpath('//main')
    guide_exam_groups(data.get('exams'),scope[0] if scope else root,p)
    return p


def enrich_guide(base, root, url, year):
    """The guide is an exact profile link; keep authoritative catalog metadata."""
    raw = root.get('data-mirea-guide-json')
    data = json.loads(raw) if raw else embedded_guide_data(root,url)
    if data:
        LOG.info('Встроенный JSON карточки: %s', url)
        return enrich_embedded(base,data,root,url,year)
    scope = root.xpath('//main')
    block = scope[0] if scope else root
    text = txt(block)
    if base.code not in CODE.findall(text) or norm(base.program_name) not in norm(text):
        return None
    detail = program_from_pairs(label_pairs(block), url, year, base.code + ' ' + base.name)
    if detail is None:
        detail = dc.replace(base, warnings=[], exam_groups=[], statistics=[])
    detail.code = base.code
    detail.name = base.name
    detail.program_name = base.program_name
    detail.institute = base.institute
    detail.form = base.form
    detail.budget_places = base.budget_places
    detail.paid_places = base.paid_places
    detail.url = url
    detail.source_url = url
    ex = exam_section(block)
    if ex and not detail.exam_groups:
        detail.exam_groups, warn = exam_groups(ex)
        detail.warnings.extend(warn)
        if detail.exam_groups:
            detail.has_additional_exams = bool(re.search(r'творческ|профессиональн|\bдви\b|дополнительн\w+\s+вступительн', ex, re.I))
    history(block, detail)
    return detail


def candidates(root, url, year):
    specific = mirea_catalog(root, url, year)
    if specific:
        return specific
    result = []
    for table in root.xpath('//table'):
        for pairs in mapped_rows(table):
            p = program_from_pairs(pairs, url, year)
            if p:
                result.append((p, links_in([x[3] for x in pairs], url)))
    if not result:
        for h in root.xpath('//h1|//h2|//h3|//h4|//a[@href]'):
            head = txt(h)
            if not CODE.search(head) or len(head) > 250:
                continue
            for block in [h, *list(h.iterancestors())[:5]]:
                if len(set(CODE.findall(txt(block)))) != 1:
                    break
                pairs = label_pairs(block)
                p = program_from_pairs(pairs, url, year, head)
                if p and (pairs or h.tag == 'a' or exam_section(block)):
                    direct = links_in([h], url) if h.tag == 'a' else links_in([block], url)
                    if p.form or not direct or h.tag == 'a':
                        ex = exam_section(block)
                        if ex and not p.exam_groups:
                            p.exam_groups, warnings = exam_groups(ex)
                            p.warnings.extend(warnings)
                            p.has_additional_exams = bool(re.search(r'творческ|профессиональн|\bдви\b|дополнительн\w+\s+вступительн', ex, re.I)) if p.exam_groups else None
                        history(block, p)
                        result.append((p, direct))
                        break
    if not result and len(set(CODE.findall(txt(root)))) == 1:
        p = program_from_pairs(label_pairs(root), url, year)
        if p:
            result.append((p, []))
    if len(result) == 1:
        p, _ = result[0]
        if len(set(CODE.findall(txt(root)))) == 1:
            ex = exam_section(root)
            if ex and not p.exam_groups:
                p.exam_groups, warn = exam_groups(ex)
                p.warnings.extend(warn)
                p.has_additional_exams = bool(re.search(r'творческ|профессиональн|\bдви\b|дополнительн\w+\s+вступительн', ex, re.I)) if p.exam_groups else None
            history(root, p)
    return result


def merge(base, detail):
    if base.code != detail.code or (base.form and detail.form and base.form != detail.form) or (base.program_name and detail.program_name and norm(base.program_name) != norm(detail.program_name)):
        return None
    p = dc.replace(base, warnings=list(base.warnings) + detail.warnings, statistics=[dc.replace(s) for s in base.statistics])
    for f in ('name', 'program_name', 'institute', 'form', 'price', 'budget_places', 'paid_places', 'passing_score', 'passing_score_paid', 'passing_score_year', 'passing_score_paid_year', 'has_additional_exams'):
        if getattr(detail, f) is not None:
            setattr(p, f, getattr(detail, f))
    for s in detail.statistics:
        for f in ('passing_score', 'passing_score_paid', 'average_score'):
            stat_add(p, s.year, f, getattr(s, f))
    if detail.exam_groups:
        p.exam_groups = detail.exam_groups
    p.direction_statistics = list(detail.direction_statistics)
    p.source_url = detail.source_url
    p.url = detail.url
    update_latest(p)
    return p


def unique_urls(programs):
    seen = {}
    base_counts = defaultdict(set)
    for p in programs:
        base_counts[urldefrag(p.source_url or p.url)[0]].add(identity(p))
    for p in programs:
        base = urldefrag(p.source_url or p.url)[0]
        fragment = '-'.join([p.code, norm(p.form or 'unknown'), norm(p.program_name or 'no-profile')])
        p.url = base if is_guide_url(base) and len(base_counts[base]) == 1 else base + '#' + quote(re.sub(r'\s+', '-', fragment), safe='.-')
        if p.url in seen:
            existing = seen[p.url]
            if dc.asdict(existing) != dc.asdict(p):
                existing.warnings.append('Несовпадающие записи с одинаковым URL — требуется проверить профиль/форму')
        else:
            seen[p.url] = p
    return list(seen.values())


def enrich_pdf(programs, data, year):
    import pdfplumber
    records = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages:
            for table in page.extract_tables():
                if not table:
                    continue
                header = None
                for row in table:
                    cells = [clean(c) for c in row]
                    mapped = [field(c) for c in cells]
                    if 'price' in mapped and ('code' in mapped or 'code_name' in mapped or 'name' in mapped):
                        header = list(zip(mapped, cells))
                        continue
                    if not header:
                        continue
                    vals = {f: cells[i] for i, (f, _) in enumerate(header) if f and i < len(cells)}
                    code = CODE.search(' '.join(cells))
                    price = number(vals.get('price'))
                    if code and price and price >= 1000:
                        records.append((code.group(), norm(vals.get('program_name')), form_of(vals.get('form', '')), price))
    for p in programs:
        matches = [r for r in records if r[0] == p.code and r[2] == p.form and (not r[1] or r[1] == norm(p.program_name))]
        prices = {r[3] for r in matches}
        if len(prices) == 1:
            v = prices.pop()
            if p.price is None:
                p.price = v
            elif p.price != v:
                p.warnings.append(f'Цена HTML {p.price} / PDF {v} — требуется проверка')
    LOG.info('PDF: %s строк стоимости распознано', len(records))


def apply_minimums(programs, path):
    if not path:
        return
    supplied = json.loads(Path(path).read_text(encoding='utf-8'))
    if supplied.get('catalog_year') != programs[0].catalog_year:
        raise ValueError('Год файла минимальных баллов не совпадает с годом каталога')
    if not supplied.get('source_url') or not safe_url(supplied['source_url']):
        raise ValueError('Укажи официальный source_url для минимальных баллов')
    for p in programs:
        for g in p.exam_groups:
            for o in g.options:
                scores = supplied.get('subjects', {}).get(o.name, {})
                for f in ('min_score', 'min_score_budget', 'min_score_paid'):
                    v = scores.get(f)
                    if v is not None and (type(v) != int or not 0 <= v <= 100):
                        raise ValueError(f'Некорректный {f}: {o.name}')
                    if getattr(o, f) is None and v is not None:
                        setattr(o, f, v)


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
            uni = {'name': UNIVERSITY_NAME, 'source_url': SOURCE_URL, 'has_dormitory': None, 'has_military_dept': None}
            uni = {k:v for k,v in uni.items() if k in cols}
            ukeys = list(uni)
            uquery = sql.SQL('INSERT INTO universities ({}) VALUES ({}) ON CONFLICT (source_url) DO UPDATE SET name=EXCLUDED.name RETURNING id').format(sql.SQL(',').join(map(sql.Identifier, ukeys)), sql.SQL(',').join(sql.Placeholder() for _ in ukeys))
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
    local = dict(x.rsplit('=', 1) for x in args.page)
    if args.html:
        local[args.catalog_url] = args.html
    fetch = Fetcher(args.cache, local, args.offline)
    root = fetch.get(args.catalog_url)
    entries = candidates(root, args.catalog_url, args.year)
    if not entries:
        LOG.error('Не найдено ни одной программы. Сохрани HTML из F12 и пришли его с журналом.')
        return 2
    LOG.info('В каталоге найдено программ: %d', len(entries))
    if (args.catalog_only or args.limit is not None) and not args.dry_run:
        raise ValueError('--catalog-only и --limit разрешены только в DRY_RUN')
    if args.limit is not None:
        if args.limit < 1:
            raise ValueError('--limit должен быть положительным')
        entries = entries[:args.limit]
    failures = []
    programs = []
    visited = {}
    for p, links in entries:
        if args.catalog_only:
            programs.append(p)
            continue
        found = []
        for url in links:
            if url not in visited:
                try:
                    detail_root = fetch.get(url)
                    if is_guide_url(url):
                        detail = enrich_guide(p, detail_root, url, args.year)
                        visited[url] = [(detail, [])] if detail else []
                        if detail is None or not detail.exam_groups:
                            LOG.warning('Детальная карточка требует настройки: %s', url)
                    else:
                        visited[url] = candidates(detail_root, url, args.year)
                except Exception as e:
                    if args.offline and url not in local:
                        LOG.warning('Нет локальной страницы %s', url)
                    else:
                        LOG.warning('Не удалось разобрать %s: %s', url, e)
                    failures.append(url)
                    visited[url] = []
            for detail, _ in visited[url]:
                merged = merge(p, detail)
                if merged:
                    found.append(merged)
        programs.extend(found or [p])
    programs = unique_urls(programs)
    if args.price_pdf:
        try:
            if args.price_pdf.startswith('https://'):
                data = fetch.get(args.price_pdf, pdf=True)
            else:
                data = Path(args.price_pdf).read_bytes()
            enrich_pdf(programs, data, args.year)
        except Exception as e:
            LOG.warning('Не удалось разобрать PDF цен: %s', e)
            failures.append('price_pdf')
    else:
        for a in root.xpath('//a[@href]'):
            link = urljoin(args.catalog_url, a.get('href'))
            if safe_url(link) and '.pdf' in urlsplit(link).path.lower() and re.search(r'стоимост|цен[аы]|платн', txt(a), re.I):
                LOG.info('Возможный PDF цен (проверь год, затем --price-pdf): %s', link)
    apply_minimums(programs, args.minimums_json)
    for p in programs:
        if not p.form:
            p.warnings.append('Форма обучения не распознана')
        if not p.exam_groups:
            p.warnings.append('Экзамены не распознаны')
        if p.price is None:
            LOG.warning('Цена NULL: %s', p.url)
        if p.passing_score is not None and p.passing_score_year is None:
            LOG.warning('Не установлен год бюджетного проходного балла: %s', p.url)
        print(json.dumps(dc.asdict(p), ensure_ascii=False, indent=2))
    print('\n=== ИТОГ ===')
    print(f'Программ: {len(programs)}; групп экзаменов: {sum(len(p.exam_groups) for p in programs)}; ошибок страниц: {len(failures)}')
    for fieldname in ('form','program_name','institute','price','budget_places','paid_places','passing_score','passing_score_paid','passing_score_year','passing_score_paid_year'):
        print(f'{fieldname}: {sum(getattr(p,fieldname) is not None for p in programs)}/{len(programs)}')
    print(f'Всего бюджетных мест (сумма известных): {sum(p.budget_places or 0 for p in programs)}')
    print(f'Всего платных мест (сумма известных): {sum(p.paid_places or 0 for p in programs)}')
    print(f'История профилей: {sum(len(p.statistics) for p in programs)} записей; история направления до 2024 (только JSON, не БД): {sum(len(p.direction_statistics) for p in programs)}')
    print(f'Программы с предупреждениями: {sum(bool(p.warnings) for p in programs)}')
    if args.dry_run:
        print('DRY_RUN=True: соединение с БД НЕ открывалось; данные НЕ записаны.')
        return 0
    validate(programs, failures)
    save_db(programs)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalog-url', default=CATALOG_URL)
    parser.add_argument('--year', type=int, default=CATALOG_YEAR)
    parser.add_argument('--html', help='локальный HTML каталога')
    parser.add_argument('--page', action='append', default=[], metavar='URL=FILE', help='сохранённая страница программы; можно повторять')
    parser.add_argument('--catalog-only', action='store_true', help='только таблица каталога, не открывать карточки; только DRY_RUN')
    parser.add_argument('--limit', type=int, help='обработать первые N программ; только DRY_RUN')
    parser.add_argument('--offline', action='store_true', help='не отправлять HTTP-запросы')
    parser.add_argument('--price-pdf', help='путь/официальный HTTPS URL PDF годовых цен именно за выбранный год')
    parser.add_argument('--minimums-json', help='проверенный вручную справочник минимумов для ЕГЭ')
    parser.add_argument('--cache', default='mirea_debug')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--dry-run', dest='dry_run', action='store_true')
    mode.add_argument('--write', dest='dry_run', action='store_false')
    parser.set_defaults(dry_run=DRY_RUN)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(levelname)s: %(message)s')
    try:
        return run(args)
    except Exception as e:
        if not args.dry_run and not isinstance(e, (ValueError, SourceError)):
            LOG.error('Ошибка (%s); проверь подключение/схему. Транзакция не завершена.', type(e).__name__)
        else:
            LOG.error('%s: %s', type(e).__name__, e)
        return 1


if __name__ == '__main__':
    sys.exit(main())
