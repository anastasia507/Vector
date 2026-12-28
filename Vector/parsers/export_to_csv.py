"""Export the current database catalog to CSV without modifying the database."""
import csv
import os
from pathlib import Path
from contextlib import closing
import psycopg2
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent

def main():
    load_dotenv(BASE_DIR / ".env")
    if not os.getenv("DATABASE_URL"):
        raise ValueError("Укажите DATABASE_URL в .env")
    with closing(psycopg2.connect(os.environ["DATABASE_URL"], connect_timeout=15)) as conn, conn.cursor() as cur:
        cur.execute("""SELECT u.name AS university, u.city, p.code, p.name AS program,
                       p.price, p.budget_places, p.paid_places, p.passing_score,
                       u.has_dormitory, u.has_military_dept, p.url
                       FROM programs p JOIN universities u ON u.id = p.university_id""")
        headers = [desc[0] for desc in cur.description]
        rows = cur.fetchall()
    with (BASE_DIR / "all_programs.csv").open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.writer(file)
        writer.writerow(headers)
        writer.writerows(rows)
    print("Экспортировано:", len(rows))

if __name__ == "__main__":
    main()
