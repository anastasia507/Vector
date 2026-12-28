"""Сравнение классификаторов на одной выгрузке программ."""

import argparse
import csv
import os
import random
import re
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
PROGRAMS = BASE_DIR / "dry_run.csv"
PREDICTIONS = BASE_DIR / "predictions.csv"
LABELS = BASE_DIR / "labels_compare.csv"
CATEGORY_SQL = BASE_DIR / "sql" / "002_categories.sql"

SAMPLE_SIZE = 180
SAMPLE_SEED = 42  # Повторяемая выборка для одной и той же выгрузки
CPU_THREADS = 6
METHODS = {
    "rules": "Справочник",
    "MiniLM": "MiniLM",
    "hybrid": "MiniLM и справочник",
}


def read_csv(path, delimiter=";"):
    with path.open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file, delimiter=delimiter))
    if not rows:
        raise ValueError(f"В файле {path.name} нет данных.")
    return rows


def write_csv(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]), delimiter=";")
        writer.writeheader()
        writer.writerows(rows)


def load_categories():
    sql = CATEGORY_SQL.read_text(encoding="utf-8-sig")
    pattern = r"SET description = '(.*?)'\s*WHERE name = '(.*?)'"
    matches = re.findall(pattern, sql, re.S)
    if len(matches) < 2 or len(matches) != len(re.findall(r"UPDATE\s+categories\b", sql, re.I)):
        raise ValueError(f"Проверьте формат описаний в {CATEGORY_SQL.name}.")
    return [(index, name, description) for index, (description, name) in enumerate(matches)]


def compare(programs, categories):
    # Для подсчёта метрик по готовым прогнозам модель не нужна.
    os.environ["HF_HUB_OFFLINE"] = "1"
    import torch
    import classify_programs as classifier

    torch.set_num_threads(CPU_THREADS)
    model = classifier.SentenceTransformer(classifier.MODEL_NAME, local_files_only=True)
    names = [name for _, name, _ in categories]
    category_vectors = classifier.embed(model, classifier.category_texts(categories))
    texts = [classifier.program_text(program) for program in programs]
    similarities = classifier.embed(model, texts) @ category_vectors.T

    results = []
    for program, scores in zip(programs, similarities.tolist()):
        prefix = program["code"].strip()[:2]
        allowed = classifier.CODE_CATEGORIES.get(prefix, ())
        probs = classifier.softmax(scores)
        model_ids, model_status = classifier.decide(scores, probs)
        hybrid_ids, hybrid_status = classifier.hybrid(prefix, scores, probs, names)
        results.append({
            "id": program["program_id"],
            "code": program["code"],
            "name": program["program_name"] or program["name"],
            "rules": "|".join(allowed),
            "MiniLM": "|".join(names[i] for i in model_ids),
            "hybrid": "|".join(names[i] for i in hybrid_ids),
            "model_status": model_status,
            "status": hybrid_status,
            "original": program["category_1"],
            "score": round(probs[model_ids[0]], 4),
        })
    return results


def create_sample(programs):
    if LABELS.exists():
        return
    size = min(SAMPLE_SIZE, len(programs))
    sample = random.Random(SAMPLE_SEED).sample(programs, size)
    fields = ("program_id", "code", "name", "program_name", "institute")
    rows = []
    for program in sample:
        row = {field: program[field] for field in fields}
        row["categories"] = ""
        rows.append(row)
    write_csv(LABELS, rows)


def report(results):
    for method, title in METHODS.items():
        one = sum(bool(row[method]) and "|" not in row[method] for row in results)
        several = sum("|" in row[method] for row in results)
        review = "—"
        if method != "rules":
            field = "model_status" if method == "MiniLM" else "status"
            review = sum(row[field] == "needs_review" for row in results)
        print(f"{title}: одна категория — {one}, несколько — {several}, на проверку — {review}")
    changed = sum(row["MiniLM"].split("|")[0] != row["hybrid"].split("|")[0] for row in results)
    print(f"Изменилась основная категория у {changed} программ.")


def category_set(text):
    return {name.strip() for name in text.split("|") if name.strip()}


def load_labels(categories):
    predictions = {row["id"]: row for row in read_csv(PREDICTIONS)}
    valid_names = {name for _, name, _ in categories}
    items = []
    for row in read_csv(LABELS):
        truth = category_set(row["categories"])
        if not truth:
            continue
        program_id = row["program_id"]
        if program_id not in predictions:
            raise ValueError(f"В прогнозах нет программы с ID {program_id}.")
        unknown = truth - valid_names
        if unknown:
            raise ValueError(f"Программа {program_id}: неизвестные категории {sorted(unknown)}")
        items.append((predictions[program_id], truth))
    if not items:
        raise ValueError(f"Заполните столбец categories в {LABELS.name}.")
    return items


def score(items):
    print(f"Размечено программ: {len(items)}")
    for method, title in METHODS.items():
        correct = predicted_count = expected_count = exact = covered = 0
        for row, truth in items:
            predicted = category_set(row[method])
            correct += len(predicted & truth)
            predicted_count += len(predicted)
            expected_count += len(truth)
            exact += predicted == truth
            covered += bool(predicted)

        precision = correct / predicted_count if predicted_count else 0
        recall = correct / expected_count
        f1 = 2 * correct / (predicted_count + expected_count)
        print(f"{title}: охват {covered / len(items):.2%}, точное совпадение {exact / len(items):.2%}")
        print(f"  Микроусреднение: Precision {precision:.2%}, Recall {recall:.2%}, F1 {f1:.2%}")


def main():
    parser = argparse.ArgumentParser(description="Сравнение методов классификации")
    parser.add_argument("--score", action="store_true", help="Оценить методы по labels_compare.csv")
    args = parser.parse_args()
    try:
        categories = load_categories()
        if args.score:
            score(load_labels(categories))
            return
        programs = read_csv(PROGRAMS, delimiter=",")
        results = compare(programs, categories)
        write_csv(PREDICTIONS, results)
        create_sample(programs)
        report(results)
    except FileNotFoundError as error:
        parser.error(f"Файл не найден: {error.filename}")
    except KeyError as error:
        parser.error(f"Проверьте столбец {error} и разделитель CSV.")
    except ValueError as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()

