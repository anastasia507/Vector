from existing_neon import configure, preview, save_existing
import re
import json
import logging
from io import StringIO, BytesIO
from pathlib import Path
from urllib.parse import urljoin

import requests
import pandas as pd
import psycopg2
from bs4 import BeautifulSoup


BASE_DIR = Path(__file__).resolve().parent

CATALOG_URL = "https://sfu.ru/ru/admission/bachelor/exams-destinations"

PASSING_SCORE_URL = (
    "https://sfu.ru/sapi/file-upload/"
    "f62435ea4b324c9ac6b3c5060fc9da1e.pdf"
)

UNIVERSITY_NAME = "Сибирский федеральный университет"
CITY = "Красноярск"

DRY_RUN = True


CSV_PATH = BASE_DIR / "sfu_programs.csv"
JSON_PATH = BASE_DIR / "sfu_programs.json"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"
    )
}

STUDY_FORMS = ["Очная", "Очно-заочная", "Заочная"]

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

session = requests.Session()
session.headers.update(HEADERS)


def clean(value):
    if value is None:
        return None
    value = str(value).replace("\xa0", " ")
    value = re.sub(r"\s+", " ", value).strip()
    if value.lower() in ("", "-", "—", "–", "none", "nan"):
        return None
    return value


def normalize_name(value):
    value = clean(value)
    if not value:
        return ""
    value = value.lower().replace("ё", "е")
    value = re.sub(r"[^\w\s]", " ", value)
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def to_int(value):
    value = clean(value)
    if value is None:
        return None
    value = value.replace(" ", "")
    match = re.search(r"\d+", value)
    return int(match.group()) if match else None


def to_price(value):
    value = clean(value)
    if value is None:
        return None
    digits = re.sub(r"[^\d]", "", value)
    return int(digits) if digits else None


def extract_code(value):
    if not value:
        return None
    match = re.search(r"(?<!\d)\d{2}\.\d{2}\.\d{2}(?!\d)", str(value))
    return match.group(0) if match else None


def get_page(url):
    response = session.get(url, timeout=40)
    response.raise_for_status()
    response.encoding = response.apparent_encoding
    return response.text


def discover_catalog_pages():
    html = get_page(CATALOG_URL)
    soup = BeautifulSoup(html, "lxml")
    pages = {"Очная": CATALOG_URL, "Очно-заочная": None, "Заочная": None}
    for tag in soup.find_all(["a", "button"]):
        text = clean(tag.get_text(" ", strip=True)) or ""
        href = tag.get("href")
        if not href:
            continue
        url = urljoin(CATALOG_URL, href)
        if "tab=" not in url:
            continue
        text = text.lower()
        if "очно-заоч" in text:
            pages["Очно-заочная"] = url
        elif "заочная" in text and "очно" not in text:
            pages["Заочная"] = url
    return pages


def find_catalog_table(html):
    tables = pd.read_html(StringIO(html))
    for table in tables:
        columns = [clean(c).lower() or "" for c in table.columns]
        combined = " ".join(columns)
        if "код" in combined and "направление" in combined and "бюджет" in combined and "плат" in combined:
            return table
    return None


def get_column(columns, patterns):
    for index, column in enumerate(columns):
        name = clean(column)
        if name is None:
            continue
        name = name.lower()
        if all(pattern in name for pattern in patterns):
            return index
    return None


def parse_catalog_page(url, form):
    logging.info("Загружаю каталог: %s", url)
    html = get_page(url)
    table = find_catalog_table(html)
    if table is None:
        logging.warning("Не найдена таблица программ для формы: %s", form)
        return []

    columns = [clean(c) or "" for c in table.columns]
    logging.info("Столбцы таблицы: %s", columns)

    code_col = get_column(columns, ["код"])
    direction_col = get_column(columns, ["направление"])
    program_col = get_column(columns, ["наименования"])
    institute_col = get_column(columns, ["институт"])
    budget_col = get_column(columns, ["бюджет"])
    paid_col = get_column(columns, ["плат"])
    price_col = get_column(columns, ["стоимость"])

    if code_col is None or direction_col is None:
        logging.warning("Не удалось определить основные столбцы для формы %s", form)
        return []

    records = []
    for row_number, (_, row) in enumerate(table.iterrows(), start=1):
        values = list(row)
        code = extract_code(values[code_col])
        if not code:
            continue
        direction = clean(values[direction_col])
        if not direction:
            continue

        program_name = clean(values[program_col]) if program_col is not None else None
        institute = clean(values[institute_col]) if institute_col is not None else None
        budget = to_int(values[budget_col]) if budget_col is not None else None
        paid = to_int(values[paid_col]) if paid_col is not None else None
        price = to_price(values[price_col]) if price_col is not None else None

        unique_url = f"{url}#{code}-{normalize_name(institute or '')[:30]}"

        records.append({
            "university": UNIVERSITY_NAME,
            "city": CITY,
            "name": direction,
            "code": code,
            "program_name": program_name,
            "institute": institute,
            "form": form,
            "tuition": price,
            "budget_places": budget,
            "paid_places": paid,
            "passing_score_2025": None,
            "dormitory": None,
            "military_department": None,
            "url": unique_url,
            "passing_score_source": PASSING_SCORE_URL if form == "Очная" else None,
            "catalog_year": "2026/2027",
        })

    logging.info("Найдено записей для формы %s: %s", form, len(records))
    return records


