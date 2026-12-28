"""Проверочная выгрузка экзаменов по сохранённым официальным источникам."""
import argparse
import collections
import csv
import json
import re
from pathlib import Path
from bs4 import BeautifulSoup
import pymupdf

DRY_RUN = True
CODE = re.compile(r'\b\d{2}\.\d{2}\.\d{2}\b')
URL = {
    1: 'https://priem.mai.ru/orders/programs/',
    2: 'https://api.mirror.bmstu.ru/file/123748/download',
    3: 'https://sfu.ru/exams-destinations',
    4: 'https://info.abiturient.tsu.ru/ru/content/направления-и-программы-бакалавриата-и-специалитета-по-факультетам',
    10: 'https://abit.itmo.ru/programs/bachelor',
    13: 'https://abiturient.spbu.ru/medialibrary/ru/2026/bac/bak_spec_prog_VI_2026.pdf',
}
MIN_TGU = 'https://info.abiturient.tsu.ru/ru/content/минимальные-баллы'
NAMES = {1:'МАИ',2:'МГТУ им. Баумана',3:'СФУ',4:'ТГУ',10:'ИТМО',13:'СПбГУ'}
FORMS = {'о':'очная','озо':'очно-заочная','зо':'заочная'}

def clean(x):
    return ' '.join((x or '').split())

def tag_text(tag):
    return clean(tag.get_text(' ',strip=True)) if tag else ''

def norm(x):
    return re.sub(r'[^а-яa-z0-9]','',clean(x).casefold().replace('ё','е'))

def subject(x):
    aliases = {'информатика и икт':'Информатика', 'информатика и информационно-коммуникационные технологии':'Информатика',
               'математика':'Математика профильная', 'профильная математика':'Математика профильная'}
    return aliases.get(x.casefold(),x[0].upper()+x[1:])

def score(x):
    return int(x) if x.isdecimal() and 0 <= int(x) <= 100 else None

def option(name, b=None, p=None, kind=None):
    return dict(name=subject(name),min_score=b if b==p else None,budget_min_score=b,paid_min_score=p,exam_type=kind)

def group(n,opts):
    return dict(group_number=n,required_count=1,options=opts)

def html(cache,name):
    return BeautifulSoup((cache/name).read_bytes(),'html.parser')

def expand(table):
    spans={}
    for tr in table.select('tr'):
        row={col:cell for col,(cell,_) in spans.items()}
        spans={col:(cell,n-1) for col,(cell,n) in spans.items() if n>1}
        col=0
        for cell in tr.find_all(['td','th'],recursive=False):
            while col in row:
                col+=1
            width,height=int(cell.get('colspan',1)),int(cell.get('rowspan',1))
            for i in range(col,col+width):
                row[i]=cell
                if height>1:
                    spans[i]=(cell,height-1)
            col+=width
        if row:
            yield [row.get(i) for i in range(max(row)+1)]

def tgu_minima(cache):
    table=html(cache,'tgu_min').select_one('table')
    result={}
    for cells in list(expand(table))[2:]:
        if len(cells)<3 or not tag_text(cells[0]):
            continue
        result[norm(subject(tag_text(cells[0])))]=[tag_text(c) for c in cells[1:3]]
    return result

def tgu_value(text,institute):
    if score(text) is not None:
        return score(text)
    if not institute:
        return None
    values=set()
    for match in re.finditer(r'\b(\d{2,3})\b([^\d]*)',text):
        pattern=r'(?<![\w-])'+re.escape(institute)+r'(?![\w-])'
        if re.search(pattern,match[2],re.I):
            values.add(score(match[1]))
    return next(iter(values)) if len(values)==1 else None

