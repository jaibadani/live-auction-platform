"""A live auction in the terminal: you bid against a computer rival.

Runs inside the API container, see scripts/demo.sh. Everything goes through the public HTTP API
and the WebSocket, except for making the admin who fills the wallets.

    python -m app.demo             bid yourself
    python -m app.demo --auto      watch a whole sale without typing
"""

import argparse
import json
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta

from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

from app.infra.db import get_sessionmaker
from app.infra.models import Role
from app.services import accounts

WALLET, START, STEP, RIVAL_MAX = 1_000_000, 100_000, 5_000, 200_000  # paise


class Refused(Exception):
    pass


def rupees(paise: int) -> str:
    return f"₹{paise / 100:,.0f}"


class Person:
    def __init__(self, api: str, email: str, password: str, role: str | None = None) -> None:
        self.api, self.email, self.token = api, email, ""
        login = {"email": email, "password": password}
        if role:
            self.call("POST", "/auth/register", login | {"role": role})
        self.token = self.call("POST", "/auth/login", login)["access_token"]
        self.id = self.call("GET", "/me")["user_id"]

    def call(self, method: str, path: str, body: dict | None = None) -> dict:
        headers = {"Content-Type": "application/json", "Idempotency-Key": secrets.token_hex(16)}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.api + path, data, headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=15) as reply:
                return json.load(reply)
        except urllib.error.HTTPError as error:
            raise Refused(json.loads(error.read()).get("detail", error.reason)) from None

    def balance(self) -> str:
        return rupees(self.call("GET", "/me")["balance"])


class Screen(threading.Thread):
    """Prints every change of the auction, as the WebSocket reports it."""

    def __init__(self, url: str, names: dict[int, str]) -> None:
        super().__init__(daemon=True)
        self.url, self.names, self.over = url, names, threading.Event()
        self.leader: int | None = None

    def run(self) -> None:
        seen = None
        while not self.over.is_set():
            try:
                with connect(self.url) as socket:
                    for text in socket:
                        state = json.loads(text)
                        self.leader = state["leader_id"]
                        now = (state["price"], self.leader, state["end_time"])
                        if state["status"] not in ("live", "extended"):
                            return self.over.set()
                        if state["price"] and now != seen:
                            seen = now
                            self.show(state)
            except (OSError, WebSocketException):
                time.sleep(1)

    def show(self, state: dict) -> None:
        left = (datetime.fromisoformat(state["end_time"]) - datetime.now(UTC)).total_seconds()
        who = self.names[self.leader]
        print(f"  LIVE  {rupees(state['price'])}, {who} leading, {max(0, left):.0f} s left")


def wait_for(person: Person, path: str, *states: str) -> str:
    """The money moves in the background, a moment after the auction."""
    for _ in range(60):
        try:
            state = person.call("GET", path)["state"]
            if state in states:
                return state
        except Refused:
            pass  # not there yet
        time.sleep(0.5)
    sys.exit(f"Still not {states[0]} after 30 seconds. See docs/runbook.md.")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--auto", action="store_true", help="bid without asking")
    parser.add_argument("--seconds", type=int, default=90, help="length of the auction")
    parser.add_argument("--api", default="http://api:8000")
    parser.add_argument("--live", default="ws://live:8000")
    args = parser.parse_args()

    run, password = secrets.token_hex(3), secrets.token_urlsafe(12)
    with get_sessionmaker()() as session:
        accounts.register(session, f"admin-{run}@example.com", password, Role.ADMIN)
    admin = Person(args.api, f"admin-{run}@example.com", password)
    seller = Person(args.api, f"seller-{run}@example.com", password, "seller")
    you = Person(args.api, f"you-{run}@example.com", password, "buyer")
    rival = Person(args.api, f"rival-{run}@example.com", password, "buyer")
    for person in (you, rival):
        admin.call("POST", f"/admin/wallets/{person.id}/credit", {"amount": WALLET})

    now = datetime.now(UTC)
    item = seller.call("POST", "/items", {"title": f"Vintage camera {run}"})
    auction = seller.call(
        "POST",
        "/auctions",
        {
            "item_id": item["id"],
            "category": "demo",
            "starting_price": START,
            "min_increment": STEP,
            "start_time": now.isoformat(),
            "end_time": (now + timedelta(seconds=args.seconds)).isoformat(),
        },
    )
    path = f"/auctions/{auction['id']}"
    try:
        seller.call("POST", f"{path}/start")
    except Refused:
        pass  # the scheduler was faster

    print(
        f"\nA vintage camera is for sale. Bids start at {rupees(START)}, steps of {rupees(STEP)}."
    )
    print(f"You have {you.balance()}. A rival bids against you, up to a secret maximum.\n")
    screen = Screen(f"{args.live}{path}/live", {you.id: "you are", rival.id: "the rival is"})
    screen.start()
    rival.call("PUT", f"{path}/proxy-bid", {"max_amount": RIVAL_MAX})
    time.sleep(1)

    if not args.auto:
        print("\nType an amount in rupees and press Enter. Try a low one, too, to see it refused.")
        print("A bid in the last 30 seconds gives everybody 30 seconds more.\n")
    offers = iter((90_000, 120_000, 160_000, 210_000))  # too low, outbid, outbid, winning

    def bid_in_turn() -> None:
        while not screen.over.is_set():
            if args.auto:
                amount = next(offers, None)
                if amount is None:
                    return
                time.sleep(2)
                print(f"> {amount // 100}")
            else:
                line = sys.stdin.readline()
                if not line:
                    return
                try:
                    amount = round(float(line.strip().lstrip("₹").replace(",", "")) * 100)
                except (ValueError, OverflowError):
                    print("  Type a number, such as 1500.")
                    continue
            try:
                result = you.call("POST", f"{path}/bids", {"amount": amount})
                if not result["leading"]:
                    print("  Accepted, but the rival outbid you at once.")
            except Refused as refusal:
                # The API speaks of paise.
                text = re.sub(r"\d+", lambda paise: rupees(int(paise[0])), str(refusal))
                print(f"  Refused: {text}")

    threading.Thread(target=bid_in_turn, daemon=True).start()
    screen.over.wait()

    sale = seller.call("GET", path)
    print(f"\nThe auction is over at {rupees(sale['current_price'])}.")
    if sale["high_bidder_id"] != you.id:
        print("The rival won. Run the demo again and bid higher.\n")
        return
    print("You won!")
    escrow = f"{path}/escrow"
    if wait_for(you, escrow, "awaiting_delivery", "failed") == "failed":
        print(f"But you have only {you.balance()}, so the payment failed. The sale is cancelled.\n")
        return
    print(f"1. The money is held safely.   You: {you.balance()}   Seller: {seller.balance()}")
    seller.call("POST", f"{path}/ship")
    print("2. The seller has shipped the camera.")
    you.call("POST", f"{path}/confirm-delivery")
    wait_for(you, escrow, "completed")
    print(f"3. You confirmed the delivery. You: {you.balance()}   Seller: {seller.balance()}\n")


if __name__ == "__main__":
    main()
