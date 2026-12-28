"""Оценка классификации по ручной разметке."""

import argparse
import csv
import sys

import psycopg
from psycopg.rows import dict_row
from sentence_transformers import SentenceTransformer

from classify_programs import (MODEL_NAME, category_texts, database_url, hybrid,
                               embed, load_categories, load_programs, program_text, softmax)

TOP1_GRID = (0.4, 0.5, 0.6, 0.7, 0.8)


def export(cur, path):
    cur.execute("SELECT id, code, name, program_name, institute FROM programs ORDER BY code")
    # BOM для Excel
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["program_id", "code", "name", "program_name", "institute", "categories"])
        for p in cur.fetchall():
            writer.writerow([p[k] or "" for k in ("id", "code", "name", "program_name", "institute")] + [""])


def read_labels(path):
    """Пропускает программы без разметки."""
    labels = {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            names = {n.strip() for n in row["categories"].split("|") if n.strip()}
            if names:
                labels[int(row["program_id"])] = names
    return labels


def main():
    parser = argparse.ArgumentParser(description="Качество классификации на размеченной выборке")
    parser.add_argument("labels", nargs="?", help="CSV с колонками program_id и categories")
    parser.add_argument("--export", metavar="FILE", help="выгрузить программы в FILE для разметки и выйти")
    args = parser.parse_args()

    url = database_url()
    if not url:
        sys.exit("Задайте DATABASE_URL — строку подключения из панели Neon.")

    with psycopg.connect(url, prepare_threshold=None) as conn:
        conn.read_only = True
        with conn.cursor(row_factory=dict_row) as cur:
            categories = load_categories(cur)
            if args.export:
                export(cur, args.export)
                print(f"Выгружено в {args.export}")
                return
            programs = {p["id"]: p for p in load_programs(cur)[0]}

    if not args.labels:
        parser.error("укажите файл разметки или --export")
    labels = read_labels(args.labels)
    items = [(pid, programs[pid]) for pid in labels if pid in programs]
    if not items:
        sys.exit("В разметке нет ни одной программы из базы.")
    if len(items) < len(labels):
        print(f"В разметке {len(labels) - len(items)} программ нет в базе — они пропущены.")
    names = [name for _, name, _ in categories]
    unknown = set().union(*labels.values()) - set(names)
    if unknown:
        sys.exit(f"В разметке есть названия, которых нет в таблице categories: {sorted(unknown)}")

    model = SentenceTransformer(MODEL_NAME)
    sim = embed(model, [program_text(p) for _, p in items]) @ embed(model, category_texts(categories)).T

    top1_ok = precision = recall = 0
    errors = []
    grid = {t: [0, 0] for t in TOP1_GRID}  # [на проверке, ошибок среди auto]
    for (pid, p), cos in zip(items, sim.tolist()):
        probs = softmax(cos)
        chosen, _ = hybrid(str(p["code"] or "").strip()[:2], cos, probs, names)
        truth = labels[pid]
        predicted = {names[i] for i in chosen}
        hit = names[chosen[0]] in truth
        top1_ok += hit
        precision += len(truth & predicted) / len(predicted)
        recall += len(truth & predicted) / len(truth)
        if not hit:
            errors.append((p, truth, [(names[i], probs[i]) for i in chosen]))
        for t in grid:
            _, status = hybrid(str(p["code"] or "").strip()[:2], cos, probs, names, top1_min=t)
            grid[t][0] += int(status == "needs_review")
            grid[t][1] += int(status == "auto" and not hit)

    n = len(items)
    precision, recall = precision / n, recall / n
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    print(f"Программ в выборке: {n}")
    print(f"Точность top-1 после применения правил: {top1_ok / n:.1%} ({top1_ok}/{n})")
    print(f"Несколько категорий: точность {precision:.1%}, полнота {recall:.1%}, F1 {f1:.1%}")
    print("\nПодбор REVIEW_TOP1 (остальные пороги не меняются):")
    print("  порог  на проверку  ошибки вне проверки")
    for t, (review, wrong) in grid.items():
        print(f"  {t:<6} {review / n:>11.1%} {wrong:>20}")
    if errors:
        print("\nОшибки top-1:")
        for p, truth, top in errors:
            print(f"  {p['id']}  {p['code']} {p['name']} / {p['program_name']}")
            print(f"      истина: {' | '.join(sorted(truth))}")
            print("      итог: " + ", ".join(f"{name} {confidence:.2f}" for name, confidence in top))


if __name__ == "__main__":
    main()
