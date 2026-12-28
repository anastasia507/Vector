import argparse
import json
import os
from pathlib import Path
from urllib.parse import urlsplit
import psycopg
from dotenv import load_dotenv

parser = argparse.ArgumentParser()
parser.add_argument('--write', action='store_true')
parser.add_argument('--file', default='mai_parser_review.json')
args = parser.parse_args()
rows = json.loads(Path(args.file).read_text(encoding='utf-8-sig'))
fields = ('program_name', 'form', 'institute', 'price', 'budget_places', 'paid_places')
def key(url):
    p = urlsplit(url)
    if p.hostname != 'priem.mai.ru':
        raise ValueError('Unexpected URL: ' + url)
    return p.path.rstrip('/')
assert len(rows) == len({key(p['url']) for p in rows}) == 100
assert all(not p['warnings'] for p in rows)
print('Programs:', len(rows), 'History rows:', sum(len(p['statistics']) for p in rows))
if not args.write:
    print('DRY RUN: no database changes')
    raise SystemExit(0)
load_dotenv()
with psycopg.connect(os.environ['DATABASE_URL'], connect_timeout=15) as conn:
    with conn.cursor() as cur:
        cur.execute("SELECT p.id,p.url,p.code FROM programs p JOIN universities u ON u.id=p.university_id WHERE u.name=%s", ('Московский авиационный институт',))
        existing = {}
        for pid,url,code in cur.fetchall():
            k=key(url)
            if k in existing: raise ValueError('Duplicate URL: '+url)
            existing[k]=(pid,code)
        for p in rows:
            if key(p['url']) not in existing or existing[key(p['url'])][1]!=p['code']:
                raise ValueError('URL/code mismatch: '+p['url'])
        for p in rows:
            pid=existing[key(p['url'])][0]
            assignments=', '.join(f'{f}=COALESCE({f}, %s)' for f in fields)
            cur.execute(f'UPDATE programs SET {assignments}, updated_at=NOW() WHERE id=%s', tuple(p.get(f) for f in fields)+(pid,))
            for f in ('passing_score','passing_score_paid'):
                if p.get(f) is not None:
                    cur.execute(f'UPDATE programs SET {f}=%s, {f}_year=%s WHERE id=%s AND {f} IS NULL', (p[f],p[f+'_year'],pid))
            for s in p['statistics']:
                cur.execute('''INSERT INTO program_statistics (program_id,year,passing_score,passing_score_paid,average_score)
                VALUES (%s,%s,%s,%s,%s) ON CONFLICT (program_id,year) DO UPDATE SET
                passing_score=COALESCE(program_statistics.passing_score,EXCLUDED.passing_score),
                passing_score_paid=COALESCE(program_statistics.passing_score_paid,EXCLUDED.passing_score_paid),
                average_score=COALESCE(program_statistics.average_score,EXCLUDED.average_score)''', (pid,s['year'],s['passing_score'],s['passing_score_paid'],s['average_score']))
print('SUCCESS: 100 MAI programs processed; existing values preserved')
