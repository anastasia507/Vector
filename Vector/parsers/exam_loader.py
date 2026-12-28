"""DRY_RUN and transactional import for reviewed exam catalogs."""
import argparse
import json
import os
import re
import sys
import warnings
from collections import Counter
from contextlib import closing
from pathlib import Path

PROJECT = Path(__file__).resolve().parent
UNIVERSITIES = {'mai': 1, 'bmstu': 2, 'sfu': 3, 'tgu': 4, 'itmo': 10, 'spbu': 13}
MIN_FIELDS = ('min_score', 'min_score_budget', 'min_score_paid')


def subject_key(name):
    return ' '.join(name.casefold().replace('ё', 'е').split())


def additional_exams(row):
    """Only set true when the source explicitly identifies an additional test."""
    for group in row['exam_groups']:
        for option in group['options']:
            if re.search(r'творческ|рисунок|живопись|черчение|сольфеджио|\bдви\b|сценическ|физическ.*(?:подготов|культур)|композици|портфолио',
                         f"{option['name']} {option.get('exam_type') or ''}", re.I):
                return True
    return None


def build_plan(rows, university_id):
    selected = [r for r in rows if r['university_id'] == university_id]
    if not selected or len({r['id'] for r in selected}) != len(selected) or len({r['url'] for r in selected}) != len(selected):
        raise ValueError('Неоднозначный список program_id или URL')
    groups = {}
    options = {}
    flags = {}
    subjects = {}
    blocked = []
    missing = []
    for row in selected:
        pid = row['id']
        if row.get('issue'):
            missing.append((pid, row['issue']))
            if re.search(r'несколько совпадений|неоднознач|отличается от catalog_year', row['issue'], re.I):
                blocked.append((pid, row['issue']))
            continue
        if not row['exam_groups']:
            missing.append((pid, 'Не опубликован список испытаний'))
            continue
        flags[pid] = additional_exams(row)
        for group in row['exam_groups']:
            number = group['group_number']
            required = group['required_count']
            key = (pid, number)
            if key in groups or not 1 <= required <= len(group['options']) or number < 1:
                raise ValueError(f'Некорректная группа {key}')
            groups[key] = required
            for option in group['options']:
                name = option['name'].strip()
                normalized = subject_key(name)
                option_key = (*key, normalized)
                scores = (option['min_score'], option['budget_min_score'], option['paid_min_score'])
                if not normalized or option_key in options or any(s is not None and (type(s) is not int or not 1 <= s <= 100) for s in scores):
                    raise ValueError(f'Некорректный предмет {option_key}')
                if scores[0] is not None and not scores[0] == scores[1] == scores[2]:
                    raise ValueError(f'Противоречивый общий минимум {option_key}')
                subjects.setdefault(normalized, name)
                options[option_key] = scores
    return selected, groups, options, flags, subjects, missing, blocked