def tgu(cache):
    table=html(cache,'tgu').select_one('table')
    assert 'Стоимость обучения 2026' in tag_text(table.select_one('tr'))
    minima=tgu_minima(cache)
    records=[]
    for row_number,cells in enumerate(expand(table)):
        if len(cells)<15 or not CODE.fullmatch(tag_text(cells[1])):
            continue
        labels=[tag_text(p) for p in cells[0].select('p') if tag_text(p)]
        if not labels:
            continue
        first=labels[0]
        filtered=[s for s in labels[1:] if s!='Не аккредитована']
        institute=filtered[-1] if filtered and not filtered[-1].startswith(('(','•')) and not filtered[-1].endswith(':') else None
        name=next((x for x in filtered if not x.startswith(('(','•')) and x!=institute and not x.endswith(':')),None)
        groups=[]
        raw=[]
        for para in cells[10].select('p'):
            label=tag_text(para)
            if label.startswith('*') or re.match(r'^(?:На базе СПО|Для иностранных граждан|На базе высшего образования)',label,re.I):
                break
            if re.fullmatch(r'Для граждан РФ(?: и СНГ)?:',label,re.I):
                continue
            if label:
                if raw and raw[-1].endswith('/'):
                    raw[-1]+=' '+label
                else:
                    raw.append(label)
        issue=None
        for n,label in enumerate(raw,1):
            creative=re.match(r'^Творческ(?:к)?ое испытание \d+\b',label,re.I)
            names=[label.rstrip(';')] if creative else [clean(s) for s in label.split('/')]
            if not creative and any(not s or re.search(r'\d|;|\bили\b|\bпо выбору\b',s,re.I) for s in names):
                groups=[]
                issue='Не распознана структура испытаний: '+label
                break
            opts=[]
            for s in names:
                b,p=minima.get(norm(subject(s)),('',''))
                opts.append(option(s,tgu_value(b,institute),tgu_value(p,institute)))
            groups.append(group(n,opts))
        code=tag_text(cells[1])
        form=FORMS.get(tag_text(cells[2]).lower())
        anchor=f"{code}-{(form or '').capitalize()}-{(institute or '')[:20]}-{(name or '')[:40]}{row_number}"
        records.append(dict(url=f"{URL[4]}#{anchor}",code=code,name=first,program_name=name,form=form,
                            institute=institute,exam_groups=groups,issue=issue,exam_source=URL[4],min_source=MIN_TGU,
                            exam_year=2026,raw=raw))
    return records

def pdf_words(words,rect):
    x0,y0,x1,y1=rect
    return clean(' '.join(w[4] for w in sorted(words,key=lambda w:(round(w[1],1),w[0]))
                          if x0 <= (w[0]+w[2])/2 < x1 and y0 <= (w[1]+w[3])/2 < y1))

def spbu(cache):
    records=[]
    with pymupdf.open(cache/'spbu.pdf') as doc:
        page=doc[0]
        assert 'в 2026 году по программам бакалавриата' in page.get_text()
        assert 1950 < page.rect.width < 1965
        words=page.get_text('words')
        drawings=[item for drawing in page.get_drawings() for item in drawing['items']]
        def lines(left,right):
            return sorted({round(item[1].y,2) for item in drawings if item[0]=='l'
                           and abs(item[1].y-item[2].y)<.1 and item[1].y>276
                           and abs(item[1].x-left)<1 and abs(item[2].x-right)<1})
        borders=lines(36,271)
        exam_lines=lines(712,804)
        group_lines=lines(631,712)
        for lo,hi in zip(borders,borders[1:]):
            local=[w for w in words if lo <= (w[1]+w[3])/2 < hi]
            direction=pdf_words(local,(35,lo,272,hi))
            c=CODE.match(direction)
            if not c or c[0].endswith('.00') or '.04.' in c[0]:
                continue
            profile=pdf_words(local,(272,lo,432,hi))
            form=pdf_words(local,(432,lo,489,hi)).lower()
            if not profile or form not in FORMS.values():
                continue
            priorities=[lo]+[y for y in group_lines if lo+.05<y<hi-.05]+[hi]
            slices=[lo]+[y for y in exam_lines if lo+.05<y<hi-.05]+[hi]
            groups=collections.defaultdict(list)
            errors=[]
            for begin,end in zip(slices,slices[1:]):
                pr=next(((a,b) for a,b in zip(priorities,priorities[1:]) if a<=(begin+end)/2<b),None)
                label=pdf_words(local,(630,pr[0],712,pr[1])) if pr else ''
                match=re.match(r'(\d+)(?:\s|$)',label)
                kind=pdf_words(local,(804,begin,875,end))
                name=pdf_words(local,(712,begin,804,end))
                b=pdf_words(local,(875,begin,949,end))
                p=pdf_words(local,(949,begin,1030,end))
                if not name or not match or (score(b) is None and score(p) is None):
                    errors.append([label,name,kind,b,p])
                    continue
                groups[int(match[1])].append(option(name,score(b),score(p),kind))
            numbered=[group(n,opts) for n,opts in sorted(groups.items())]
            records.append(dict(code=c[0],name=clean(direction[c.end():]),program_name=profile,form=form,
                                exam_groups=numbered if not errors else [],issue=str(errors) if errors else None,
                                exam_source=URL[13],exam_year=2026))
    return records

