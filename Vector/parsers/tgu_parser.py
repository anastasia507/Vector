from existing_neon import configure, preview, save_existing
import re
import json
import logging
from pathlib import Path

import requests
import pandas as pd
import psycopg2
from bs4 import BeautifulSoup


BASE_DIR = Path(__file__).resolve().parent

URL = "https://info.abiturient.tsu.ru/ru/content/направления-и-программы-бакалавриата-и-специалитета-по-факультетам"

UNIVERSITY_NAME = "Томский государственный университет"
CITY = "Томск"

DRY_RUN = True


logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")


def clean(value):
    if value is None:
        return None
    value = str(value).replace("\xa0", " ")
    value = re.sub(r"\s+", " ", value).strip()
    return value or None


def parse_int(value):
    value = clean(value)
    if not value or value in {"-", "—"}:
        return None
    match = re.search(r"\d+", value)
    return int(match.group()) if match else None


def parse_price(value):
    value = clean(value)
    if not value or value in {"-", "—"}:
        return None
    match = re.search(r"\d[\d\s]*", value)
    if not match:
        return None
    return int(re.sub(r"\s", "", match.group()))


def parse_first_cell(cell):
    paragraphs = [clean(p.get_text(" ", strip=True)) for p in cell.find_all("p")]
    paragraphs = [p for p in paragraphs if p]
    if not paragraphs:
        return {"name": None, "program_name": None, "institute": None}

    name = paragraphs[0]
    institute = None
    program_name = None
    ignored = {"Не аккредитована"}
    filtered = [p for p in paragraphs[1:] if p not in ignored]

    if filtered:
        last = filtered[-1]
        if not last.startswith("•") and not last.startswith("(") and not last.endswith(":"):
            institute = last

    for paragraph in filtered:
        if paragraph.startswith("(") or paragraph == institute or paragraph.startswith("•") or paragraph.endswith(":"):
            continue
        program_name = paragraph
        break

    return {"name": name, "program_name": program_name, "institute": institute}


def expand_table_rows(table):
    spans = {}
    result = []
    for tr in table.find_all("tr"):
        grid = {}
        new_spans = {}
        for col, (cell, remaining) in spans.items():
            grid[col] = cell
            if remaining > 1:
                new_spans[col] = (cell, remaining - 1)
        col = 0
        for cell in tr.find_all(["td", "th"], recursive=False):
            while col in grid:
                col += 1
            colspan = int(cell.get("colspan", 1))
            rowspan = int(cell.get("rowspan", 1))
            for offset in range(colspan):
                current_col = col + offset
                grid[current_col] = cell
                if rowspan > 1:
                    new_spans[current_col] = (cell, rowspan - 1)
            col += colspan
        spans = new_spans
        if grid:
            result.append([grid.get(i) for i in range(max(grid) + 1)])
    return result


def parse_programs():
    logging.info("Загружаю страницу ТГУ")
    response = requests.get(URL, headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")
    tables = soup.find_all("table")
    if not tables:
        raise ValueError("На странице не найдены таблицы")

    rows = expand_table_rows(tables[0])
    logging.info("Строк в основной таблице: %s", len(rows))

    records = []
    form_map = {"О": "Очная", "ОЗО": "Очно-заочная", "ЗО": "Заочная"}

    for row_number, cells in enumerate(rows):
        if len(cells) < 15:
            continue
        values = [clean(cell.get_text(" ", strip=True)) if cell else None for cell in cells[:15]]
        code = values[1]
        if not code or not re.fullmatch(r"\d{2}\.\d{2}\.\d{2}", code):
            continue

        first_cell = parse_first_cell(cells[0])
        form = form_map.get(values[2])
        if not form:
            logging.warning("Неизвестная форма обучения: %s, код %s", values[2], code)

        anchor = (
            f"{code}-{form or ''}-"
            f"{(first_cell['institute'] or '')[:20]}-"
            f"{(first_cell['program_name'] or '')[:40]}"
            f"{row_number}"
        )
        unique_url = f"{URL}#{anchor}"

        record = {
            "university": UNIVERSITY_NAME,
            "city": CITY,
            "code": code,
            "name": first_cell["name"],
            "program_name": first_cell["program_name"],
            "institute": first_cell["institute"],
            "form": form,
            "budget_places": parse_int(values[5]),
            "paid_places": parse_int(values[9]),
            "passing_score": parse_int(values[11]),
            "passing_score_paid": parse_int(values[12]),
            "price": parse_price(values[13]),
            "catalog_year": 2026,
            "url": unique_url,
        }
        records.append(record)

    logging.info("Найдено программ: %s", len(records))
    return records


def save_files(records):
    csv_path = BASE_DIR / "tgu_programs.csv"
    json_path = BASE_DIR / "tgu_programs.json"
    pd.DataFrame(records).to_csv(csv_path, index=False, encoding="utf-8-sig")
    with open(json_path, "w", encoding="utf-8") as file:
        json.dump(records, file, ensure_ascii=False, indent=4)
    logging.info("CSV сохранён: %s", csv_path)
    logging.info("JSON сохранён: %s", json_path)


def print_statistics(records):
    fields = ["code", "name", "program_name", "institute", "form",
              "budget_places", "paid_places", "passing_score",
              "passing_score_paid", "price"]
    print("\nСТАТИСТИКА:")
    for field in fields:
        filled = sum(record.get(field) is not None for record in records)
        print(f"{field}: {filled}/{len(records)}")
    print("\nФОРМЫ ОБУЧЕНИЯ:")
    for form in ["Очная", "Очно-заочная", "Заочная"]:
        count = sum(record["form"] == form for record in records)
        print(f"{form}: {count}")
    print("\nПРИМЕРЫ ПРОГРАММ:")
    for record in records[:5]:
        print(record["code"], "|", record["name"], "|", record["program_name"],
              "|", record["institute"], "|", record["form"])


def save_to_database(records):
    if DRY_RUN:
        return preview(records, 'tgu', 'tgu_parser_review.json')
    return save_existing(records, 'tgu', URL, 'tgu_parser_review.json', fields=('education_level', 'form', 'institute', 'program_name', 'catalog_year'))


def main():
    logging.info("Запуск парсера ТГУ")
    records = parse_programs()
    if not records:
        logging.warning("Программы не найдены")
        return
    save_files(records)
    print_statistics(records)
    save_to_database(records)
    logging.info("Парсер ТГУ завершил работу")


if __name__ == "__main__":
    from exam_loader import dispatch

    if not dispatch('tgu', DRY_RUN):
        DRY_RUN = not configure()
        main()