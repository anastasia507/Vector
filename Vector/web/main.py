"""Вектор. Запуск из каталога проекта: python main.py"""
import os
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Literal

import psycopg
import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout

load_dotenv(Path(__file__).with_name(".env"), interpolate=False)


@asynccontextmanager
async def lifespan(app):
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError("Укажи DATABASE_URL в .env рядом с main.py")
    with ConnectionPool(url, check=ConnectionPool.check_connection, min_size=0, max_size=4, timeout=12, open=False,
                        kwargs={"row_factory": dict_row, "connect_timeout": 8}) as pool:
        app.state.pool = pool
        try:
            import json
            report = coverage()
            print(json.dumps(report, ensure_ascii=False, indent=2))
        except HTTPException:
            print("Не удалось собрать статистику Neon. Проверьте схему и соединение.")
        yield


app = FastAPI(title="Вектор", version="4.5", lifespan=lifespan)


@contextmanager
def connection():
    try:
        with app.state.pool.connection() as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            db.execute("SET LOCAL search_path TO public")
            yield db
    except (psycopg.Error, PoolTimeout) as exc:
        print("Ошибка PostgreSQL:", type(exc).__name__, getattr(exc, "sqlstate", None))
        raise HTTPException(503, "Проверь подключение к Neon, схему и права чтения.") from None


from fastapi.responses import FileResponse


@app.get("/", include_in_schema=False)
def homepage():
    return FileResponse(Path(__file__).with_name("index.html"))



FORM_SQL = """CASE translate(btrim(form), 'АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ', 'абвгдеёжзийклмнопрстуфхцчшщъыьэюя')
    WHEN 'очная' THEN 'Очная'
    WHEN 'очно-заочная' THEN 'Очно-заочная'
    WHEN 'заочная' THEN 'Заочная'
    WHEN 'заочная с дт' THEN 'Заочная с ДТ'
    ELSE nullif(btrim(form), '')
END"""


@app.get("/api/filters")
def filters():
    with connection() as db:
        return {
            "directions": db.execute("""
                SELECT btrim(code) AS code, mode() WITHIN GROUP (ORDER BY btrim(name)) AS name
                FROM programs WHERE nullif(btrim(code),'') IS NOT NULL
                GROUP BY btrim(code) ORDER BY 2,1
            """).fetchall(),
            "profiles": db.execute("""
                SELECT DISTINCT btrim(code) AS code, btrim(program_name) AS profile
                FROM programs WHERE nullif(btrim(program_name),'') IS NOT NULL ORDER BY 2
            """).fetchall(),
            "forms": [r["form"] for r in db.execute(f"SELECT DISTINCT {FORM_SQL} AS form FROM programs WHERE nullif(btrim(form), '') IS NOT NULL ORDER BY 1")],
            "levels": [r["education_level"] for r in db.execute("SELECT DISTINCT education_level FROM programs WHERE education_level IS NOT NULL AND education_level <> '' ORDER BY education_level")],
            "tagged": db.execute("SELECT COUNT(DISTINCT program_id) AS n FROM program_categories").fetchone()["n"]
        }



@app.get("/api/universities")
def universities(city: str = ""):
    city = city.strip()
    condition = "WHERE u.city = %s" if city else ""
    with connection() as db:
        rows = db.execute(f"""
            SELECT u.*, COUNT(p.id) AS program_count
            FROM universities u LEFT JOIN programs p ON p.university_id = u.id
            {condition}
            GROUP BY u.id ORDER BY program_count DESC, u.id
        """, (city,) if city else ()).fetchall()
    return dict(source="Neon", university_count=len(rows),
                program_count=sum(r["program_count"] for r in rows), items=rows)


SELECT = f"""
 SELECT p.id, p.code, p.name, p.program_name, p.university_id,
        u.name AS university, u.city, p.institute, p.form, p.education_level,
        p.price, p.budget_places, p.paid_places, p.catalog_year,
        p.passing_score, p.passing_score_paid, p.price_flag, p.score_flag, p.url, p.updated_at
 FROM (
    SELECT id, code, name, program_name, university_id, institute, {FORM_SQL} AS form, education_level,
           budget_places, paid_places, catalog_year, url, updated_at,
           CASE WHEN price BETWEEN 10000 AND 2000000 THEN price END AS price,
           CASE WHEN passing_score >= 100 THEN passing_score END AS passing_score,
           price IS NOT NULL AND price NOT BETWEEN 10000 AND 2000000 AS price_flag,
           passing_score IS NOT NULL AND passing_score < 100 AS score_flag,
           passing_score_paid
    FROM programs
 ) p JOIN universities u ON u.id = p.university_id
"""
ORDER = {"name": "p.name", "price": "p.price", "score": "p.passing_score",
         "budget": "p.budget_places"}


