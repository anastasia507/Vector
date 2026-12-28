from existing_neon import configure, preview, save_existing
import re
import requests
from io import BytesIO
from collections import defaultdict, Counter
from difflib import SequenceMatcher
import psycopg2
import logging

UNIVERSITY_NAME = "Санкт-Петербургский государственный университет"
CITY = "Санкт-Петербург"
CATALOG_YEAR = 2026

DRY_RUN = True


PDF_URLS = {
    "catalog": (
        "https://abiturient.spbu.ru/medialibrary/ru/2026/bac/"
        "bak_spec_prog_VI_2026.pdf"
    ),
    "results": {
        2022: "https://abiturient.spbu.ru/upload/medialibrary/dec/iffgg9htah6pa61eemqpv1ddjy0cpcfe/priem_bac_spec_2022.pdf",
        2023: "https://abiturient.spbu.ru/upload/medialibrary/7fb/1ugc4dslaui750uofvkjcwt0adc0uh61/priem_bac_spec_2023.pdf",
        2024: "https://abiturient.spbu.ru/upload/medialibrary/3c0/kcumiyzfm0hqey258970uohhdt75qnr8/priem_bac_spec_2024.pdf",
        2025: "https://abiturient.spbu.ru/upload/medialibrary/77c/wmxvldiywg1jx4u1ew6tpsyl61ipq5oc/priem_bac_spec_2025.pdf",
        2026: "https://abiturient.spbu.ru/upload/iblock/19c/ulcynyi4e9pfkdvsw6wnmjik983rktd0/priem_bac_spec_2026.pdf",
    }
}

HEADERS = {"User-Agent": "Mozilla/5.0"}
SESSION = requests.Session()
SESSION.headers.update(HEADERS)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")


def clean_text(value):
    if value is None:
        return None
    value = str(value).replace("\xa0", " ").replace("\n", " ")
    value = re.sub(r"\s+", " ", value).strip()
    return value if value else None


def parse_number(value):
    value = clean_text(value)
    if not value or value in ("—", "-", "–", "— —"):
        return None
    value = value.replace(" ", "").replace(",", ".")
    try:
        number = float(value)
        return int(number) if number.is_integer() else number
    except ValueError:
        return None


def parse_direction(value):
    value = clean_text(value)
    if not value:
        return None, None
    match = re.match(r"^(\d{2}\.\d{2}\.\d{2})\s+(.+)$", value)
    if not match:
        return None, None
    return match.group(1), clean_text(match.group(2))


def normalize_form(value):
    value = clean_text(value)
    if not value:
        return None
    value = value.lower()
    value = re.sub(r"\s*-\s*", "-", value)
    return value


