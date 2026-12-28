"""Классификация программ по описанию и коду направления."""

import argparse
import csv
import hashlib
import math
import os
import sys
from collections import Counter
from typing import NamedTuple

import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row
from sentence_transformers import SentenceTransformer

MODEL_NAME = "paraphrase-multilingual-MiniLM-L12-v2"


TEMPERATURE = 0.05
MIN_SECONDARY = 0.25  # Минимальная оценка дополнительной категории
MAX_CATEGORIES = 3
REVIEW_TOP1 = 0.50
REVIEW_MARGIN = 0.10
REVIEW_COSINE = 0.25

# Наличие служебных полей проверяем при подключении.
OPTIONAL_COLUMNS = ("status", "input_hash")

FIELDS = ("code", "name", "program_name", "institute")
REVIEW_FILE = "review.csv"
DRY_RUN_FILE = "dry_run.csv"

# Первые две цифры кода определяют группу для текста программы.
CODE_GROUPS = {
    "01": "Математика и механика",
    "02": "Компьютерные и информационные науки",
    "03": "Физика и астрономия",
    "04": "Химия и науки о материалах",
    "05": "Науки о Земле",
    "06": "Биологические науки",
    "07": "Архитектура и градостроительство",
    "08": "Строительство и ЖКХ",
    "09": "Информатика и вычислительная техника",
    "10": "Информационная безопасность",
    "11": "Электроника, радиотехника и системы связи",
    "12": "Фотоника, приборостроение, оптические и биотехнические системы и технологии",
    "13": "Электро- и теплоэнергетика",
    "14": "Ядерная энергетика и технологии",
    "15": "Машиностроение",
    "16": "Физико-технические науки и технологии",
    "17": "Оружие и системы вооружения",
    "18": "Химические технологии",
    "19": "Промышленная экология и биотехнологии",
    "20": "Техносферная безопасность и природообустройство",
    "21": "Прикладная геология, горное дело, нефтегазовое дело и геодезия",
    "22": "Технологии материалов",
    "23": "Транспортные машины и транспортно-технологические комплексы",
    "24": "Авиационная и ракетно-космическая техника",
    "25": "Аэронавигация и эксплуатация авиационной и ракетно-космической техники",
    "26": "Морская техника и средства освоения океана",
    "27": "Управление в технических системах",
    "28": "Нанотехнологии и наноматериалы",
    "29": "Химическая технология материалов современной энергетики",
    "31": "Здравоохранение и медицинские науки",
    "32": "Науки о здоровье и профилактическая медицина",
    "33": "Фармация",
    "34": "Сестринское дело",
    "35": "Сельское хозяйство, лесное дело, рыболовство и ветереринария",
    "36": "Ветеринария и зоотехния",
    "37": "Психологические науки",
    "38": "Экономика и управление",
    "39": "Социология и социальная работа",
    "40": "Юриспруденция",
    "41": "Политические науки и регионоведение",
    "42": "Средства массовой информации и библиотечно-информационная деятельность",
    "43": "Сервис и туризм",
    "44": "Образование и педагогика",
    "45": "Языкознание и литературоведение",
    "46": "История и археология",
    "47": "Философия, этика и религиоведение",
    "48": "Теология и религиозные служения",
    "49": "Физическая культура и спорт",
    "50": "Искусства и дизайн",
    "51": "Культура и организация досуговой деятельности",
    "52": "Музыкальное искусство",
    "53": "Музыкально-театральное искусство и словесное творчество",
    "54": "Изобразительное и прикладные виды искусств",
    "55": "Техническая эстетика и дизайн",
    "56": "Образование и педагогика (профессиональное обучение)",
    "57": "Сельское хозяйство (агрономия)",
    "58": "Востоковедение и африканистика",
}