@app.get("/api/programs")
def programs(q: str = "", city: str = "", university_id: int | None = None,
             dvi: Literal["", "yes", "no", "unknown"] = "",
             direction: str = "", profile: str = "",
             form: str = "", education_level: str = "", category_id: int | None = None,
             max_price: int | None = Query(None, ge=0),
             max_score: int | None = Query(None, ge=0), budget_only: bool = False,
             sort: Literal["name", "price", "score", "budget"] = "name",
             desc: bool = False, limit: int = Query(30, ge=1, le=100),
             offset: int = Query(0, ge=0),
             ids: str | None = Query(None, max_length=24000, pattern=r"^[0-9]{1,10}(,[0-9]{1,10})*$")):
    filters, args = [], []
    if ids is not None:
        filters.append("p.id = ANY(%s::bigint[])")
        args.append([int(i) for i in ids.split(",")])
    if profile.strip():
        filters.append("btrim(p.program_name) ILIKE %s ESCAPE '!'")
        args.append("%" + profile.strip().replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%")
    if q.strip():
        
        term = q.strip().replace("!", "!!").replace("%", "!%").replace("_", "!_")
        filters.append("concat_ws(' ', p.code, p.name, p.program_name, u.name) ILIKE %s ESCAPE '!'")
        args.append("%" + term + "%")
    for clause, value in [
        ("btrim(p.code) = %s", direction.strip()), ("u.city = %s", city.strip()), ("p.university_id = %s", university_id),
        ("p.form = %s", {"очная":"Очная", "очно-заочная":"Очно-заочная", "заочная":"Заочная", "заочная с дт":"Заочная с ДТ"}.get(form.strip().casefold(), form.strip())), ("p.education_level = %s", education_level.strip()),
        ("p.price <= %s", max_price), ("p.passing_score <= %s", max_score),
        ("EXISTS (SELECT 1 FROM program_categories pc WHERE pc.program_id=p.id AND pc.category_id=%s)", category_id)
    ]:
        if value is not None and value != "":
            filters.append(clause)
            args.append(value)
    if budget_only:
        filters.append("p.budget_places > 0")
    where = " WHERE " + " AND ".join(filters) if filters else ""
    order = ORDER[sort] + (" DESC" if desc else " ASC") + " NULLS LAST, p.id"
    with connection() as db:
        if dvi:
            data, subjects, programs_info = exam_data(db)
            kinds = {s["id"]: s["kind"] for s in subjects}
            selected_ids = [p["id"] for p in programs_info
                            if exam_status(data[p["id"]].values(), kinds, p["extra"]) == dvi]
            where += (" AND " if where else " WHERE ") + "p.id = ANY(%s::bigint[])"
            args.append(selected_ids)
        total = db.execute("SELECT COUNT(*) AS n FROM (" + SELECT + where + ") t", args).fetchone()["n"]
        items = db.execute(SELECT + where + " ORDER BY " + order + " LIMIT %s OFFSET %s",
                           [*args, limit, offset]).fetchall()
    return dict(total=total, limit=limit, offset=offset, items=items)


@app.get("/api/programs/{program_id}")
def detail(program_id: int):
    with connection() as db:
        def rows(sql):
            return db.execute(sql, (program_id,)).fetchall()

        matches = rows(SELECT + " WHERE p.id=%s")
        if not matches:
            raise HTTPException(404, "Программа не найдена")
        result = matches[0]
        result["history"] = rows("""
            SELECT year, CASE WHEN passing_score >= 100 THEN passing_score END AS passing_score, passing_score_paid, average_score
            FROM program_statistics WHERE program_id=%s ORDER BY year
        """)
        result["categories"] = rows("""
            SELECT c.id, c.name FROM categories c
            JOIN program_categories pc ON pc.category_id=c.id
            WHERE pc.program_id=%s ORDER BY c.name
        """)
        groups = {}
        for r in rows("""
            SELECT g.id, g.group_number, g.required_count, s.id AS subject_id, s.name, s.exam_type, o.min_score
            FROM exam_groups g LEFT JOIN exam_options o ON o.group_id=g.id
            LEFT JOIN subjects s ON s.id=o.subject_id
            WHERE g.program_id=%s ORDER BY g.group_number, s.name
        """):
            group = groups.setdefault(r["id"], dict(number=r["group_number"],
                                      required_count=r["required_count"], options=[]))
            if r["subject_id"] is not None:
                group["options"].append(dict(subject_id=r["subject_id"], name=r["name"],
                                             kind=exam_kind(r), min_score=r["min_score"]))
        result["exam_groups"] = list(groups.values())
        return result


@app.get("/api/categories")
def categories():
    with connection() as db:
        return db.execute("SELECT id, name, description FROM categories ORDER BY name").fetchall()



def exam_kind(row):
    if row["exam_type"] == "EGE" and row["name"].strip().casefold() in {
        "основы безопасности жизнедеятельности", "физическая культура"
    }:
        return "REVIEW"
    return row["exam_type"]


def load_subjects(db):
    rows = db.execute("SELECT id, name, exam_type FROM subjects ORDER BY id").fetchall()
    return [dict(row, kind=exam_kind(row)) for row in rows]


@app.get("/api/subjects")
def subjects():
    with connection() as db:
        return load_subjects(db)


from itertools import combinations
from collections import defaultdict
from pydantic import BaseModel, Field, StrictInt
from typing import Annotated


class Results(BaseModel):
    scores: dict[int, Annotated[StrictInt, Field(ge=0, le=100)]]


def evaluate(groups, scores):
    if not groups:
        return None
    states = {frozenset(): True}
    for group in groups:
        n = group["required_count"]
        options = group["options"]
        if not n or n < 1 or n > len(options):
            return None
        eligible = [s for s, low in options.items()
                    if s in scores and scores[s] > 0 and (low is None or scores[s] >= low)]
        following = {}
        for used, known in states.items():
            for choice in combinations([s for s in eligible if s not in used], n):
                key = used.union(choice)
                following[key] = following.get(key, False) or (known and all(options[s] is not None for s in choice))
        states = following
    if not states:
        return {"status": "missing"}
    best = max(states, key=lambda ids: (states[ids], sum(scores[s] for s in ids)))
    return {"status": "ok" if states[best] else "unknown",
            "total": sum(scores[s] for s in best), "subjects": sorted(best)}


def requirements(db):
    data = defaultdict(dict)
    for r in db.execute("""
        SELECT g.program_id, g.id, g.required_count, o.subject_id, o.min_score
        FROM exam_groups g LEFT JOIN exam_options o ON o.group_id=g.id
        ORDER BY g.program_id, g.group_number
    """):
        group = data[r["program_id"]].setdefault(r["id"], dict(required_count=r["required_count"], options={}))
        if r["subject_id"] is not None:
            group["options"][r["subject_id"]] = r["min_score"]
    return data


def exam_data(db):
    programs_info = db.execute("""
        SELECT id, education_level, to_jsonb(p)->>'has_additional_exams' AS extra
        FROM programs p
    """).fetchall()
    return requirements(db), load_subjects(db), programs_info


def exam_status(groups, kinds, extra):
    if extra == "true":
        return "yes"
    uncertain = not groups
    for g in groups:
        types = [kinds.get(i) for i in g["options"]]
        n = g["required_count"]
        if not n or n < 1 or n > len(types):
            uncertain = True
        elif len(types) - types.count("DVI") < n:
            return "yes"
        elif types.count("EGE") < n:
            uncertain = True
    return "unknown" if uncertain else "no"


LANGUAGES = {"английский язык", "испанский язык", "китайский язык",
             "немецкий язык", "французский язык"}


def language_match(groups, scores, generic, languages):
    direct = evaluate(groups, scores)
    if not direct or direct["status"] != "missing" or generic is None:
        return direct
    if not any(generic in g["options"] for g in groups):
        return direct
    candidates = []
    for sid in sorted(languages.intersection(scores)):
        expanded = []
        for g in groups:
            opts = g["options"].copy()
            if generic in opts:
                minimum = opts.pop(generic)
                opts.setdefault(sid, minimum)
            expanded.append(dict(required_count=g["required_count"], options=opts))
        result = evaluate(expanded, scores)
        if result and result["status"] != "missing":
            result["language_check"] = sid
            candidates.append(result)
    return max(candidates, key=lambda x: (x["status"] == "ok", x["total"]), default=direct)


@app.post("/api/match")
def match(payload: Results):
    with connection() as db:
        data, subjects, programs_info = exam_data(db)
    kinds = {s["id"]: s["kind"] for s in subjects}
    names = {s["name"].strip().casefold(): s["id"] for s in subjects if s["kind"] == "EGE"}
    generic = names.get("иностранный язык")
    languages = {names[n] for n in LANGUAGES if n in names}
    scores = {k: v for k, v in payload.scores.items() if kinds.get(k) == "EGE" and k != generic}
    result = {}
    for p in programs_info:
        level = (p["education_level"] or "").lower()
        if 'магистр' in level or 'магистрат' in level or 'аспирант' in level:
            continue
        groups = list(data[p["id"]].values())
        selected = language_match(groups, scores, generic, languages)
        if selected:
            selected["dvi"] = exam_status(groups, kinds, p["extra"])
            selected["extra"] = selected["dvi"] != "no"
            result[p["id"]] = selected
    return result


@app.get("/api/coverage")
def coverage():
    with connection() as db:
        totals = db.execute("""
            SELECT count(*) AS programs, count(education_level) AS levels,
                   count(DISTINCT id) FILTER (WHERE EXISTS
                   (SELECT 1 FROM program_categories pc WHERE pc.program_id=p.id)) AS tagged,
                   count(*) FILTER (WHERE passing_score < 100) AS low_scores
            FROM programs p
        """).fetchone()
        totals["categories"] = db.execute("""
            SELECT c.name, count(DISTINCT pc.program_id) AS programs
            FROM categories c LEFT JOIN program_categories pc ON c.id=pc.category_id
            GROUP BY c.id,c.name ORDER BY programs DESC
        """).fetchall()
        groups = requirements(db)
        totals["with_groups"] = len(groups)
        totals["with_options"] = sum(all(g["required_count"] and 0 < g["required_count"] <= len(g["options"])
                                        for g in gs.values()) for gs in groups.values())
        totals["unknown_minima"] = sum(any(None in g["options"].values() for g in gs.values())
                                          for gs in groups.values())
        return totals


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)
