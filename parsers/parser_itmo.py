from existing_neon import configure, preview, save_existing
import requests
import json
import re
import logging
from bs4 import BeautifulSoup
import psycopg2

BASE_URL = "https://abit.itmo.ru"
API_URL = "https://abitlk.itmo.ru/api/v1"

HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept-Language": "ru"
}

DEGREE = "bachelor"

UNIVERSITY_ID = 10
CATALOG_YEAR = 2027
QUOTAS_YEAR = 2026
SCORE_YEARS = (2022, 2023, 2024, 2025)

CATALOG_URL = BASE_URL + "/programs/bachelor"

DRY_RUN = True


UNIVERSITY_NAME = "Университет ИТМО"
UNIVERSITY_CITY = "Санкт-Петербург"
UNIVERSITY_SOURCE_URL = "https://abit.itmo.ru/"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)


def get_session():
    session = requests.Session()
    session.headers.update(HEADERS)
    return session


def normalize_code(code):
    if not code:
        return None
    return re.sub(r"\s+", "", str(code))


def get_catalog(session):
    url = API_URL + "/programs/short"
    result = []
    page = 1
    while True:
        response = session.get(
            url,
            params={"degree": DEGREE, "page": page},
            timeout=30
        )
        response.raise_for_status()
        data = response.json()
        if not data.get("result"):
            raise ValueError(f"Неожиданный ответ каталога на странице {page}")
        groups = data.get("result", {}).get("groups", [])
        if not groups:
            break
        for item in groups:
            programs = item.get("programs") or []
            codes = list(dict.fromkeys(
                normalize_code(p.get("direction_code"))
                for p in programs
                if p.get("direction_code")
            ))
            if not codes:
                print("Предупреждение: у программы нет кодов:", item.get("name"))
                continue
            result.append({
                "external_id": item.get("id"),
                "name": item.get("name"),
                "degree": item.get("degree"),
                "catalog_year": item.get("year"),
                "slug": item.get("slug"),
                "direction_codes": codes
            })
        page += 1
    return result


def get_admission_quotas(session, year):
    url = API_URL + "/glossary/competitive_groups/admission_quotas"
    response = session.get(
        url,
        params={"degree": DEGREE, "year": year, "limit": 1000},
        timeout=30
    )
    response.raise_for_status()
    data = response.json()
    if not data.get("ok"):
        raise ValueError(f"Ошибка получения мест: {data}")
    items = data.get("result", {}).get("items", [])
    result = []
    for item in items:
        quotas = item.get("admission_quotas") or {}
        codes = list(dict.fromkeys(
            normalize_code(code)
            for code in item.get("direction_codes", [])
            if code
        ))
        result.append({
            "external_id": item.get("id"),
            "title": item.get("title"),
            "year": item.get("year"),
            "direction_codes": codes,
            "budget_places": quotas.get("budget"),
            "paid_places": quotas.get("contract"),
            "target_quota": quotas.get("target_reception"),
            "special_quota": quotas.get("special_quota"),
            "invalid_quota": quotas.get("invalid"),
            "contract_foreign": quotas.get("contract_foreign")
        })
    return result


def get_scores(session, years):
    url = BASE_URL + "/ru/bachelor"
    response = session.get(url, timeout=30)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")
    script = soup.find("script", id="__NEXT_DATA__")
    if script is None:
        raise ValueError("Не найден __NEXT_DATA__ на странице ITMO")
    page_data = json.loads(script.string or script.get_text())
    scores = (
        page_data
        .get("props", {})
        .get("pageProps", {})
        .get("scores", [])
    )
    if not scores:
        raise ValueError("На странице ITMO не найдены данные о проходных баллах")
    result = []
    for item in scores:
        if item.get("degree") != DEGREE:
            continue
        if item.get("year") not in years:
            continue
        if item.get("study_form") != "internal":
            continue
        codes = list(dict.fromkeys(
            normalize_code(code)
            for code in item.get("direction_codes", [])
            if code
        ))
        if not codes:
            continue
        result.append({
            "external_id": item.get("id"),
            "title": item.get("title"),
            "year": item.get("year"),
            "direction_codes": codes,
            "budget_passing_score": item.get("pass_score"),
            "average_score": item.get("average_score"),
            "paid_passing_score": item.get("contract")
        })
    return result


def build_indexes(quotas, scores):
    quota_by_code = {}
    scores_by_code_year = {}
    for group in quotas:
        for code in group["direction_codes"]:
            quota_by_code.setdefault(code, []).append(group)
    for score in scores:
        for code in score["direction_codes"]:
            key = (code, score["year"])
            scores_by_code_year.setdefault(key, []).append(score)
    return quota_by_code, scores_by_code_year


def get_unique_value(values):
    values = list(dict.fromkeys(
        value for value in values if value is not None
    ))
    if len(values) == 1:
        return values[0]
    return None


