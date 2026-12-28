import argparse
import csv
import os
from dotenv import load_dotenv
import json
import logging
import re
import hashlib
from pathlib import Path

import psycopg2


BASE_DIR = Path(__file__).resolve().parent

DIRECTIONS_FILE = BASE_DIR / "directions_data.json"
PLACES_FILE = BASE_DIR / "places.json"
BALLS_FILE = BASE_DIR / "vlgu_balls_raw.csv"

DRY_RUN = True
CATALOG_YEAR = 2026

UNIVERSITY_NAME = "Владимирский государственный университет"
UNIVERSITY_CITY = "Владимир"
UNIVERSITY_URL = "https://prkom.vlsu.ru/"

load_dotenv(BASE_DIR / ".env")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)


def normalize(value):
    value = str(value or "").lower().replace("ё", "е")
    value = re.sub(r"\([^)]*\)", "", value)
    value = re.sub(r"[^а-яa-z0-9]+", " ", value)
    return " ".join(value.split())


def to_int(value):
    value = str(value or "").strip()
    value = value.replace(",", ".").replace(" ", "")
    if not value or value == "-":
        return None
    try:
        number = float(value)
    except (ValueError, TypeError):
        return None
    if not number.is_integer():
        return None
    return int(number)


def to_price(value):
    if value is None:
        return None
    value = str(value).strip()
    value = value.replace("\xa0", "").replace(" ", "")
    value = value.replace(",", ".")
    if not value or value == "-":
        return None
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def normalize_form(value):
    value = normalize(value)
    if "очно заоч" in value:
        return "Очно-заочная"
    if "заоч" in value and "с дт" in value:
        return "Заочная с ДТ"
    if "заоч" in value:
        return "Заочная"
    if "очн" in value:
        return "Очная"
    return value


def degree_from_code(code):
    code = str(code or "").strip()
    if re.match(r"^\d{2}\.02\.", code):
        return "СПО"
    if re.match(r"^\d{2}\.03\.", code):
        return "Бакалавриат"
    if re.match(r"^\d{2}\.04\.", code):
        return "Магистратура"
    if re.match(r"^\d{2}\.05\.", code):
        return "Специалитет"
    return None


def load_json(path):
    if not path.exists():
        raise FileNotFoundError(f"Файл не найден: {path}")
    with open(path, "r", encoding="utf-8") as file:
        return json.load(file)


def load_directions():
    source = load_json(DIRECTIONS_FILE)
    result = []
    for institute in source.get("data", []):
        institute_name = institute.get("name")
        for direction in institute.get("directions", []):
            code = str(direction.get("code") or "").strip()
            if not code:
                continue
            result.append({
                "code": code,
                "name": direction.get("title"),
                "program_name": direction.get("profile"),
                "institute": institute_name,
                "external_id": str(direction.get("external_id") or "").strip(),
                "exams": direction.get("exams"),
                "professions": direction.get("professions"),
                "skills": direction.get("skills"),
                "disciplines": direction.get("disciplines")
            })
    return result


def load_places():
    source = load_json(PLACES_FILE)
    result = {}
    for item in source.get("Data", []):
        external_id = str(item.get("ExternalId") or "").strip()
        if external_id:
            result[external_id] = item
    return result


def get_place_data(place, form_name):
    target_form = normalize_form(form_name)
    for education_form in place.get("EducationForms", []):
        source_form = education_form.get("Name")
        if normalize_form(source_form) != target_form:
            continue
        budget = 0
        paid = 0
        price = None
        alien_price = None
        for item in education_form.get("Places", []):
            funding = normalize(item.get("FinSource"))
            count = to_int(item.get("Count")) or 0
            if "бюджет" in funding:
                budget += count
            elif "плат" in funding or "договор" in funding:
                paid += count
                current_price = to_price(item.get("Price"))
                current_alien_price = to_price(item.get("AlienPrice"))
                if current_price is not None and current_price > 0:
                    price = current_price
                if current_alien_price is not None and current_alien_price > 0:
                    alien_price = current_alien_price
        return {
            "form": source_form,
            "term": education_form.get("Term"),
            "budget_places": budget or None,
            "paid_places": paid or None,
            "price": price,
            "alien_price": alien_price
        }
    return None