def bmstu(cache):
    subjects=['Русский язык','Математика','Физика','Информатика','Обществознание',
              'История','Английский язык','Биология','Химия','Литература','Творческое испытание']
    records=[]
    with pymupdf.open(cache/'baum.pdf') as doc:
        assert 'Баумана в 2026 г.' in doc[0].get_text()
        assert 'цветом выделены' in doc[-1].get_text()
        for page in list(doc)[:2]:
            table=page.find_tables().tables[0]
            blue=[p['rect'] for p in page.get_drawings() if p.get('fill') and
                  p['fill'][2]>.9 and p['fill'][0]<.85 and p['fill'][1]>.8]
            for values,row in zip(table.extract(),table.rows):
                codes=[clean(value) for value in clean(values[1]).split('/')]
                if not all(CODE.fullmatch(code) for code in codes):
                    continue
                singles=[]
                alternatives=[]
                issue=None
                for name,val,cell in zip(subjects,values[2:],row.cells[2:]):
                    token=clean(val)
                    if token in ('','-','—'):
                        continue
                    mark=re.fullmatch(r'(\d{2,3})(?: \(([IV]+)\))?',token)
                    if not mark or score(mark[1]) is None or cell is None:
                        issue='Не распознано значение: '+token
                        break
                    rect=pymupdf.Rect(cell)
                    center=(rect.tl+rect.br)/2
                    opts=alternatives if any(r.contains(center) for r in blue) else singles
                    opts.append(option(name,int(mark[1]),int(mark[1])))
                if len(alternatives)==1:
                    issue='Распознан только один предмет в выделенной группе'
                groups=[[o] for o in singles]+([alternatives] if alternatives else [])
                for code in codes:
                    records.append(dict(code=code,name=clean(values[0]),exam_year=2026,exam_source=URL[2],
                        exam_groups=[group(i,g) for i,g in enumerate(groups,1)] if not issue else [],issue=issue))
    return records


def mai(cache):
    records=[]
    for file in [cache/'mai_archived', *sorted((cache/'mai_cards').glob('*.html'))]:
        if not file.exists():
            continue
        page=BeautifulSoup(file.read_bytes(),'html.parser')
        link=page.select_one('link[rel=canonical]')
        code=CODE.search(tag_text(page.title))
        context=page.find(string=lambda x:x and 'Стоимость обучения 2026' in x)
        if not link or not code or not context:
            continue
        acc=next((b for b in page.select('button.accordion-button')
                  if tag_text(b)=='Минимальное количество баллов для подачи заявления'),None)
        if not acc:
            continue
        groups=[]
        issue=None
        for line in acc.parent.select('dl'):
            name=tag_text(line.dt)
            if not name:
                continue
            marks=[re.match(r'^(\d{2,3})\b',tag_text(tag)) for tag in line.select('dd')]
            if len(marks)!=2:
                issue='Структура минимумов не подтверждена'
                break
            match=re.match(r'^(\d+)\)\s*(или\s+)?(.+)$',name)
            if not match:
                issue='Структура предметов не подтверждена'
                break
            n=int(match[1])
            subject_name=re.sub(r'\s*\(профильная\)$','',match[3])
            values=[score(m[1]) if m else None for m in marks]
            opt=option(subject_name,*values)
            if match[2] and groups and groups[-1]['group_number']==n:
                groups[-1]['options'].append(opt)
            elif not match[2] and n==len(groups)+1:
                groups.append(group(n,[opt]))
            else:
                issue='Порядок групп не подтверждён'
                break
        records.append(dict(url=link['href'],code=code[0],exam_groups=groups if not issue else [],exam_year=2026,
                            exam_source=link['href'],issue=issue))
    return records