def get_quota_for_code(code, quota_by_code):
    groups = quota_by_code.get(code, [])
    individual_groups = [
        group for group in groups
        if len(group["direction_codes"]) == 1
    ]
    budget_places = get_unique_value([
        group["budget_places"] for group in individual_groups
    ])
    paid_places = get_unique_value([
        group["paid_places"] for group in individual_groups
    ])
    problems = []
    if groups and not individual_groups:
        problems.append("Квота общая для нескольких направлений")
    if len(individual_groups) > 1:
        problems.append("Найдено несколько отдельных квот для одного кода")
    if individual_groups:
        budget_values = list(dict.fromkeys(
            group["budget_places"] for group in individual_groups
            if group["budget_places"] is not None
        ))
        paid_values = list(dict.fromkeys(
            group["paid_places"] for group in individual_groups
            if group["paid_places"] is not None
        ))
        if len(budget_values) > 1:
            problems.append("Разные значения бюджетных мест в группах")
        if len(paid_values) > 1:
            problems.append("Разные значения платных мест в группах")
    return {
        "budget_places": budget_places,
        "paid_places": paid_places,
        "groups": groups,
        "problems": problems
    }


def get_score_for_code(code, year, scores_by_code_year):
    records = scores_by_code_year.get((code, year), [])
    budget_values = list(dict.fromkeys(
        record["budget_passing_score"] for record in records
        if record["budget_passing_score"] is not None
    ))
    average_values = list(dict.fromkeys(
        record["average_score"] for record in records
        if record["average_score"] is not None
    ))
    paid_values = list(dict.fromkeys(
        record["paid_passing_score"] for record in records
        if record["paid_passing_score"] is not None
    ))
    problems = []
    if len(budget_values) == 0:
        budget_score = None
        problems.append("Нет бюджетного проходного балла")
    elif len(budget_values) == 1:
        budget_score = budget_values[0]
    else:
        budget_score = None
        problems.append(f"Несколько бюджетных баллов: {budget_values}")
    if len(average_values) == 1:
        average_score = average_values[0]
    else:
        average_score = None
    if len(paid_values) == 1:
        paid_score = paid_values[0]
    else:
        paid_score = None
    return {
        "budget_passing_score": budget_score,
        "average_score": average_score,
        "paid_passing_score": paid_score,
        "records": records,
        "problems": problems
    }


def merge_data(catalog, quotas, scores):
    quota_by_code, scores_by_code_year = build_indexes(quotas, scores)
    result = []
    seen = set()
    for program in catalog:
        for code in program["direction_codes"]:
            key = (program["external_id"], code)
            if key in seen:
                continue
            seen.add(key)
            quota_info = get_quota_for_code(code, quota_by_code)
            year_scores = {}
            score_problems = {}
            for year in SCORE_YEARS:
                score_info = get_score_for_code(code, year, scores_by_code_year)
                year_scores[year] = score_info
                if score_info["problems"]:
                    score_problems[str(year)] = score_info["problems"]
            score_2025 = year_scores[2025]
            unique_url = f"{BASE_URL}/programs/bachelor#{code}-{program['external_id']}"
            program_result = {
                "university_id": UNIVERSITY_ID,
                "external_id": program["external_id"],
                "name": program["name"],
                "program_name": program["name"],
                "code": code,
                "degree": program["degree"],
                "catalog_year": program["catalog_year"],
                "slug": program["slug"],
                "budget_places": quota_info["budget_places"],
                "paid_places": quota_info["paid_places"],
                "passing_score": score_2025["budget_passing_score"],
                "passing_score_paid": score_2025["paid_passing_score"],
                "passing_score_2022": year_scores[2022]["budget_passing_score"],
                "passing_score_2023": year_scores[2023]["budget_passing_score"],
                "passing_score_2024": year_scores[2024]["budget_passing_score"],
                "passing_score_2025": year_scores[2025]["budget_passing_score"],
                "average_score_2022": year_scores[2022]["average_score"],
                "average_score_2023": year_scores[2023]["average_score"],
                "average_score_2024": year_scores[2024]["average_score"],
                "average_score_2025": year_scores[2025]["average_score"],
                "quota_groups": quota_info["groups"],
                "quota_problems": quota_info["problems"],
                "score_problems": score_problems,
                "scores_by_year": {
                    str(year): year_scores[year]["records"]
                    for year in SCORE_YEARS
                },
                "url": unique_url
            }
            result.append(program_result)
    return result


def save_to_database(programs):
    if DRY_RUN:
        return preview(programs, 'itmo', 'parser_itmo_review.json')
    return save_existing(programs, 'itmo', UNIVERSITY_SOURCE_URL, 'parser_itmo_review.json', fields=('education_level',))


def main():
    logging.info("Запуск парсера ИТМО")
    session = get_session()
    logging.info("Получаем каталог ITMO...")
    catalog = get_catalog(session)
    logging.info("Получаем количество мест...")
    quotas = get_admission_quotas(session, year=QUOTAS_YEAR)
    logging.info("Получаем проходные баллы за 2022–2025 годы...")
    scores = get_scores(session, years=SCORE_YEARS)
    logging.info("Объединяем данные по кодам направлений...")
    programs = merge_data(catalog, quotas, scores)
    logging.info("Итоговых записей: %s", len(programs))
    save_to_database(programs)
    logging.info("Парсер ИТМО завершил работу")


if __name__ == "__main__":
    from exam_loader import dispatch

    if not dispatch('itmo', DRY_RUN):
        DRY_RUN = not configure()
        main()