def detect_form_and_funding(section_text):
    if "форма обучения" not in section_text:
        return None, None
    if "очно заоч" in section_text:
        form = "Очно-заочная"
    elif "заоч" in section_text:
        form = "Заочная"
    else:
        form = "Очная"
    if "федерального бюджета" in section_text:
        funding = "Бюджет"
    elif "договорам" in section_text or "оплатой стоимости" in section_text:
        funding = "Платное"
    else:
        funding = None
    return form, funding


def parse_balls():
    if not BALLS_FILE.exists():
        raise FileNotFoundError(f"Файл не найден: {BALLS_FILE}")
    with open(BALLS_FILE, "r", encoding="utf-8-sig", newline="") as file:
        rows = list(csv.reader(file))
    results = []
    current_form = None
    current_funding = None
    current_degree = None
    current_code = None
    current_name = None

    for raw_row in rows:
        row = list(raw_row) + [""] * max(0, 7 - len(raw_row))
        page, col1, col2, col3, places, score, average = [
            str(value).strip() for value in row[:7]
        ]
        section_text = normalize(" ".join([col1, col2, col3]))

        detected_form, detected_funding = detect_form_and_funding(section_text)
        if detected_form:
            current_form = detected_form
            current_funding = detected_funding
            current_degree = None
            current_code = None
            current_name = None
            continue

        if "набор 2025" in section_text:
            current_code = None
            current_name = None
            continue

        metadata = col1 or col2
        metadata_norm = normalize(metadata)

        if "бакалавриат" in metadata_norm and "специалитет" not in metadata_norm:
            current_degree = "Бакалавриат"
            current_code = None
            current_name = None
            continue
        if "магистратура" in metadata_norm:
            current_degree = "Магистратура"
            current_code = None
            current_name = None
            continue
        if "специалитет" in metadata_norm and "бакалавриат" not in metadata_norm:
            current_degree = "Специалитет"
            current_code = None
            current_name = None
            continue
        if "бакалавриат" in metadata_norm and "специалитет" in metadata_norm:
            current_degree = None
            current_code = None
            current_name = None
            continue
        if "отделение среднего профессионального" in metadata_norm:
            current_degree = "СПО"
            current_code = None
            current_name = None
            continue

        if (col1 and not re.fullmatch(r"\d{2}\.\d{2}\.\d{2}", col1)
                and not col2 and not col3 and not places and not score):
            if col1.isupper():
                current_code = None
                current_name = None
            continue

        if re.fullmatch(r"\d{2}\.\d{2}\.\d{2}", col1):
            current_code = col1
            current_name = col2 or None
            profile = col3 or None
        elif not col1 and current_code and (col2 or col3) and to_int(score) is not None:
            profile = col3 or col2
        else:
            continue

        if not current_form or not current_funding or not current_code:
            continue

        degree = degree_from_code(current_code)
        if degree == "СПО":
            continue

        passing_score = to_int(score)
        if passing_score is None or not profile:
            continue

        results.append({
            "code": current_code,
            "name": current_name,
            "profile": profile,
            "form": current_form,
            "funding": current_funding,
            "degree": degree,
            "passing_score": passing_score,
            "average_score": to_price(average),
            "enrolled": to_int(places),
            "page": to_int(page)
        })

    unique = {}
    for item in results:
        key = (
            item["code"], normalize(item["profile"]), item["form"],
            item["funding"], item["degree"], item["passing_score"], item["page"]
        )
        unique[key] = item
    return list(unique.values())


