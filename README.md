"""Monitor intraday KOSPI 200 cash-index and futures-book updates."""
import argparse
import json
import math
import os
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen

KST = timezone(timedelta(hours=9))
INDEX = "H0UPCNT0"
FUTURE = "H0IFASP0"
APPROVAL_URL = "https://openapi.koreainvestment.com:9443/oauth2/Approval"

def approval_key():
    body = {
        "grant_type": "client_credentials",
        "appkey": os.environ["KIS_APP_KEY"],
        "secretkey": os.environ["KIS_APP_SECRET"],
    }
    request = Request(APPROVAL_URL, json.dumps(body).encode(),
                      {"Content-Type": "application/json"})
    with urlopen(request, timeout=10) as response:
        return json.load(response)["approval_key"]


def decode(frame, symbols, now):
    marker, channel, count, data = frame.split("|", 3)
    if marker != "0" or channel not in symbols:
        return
    fields = data.split("^")
    count = int(count)
    if count < 1 or len(fields) % count:
        raise ValueError("Malformed KIS quote frame")
    width = len(fields) // count
    if (channel == FUTURE and width != 38) or width < 3:
        raise ValueError("Unexpected KIS field layout")
    for offset in range(0, len(fields), width):
        row = fields[offset:offset + width]
        if row[0] != symbols[channel]:
            continue
        stamp = datetime.combine(now.date(), datetime.strptime(row[1], "%H%M%S").time(), KST)
        if channel == INDEX:
            yield channel, stamp, (float(row[2]),)
        else:
            yield channel, stamp, (float(row[7]), float(row[2]), int(row[27]), int(row[22]))


def stream(symbols):
    from websockets.sync.client import connect
    key = approval_key()
    with connect("ws://ops.koreainvestment.com:21000", open_timeout=10) as ws:
        for channel, symbol in symbols.items():
            ws.send(json.dumps({
                "header": {"approval_key": key, "custtype": "P", "tr_type": "1",
                           "content-type": "utf-8"},
                "body": {"input": {"tr_id": channel, "tr_key": symbol}},
            }))
        while True:
            message = ws.recv()
            if isinstance(message, bytes):
                message = message.decode()
            if message.startswith("0|"):
                yield from decode(message, symbols, datetime.now(KST))
            elif message.startswith("{"):
                control = json.loads(message)
                if control["header"]["tr_id"] == "PINGPONG":
                    ws.pong(message.encode())
                elif control.get("body", {}).get("rt_cd") != "0":
                    raise ValueError("KIS rejected subscription; check symbols and entitlement")


def demo():
    for bid in (400.1, 401.4, 401.5, 400.1, 398.8):
        now = datetime.now(KST)
        yield INDEX, now, (400.0,)
        yield FUTURE, now, (bid, bid + 0.05, 3, 2)
        time.sleep(0.2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--index-code")
    parser.add_argument("--future-code")
    parser.add_argument("--expiry", type=date.fromisoformat)
    parser.add_argument("--rate", type=float)
    parser.add_argument("--dividend-yield", type=float)
    parser.add_argument("--buffer-pt", type=float)
    parser.add_argument("--max-age-sec", type=float, default=5)
    args = parser.parse_args()
    if args.demo:
        expiry = datetime.now(KST).date() + timedelta(days=10)
        rate, div, buffer = 0.03, 0.02, 0.5
        symbols = {INDEX: "DEMO-INDEX", FUTURE: "DEMO-FUT"}
        feed = demo()
    else:
        expiry, rate, div, buffer = args.expiry, args.rate, args.dividend_yield, args.buffer_pt
        symbols = {INDEX: args.index_code, FUTURE: args.future_code}
        if not all(symbols.values()) or None in (expiry, rate, div, buffer):
            parser.error("supply both contract codes, expiry, rate, dividend yield and buffer")
        feed = stream(symbols)
    if not all(map(math.isfinite, (rate, div, buffer, args.max_age_sec))) or min(buffer, args.max_age_sec) <= 0:
        parser.error("invalid model parameters")
    cache = {}
    active = None
    path = Path("logs") / ("stream-demo.jsonl" if args.demo else "live-signals.jsonl")
    path.parent.mkdir(exist_ok=True)
    with path.open("a", encoding="utf-8") as journal:
        for channel, stamp, values in feed:
            now = datetime.now(KST)
            if expiry <= now.date():
                raise ValueError("select a pre-expiry futures contract")
            if channel in cache and stamp < cache[channel][0]:
                continue
            cache[channel] = stamp, values
            if len(cache) < 2:
                continue
            if any(not 0 <= (now - ts).total_seconds() <= args.max_age_sec for ts, _ in cache.values()):
                active = None
                continue
            spot = cache[INDEX][1][0]
            bid, ask, bid_qty, ask_qty = cache[FUTURE][1]
            if not (all(map(math.isfinite, (spot, bid, ask))) and spot > 0
                    and 0 < bid <= ask and min(bid_qty, ask_qty) > 0):
                active = None
                continue
            fair = spot * math.exp((rate-div) * (expiry-now.date()).days / 365)
            sell, buy = bid-fair, fair-ask
            direction = "cash_and_carry" if sell > buffer else "reverse_cash_and_carry" if buy > buffer else None
            print(f"{now:%H:%M:%S} SPOT {spot:.2f} FAIR {fair:.2f} "
                  f"SELL_GAP {sell:+.2f} pt BUY_GAP {buy:+.2f} pt", flush=True)
            if direction and direction != active:
                event = dict(time=now.isoformat(), direction=direction, index=symbols[INDEX],
                             future=symbols[FUTURE], spot=spot, bid=bid, ask=ask, bid_qty=bid_qty,
                             ask_qty=ask_qty, spot_time=cache[INDEX][0].isoformat(),
                             future_time=cache[FUTURE][0].isoformat(), fair=fair, expiry=str(expiry),
                             rate=rate, dividend_yield=div, buffer_pt=buffer,
                             excess_pt=max(sell, buy)-buffer)
                journal.write(json.dumps(event) + "\n")
                journal.flush()
                print(f"  [SIGNAL] {direction} excess={event['excess_pt']:+.2f} pt", flush=True)
            active = direction


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
