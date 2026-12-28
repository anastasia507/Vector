"""Сохранение проверенной выгрузки для вузов, уже заведённых в Neon."""
import argparse
import json
import os
import re
from collections import Counter
from contextlib import closing
from pathlib import Path

FIELDS = ('name', 'program_name', 'institute', 'form', 'education_level',
          'catalog_year', 'price', 'budget_places', 'paid_places')
SCORE_FIELDS = ('passing_score', 'passing_score_paid', 'average_score')


def configure():
    parser = argparse.ArgumentParser()
    parser.add_argument('--write', action='store_true', help='Обновить существующие URL в Neon')
    return parser.parse_args().write


def education_level(code):
    if not re.fullmatch(r'\d{2}\.\d{2}\.\d{2}', code or ''):
        return None
    return {'03': 'Бакалавриат', '04': 'Магистратура', '05': 'Специалитет'}.get(code.split('.')[1])


def prepare(row, source):
    item = row.copy()
    item['education_level'] = education_level(item.get('code'))
    if source == 'sfu':
        item['price'] = item.get('tuition')
        year = item.get('catalog_year')
        if isinstance(year, str) and re.fullmatch(r'20\d\d/20\d\d', year):
            item['catalog_year'] = int(year[:4])
    history = item.get('program_statistics', [])
    if source == 'mai':
        history = [dict(year=int(y), passing_score=v.get('budget'), passing_score_paid=v.get('paid'))
                   for y, v in (item.get('scores') or {}).items()]
    if source == 'sfu':
        history = [dict(year=2025, passing_score=item.get('passing_score_2025'))]
    item['program_statistics'] = [h for h in history if any(h.get(k) is not None for k in SCORE_FIELDS)]
    return item


def preview(rows, source, filename):
    records = [prepare(row, source) for row in rows]
    urls = Counter(row.get('url') for row in records)
    report = {
        'total': len(records),
        'with_fields': {field: sum(row.get(field) not in (None, '', []) for row in records)
                        for field in (*FIELDS, 'exam_groups', 'program_statistics')},
        'duplicate_urls': [url for url, count in urls.items() if url and count > 1],
        'missing_url': urls[None] + urls[''],
    }
    path = Path(filename)
    path.write_text(json.dumps({'report': report, 'programs': records}, ensure_ascii=False,
                               indent=2, allow_nan=False), encoding='utf-8')
    print(report)
    return records


