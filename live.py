"""KOSPI 200 futures–spot fair-value monitor for daily CSV replay."""
import argparse
import csv
import json
import math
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