def itmo(cache):
    records=[]
    saved=json.loads((cache/'itmo_identity.json').read_text())
    for item in saved['catalog']:
        slug=item.get('slug') or ''
        if not re.fullmatch(r'[A-Za-z0-9_-]+',slug):
            continue
        file=cache/'itmo_cards'/slug
        if not file.exists():
            continue
        page=BeautifulSoup(file.read_bytes(),'html.parser')
        data=page.select_one('script#__NEXT_DATA__')
        payload=json.loads(data.string)['props']['pageProps']['apiProgram'] if data else {}
        for direction in payload.get('directions',[]):
            code=direction['code']
            if code not in item['direction_codes']:
                continue
            contests=collections.defaultdict(dict)
            for d in direction.get('disciplines',[]):
                if d.get('type')!='common' or d.get('year')!=item['catalog_year']:
                    continue
                title=d['discipline']['title']
                if not title or not d.get('stack') or not d.get('priority'):
                    continue
                mark=d.get('min_score') or None
                contests[d['stack']][d['priority']]=option(title,mark,mark)
            stacks=list(contests.values())
            positions=sorted(set().union(*(s.keys() for s in stacks)))
            differs=[n for n in positions if any(s.get(n)!=stacks[0].get(n) for s in stacks)]
            groups=[]
            issue=None
            if len(positions)>=3 and all(set(s)==set(positions) for s in stacks) and len(differs)<=1:
                groups=[group(n,list({s[n]['name']:s[n] for s in stacks}.values())) for n in positions]
            elif stacks:
                issue='Разные целые комбинации ЕГЭ. Нельзя представить независимыми группами'
            else:
                issue='В карточке нет списка школьных испытаний нужного года'
            records.append(dict(code=code,url=f"{URL[10]}#{code}-{item['external_id']}",exam_groups=groups,
                exam_year=item['catalog_year'],exam_source='https://abit.itmo.ru/program/bachelor/'+slug,
                exam_sets=stacks,issue=issue))
    return records


SFU_PDF='https://sfu.ru/sapi/file-upload/216f010a4ee69d764f9ff1243740e1a0.pdf?v=1772773978725'
SFU_TABS={'e9253131d1a508':'Заочная','2b45e25bc8af78':'Очно-заочная'}

def sfu(cache, programs):
    from urllib.parse import parse_qs, urlsplit
    path=cache/'sfu_rules_web.txt'
    if not path.exists():
        return []
    raw=path.read_text(encoding='utf-8')
    raw=re.sub(r'(?m)(?<= )([4-9][0-9])(?:[1-9]|[1-3][0-9])(?=\nКод Наименование направления)',r'\1',raw)
    assert 'Приемная кампания – 2026' in raw and 'общеобразовательных и дополнительных' in raw
    by_code=collections.defaultdict(list)
    for program in programs:
        url=urlsplit(program['url'])
        code,sep,institute=url.fragment.partition('-')
        if sep and code==program['code']:
            tab=parse_qs(url.query).get('tab',[None])[0]
            form=SFU_TABS.get(tab) if tab else 'Очная'
            if form:
                by_code[code].append((program,institute,form))
    form=None
    records=[]
    segments=re.split(r'(?im)^(очная форма обучения|очно-заочная форма обучения|заочная форма обучения|\d{2}\.\d{2}\.\d{2})(?=\s|$)',raw)
    for token, body in zip(segments[1::2],segments[2::2]):
        if not CODE.fullmatch(token):
            form=token.split()[0].capitalize()
            continue
        found=re.split(r'(?<!\S)1\.\s+',clean(body),maxsplit=1)
        if len(found)!=2:
            continue
        header, exams=found
        inherited={
            ('Очная','44.05.01','Психолого-педагогическая профилактика'): 'ЛПИ – филиал СФУ',
            ('Очная','13.03.02','Гидроэлектростанции'): 'Саяно-Шушенский филиал СФУ',
            ('Очно-заочная','38.03.02','Проектный менеджмент'): 'ХТИ – филиал СФУ',
        }
        for (f,c,title),institute in inherited.items():
            if (form,token)==(f,c) and norm(title) in norm(header) and norm(institute) not in norm(header):
                header+=' '+institute
        exams='1. '+exams
        if (form,token)==('Очно-заочная','08.03.01'):
            exams=exams.replace('информатика341 / 46','информатика 41 / 46',1)
        if 'ХТИ' in header and token=='23.03.03':
            exams=re.sub(r'Русский язык 40(?:15|20)\b','Русский язык 40',exams,count=1)
        groups=[]
        labels=re.findall(r'(?<!\S)([1-7])\.\s+(.*?)(?=\s[1-7]\.\s|$)',exams)
        for n,label in labels:
            match=re.match(r'(.*?)\s+((?:[1-9]\d|100)(?:\s*/\s*(?:[1-9]\d|100))*)(?=\s|$)',label)
            if not match:
                continue
            names=[clean(re.sub(r'[1-9]\s*$','',x)) for x in match[1].split('/')]
            marks=[score(clean(x)) for x in match[2].split('/')]
            if len(names)!=len(marks) or any(m is None for m in marks) or any(not x or len(x)>95 or re.search(r'\d',x) for x in names):
                continue
            groups.append(group(int(n),[option(name,m,m) for name,m in zip(names,marks)]))
        if (len(groups)<3 or len(groups)!=len(labels)
                or [g['group_number'] for g in groups]!=list(range(1,len(groups)+1))):
            continue
        for program,institute,program_form in by_code[token]:
            if form==program_form and norm(header).startswith(norm(program['name'])) and norm(header).endswith(norm(institute)):
                records.append(dict(code=token,url=program['url'],exam_groups=groups,exam_year=2026,exam_source=SFU_PDF))
    return records