# Допустимые категории по группам. Названия должны совпадать с categories.name.
CODE_CATEGORIES = {
    "01": ("Естественные науки", "IT"),
    "02": ("IT", "Естественные науки"),
    "03": ("Естественные науки",),
    "04": ("Естественные науки",),
    "05": ("Естественные науки",),
    "06": ("Естественные науки", "Медицина"),
    "07": ("Строительство и архитектура", "Искусство и дизайн"),
    "08": ("Строительство и архитектура",),
    "09": ("IT", "Инженерия", "Экономика"),
    "10": ("IT",),
    "11": ("Инженерия", "IT"),
    "12": ("Инженерия", "Медицина"),
    "13": ("Инженерия", "Естественные науки"),
    "14": ("Инженерия", "Естественные науки"),
    "15": ("Инженерия",),
    "16": ("Инженерия", "Естественные науки"),
    "17": ("Инженерия",),
    "18": ("Инженерия", "Естественные науки"),
    "19": ("Естественные науки", "Инженерия"),
    "20": ("Инженерия", "Естественные науки", "Строительство и архитектура"),
    "21": ("Естественные науки", "Инженерия"),
    "22": ("Инженерия", "Естественные науки"),
    "23": ("Инженерия",),
    "24": ("Инженерия",),
    "25": ("Инженерия", "IT"),
    "26": ("Инженерия",),
    "27": ("IT", "Инженерия"),
    "28": ("Инженерия", "Естественные науки"),
    "29": ("Инженерия", "Естественные науки"),
    "31": ("Медицина",),
    "32": ("Медицина",),
    "33": ("Медицина",),
    "34": ("Медицина",),
    "35": ("Естественные науки", "Медицина"),
    "36": ("Естественные науки", "Медицина"),
    "37": ("Социальные науки", "Гуманитарные"),
    "38": ("Экономика",),
    "39": ("Социальные науки", "Гуманитарные"),
    "40": ("Юриспруденция",),
    "41": ("Социальные науки", "Гуманитарные"),
    "42": ("Гуманитарные", "IT"),
    "43": ("Социальные науки", "Гуманитарные"),
    "44": ("Образование и педагогика",),
    "45": ("Гуманитарные", "Образование и педагогика"),
    "46": ("Гуманитарные",),
    "47": ("Гуманитарные",),
    "48": ("Гуманитарные",),
    "49": ("Образование и педагогика", "Естественные науки"),
    "50": ("Искусство и дизайн", "Гуманитарные"),
    "51": ("Гуманитарные", "Искусство и дизайн"),
    "52": ("Искусство и дизайн",),
    "53": ("Искусство и дизайн",),
    "54": ("Искусство и дизайн",),
    "55": ("Искусство и дизайн", "Инженерия"),
    "56": ("Образование и педагогика",),
    "57": ("Естественные науки", "Медицина"),
    "58": ("Гуманитарные",),
}

# confidence хранит оценку softmax до применения правил справочника.


class Result(NamedTuple):
    program: dict
    categories: list  # (category_id, name, confidence)
    status: str
    top: list         # (name, confidence) для отчёта


def program_text(p):
    group = CODE_GROUPS.get(str(p.get("code") or "").strip()[:2])
    parts = [f"Направление подготовки относится к группе «{group}»"] if group else []
    parts += [str(p[k]).strip() for k in FIELDS if p.get(k) is not None and str(p[k]).strip()]
    return ". ".join(parts)


def input_hash(p):
    raw = "|".join("" if p.get(k) is None else str(p[k]).strip() for k in FIELDS)
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def softmax(cos):
    top = max(cos)
    exps = [math.exp((c - top) / TEMPERATURE) for c in cos]
    total = sum(exps)
    return [e / total for e in exps]


def decide(cos, probs, top1_min=REVIEW_TOP1, margin_min=REVIEW_MARGIN, cosine_min=REVIEW_COSINE):
    """Возвращает индексы категорий и статус проверки."""
    order = sorted(range(len(probs)), key=lambda i: probs[i], reverse=True)
    best, second = order[0], order[1]
    chosen = [best] + [i for i in order[1:MAX_CATEGORIES] if probs[i] >= MIN_SECONDARY]
    ambiguous = (probs[best] < top1_min or probs[best] - probs[second] < margin_min
                 or cos[best] < cosine_min)
    return chosen, "needs_review" if ambiguous else "auto"