def write_exams(rows, university_id, dsn):
    import psycopg2
    from psycopg2.extras import execute_values

    selected, groups, options, flags, titles, _, blocked = build_plan(rows, university_id)
    if blocked:
        raise ValueError(f'Загрузка остановлена. Неоднозначные программы: {blocked}')
    if not groups:
        raise ValueError('Нет подтверждённых экзаменов для записи')
    with closing(psycopg2.connect(dsn, connect_timeout=15, sslmode='require')) as db, db, db.cursor() as cur:
        cur.execute("SET LOCAL lock_timeout='10s'")
        cur.execute("""SELECT table_name,column_name FROM information_schema.columns
                       WHERE table_schema='public' AND table_name IN ('exam_options','programs')""")
        required = {('exam_options', name) for name in MIN_FIELDS} | {('programs','has_additional_exams')}
        if missing := required - set(cur.fetchall()):
            raise ValueError(f'В целевой базе отсутствуют колонки: {sorted(missing)}')
        cur.execute("""SELECT id,url,code,catalog_year,name,program_name,form,institute
                       FROM public.programs WHERE university_id=%s ORDER BY id FOR UPDATE""", (university_id,))
        fields = ('id','url','code','catalog_year','name','program_name','form','institute')
        expected = sorted((tuple(row.get(f) for f in fields) for row in selected), key=lambda r:r[0])
        if cur.fetchall() != expected:
            raise ValueError('Каталог Neon изменился или сопоставление неоднозначно. Обновите снимок каталога')
        cur.execute("LOCK TABLE public.exam_groups, public.exam_options, public.subjects IN SHARE ROW EXCLUSIVE MODE")
        cur.execute("SELECT id,name FROM public.subjects")
        subject_ids = {}
        for sid, name in cur.fetchall():
            key = subject_key(name)
            if key in titles and key in subject_ids:
                raise ValueError(f'Неоднозначная запись в справочнике: {name}')
            subject_ids[key] = sid
        additions = [(titles[k],) for k in sorted(titles.keys()-subject_ids.keys())]
        if additions:
            inserted = execute_values(cur, "INSERT INTO public.subjects(name) VALUES %s RETURNING id,name", additions, fetch=True)
            subject_ids.update((subject_key(name), sid) for sid,name in inserted)

        cur.execute("""SELECT id,program_id,group_number,required_count FROM public.exam_groups
                       WHERE program_id=ANY(%s) ORDER BY id""", (list(flags),))
        existing = {}
        for gid, pid, number, count in cur.fetchall():
            key = (pid, number)
            if key in existing or groups.get(key) != count:
                raise ValueError(f'Неоднозначная или изменившаяся группа {key}')
            existing[key] = gid
        if existing:
            allowed = {(existing[pid,n],subject_ids[s]) for pid,n,s in options if (pid,n) in existing}
            cur.execute("SELECT group_id,subject_id FROM public.exam_options WHERE group_id=ANY(%s)", (list(existing.values()),))
            if set(cur.fetchall()) - allowed:
                raise ValueError('Состав существующей группы отличается от источника')
        create = [(pid,n,groups[pid,n]) for pid,n in sorted(groups.keys()-existing.keys())]
        if create:
            inserted = execute_values(cur, """INSERT INTO public.exam_groups(program_id,group_number,required_count)
                                          VALUES %s RETURNING id,program_id,group_number""", create, fetch=True)
            existing.update(((pid,n),gid) for gid,pid,n in inserted)
        payload = [(existing[pid,n],subject_ids[s],*scores) for (pid,n,s),scores in options.items()]
        execute_values(cur, """INSERT INTO public.exam_options(group_id,subject_id,min_score,min_score_budget,min_score_paid)
                               VALUES %s ON CONFLICT(group_id,subject_id) DO UPDATE SET
                               min_score=EXCLUDED.min_score,
                               min_score_budget=EXCLUDED.min_score_budget,
                               min_score_paid=EXCLUDED.min_score_paid
                               WHERE (exam_options.min_score,exam_options.min_score_budget,exam_options.min_score_paid)
                               IS DISTINCT FROM (EXCLUDED.min_score,EXCLUDED.min_score_budget,EXCLUDED.min_score_paid)""", payload)
        extra = [pid for pid, flag in flags.items() if flag is True]
        if extra:
            cur.execute("""UPDATE public.programs SET has_additional_exams=true
                           WHERE id=ANY(%s) AND has_additional_exams IS DISTINCT FROM true""", (extra,))
        cur.execute("""SELECT group_id,subject_id,min_score,min_score_budget,min_score_paid
                       FROM public.exam_options WHERE group_id=ANY(%s)""", (list(existing.values()),))
        actual = cur.fetchall()
        if len(actual)!=len(payload) or set(actual)!=set(payload):
            raise ValueError('Контрольная сверка экзаменов не прошла')
        return dict(programs=len(flags),groups=len(groups),options=len(options),additional=len(extra))


def project_file(name):
    for directory in (PROJECT, PROJECT / 'exams6'):
        path = directory / name
        if path.is_file():
            return path
    raise FileNotFoundError(f'Файл {name} не найден рядом с парсерами или в exams6')