def normalize_program_name(value):
    value = clean_text(value)
    if not value:
        return None
    value = value.lower().replace("ё", "е")
    value = re.sub(r"\s*\(с дополнительн(?:ой|ыми) квалификаци.*$", "", value, flags=re.IGNORECASE)
    value = re.sub(r"[«»\"'“”]", "", value)
    value = re.sub(r"[-–—]", " ", value)
    value = re.sub(r"[^\w\s]", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value if value else None


def make_key(code, program_name, form):
    return (code, normalize_program_name(program_name), normalize_form(form))


def download_pdf(url, title):
    logging.info("Скачиваем: %s", title)
    response = SESSION.get(url, timeout=60)
    response.raise_for_status()
    logging.info("HTTP: %s, размер: %s байт", response.status_code, len(response.content))
    return BytesIO(response.content)


def extract_pdf_tables(url, title):
    import pdfplumber

    pdf_file = download_pdf(url, title)
    all_rows = []
    with pdfplumber.open(pdf_file) as pdf:
        logging.info("Страниц: %s", len(pdf.pages))
        for page in pdf.pages:
            tables = page.extract_tables()
            for table in tables:
                for row in table:
                    if not row:
                        continue
                    cleaned = [clean_text(cell) for cell in row]
                    if any(cleaned):
                        all_rows.append(cleaned)
    logging.info("Извлечено строк: %s", len(all_rows))
    return all_rows


def parse_catalog():
    logging.info("КАТАЛОГ СПбГУ — 2026")
    rows = extract_pdf_tables(PDF_URLS["catalog"], "Каталог образовательных программ 2026")
    programs = []
    skipped = 0
    for row in rows:
        if len(row) < 5:
            continue
        code, direction_name = parse_direction(row[0])
        if not code:
            continue
        program_name = clean_text(row[1])
        form = normalize_form(row[2])
        budget_places = parse_number(row[3])
        paid_places = parse_number(row[4])
        if not program_name or not form:
            skipped += 1
            continue
        programs.append({
            "code": code,
            "name": direction_name,
            "program_name": program_name,
            "form": form,
            "catalog_year": CATALOG_YEAR,
            "budget_places": budget_places,
            "paid_places": paid_places,
            "passing_score": None,
            "passing_score_paid": None,
            "passing_score_2022": None,
            "passing_score_2023": None,
            "passing_score_2024": None,
            "passing_score_2025": None,
        })
    logging.info("Найдено программ: %s, пропущено строк: %s", len(programs), skipped)
    return programs


def parse_results(year):
    logging.info("РЕЗУЛЬТАТЫ ПРИЕМА — %s", year)
    rows = extract_pdf_tables(PDF_URLS["results"][year], f"Результаты приема {year}")
    results = {}
    ambiguous_keys = set()
    skipped = 0
    for row in rows:
        if len(row) < 9:
            continue
        code, direction_name = parse_direction(row[0])
        if not code:
            continue
        program_name = clean_text(row[1])
        form = normalize_form(row[2])
        if not program_name or not form:
            skipped += 1
            continue
        budget_score = parse_number(row[4])
        paid_score = parse_number(row[7])
        key = make_key(code, program_name, form)
        if key in ambiguous_keys:
            skipped += 1
            continue
        if key in results:
            results.pop(key)
            ambiguous_keys.add(key)
            skipped += 1
            continue
        results[key] = {
            "program_name": program_name,
            "form": form,
            "budget_score": budget_score,
            "paid_score": paid_score,
            "budget_score_without_achievements": parse_number(row[3]),
            "paid_score_without_achievements": parse_number(row[6]),
            "average_budget_score": parse_number(row[5]),
            "average_paid_score": parse_number(row[8]),
        }
    logging.info("Найдено однозначных записей: %s, неоднозначных: %s, пропущено: %s",
                 len(results), len(ambiguous_keys), skipped)
    return results


def merge_data(catalog, historical_results):
    logging.info("ОБЪЕДИНЕНИЕ ДАННЫХ")
    merged = []
    matched_by_year = defaultdict(int)
    missing_by_year = defaultdict(int)
    ambiguous_catalog_count = defaultdict(int)
    catalog_keys = [make_key(p["code"], p["program_name"], p["form"]) for p in catalog]
    key_counts = Counter(catalog_keys)
    ambiguous_catalog_keys = {key for key, count in key_counts.items() if count > 1}
    if ambiguous_catalog_keys:
        logging.warning("В каталоге есть повторяющиеся ключи: %s", len(ambiguous_catalog_keys))
    for program in catalog:
        item = program.copy()
        key = make_key(item["code"], item["program_name"], item["form"])
        for year in range(2022, 2027):
            if key in ambiguous_catalog_keys:
                missing_by_year[year] += 1
                ambiguous_catalog_count[year] += 1
                continue
            result = historical_results.get(year, {}).get(key)
            if result is None:
                missing_by_year[year] += 1
                continue
            matched_by_year[year] += 1
            item.setdefault("program_statistics", []).append({
                "year": year,
                "passing_score": result["budget_score"],
                "passing_score_paid": result["paid_score"],
            })
            if year == 2026:
                item["passing_score"] = result["budget_score"]
                item["passing_score_paid"] = result["paid_score"]
            else:
                item[f"passing_score_{year}"] = result["budget_score"]
        item["url"] = (
            f"https://abiturient.spbu.ru/#{item['code']}-"
            f"{normalize_form(item['form'])}-"
            f"{(item.get('program_name') or '')[:30]}"
        )
        merged.append(item)
    for year in range(2022, 2027):
        logging.info("%s: совпадений — %s, не найдено — %s, неоднозначных — %s",
                     year, matched_by_year[year], missing_by_year[year], ambiguous_catalog_count[year])
    return merged


def save_to_database(programs):
    if DRY_RUN:
        return preview(programs, 'spbgu', 'parser_spbgu_review.json')
    return save_existing(programs, 'spbgu', 'https://abiturient.spbu.ru/', 'parser_spbgu_review.json', fields=('education_level', 'form', 'program_name', 'catalog_year'))


def print_statistics(programs):
    print("\n" + "=" * 70)
    print("СТАТИСТИКА")
    print("=" * 70)
    print(f"Всего программ: {len(programs)}")
    print("С бюджетными местами:", sum(p["budget_places"] is not None for p in programs))
    print("С платными местами:", sum(p["paid_places"] is not None for p in programs))
    print("С бюджетным проходным баллом 2026:", sum(p["passing_score"] is not None for p in programs))
    print("С платным проходным баллом 2026:", sum(p["passing_score_paid"] is not None for p in programs))
    for year in range(2022, 2026):
        field = f"passing_score_{year}"
        print(f"С проходным баллом за {year}:", sum(p[field] is not None for p in programs))
    keys = [make_key(p["code"], p["program_name"], p["form"]) for p in programs]
    duplicates = len(keys) - len(set(keys))
    print("Повторяющихся ключей программ:", duplicates)
def parse_exams():
    """Парсит экзамены СПбГУ из PDF bak_spec_prog_VI_2026.pdf."""
    import pdfplumber

    logging.info("ПАРСИНГ ЭКЗАМЕНОВ СПбГУ")
    pdf_file = download_pdf(PDF_URLS["catalog"], "Каталог образовательных программ 2026")
    exams_by_key = {}

    with pdfplumber.open(pdf_file) as pdf:
        for page in pdf.pages:
            tables = page.extract_tables()
            for table in tables:
                current_code = None
                current_form = None
                for row in table:
                    if not row or len(row) < 9:
                        continue
                    cleaned = [clean_text(c) for c in row]
                    code_match = re.search(r"\d{2}\.\d{2}\.\d{2}", cleaned[0] or "")
                    if code_match:
                        current_code = code_match.group(0)
                    if cleaned[2]:
                        current_form = normalize_form(cleaned[2])
                    if not current_code or not current_form:
                        continue
                    subject = clean_text(cleaned[4])
                    min_budget = parse_number(cleaned[8])
                    min_paid = parse_number(cleaned[9])
                    if not subject or not min_budget:
                        continue
                    key = (current_code, current_form)
                    exams_by_key.setdefault(key, []).append({
                        "subject": subject,
                        "min_budget": min_budget,
                        "min_paid": min_paid,
                    })
    logging.info("Экзаменов по кодам: %s", len(exams_by_key))
    return exams_by_key


def save_exams(exams_by_key):
    """Записывает экзамены в exam_groups/exam_options для программ СПбГУ."""
    if DRY_RUN:
        logging.info("DRY_RUN=True — экзамены не записаны")
        return

    connection = psycopg2.connect(**DB_CONFIG)
    try:
        with connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT id FROM universities WHERE name LIKE '%Санкт-Петербургский%' LIMIT 1"
                )
                row = cursor.fetchone()
                if not row:
                    logging.warning("СПбГУ не найден в universities")
                    return
                university_id = row[0]

                for (code, form), subjects in exams_by_key.items():
                    cursor.execute(
                        """SELECT id FROM programs
                           WHERE university_id = %s AND code = %s AND form = %s""",
                        (university_id, code, form)
                    )
                    program_ids = [r[0] for r in cursor.fetchall()]
                    if not program_ids:
                        continue

                    for program_id in program_ids:
                        cursor.execute(
                            """INSERT INTO exam_groups (program_id, group_number, required_count)
                               VALUES (%s, 1, %s)
                               ON CONFLICT (program_id, group_number)
                               DO UPDATE SET required_count = EXCLUDED.required_count
                               RETURNING id""",
                            (program_id, len(subjects))
                        )
                        group_id = cursor.fetchone()[0]

                        for subj in subjects:
                            cursor.execute(
                                "SELECT id FROM subjects WHERE name = %s",
                                (subj["subject"],)
                            )
                            subj_row = cursor.fetchone()
                            if subj_row:
                                subject_id = subj_row[0]
                            else:
                                cursor.execute(
                                    "INSERT INTO subjects (name, exam_type) VALUES (%s, 'EGE') RETURNING id",
                                    (subj["subject"],)
                                )
                                subject_id = cursor.fetchone()[0]

                            cursor.execute(
                                """INSERT INTO exam_options (group_id, subject_id, min_score, min_score_budget, min_score_paid)
                                   VALUES (%s, %s, %s, %s, %s)
                                   ON CONFLICT (group_id, subject_id) DO UPDATE SET
                                       min_score = EXCLUDED.min_score,
                                       min_score_budget = EXCLUDED.min_score_budget,
                                       min_score_paid = EXCLUDED.min_score_paid""",
                                (group_id, subject_id, subj["min_budget"], subj["min_budget"], subj["min_paid"])
                            )
        logging.info("Экзамены СПбГУ записаны")
    finally:
        connection.close()

def main():
    logging.info("ПАРСЕР СПбГУ")
    catalog = parse_catalog()
    historical_results = {}
    for year in range(2022, 2027):
        historical_results[year] = parse_results(year)
    programs = merge_data(catalog, historical_results)
    print_statistics(programs)
    save_to_database(programs)
    logging.info("Работа парсера завершена.")


if __name__ == "__main__":
    from exam_loader import dispatch

    if not dispatch('spbu', DRY_RUN):
        DRY_RUN = not configure()
        main()