def save_existing(rows, source, university_url, filename, fields=FIELDS):
    """Обновляет только найденные URL одной транзакцией с проверкой принадлежности."""
    import psycopg2
    from psycopg2 import sql
    from dotenv import load_dotenv

    records = preview(rows, source, filename)
    urls = [row.get('url') for row in records]
    if not urls or any(not url for url in urls) or len(urls) != len(set(urls)):
        raise ValueError('Пустой список, отсутствующие или повторяющиеся URL')
    load_dotenv(Path(__file__).with_name('.env'))
    dsn = os.getenv('DATABASE_URL')
    if not dsn:
        raise ValueError('Укажите DATABASE_URL в .env')
    with closing(psycopg2.connect(dsn, connect_timeout=15, sslmode='require')) as db, db, db.cursor() as cur:
        cur.execute("SET LOCAL lock_timeout='5s'")
        cur.execute('SELECT id FROM universities WHERE source_url=%s FOR SHARE', (university_url,))
        result = cur.fetchone()
        if result is None:
            raise ValueError('Вуз по source_url отсутствует')
        cur.execute('SELECT url,id,code FROM programs WHERE university_id=%s AND url=ANY(%s) FOR UPDATE',
                    (result[0], urls))
        matches = {url: (pid, code) for url, pid, code in cur.fetchall()}
        unmatched = [r['url'] for r in records
                     if r['url'] not in matches or matches[r['url']][1] != r.get('code')]
        if unmatched:
            Path(filename).with_suffix('.unmatched.json').write_text(
                json.dumps(unmatched, ensure_ascii=False, indent=2), encoding='utf-8')
            raise ValueError(f'На ручную сверку URL и кода отправлено {len(unmatched)} строк')
        if any(row.get('exam_groups') for row in records):
            cur.execute("LOCK TABLE exam_groups IN SHARE ROW EXCLUSIVE MODE")
        for row in records:
            pid = matches[row['url']][0]
            values = {k: row[k] for k in fields if row.get(k) not in (None, '')}
            if values:
                assignments = sql.SQL(', ').join(sql.SQL('{}=%s').format(sql.Identifier(k)) for k in values)
                cur.execute(sql.SQL('UPDATE programs SET {}, updated_at=now() WHERE id=%s').format(assignments),
                            (*values.values(), pid))
            if row.get('exam_groups'):
                write_exam_groups(cur, pid, row['exam_groups'])
            for stat in row['program_statistics']:
                cur.execute("""INSERT INTO program_statistics
                    (program_id,year,passing_score,passing_score_paid,average_score)
                    VALUES (%s,%s,%s,%s,%s)
                    ON CONFLICT (program_id,year) DO UPDATE SET
                    passing_score=coalesce(program_statistics.passing_score,excluded.passing_score),
                    passing_score_paid=coalesce(program_statistics.passing_score_paid,excluded.passing_score_paid),
                    average_score=coalesce(program_statistics.average_score,excluded.average_score)
                    WHERE (program_statistics.passing_score IS NULL OR excluded.passing_score IS NULL OR program_statistics.passing_score=excluded.passing_score)
                      AND (program_statistics.passing_score_paid IS NULL OR excluded.passing_score_paid IS NULL OR program_statistics.passing_score_paid=excluded.passing_score_paid)
                      AND (program_statistics.average_score IS NULL OR excluded.average_score IS NULL OR program_statistics.average_score=excluded.average_score)""",
                    (pid, stat['year'], *(stat.get(k) for k in SCORE_FIELDS)))
                if cur.rowcount != 1:
                    raise ValueError(f'Расхождение статистики program_id={pid}, год {stat["year"]}')


def write_exam_groups(cur, program_id, groups):
    """Сохраняет подтверждённые группы и сохраняет их идентификаторы."""
    cur.execute("SELECT id,group_number,required_count FROM exam_groups WHERE program_id=%s", (program_id,))
    existing = cur.fetchall()
    by_number = {number: (gid,count) for gid,number,count in existing}
    desired = {g['group_number'] for g in groups}
    if len(existing)!=len(by_number) or not by_number.keys() <= desired:
        raise ValueError(f'Требуется сверка групп программы {program_id}')
    for group in groups:
        number, count = group['group_number'], group['required_count']
        names = [item['name'] for item in group['options']]
        if len(set(names)) != len(names) or not 1 <= count <= len(names):
            raise ValueError(f'Некорректная группа {number} программы {program_id}')
        subject_ids = {}
        for name in names:
            cur.execute("INSERT INTO subjects(name) VALUES(%s) ON CONFLICT(name) DO NOTHING", (name,))
            cur.execute("SELECT id FROM subjects WHERE name=%s", (name,))
            subject_ids[name] = cur.fetchone()[0]
        if number in by_number:
            gid, old_count = by_number[number]
            cur.execute("SELECT subject_id FROM exam_options WHERE group_id=%s", (gid,))
            old_subjects = {row[0] for row in cur.fetchall()}
            if old_count != count or old_subjects - set(subject_ids.values()):
                raise ValueError(f'Требуется сверка состава группы {number} программы {program_id}')
        else:
            cur.execute("""INSERT INTO exam_groups(program_id,group_number,required_count)
                           VALUES(%s,%s,%s) RETURNING id""", (program_id,number,count))
            gid = cur.fetchone()[0]
        for option in group['options']:
            cur.execute("""INSERT INTO exam_options(group_id,subject_id,min_score) VALUES(%s,%s,%s)
                        ON CONFLICT(group_id,subject_id) DO UPDATE SET
                        min_score=coalesce(excluded.min_score,exam_options.min_score)""",
                        (gid, subject_ids[option['name']], option['min_score']))
