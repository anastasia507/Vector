import os, sys, csv, re, random, collections
from pathlib import Path
out = Path(__file__).resolve().parent
root = out

def read(p):
    return list(csv.DictReader(p.open(encoding='utf-8-sig'), delimiter=';' if p.name != 'dry_run.csv' else ','))

def save(p, rows):
    with p.open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), delimiter=';')
        w.writeheader()
        w.writerows(rows)
pred = out / 'predictions.csv'
lab = out / 'labels_compare.csv'
import argparse

def main():
    parser = argparse.ArgumentParser(description='Сравнение справочника, MiniLM и гибридной классификации')
    parser.add_argument('--score', action='store_true', help='Оценить методы по labels_compare.csv')
    if not parser.parse_args().score:
        os.environ['HF_HUB_OFFLINE'] = '1'
        import classify_programs as c
        import torch
        torch.set_num_threads(6)
        rows = read(root / 'dry_run.csv')
        cats = [(i, n, d) for i, (d, n) in enumerate(re.findall("SET description = '(.*?)'\\s*WHERE name = '(.*?)'", (root / 'sql/002_categories.sql').read_text(encoding='utf-8-sig'), re.S))]
        assert len(cats) == 11, len(cats)
        names = [n for _, n, _ in cats]
        model = c.SentenceTransformer(c.MODEL_NAME, local_files_only=True)
        mat = c.embed(model, c.category_texts(cats))
        sim = c.embed(model, [c.program_text(r) for r in rows]) @ mat.T
        result = []
        for r, v in zip(rows, sim.tolist()):
            pre = r['code'][:2]
            allowed = c.CODE_CATEGORIES.get(pre, ())
            probs = c.softmax(v)
            m, ms = c.decide(v, probs)
            h, hs = c.hybrid(pre, v, probs, names)
            result.append(dict(id=r['program_id'], code=r['code'], name=r['program_name'] or r['name'], rules='|'.join(allowed), MiniLM='|'.join((names[i] for i in m)), hybrid='|'.join((names[i] for i in h)), model_status=ms, status=hs, original=r['category_1'], score=round(probs[m[0]], 4)))
        save(pred, result)
        if not lab.exists():
            save(lab, [dict(**{k: r[k] for k in ['program_id', 'code', 'name', 'program_name', 'institute']}, categories='') for r in random.Random(42).sample(rows, min(180, len(rows)))])
        for key, field in [('rules', None), ('MiniLM', 'model_status'), ('hybrid', 'status')]:
            counts = collections.Counter((len(x[key].split('|')) if x[key] else 0 for x in result))
            review = sum((x[field] == 'needs_review' for x in result)) if field else '-'
            print(key, 'одна категория', counts[1], 'несколько', sum((v for k, v in counts.items() if k > 1)), 'на проверку', review)
        print('Изменена первая категория:', sum((x['MiniLM'].split('|')[0] != x['hybrid'].split('|')[0] for x in result)))
    else:
        data = {r['id']: r for r in read(pred)}
        labels = [(data[r['program_id']], set(r['categories'].strip().split('|'))) for r in read(lab) if r['categories'].strip()]
        if not labels:
            sys.exit('No labels')
        vocab = set(re.findall("WHERE name = '(.*?)'", (root / 'sql/002_categories.sql').read_text(encoding='utf-8-sig')))
        assert all((y <= vocab for _, y in labels)), 'Unknown category'
        for key in ['rules', 'MiniLM', 'hybrid']:
            tp = fp = fn = ok = covered = 0
            for r, y in labels:
                x = set(r[key].split('|')) - {''}
                tp += len(x & y)
                fp += len(x - y)
                fn += len(y - x)
                ok += x == y
                covered += bool(x)
            print(key, 'N', len(labels), 'coverage', covered / len(labels), 'exact', ok / len(labels), 'micro P R F1', tp / max(1, tp + fp), tp / (tp + fn), 2 * tp / (2 * tp + fp + fn))

if __name__ == "__main__":
    main()