def make_record_key(direction, form):
    parts = [
        direction.get("code") or "",
        normalize(direction.get("name")),
        normalize(direction.get("program_name")),
        normalize(direction.get("institute")),
        normalize_form(form),
        str(CATALOG_YEAR)
    ]
    raw_key = "|".join(parts)
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def match_ball(direction, form, funding, balls):
    code = direction.get("code")
    profile = normalize(direction.get("program_name"))
    degree = degree_from_code(code)
    target_form = normalize_form(form)
    if not code or not profile or not degree:
        return None
    candidates = [
        item for item in balls
        if item.get("code") == code
        and normalize_form(item.get("form")) == target_form
        and item.get("funding") == funding
        and item.get("degree") == degree
    ]
    exact = [item for item in candidates if normalize(item.get("profile")) == profile]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        scores = {item.get("passing_score") for item in exact}
        if len(scores) == 1:
            return exact[0]
    return None


def build_programs(directions, places, balls):
    result = []
    profiles_by_external_id = {}
    for direction in directions:
        external_id = direction.get("external_id")
        if not external_id:
            continue
        profile = normalize(direction.get("program_name"))
        if profile:
            profiles_by_external_id.setdefault(external_id, set()).add(profile)

    for direction in directions:
        external_id = direction.get("external_id")
        place = places.get(external_id)
        if not place:
            logging.warning("Нет данных о местах: %s %s", direction.get("code"), direction.get("name"))
            continue

        profiles_count = len(profiles_by_external_id.get(external_id, set()))
        places_scope = "Общие для направления" if profiles_count > 1 else "Для программы"

        for education_form in place.get("EducationForms", []):
            form_name = education_form.get("Name")
            place_data = get_place_data(place, form_name)
            if not place_data:
                continue

            budget_ball = match_ball(direction, form_name, "Бюджет", balls)
            paid_ball = match_ball(direction, form_name, "Платное", balls)

            anchor = (
                f"{direction.get('code')}-"
                f"{normalize_form(form_name)}-"
                f"{(direction.get('program_name') or '')[:30]}"
            )
            unique_url = f"{UNIVERSITY_URL}direction.html#{anchor}"

            result.append({
                "record_key": make_record_key(direction, form_name),
                "university": UNIVERSITY_NAME,
                "city": UNIVERSITY_CITY,
                "source_url": UNIVERSITY_URL,
                "code": direction.get("code"),
                "name": direction.get("name"),
                "program_name": direction.get("program_name"),
                "institute": direction.get("institute"),
                "form": form_name,
                "catalog_year": CATALOG_YEAR,
                "term": place_data.get("term"),
                "price": place_data.get("price"),
                "alien_price": place_data.get("alien_price"),
                "budget_places": place_data.get("budget_places"),
                "paid_places": place_data.get("paid_places"),
                "places_scope": places_scope,
                "passing_score": budget_ball.get("passing_score") if budget_ball else None,
                "passing_score_paid": paid_ball.get("passing_score") if paid_ball else None,
                "external_id": external_id,
                "url": unique_url
            })
    return result