def read_inventory(dsn, university_id):
    import psycopg2
    from psycopg2.extras import RealDictCursor

    with closing(psycopg2.connect(dsn, connect_timeout=15, sslmode='require')) as db:
        db.set_session(readonly=True)
        with db.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""SELECT id, university_id, url, code, catalog_year, name,
                                  program_name, form, institute
                           FROM public.programs WHERE university_id=%s ORDER BY id""",
                        (university_id,))
            return [dict(row) for row in cur.fetchall()]


def run(source, dry_run=True, argv=None):
    cli = argparse.ArgumentParser(description='Экзамены существующих программ')
    cli.add_argument('--exams',action='store_true',help=argparse.SUPPRESS)
    cli.add_argument('--write',action='store_true')
    cli.add_argument('--dry-run',action='store_true')
    cli.add_argument('--snapshot',type=Path,help='Использовать проверенную выгрузку вместо нового сбора')
    cli.add_argument('--out',type=Path)
    args = cli.parse_args(argv)
    if args.write and args.dry_run:
        cli.error('--write и --dry-run несовместимы')
    if args.write:
        dry_run = False
    if args.dry_run:
        dry_run = True
    from dotenv import load_dotenv
    load_dotenv(PROJECT / '.env')
    dsn = os.getenv('DATABASE_URL')
    uid = UNIVERSITIES[source]
    if args.snapshot:
        rows = json.loads(args.snapshot.read_text(encoding='utf-8-sig'))
    elif not dsn:
        if not dry_run:
            cli.error('Для записи укажите DATABASE_URL в .env или окружении')
        snapshot = project_file('exams.json')
        warnings.warn(f'DATABASE_URL отсутствует. Используется сохранённый снимок {snapshot}')
        rows = json.loads(snapshot.read_text(encoding='utf-8-sig'))
    else:
        import importlib.util
        script = project_file('parser_exams_dry_run.py')
        spec = importlib.util.spec_from_file_location('exam_catalog', script)
        collector = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(collector)
        inventory = read_inventory(dsn, uid)
        if not inventory:
            raise ValueError(f'В Neon нет программ для university_id={uid}')
        try:
            rows = collector.collect_live(inventory, uid)
        except collector.SourceUnavailable as exc:
            if not dry_run:
                raise ValueError(f'{exc} Для записи из проверенного снимка укажите --snapshot') from exc
            snapshot = project_file('exams.json')
            warnings.warn(f'{exc} Для DRY_RUN используется сохранённый снимок {snapshot}')
            rows = json.loads(snapshot.read_text(encoding='utf-8-sig'))
    selected, groups, options, flags, _, missing, blocked = build_plan(rows,uid)
    result = dict(total=len(selected),programs=len(flags),groups=len(groups),options=len(options),
                  score_coverage=dict(zip(MIN_FIELDS,(sum(s[i] is not None for s in options.values()) for i in range(3)))),
                  additional=sum(v is True for v in flags.values()), missing=missing,blocked=blocked)
    out = args.out or Path(f'{source}_exams_review.json')
    out.write_text(json.dumps(dict(summary=result,programs=selected),ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k not in ('missing','blocked')},ensure_ascii=False))
    if missing:
        warnings.warn(f'{len(missing)} программ требуют сверки или данных. Подробности в {out}')
    if blocked:
        warnings.warn(f'Обнаружено неоднозначное сопоставление: {blocked}')
    if not dry_run:
        if blocked:
            raise ValueError(f'Загрузка остановлена. Неоднозначные программы: {blocked}')
        if not dsn:
            cli.error('Укажите DATABASE_URL в .env')
        print(json.dumps(write_exams(rows,uid,dsn),ensure_ascii=False))


def dispatch(source, dry_run):
    if '--exams' not in sys.argv:
        return False
    try:
        run(source,dry_run)
    except (ValueError, OSError) as exc:
        print(f'Предупреждение: {exc}',file=sys.stderr)
        raise SystemExit(2)
    return True
