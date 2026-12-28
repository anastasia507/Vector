from existing_neon import configure, preview, save_existing
import re
import time
import logging
import warnings
from urllib.parse import urljoin, urldefrag

import psycopg2
from bs4 import BeautifulSoup
from urllib3.exceptions import InsecureRequestWarning

DRY_RUN = True
LIST_URL = "https://bmstu.ru/bachelor/majors"
UNIVERSITY_NAME = "МГТУ имени Н. Э. Баумана"
UNIVERSITY_CITY = "Москва"
HAS_DORMITORY = "Да"
HAS_MILITARY_DEPT = "Да"


REQUEST_DELAY = 2

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)
warnings.simplefilter("ignore", InsecureRequestWarning)

def clean_text(value):
    if value is None: return None
    value = re.sub(r"\s+", " ", str(value)).strip()
    return value or None

def to_int(value):
    if value is None: return None
    match = re.search(r"\d+", str(value).replace("\xa0", " "))
    return int(match.group()) if match else None

def to_price(value):
    if value is None: return None
    normalized = str(value).replace("\xa0", " ").replace(" ", "")
    match = re.search(r"\d+(?:[.,]\d+)?", normalized)
    return float(match.group().replace(",", ".")) if match else None

def fetch_html_with_browser(page, url, scroll=False):
    try:
        page.goto(url, timeout=60000, wait_until="networkidle")
        if scroll:
            for _ in range(5):
                page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                time.sleep(1.5)
        time.sleep(2)
        return page.content()
    except Exception as e:
        logger.warning("Не удалось загрузить %s: %s", url, e)
        return None

def get_program_links(html, page_url):
    soup = BeautifulSoup(html, "html.parser")
    links = set()
    for tag in soup.select("a[href]"):
        href = clean_text(tag.get("href"))
        if not href: continue
        absolute_url = urldefrag(urljoin(page_url, href)).url
        if "/bachelor/majors/" in absolute_url and absolute_url.rstrip("/") != page_url.rstrip("/"):
            links.add(absolute_url)
    return sorted(links)

def extract_from_soup(soup):
    """Извлекает бюджетные и платные места из текущего HTML."""
    budget_places = None
    paid_places = None

    for div in soup.find_all("div", class_="_17uhw"):
        spans = div.find_all("span")
        if len(spans) >= 2:
            label = spans[0].get_text(" ", strip=True) or ""
            value_text = spans[1].get_text(" ", strip=True) or ""
            nums = re.findall(r"\d+", value_text)
            if not nums:
                continue
            value = int(nums[0])
            if "Число бюджетных мест" in label:
                budget_places = value
            elif "Число платных мест" in label:
                paid_places = value
    return budget_places, paid_places

def extract_program(html, url):
    soup = BeautifulSoup(html, "html.parser")

    title = None
    for h1 in soup.find_all("h1"):
        text = clean_text(h1.get_text(" ", strip=True)) or ""
        if "Важное уведомление" not in text and "JavaScript" not in text:
            title = text
            break
    if not title:
        title_tag = soup.find("title")
        if title_tag:
            title = clean_text(title_tag.get_text(" ", strip=True))
            title = re.split(r"\s*[|–-]\s*", title)[0] if title else title

    code = None
    match = re.search(r"\b\d{2}\.\d{2}\.\d{2}\b", soup.get_text(" "))
    if match: code = match.group(0)

    price = None
    for tag in soup.find_all(["div", "p", "span"]):
        text = clean_text(tag.get_text(" ", strip=True)) or ""
        if "Стоимость обучения" in text:
            match = re.search(r"(\d[\d\s]*)\s*₽", text)
            if match:
                price = to_price(match.group(1))
                break
            sibling = tag.find_next_sibling()
            if sibling:
                price = to_price(sibling.get_text(" ", strip=True))
                if price: break

    budget_places, paid_places = extract_from_soup(soup)

    passing_scores = {}
    for tag in soup.find_all(["li", "div", "span"]):
        text = clean_text(tag.get_text(" ", strip=True)) or ""
        match = re.search(r"(\d{3})\s*в\s*(\d{4})\s*году", text)
        if match:
            passing_scores[int(match.group(2))] = int(match.group(1))

    latest_score = passing_scores[max(passing_scores)] if passing_scores else None

    return {
        "code": code, "name": title, "price": price,
        "budget_places": budget_places, "paid_places": paid_places,
        "passing_score": latest_score,
        "passing_scores_by_year": passing_scores,
        "url": url,
    }

def save_to_database(programs):
    if DRY_RUN:
        return preview(programs, 'bauman', 'parser_bauman_review.json')
    return save_existing(programs, 'bauman', LIST_URL, 'parser_bauman_review.json', fields=('education_level',))

def main():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(user_agent=(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ))
        page = context.new_page()

        logger.info("Загружаю список программ: %s", LIST_URL)
        html = fetch_html_with_browser(page, LIST_URL, scroll=True)
        if not html:
            logger.error("Не удалось загрузить список.")
            browser.close()
            return

        program_links = get_program_links(html, LIST_URL)
        logger.info("Найдено ссылок: %s", len(program_links))

        programs = []
        for index, url in enumerate(program_links, start=1):
            logger.info("[%s/%s] Обрабатываю %s", index, len(program_links), url)
            time.sleep(REQUEST_DELAY)

            html = fetch_html_with_browser(page, url)
            if not html: continue
            program = extract_program(html, url)

            try:
                plat_btn = page.query_selector("text=Платное")
                if plat_btn:
                    plat_btn.click()
                    time.sleep(2)
                    html_paid = page.content()
                    soup_paid = BeautifulSoup(html_paid, "html.parser")
                    _, paid_places = extract_from_soup(soup_paid)
                    if paid_places:
                        program["paid_places"] = paid_places
                    price_paid = None
                    for tag in soup_paid.find_all(["div", "p", "span"]):
                        text = clean_text(tag.get_text(" ", strip=True)) or ""
                        if "Стоимость обучения" in text:
                            match = re.search(r"(\d[\d\s]*)\s*₽", text)
                            if match:
                                price_paid = to_price(match.group(1))
                                break
                    if price_paid:
                        program["price"] = price_paid
            except Exception as e:
                logger.warning("Не удалось кликнуть на 'Платное' для %s: %s", url, e)

            programs.append(program)
            logger.info("Извлечено: %s (%s) | Цена: %s | Бюдж: %s | Плат: %s | Балл: %s",
                        program["name"], program["code"], program["price"],
                        program["budget_places"], program["paid_places"], program["passing_score"])
            if program["passing_scores_by_year"]:
                logger.info("   Баллы по годам: %s", program["passing_scores_by_year"])

        browser.close()

        if programs:
            if DRY_RUN:
                save_to_database(programs)
                logger.info("🔍 РЕЖИМ ПРОВЕРКИ (DRY_RUN=True). Данные НЕ сохранены в БД.")
                logger.info("Пример извлеченной программы: %s", programs[0])
            else:
                save_to_database(programs)
        else:
            logger.warning("Не удалось извлечь ни одной программы.")

if __name__ == "__main__":
    from exam_loader import dispatch

    if not dispatch('bmstu', DRY_RUN):
        DRY_RUN = not configure()
        main()