def key(row,uid):
    if uid in (1,3,10):
        return row.get("code"),row.get("url")
    if uid==2:
        return norm(row.get("code")),norm(row.get("name"))
    if uid==4:
        return tuple(norm(row.get(f)) for f in ('code','name','program_name','form','institute'))
    return tuple(norm(row.get(f)) for f in ('code','program_name','form'))

def collect_exams(cache, inventory, university_ids=None):
    output=[]
    findings={}
    for uid,name in NAMES.items():
        if university_ids and uid not in university_ids:
            continue
        extractor={1:mai,2:bmstu,4:tgu,10:itmo,13:spbu}.get(uid)
        programs=[p for p in inventory if p['university_id']==uid]
        source_rows=sfu(cache,programs) if uid==3 else extractor(cache)
        index=collections.defaultdict(list)
        for row in source_rows:
            index[key(row,uid)].append(row)
        result=[]
        for p in programs:
            hits=index[key(p,uid)]
            if uid==3 and len(hits)>1 and all(r['exam_groups']==hits[0]['exam_groups'] for r in hits):
                hits=hits[:1]
            if uid==4 and len(hits)>1:
                exact=[h for h in hits if h.get('url')==p['url']]
                if len(exact)==1:
                    hits=exact
            groups=[]
            if len(hits)==1:
                entry=hits[0]
                groups=entry['exam_groups']
                reason=entry.get('issue') or ('Нет однозначной структуры' if not groups else None)
                if groups and p.get('catalog_year') not in (None,entry['exam_year']):
                    groups=[]
                    reason='Год источника отличается от catalog_year'
            else:
                entry={}
                reason='Несколько совпадений' if hits else 'Нет подтверждённого совпадения'
                if uid==1 and not hits:
                    reason='Нет подтверждённой карточки МАИ с экзаменами'
            result.append(dict(p,exam_groups=groups,exam_year=entry.get('exam_year'),
                               exam_source=entry.get('exam_source') or URL[uid],
                               min_source=entry.get('min_source'),exam_sets=entry.get('exam_sets'),issue=reason))
        findings[name]=dict(total=len(result),source_rows=len(source_rows),with_exams=sum(bool(r['exam_groups']) for r in result),
                           groups=sum(len(r['exam_groups']) for r in result),
                           options=sum(len(g['options']) for r in result for g in r['exam_groups']),
                           unified_min_missing=sum(o['min_score'] is None for r in result for g in r['exam_groups'] for o in g['options']),
                           different_minimums=sum(o['budget_min_score'] is not None and o['paid_min_score'] is not None and o['budget_min_score']!=o['paid_min_score'] for r in result for g in r['exam_groups'] for o in g['options']),
                           issues=dict(collections.Counter(r['issue'] for r in result if r['issue'])))
        output.extend(result)
    return output, findings

class SourceUnavailable(ValueError):
    """The live source could not provide a usable exam list."""