def parse_passing_scores():
    import pdfplumber

    logging.info("Загружаю статистику приёма за 2025 год")
    response = session.get(PASSING_SCORE_URL, timeout=60)
    response.raise_for_status()

    scores = {}
    with pdfplumber.open(BytesIO(response.content)) as pdf:
        logging.info("Количество страниц PDF: %s", len(pdf.pages))
        for page_number in range(24, min(30, len(pdf.pages) + 1)):
            page = pdf.pages[page_number - 1]
            tables = page.extract_tables() or []
            for table in tables:
                for row in table:
                    if not row or len(row) < 5:
                        continue
                    cleaned_row = [clean(cell) for cell in row]
                    name = cleaned_row[0]
                    code = extract_code(cleaned_row[1])
                    if not name or not code:
                        continue
                    raw_score = cleaned_row[4]
                    if not raw_score:
                        continue
                    match = re.search(r"\d+", raw_score)
                    if not match:
                        continue
                    score = int(match.group())
                    scores.setdefault(code, []).append({
                        "name": name,
                        "normalized_name": normalize_name(name),
                        "score": score,
                    })
    logging.info("Найдено направлений в PDF: %s", sum(len(v) for v in scores.values()))
    return scores


def match_passing_score(record, scores):
    if record.get("form") != "Очная":
        return None
    code = record.get("code")
    direction = normalize_name(record.get("name"))
    institute = normalize_name(record.get("institute") or "")
    if not code or not direction:
        return None

    special_scores = {
        ("08.03.01", "строительство"): {"иси": 186, "хти": 201},
        ("08.05.01", "строительство уникальных зданий и сооружений"): {"иси": 203, "хти": 184},
        ("13.03.02", "электроэнергетика и электротехника"): {
            "пи": 169, "саяно шушенский филиал сфу": 154, "хти": 190
        },
    }

    key = (code, direction)
    if key in special_scores:
        for institute_name, score in special_scores[key].items():
            institute_name = normalize_name(institute_name)
            if (institute == institute_name or institute.startswith(institute_name + " ")
                    or (" " + institute_name + " ") in (" " + institute + " ")):
                return score
        return None

    candidates = [item for item in scores.get(code, []) if item["normalized_name"] == direction]
    if not candidates:
        return None
    unique_scores = {item["score"] for item in candidates if item.get("score") is not None}
    if len(unique_scores) == 1:
        return next(iter(unique_scores))
    return None


def remove_duplicates(records):
    result = []
    seen = set()
    for record in records:
        key = (record["code"], record["name"], record["program_name"],
               record["institute"], record["form"])
        if key in seen:
            continue
        seen.add(key)
        result.append(record)
    return result


def assign_passing_scores(records, scores):
    matched = 0
    full_time = 0
    from collections import Counter
    counts = Counter((r["code"], normalize_name(r["name"])) for r in records if r["form"] == "Очная")
    for record in records:
        if counts[(record["code"], normalize_name(record["name"]))] != 1 or record["form"] != "Очная":
            record["passing_score_2025"] = None
            continue
        full_time += 1
        score = match_passing_score(record, scores)
        record["passing_score_2025"] = score
        if score is not None:
            matched += 1
    logging.info("Проходные баллы найдены: %s из %s очных программ", matched, full_time)


def save_results(records):
    df = pd.DataFrame(records)
    df.to_csv(CSV_PATH, index=False, encoding="utf-8-sig")
    with open(JSON_PATH, "w", encoding="utf-8") as file:
        json.dump(records, file, ensure_ascii=False, indent=4)
    logging.info("CSV сохранён: %s", CSV_PATH)
    logging.info("JSON сохранён: %s", JSON_PATH)


def save_to_database(records):
    if DRY_RUN:
        return preview(records, 'sfu', 'sfu_parser_review.json')
    return save_existing(records, 'sfu', CATALOG_URL, 'sfu_parser_review.json', fields=('education_level', 'form', 'institute', 'program_name', 'catalog_year'))


def main():
    logging.info("Запуск парсера СФУ")
    records = []
    pages = discover_catalog_pages()

    print("\nНайденные страницы:")
    for form, url in pages.items():
        print(form, ":", url)

    for form, url in pages.items():
        if not url:
            logging.warning("Не найдена страница формы: %s", form)
            continue
        try:
            records.extend(parse_catalog_page(url, form))
        except Exception as error:
            logging.exception("Ошибка обработки формы %s: %s", form, error)

    if not records:
        logging.error("Не найдено ни одной программы. Проверь структуру сайта.")
        return

    scores = {}
    try:
        scores = parse_passing_scores()
    except Exception:
        logging.exception("Не удалось обработать PDF со статистикой")

    records = remove_duplicates(records)
    assign_passing_scores(records, scores)
    save_results(records)

    print("\n" + "=" * 55)
    print("РЕЗУЛЬТАТЫ ПАРСИНГА СФУ")
    print("=" * 55)
    print("Всего записей:", len(records))
    for field in ["code", "program_name", "institute", "tuition",
                  "budget_places", "paid_places", "passing_score_2025"]:
        filled = sum(record.get(field) is not None for record in records)
        print(f"{field}: {filled}/{len(records)}")
    print("=" * 55)

    if DRY_RUN:
        save_to_database(records)
        print("\nDRY_RUN = True. Запись в базу данных не выполнялась.")
    else:
        save_to_database(records)


if __name__ == "__main__":
    from exam_loader import dispatch

    if not dispatch('sfu', DRY_RUN):
        DRY_RUN = not configure()
        main()