def save_to_database(programs):
    if DRY_RUN:
        logging.info("DRY_RUN=True: запись в базу данных отключена")
        return

    dsn = os.getenv("DATABASE_URL")
    if not dsn:
        raise ValueError("Укажите DATABASE_URL в .env")
    connection = psycopg2.connect(dsn, connect_timeout=15)
    try:
        with connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """INSERT INTO universities (name, city, has_dormitory, has_military_dept, source_url)
                       VALUES (%s, %s, %s, %s, %s)
                       ON CONFLICT (source_url) DO UPDATE SET name = EXCLUDED.name
                       RETURNING id""",
                    (UNIVERSITY_NAME, UNIVERSITY_CITY, None, None, UNIVERSITY_URL)
                )
                university_id = cursor.fetchone()[0]
                logging.info("Вуз добавлен/найден с id=%s", university_id)

                for program in programs:
                    cursor.execute(
                        """INSERT INTO programs (
                               university_id, code, name, program_name, institute,
                               form, catalog_year, price, budget_places, paid_places,
                               passing_score, passing_score_paid, url
                           )
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                           ON CONFLICT (url) DO UPDATE SET
                               code = COALESCE(EXCLUDED.code, programs.code),
                               name = COALESCE(EXCLUDED.name, programs.name),
                               program_name = COALESCE(EXCLUDED.program_name, programs.program_name),
                               institute = COALESCE(EXCLUDED.institute, programs.institute),
                               form = COALESCE(EXCLUDED.form, programs.form),
                               catalog_year = COALESCE(EXCLUDED.catalog_year, programs.catalog_year),
                               price = COALESCE(EXCLUDED.price, programs.price),
                               budget_places = COALESCE(EXCLUDED.budget_places, programs.budget_places),
                               paid_places = COALESCE(EXCLUDED.paid_places, programs.paid_places),
                               passing_score = COALESCE(EXCLUDED.passing_score, programs.passing_score),
                               passing_score_paid = COALESCE(EXCLUDED.passing_score_paid, programs.passing_score_paid),
                               updated_at = now()
                           WHERE programs.university_id = EXCLUDED.university_id
                        """,
                        (
                            university_id,
                            program.get("code"),
                            program.get("name"),
                            program.get("program_name"),
                            program.get("institute"),
                            program.get("form"),
                            program.get("catalog_year"),
                            program.get("price"),
                            program.get("budget_places"),
                            program.get("paid_places"),
                            program.get("passing_score"),
                            program.get("passing_score_paid"),
                            program.get("url"),
                        )
                    )
                    if cursor.rowcount != 1:
                        raise ValueError("URL программы принадлежит другому вузу")
        logging.info("Данные ВлГУ записаны в PostgreSQL")
    finally:
        connection.close()


def validate_results(programs):
    keys = [p.get("record_key") for p in programs]
    duplicates = {key for key in keys if keys.count(key) > 1}
    print("\n" + "=" * 50)
    print("ПРОВЕРКА РЕЗУЛЬТАТОВ")
    print("=" * 50)
    print("Всего программ:", len(programs))
    print("Уникальных ключей:", len(set(keys)))
    print("Дублирующихся ключей:", len(duplicates))
    if duplicates:
        print("\nДУБЛИ:")
        for key in duplicates:
            print(key)
    if len(keys) == len(set(keys)) and keys:
        print("\nПРОВЕРКА ПРОЙДЕНА")
    else:
        print("\nЕСТЬ ПРОБЛЕМЫ С КЛЮЧАМИ")


def main():
    logging.info("Запуск парсера ВлГУ")
    directions = load_directions()
    places = load_places()
    balls = parse_balls()

    logging.info("Направлений: %s", len(directions))
    logging.info("Записей с местами: %s", len(places))
    logging.info("Записей с проходными баллами: %s", len(balls))

    programs = build_programs(directions, places, balls)
    validate_results(programs)

    budget_count = sum(1 for p in programs if p.get("passing_score") is not None)
    paid_count = sum(1 for p in programs if p.get("passing_score_paid") is not None)

    logging.info("Итоговых программ: %s", len(programs))
    logging.info("С бюджетным проходным баллом: %s", budget_count)
    logging.info("С платным проходным баллом: %s", paid_count)

    if not DRY_RUN:
        keys = [p.get("record_key") for p in programs]
        urls = [p.get("url") for p in programs]
        if not programs or not all(keys) or not all(urls) or len(set(keys)) != len(keys) or len(set(urls)) != len(urls):
            raise ValueError("Пустые или повторяющиеся ключи: запись отменена")
        logging.warning("ВлГУ: импорт локальных файлов, не обновление с сайта")
    save_to_database(programs)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Импорт локальных данных ВлГУ")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", dest="dry_run", action="store_false",
                      help="Записать данные в Neon")
    mode.add_argument("--dry-run", dest="dry_run", action="store_true",
                      help="Только проверка")
    parser.set_defaults(dry_run=DRY_RUN)
    args = parser.parse_args()
    DRY_RUN = args.dry_run
    main()