def sfu_pdf_text(pdf_path):
    """Build the input for sfu() from the six-column PDF table."""
    lines = []
    with pymupdf.open(pdf_path) as document:
        if not document or '2026' not in document[0].get_text():
            raise SourceUnavailable('СФУ: не подтверждён год PDF')
        lines.extend(('Приемная кампания – 2026', 'общеобразовательных и дополнительных'))
        form = None
        active = None
        for page in document:
            page_text = page.get_text()
            if re.search(r'Перечень вступительных испытаний на базе СПО|на базе среднего профессионального образования', page_text, re.I) and not re.search(r'Головная организация', page_text, re.I):
                break
            match = re.search(r'^(очная|очно-заочная|заочная) форма обучения', page_text, re.I | re.M)
            if match:
                form = match[1]
                lines.append(f'{form} форма обучения')
                active = None
            if form is None:
                continue
            for table in page.find_tables().tables:
                for cells in table.extract():
                    if len(cells) != 6:
                        continue
                    code, name, profile, institute, tests, minima = [clean(c) for c in cells]
                    if CODE.fullmatch(code):
                        active = code
                        lines.append(' '.join((code, name, profile, institute)))
                    if active and tests and minima and re.match(r'^\d+\.', tests):
                        test_rows = re.split(r'(?<!\S)(?=[1-7]\.\s)', tests)
                        test_rows = [clean(test) for test in test_rows if clean(test)]
                        score_rows = [clean(mark) for mark in (cells[5] or '').splitlines() if clean(mark)]
                        if len(test_rows) == 1:
                            lines.append(f'{test_rows[0]} {minima}')
                        elif len(test_rows) == len(score_rows):
                            lines.extend(f'{test} {mark}' for test, mark in zip(test_rows, score_rows))
    return '\n'.join(lines)


def collect_live(inventory, university_id):
    """Download only the files needed for this university and remove them on exit."""
    import tempfile
    import requests

    files = {
        2: {'baum.pdf': URL[2]},
        3: {'sfu.pdf': SFU_PDF},
        4: {'tgu': URL[4], 'tgu_min': MIN_TGU},
        13: {'spbu.pdf': URL[13]},
    }
    if university_id not in files:
        raise SourceUnavailable('Для МАИ и ИТМО используйте проверенный снимок через --snapshot')
    try:
        with tempfile.TemporaryDirectory(prefix='vuz-exams-') as name, requests.Session() as session:
            cache = Path(name)
            for filename, url in files[university_id].items():
                with session.get(url, timeout=(10, 60), stream=True) as response:
                    response.raise_for_status()
                    with (cache / filename).open('wb') as output:
                        for chunk in response.iter_content(chunk_size=65536):
                            output.write(chunk)
                if filename.endswith('.pdf'):
                    with (cache / filename).open('rb') as pdf:
                        if pdf.read(5) != b'%PDF-':
                            raise SourceUnavailable(f'Вместо PDF сервер вернул другой документ: {url}')
            if university_id == 3:
                (cache / 'sfu_rules_web.txt').write_text(sfu_pdf_text(cache / 'sfu.pdf'), encoding='utf-8')
            rows, _ = collect_exams(cache, inventory, {university_id})
            if not any(row['exam_groups'] for row in rows):
                raise SourceUnavailable(f'{NAMES[university_id]}: в свежем источнике не распознан ни один набор')
            return rows
    except (requests.RequestException, OSError, pymupdf.FileDataError, AssertionError, IndexError, AttributeError) as exc:
        raise SourceUnavailable(f'{NAMES[university_id]}: не удалось получить или разобрать источник ({type(exc).__name__})') from exc


def main():
    cli=argparse.ArgumentParser()
    cli.add_argument('--cache',type=Path,required=True)
    cli.add_argument('--programs',type=Path,required=True)
    cli.add_argument('--out',type=Path,required=True)
    args=cli.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    inventory=json.loads(args.programs.read_text(encoding='utf-8-sig'))
    output, findings = collect_exams(args.cache, inventory)
    for name,obj in [('exams.json',output),('report.json',findings),('unmatched.json',[p for p in output if p['issue']])]:
        (args.out/name).write_text(json.dumps(obj,ensure_ascii=False,indent=2),encoding='utf-8')
    with (args.out/'exams.csv').open('w',encoding='utf-8-sig',newline='') as f:
        fields=list(output[0])
        writer=csv.DictWriter(f,fieldnames=fields,delimiter=';')
        writer.writeheader()
        for row in output:
            writer.writerow(dict(row,exam_groups=json.dumps(row['exam_groups'],ensure_ascii=False)))
    print(json.dumps(findings,ensure_ascii=False,indent=2))

if __name__=='__main__':
    main()
