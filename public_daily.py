"""Download FSC daily observations for one KOSPI 200 futures maturity."""
import argparse
import json
import math
import os
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen

KST = timezone(timedelta(hours=9))
ROOT = "https://apis.data.go.kr/1160100/"
INDEX = "GetMarketIndexInfoService_V2/getStockMarketIndex"
FUTURES = "service/GetDerivativeProductInfoService/getStockFuturesPriceInfo"


def fetch(operation, key, params):
    rows = []
    page = 1
    while True:
        query = urlencode(dict(params, serviceKey=key, resultType="json",
                               pageNo=page, numOfRows=100))
        try:
            with urlopen(ROOT + operation + "?" + query, timeout=20) as response:
                payload = json.load(response)["response"]
        except HTTPError as err:
            raise RuntimeError(f"{operation}: HTTP {err.code}; check portal access and endpoint") from None
        except (ValueError, KeyError, URLError, TimeoutError):
            raise RuntimeError(f"{operation}: unsuccessful request; check key and portal response") from None
        code = str(payload["header"]["resultCode"])
        if code not in ("00", "0", "0000"):
            raise RuntimeError(f"{operation}: portal resultCode {code}")
        body = payload["body"]
        if int(body["totalCount"]) == 0:
            return []
        items = (body["items"] or {}).get("item", [])
        if isinstance(items, dict):
            items = [items]
        if not items:
            raise ValueError("incomplete API page")
        rows.extend(items)
        if len(rows) >= int(body["totalCount"]):
            return rows
        page += 1


def series(rows, field, name):
    values = {}
    for row in rows:
        if row[field] != name:
            continue
        day = datetime.strptime(row["basDt"], "%Y%m%d").date()
        if row["clpr"] in ("", None, "-"):
            continue
        price = float(str(row["clpr"]).replace(",", ""))
        if not math.isfinite(price) or price <= 0:
            continue
        if day in values:
            raise ValueError(f"ambiguous {name} on {day}")
        values[day] = price
    return values


def collect(args, key):
    today = datetime.now(KST).date()
    end = min(today, args.expiry - timedelta(days=1))
    params = dict(beginBasDt=args.start.strftime("%Y%m%d"), endBasDt=end.strftime("%Y%m%d"))
    spot = series(fetch(INDEX, key, dict(params, idxNm=args.index)), "idxNm", args.index)
    future = series(fetch(FUTURES, key, dict(params, itmsNm=args.contract)), "itmsNm", args.contract)
    days = sorted(d for d in spot.keys() & future.keys() if args.start <= d <= end)
    if not days:
        raise ValueError(f"No matched closes. Index rows={len(spot)}, contract rows={len(future)}. Check names and dates.")
    args.db.parent.mkdir(parents=True, exist_ok=True)
    model = json.dumps([args.index, args.contract, str(args.expiry), str(args.start),
                        args.rate, args.dividend_yield, args.buffer_pt], ensure_ascii=False)
    previous = "inside"
    with sqlite3.connect(args.db) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS daily (
            model TEXT, day TEXT, spot REAL, future REAL, fair REAL, basis_pt REAL,
            gap_pt REAL, direction TEXT, entry INTEGER, PRIMARY KEY(model, day))""")
        for day in days:
            fair = spot[day] * math.exp((args.rate-args.dividend_yield)*(args.expiry-day).days/365)
            gap = future[day] - fair
            direction = "inside"
            if gap > args.buffer_pt:
                direction = "cash_and_carry"
            elif gap < -args.buffer_pt:
                direction = "reverse_cash_and_carry"
            entry = direction != "inside" and direction != previous
            basis = future[day] - spot[day]
            record = (model, day.isoformat(), spot[day], future[day], fair, basis, gap, direction, entry)
            status = db.execute("SELECT * FROM daily WHERE model=? AND day=?", record[:2]).fetchone()
            if status != record:
                db.execute("INSERT OR REPLACE INTO daily VALUES (?,?,?,?,?,?,?,?,?)", record)
                print(f"{day}  BASIS {basis:+.2f} pt  GAP {gap:+.2f} pt"
                      + (f"  [SIGNAL] {direction}" if entry else ""))
            previous = direction
    print(f"Latest matched close: {days[-1]}; {len(days)} days; {args.db}", flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--contract", required=True, help="exact standard KOSPI 200 futures name")
    p.add_argument("--index", default="코스피 200")
    p.add_argument("--expiry", required=True, type=date.fromisoformat)
    p.add_argument("--start", required=True, type=date.fromisoformat)
    p.add_argument("--rate", type=float, default=0.03)
    p.add_argument("--dividend-yield", type=float, default=0.02)
    p.add_argument("--buffer-pt", type=float, default=0.50)
    p.add_argument("--watch", action="store_true", help="repeat hourly while running")
    p.add_argument("--db", type=Path, default=Path("data/public-daily.sqlite3"))
    args = p.parse_args()
    key = os.getenv("DATA_GO_KR_KEY")
    if not key:
        p.error("set DATA_GO_KR_KEY to the portal's decoded service key")
    if args.start >= args.expiry or not all(map(math.isfinite, (args.rate, args.dividend_yield, args.buffer_pt))) or args.buffer_pt <= 0:
        p.error("invalid date range or model parameters")
    while True:
        try:
            collect(args, key)
        except (ValueError, KeyError, RuntimeError) as err:
            if not args.watch:
                p.exit(1, f"{err}\n")
            print(err, flush=True)
        if not args.watch:
            return
        time.sleep(3600)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
