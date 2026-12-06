# src/presentation/cli/rank_cli.py
import argparse
import csv
from pathlib import Path

def parse_args():
    p = argparse.ArgumentParser("rank_cli")
    p.add_argument("--objective", default="net_pnl", help="метрика для сортировки (по убыванию)")
    p.add_argument("--top-k", type=int, default=50)
    p.add_argument("--auto-min-trades", action="store_true")
    p.add_argument("--neighbor-radius", type=int, default=1)   # заглушка
    p.add_argument("--robust-pos-share", type=float, default=0.55)  # заглушка
    p.add_argument("--in", dest="inp", default="reports/sweep_full.csv")
    p.add_argument("--out-top", default="reports/top_ranked.csv")
    p.add_argument("--out-robust", default="reports/top_robust.csv")
    return p.parse_args()

def read_rows(csv_path: Path):
    with open(csv_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        rows = list(reader)
    # приведение типов
    for r in rows:
        for k, v in list(r.items()):
            try:
                if v.strip() == "":
                    r[k] = None
                elif "." in v or "e" in v.lower():
                    r[k] = float(v)
                else:
                    r[k] = int(v)
            except Exception:
                pass
    return rows

def write_rows(csv_path: Path, rows):
    if not rows:
        return
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        for r in rows:
            writer.writerow({k: ("" if v is None else v) for k, v in r.items()})

def main():
    args = parse_args()
    rows = read_rows(Path(args.inp))

    # фильтр min_trades — если включён авто-режим, возьмём нижнюю четверть как порог
    if args.auto_min_trades and rows and "trades" in rows[0]:
        trades = sorted(r.get("trades", 0) for r in rows if isinstance(r.get("trades"), (int, float)))
        if trades:
            thr = trades[len(trades) // 4]
            rows = [r for r in rows if (r.get("trades") or 0) >= thr]

    # сортируем по objective
    rows = sorted(rows, key=lambda r: (r.get(args.objective) or float("-inf")), reverse=True)
    top = rows[: args.top_k]
    write_rows(Path(args.out_top), top)

    # простейший «робастный» отбор — половина top_k с более ровной metrica/trades
    robust = sorted(top, key=lambda r: (-(r.get(args.objective) or 0) / max(1, (r.get("trades") or 1))))
    write_rows(Path(args.out_robust), robust[: max(1, args.top_k // 2)])

if __name__ == "__main__":
    main()
