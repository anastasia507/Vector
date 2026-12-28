"""Export program identifiers from configured PostgreSQL to a local JSON file."""
import json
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
        cur.execute("""SELECT id, university_id, code, name, program_name, institute, form, catalog_year, url
                       FROM programs ORDER BY id""")
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, row)) for row in cur.fetchall()]
    (BASE_DIR / "neon_programs.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Сохранено:", len(rows))

if __name__ == "__main__":
    main()