def hybrid(prefix, cos, probs, names, *, top1_min=REVIEW_TOP1):
    """Применяет ограничения по коду к результату модели.

    Если правило однозначно или исключает первую категорию модели,
    выбираем из допустимых категорий и возвращаем auto.
    В остальных случаях сохраняем результат decide().
    """
    chosen, status = decide(cos, probs, top1_min=top1_min)
    allowed = [n for n in CODE_CATEGORIES.get(prefix, ()) if n in names]
    if not allowed:
        return chosen, status
    if len(allowed) == 1:
        return [names.index(allowed[0])], "auto"
    if names[chosen[0]] in allowed:
        return chosen, status
    by_prob = sorted((i for i in range(len(names)) if names[i] in allowed),
                     key=lambda i: probs[i], reverse=True)
    return [i for i in by_prob if probs[i] >= MIN_SECONDARY][:MAX_CATEGORIES] or by_prob[:1], "auto"


def category_texts(categories):
    return [f"{name}. {description}" for _, name, description in categories]


def embed(model, texts):
    """Скалярное произведение нормированных векторов равно косинусной близости."""
    return model.encode(texts, batch_size=64, normalize_embeddings=True, convert_to_numpy=True)


def load_categories(cur):
    """Загружает категории и проверяет наличие описаний."""
    cur.execute("SELECT id, name, description FROM categories ORDER BY id")
    categories = [(r["id"], r["name"], (r["description"] or "").strip()) for r in cur.fetchall()]
    if not categories:
        sys.exit("Таблица categories пуста — сначала заполните справочник.")
    missing = [name for _, name, description in categories if not description]
    if missing:
        sys.exit(f"У категорий из базы не заполнено description: {missing}. "
                 "Модель сравнивает программу с описанием — заполните его в categories.")
    return categories


def classifier_columns(cur):
    """Возвращает доступные служебные поля program_categories."""
    cur.execute("""SELECT column_name FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'program_categories'
                     AND column_name = ANY(%s)""", (list(OPTIONAL_COLUMNS),))
    return {r["column_name"] for r in cur.fetchall()}


def load_programs(cur):
    """Загружает программы с учётом доступных служебных полей."""
    columns = classifier_columns(cur)
    extra = ""
    if "input_hash" in columns:
        extra += (", ARRAY (SELECT pc.input_hash FROM program_categories pc"
                  " WHERE pc.program_id = p.id) AS hashes")
    if "status" in columns:
        extra += (", EXISTS (SELECT 1 FROM program_categories pc"
                  " WHERE pc.program_id = p.id AND pc.status = 'manual') AS has_manual")
    cur.execute(f"""
        SELECT p.id, p.code, p.name, p.program_name, p.institute,
               EXISTS (SELECT 1 FROM program_categories pc
                       WHERE pc.program_id = p.id) AS classified{extra}
        FROM programs p
        ORDER BY p.id""")
    return cur.fetchall(), columns


def needs_classification(p, columns):
    """Проверяет, нужна ли классификация программы."""
    if not p["classified"]:
        return True
    return "input_hash" in columns and input_hash(p) not in (p["hashes"] or [])


def write_result(cur, r, columns):
    """Обновляет категории программы и удаляет устаревшие связи."""
    has_status, has_hash = "status" in columns, "input_hash" in columns
    extra_columns = (", status" if has_status else "") + (", input_hash" if has_hash else "")
    extra_update = (", status = EXCLUDED.status" if has_status else "") \
        + (", input_hash = EXCLUDED.input_hash" if has_hash else "")
    tail = ([r.status] if has_status else []) + ([input_hash(r.program)] if has_hash else [])
    for category_id, _, confidence in r.categories:
        cur.execute(f"""
            INSERT INTO program_categories
                (program_id, category_id, confidence, classified_at{extra_columns})
            VALUES (%s, %s, %s, now(){", %s" * len(tail)})
            ON CONFLICT (program_id, category_id) DO UPDATE
            SET confidence = EXCLUDED.confidence,
                classified_at = now(){extra_update}
        """, [r.program["id"], category_id, round(confidence, 4), *tail])
    keep_manual = " AND status <> 'manual'" if has_status else ""
    cur.execute(f"""
        DELETE FROM program_categories
        WHERE program_id = %s AND NOT (category_id = ANY(%s)){keep_manual}
    """, (r.program["id"], [category_id for category_id, _, _ in r.categories]))


