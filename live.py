"""KOSPI 200 futures–spot fair-value monitor for daily CSV replay."""
import argparse
import csv
import json
import math
from datetime import date
from pathlib import Path


def prices(path):
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        if not {"date", "close"}.issubset(reader.fieldnames or []):
            raise ValueError(f"{path}: expected date,close columns")
        result = {}
        for row in reader:
            day = date.fromisoformat(row["date"])
            close = float(row["close"])
            if day in result or not (math.isfinite(close) and close > 0):
                raise ValueError(f"{path}:{reader.line_num}: duplicate date or invalid close")
            result[day] = close
        return result


def replay(spot, futures, expiry, rate, dividend_yield, buffer_pt, journal):
    days = sorted(spot.keys() & futures.keys())
    if not days:
        raise ValueError("spot and futures have no common trading dates")
    if days[-1] >= expiry:
        raise ValueError("use pre-expiry closes for a single futures contract")
    active = None
    for day in days:
        days_to_expiry = (expiry - day).days
        fair = spot[day] * math.exp((rate - dividend_yield) * days_to_expiry / 365)
        basis = futures[day] - spot[day]
        gap = futures[day] - fair
        direction = None
        if gap > buffer_pt:
            direction = "cash_and_carry_candidate"
        elif gap < -buffer_pt:
            direction = "reverse_cash_and_carry_candidate"
        print(f"{day}  SPOT {spot[day]:.2f}  FUT {futures[day]:.2f}  FAIR {fair:.2f}"
              f"  BASIS {basis:+.2f} pt  GAP {gap:+.2f} pt", flush=True)
        if direction and direction != active:
            event = {
                "date": day.isoformat(), "expiry": expiry.isoformat(),
                "days_to_expiry": days_to_expiry, "direction": direction,
                "spot_close": spot[day], "futures_close": futures[day],
                "fair_futures": fair, "basis_pt": basis, "gap_pt": gap,
                "buffer_pt": buffer_pt, "excess_pt": abs(gap) - buffer_pt,
                "annual_rate": rate, "annual_dividend_yield": dividend_yield,
            }
            journal.write(json.dumps(event, allow_nan=False) + "\n")
            journal.flush()
            print(f"  [SIGNAL] {direction}  excess {event['excess_pt']:+.2f} pt", flush=True)
        active = direction


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--spot", type=Path)
    parser.add_argument("--futures", type=Path)
    parser.add_argument("--expiry", type=date.fromisoformat)
    parser.add_argument("--rate", type=float, help="annual rate as decimal, e.g. 0.03")
    parser.add_argument("--dividend-yield", type=float)
    parser.add_argument("--buffer-pt", type=float)
    parser.add_argument("--journal", type=Path)
    args = parser.parse_args()
    if args.demo:
        if any(value is not None for value in (args.spot, args.futures, args.expiry)):
            parser.error("--demo supplies its own data and expiry")
        examples = Path(__file__).resolve().parent / "examples"
        args.spot, args.futures = examples / "spot.csv", examples / "futures.csv"
        args.expiry = date(2026, 12, 10)
        args.rate = 0.03 if args.rate is None else args.rate
        args.dividend_yield = 0.02 if args.dividend_yield is None else args.dividend_yield
        args.buffer_pt = 0.5 if args.buffer_pt is None else args.buffer_pt
    elif any(value is None for value in (args.spot, args.futures, args.expiry,
                                         args.rate, args.dividend_yield, args.buffer_pt)):
        parser.error("CSV mode requires --spot, --futures, --expiry, --rate,"
                     " --dividend-yield and --buffer-pt")
    if (not all(map(math.isfinite, (args.rate, args.dividend_yield, args.buffer_pt)))
            or args.buffer_pt <= 0):
        parser.error("provide finite rates and a positive buffer")
    path = args.journal or Path("logs") / ("demo-signals.jsonl" if args.demo else "signals.jsonl")
    try:
        spot, futures = prices(args.spot), prices(args.futures)
        if spot.keys() != futures.keys():
            print(f"Unmatched dates skipped: spot={len(spot.keys() - futures.keys())}, "
                  f"futures={len(futures.keys() - spot.keys())}")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as journal:
            replay(spot, futures, args.expiry, args.rate, args.dividend_yield,
                   args.buffer_pt, journal)
    except (OSError, ValueError, TypeError, OverflowError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
