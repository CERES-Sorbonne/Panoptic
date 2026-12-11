"""CSV of fake dates for testing the map's timeline with several dates per image.

Reads a project's data.db (read-only) and writes one row per instance, keyed by instance id,
with a date and its year. Images with several instances mix the cases the timeline must
handle: different dates, a shared date, dated and undated instances, no date at all.

    python scripts/gen_test_dates.py <project>/data.db out.csv [--seed 42]

Import with the "id" key and both columns in instance mode: in image mode every instance of
an image gets the same value.
"""
import argparse
import csv
import random
import sqlite3
from collections import Counter, defaultdict
from datetime import date, timedelta


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('db', help="the project's data.db")
    parser.add_argument('out', help='CSV to write')
    parser.add_argument('--seed', type=int, default=42)
    args = parser.parse_args()

    rnd = random.Random(args.seed)
    con = sqlite3.connect(f'file:{args.db}?mode=ro', uri=True)
    by_sha1 = defaultdict(list)
    for iid, sha1 in con.execute('select id, sha1 from instances order by id'):
        by_sha1[sha1].append(iid)
    con.close()

    def rand_date(year=None):
        if year is None:
            year = rnd.randint(1850, 2020) if rnd.random() < 0.7 else rnd.randint(1500, 1849)
        return date(year, 1, 1) + timedelta(days=rnd.randrange(365))

    def near(d):
        gap = rnd.choice([1, 5, 30, 120])
        return rand_date(min(2020, max(1500, d.year + rnd.choice([-1, 1]) * rnd.randint(1, gap))))

    values, cases = {}, Counter()
    for ids in by_sha1.values():
        if len(ids) == 1:
            values[ids[0]] = None if rnd.random() < 0.05 else rand_date()
            cases['1 instance, ' + ('undated' if values[ids[0]] is None else 'dated')] += 1
            continue
        r = rnd.random()
        base = rand_date()
        if r < 0.70:
            values[ids[0]] = base
            for iid in ids[1:]:
                values[iid] = near(base)
            case = 'different dates'
        elif r < 0.85:
            for iid in ids:
                values[iid] = base
            case = 'same date'
        elif r < 0.93:
            values[ids[0]] = base
            for iid in ids[1:]:
                values[iid] = None
            case = 'one dated, others undated'
        else:
            for iid in ids:
                values[iid] = None
            case = 'undated'
        cases[f'{len(ids)} instances, {case}'] += 1

    with open(args.out, 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f, delimiter=';')
        w.writerow(['id', 'date_fictive[date]', 'annee_fictive[number]'])
        for iid in sorted(values):
            d = values[iid]
            w.writerow([iid, d.isoformat() if d else '', d.year if d else ''])

    for case, n in sorted(cases.items()):
        print(f'{n:5d}  {case}')
    print(f'{len(values)} rows → {args.out}')


if __name__ == '__main__':
    main()