def classify_all(conn, model, dry_run=False, force=False):
    """Возвращает результаты классификации и число пропущенных программ."""
    with conn.cursor(row_factory=dict_row) as cur:
        categories = load_categories(cur)
        cat_matrix = embed(model, category_texts(categories))
        programs, columns = load_programs(cur)

        todo = [p for p in programs if force or needs_classification(p, columns)]
        skipped = len(programs) - len(todo)

        results = []
        if not todo:
            return results, skipped

        sim = embed(model, [program_text(p) for p in todo]) @ cat_matrix.T
        names = [name for _, name, _ in categories]
        for p, cos in zip(todo, sim.tolist()):
            probs = softmax(cos)
            chosen, status = hybrid(str(p["code"] or "").strip()[:2], cos, probs, names)
            # В отчёт попадают категории после применения правил.
            top = [(names[i], probs[i]) for i in
                   sorted(chosen, key=lambda i: probs[i], reverse=True)[:MAX_CATEGORIES]]
            results.append(Result(
                p,
                [(categories[i][0], categories[i][1], probs[i]) for i in chosen],
                status,
                top,
            ))

        if not dry_run:
            with conn.transaction():
                for r in results:
                    if not r.program.get("has_manual"):
                        write_result(cur, r, columns)
    return results, skipped


CSV_HEADER = ["program_id", "code", "name", "program_name", "institute", "status",
              "category_1", "confidence_1", "category_2", "confidence_2", "category_3", "confidence_3"]


def write_csv(path, results):
    # BOM для Excel
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(CSV_HEADER)
        for r in results:
            p = r.program
            top = [x for name, confidence in r.top for x in (name, round(confidence, 3))]
            writer.writerow([p[k] for k in ("id", "code", "name", "program_name", "institute")]
                            + [r.status] + top + [None] * (2 * MAX_CATEGORIES - len(top)))


def report(results, skipped, dry_run):
    if not results:
        print(f"Нечего классифицировать: новых программ нет ({skipped} уже классифицировано).")
        if dry_run:
            print("dry_run.csv не создаётся — смотреть результат по всем программам: "
                  "py classify_programs.py --dry-run --force")
        return
    counts = Counter(r.categories[0][1] for r in results)
    review = sum(r.status == "needs_review" for r in results)
    manual = sum(bool(r.program.get("has_manual")) for r in results)
    print(f"Обработано программ: {len(results)}, без изменений: {skipped}")
    print(f"На ручную проверку: {review}, пропущено после ручной правки: {manual}")
    for name, n in counts.most_common():
        print(f"  {name}: {n}")
    if dry_run:
        write_csv(DRY_RUN_FILE, results)
        print(f"Результат: {DRY_RUN_FILE}, в базу ничего не записано")
    elif review:
        write_csv(REVIEW_FILE, [r for r in results if r.status == "needs_review"])
        print(f"На ручную проверку: {REVIEW_FILE}")


def database_url():
    """Читает DATABASE_URL из окружения или .env."""
    load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
    return os.environ.get("DATABASE_URL")


def main():
    parser = argparse.ArgumentParser(description="Классификация новых и изменённых программ")
    parser.add_argument("--dry-run", action="store_true",
                        help=f"результат в {DRY_RUN_FILE}, в базу не писать")
    parser.add_argument("--force", action="store_true",
                        help="пересчитать все программы, а не только новые и изменённые")
    args = parser.parse_args()

    url = database_url()
    if not url:
        sys.exit("Задайте DATABASE_URL — строку подключения из панели Neon.")

    model = SentenceTransformer(MODEL_NAME)
    # Отключаем подготовленные запросы для PgBouncer.
    with psycopg.connect(url, prepare_threshold=None) as conn:
        if args.dry_run:
            conn.read_only = True
        results, skipped = classify_all(conn, model, dry_run=args.dry_run, force=args.force)
    report(results, skipped, args.dry_run)


if __name__ == "__main__":
    main()
