"use strict";
// Everything here goes through the public API: bids by HTTP, and the state of the auction by
// WebSocket. The page never decides anything about money or about who leads.

const $ = (id) => document.getElementById(id);
const rupees = (paise) =>
  "₹" + (paise / 100).toLocaleString("en-IN", { maximumFractionDigits: 2 });
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const OPEN = ["live", "extended"];

let game = null; // the answer of the server when the game began
let state = null; // the newest live update
let skew = 0; // clock of the server minus clock of this device, in ms
let socket = null;
let shown = -1; // number of bids in the list

async function call(method, path, body, headers = {}) {
  if (game) headers.Authorization = `Bearer ${game.token}`;
  if (body) headers["Content-Type"] = "application/json";
  const reply = await fetch(path, { method, headers, body: body && JSON.stringify(body) });
  const data = await reply.json().catch(() => ({}));
  if (!reply.ok) {
    const text = typeof data.detail === "string" ? data.detail : `Error ${reply.status}`;
    throw Object.assign(new Error(text), { status: reply.status, code: data.error });
  }
  return data;
}

function say(where, text, bad = false) {
  $(where).textContent = text;
  $(where).dataset.kind = bad ? "bad" : "";
}

async function begin(auction) {
  $("play").disabled = $("again").disabled = true;
  say("intro-note", "");
  const slow = setTimeout(
    () => say("intro-note", "Waking the server. This can take up to a minute."), 1500);
  try {
    game = null;
    const joined = auction ? `/${auction}/join` : "";
    open(await call("POST", `/demo/auctions${joined}`));
  } catch (error) {
    leave();
    const offline = !error.status || error.status >= 500;
    say("intro-note", offline ? "The server did not answer. Please try again." : error.message, true);
  } finally {
    clearTimeout(slow);
    $("play").disabled = $("again").disabled = false;
  }
}

function leave() {
  game = null;
  sessionStorage.removeItem("game");
  history.replaceState(null, "", location.pathname);
  $("intro").hidden = false;
  $("auction").hidden = $("wallet").hidden = true;
  $("play").textContent = "Start an auction";
}

function open(found) {
  game = found;
  state = null;
  shown = -1;
  sessionStorage.setItem("game", JSON.stringify(game));
  history.replaceState(null, "", `?auction=${game.auction.id}`);
  $("title").textContent = game.title;
  $("description").textContent = game.description;
  $("balance").textContent = rupees(game.balance);
  $("bids").replaceChildren();
  $("no-bids").hidden = false;
  $("amount").value = "";
  say("message", "");
  $("intro").hidden = $("result").hidden = true;
  $("auction").hidden = $("wallet").hidden = $("bidding").hidden = $("invite").hidden = false;
  draw();
  watch();
}

function watch() {
  if (socket) socket.close();
  const mine = game;
  const url = `${location.origin.replace("http", "ws")}/auctions/${game.auction.id}/live`;
  const now = (socket = new WebSocket(url));
  now.onmessage = ({ data }) => {
    if (mine !== game || now !== socket) return;
    const update = JSON.parse(data);
    if (state && update.version <= state.version) return;
    skew = update.sent_at * 1000 - Date.now();
    const wasOpen = !state || OPEN.includes(state.status);
    state = update;
    draw();
    list();
    if (wasOpen && !OPEN.includes(state.status)) finish(mine);
  };
  now.onclose = async () => {
    await wait(1000);
    if (mine === game && now === socket && (!state || OPEN.includes(state.status))) watch();
  };
}

const minimum = () =>
  state && state.price ? state.price + game.auction.min_increment : game.auction.starting_price;

function draw() {
  const price = state && state.price;
  const you = state && state.leader_id === game.player_id;
  $("board").dataset.leader = !price ? "none" : you ? "you" : "other";
  const over = state && !OPEN.includes(state.status);
  $("leader").textContent = over ? "Final price" : !price ? "Bidding starts at" : you ? "You lead" : "Somebody else leads";
  $("price").textContent = rupees(price || game.auction.starting_price);
  const buttons = [0, 20000, 50000].map((more) => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = `Bid ${rupees(minimum() + more)}`;
    button.onclick = () => bid(minimum() + more);
    return button;
  });
  // Replacing a button while somebody presses it would lose the click.
  $("quick").children.length
    ? [...$("quick").children].forEach((old, n) => (old.textContent = buttons[n].textContent))
    : $("quick").replaceChildren(...buttons);
  tick();
}

function tick() {
  if (!game) return;
  const running = !state || OPEN.includes(state.status);
  const end = Date.parse(state ? state.end_time : game.auction.end_time);
  const left = Math.max(0, Math.ceil((end - Date.now() - skew) / 1000));
  $("clock").textContent = running ? `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}` : "";
  $("clock-note").textContent = !running ? "Bidding is over" : left ? "left" : "closing";
}
setInterval(tick, 250);

async function bid(amount) {
  const mine = game;
  say("message", "");
  // The same key for each attempt, so that a repeated bid never counts twice.
  const key = [...crypto.getRandomValues(new Uint8Array(16))].map((b) => b.toString(16)).join("-");
  for (let attempt = 1; ; attempt++) {
    try {
      const result = await call("POST", `/auctions/${mine.auction.id}/bids`, { amount },
        { "Idempotency-Key": key });
      if (mine !== game) return;
      $("amount").value = "";
      say("message", result.leading ? "Your bid leads."
        : `Your ${rupees(amount)} was beaten at once. Somebody set a higher maximum.`);
      return;
    } catch (error) {
      if (mine !== game) return;
      if ((!error.status || error.status >= 500) && attempt < 4) {
        await wait(500 * attempt);
        continue;
      }
      const texts = {
        bid_too_low: `${rupees(amount)} is too low. The least you can bid is ${rupees(minimum())}.`,
        outbid_by_proxy: `Somebody had already offered ${rupees(amount)} as a maximum, and the first one wins a tie.`,
        auction_not_live: "Too late. The auction is over.",
      };
      say("message", texts[error.code] || error.message || "No answer. Please try again.", true);
      return;
    }
  }
}

async function list() {
  if (!state || state.sequence === shown) return;
  const mine = game;
  const wanted = (shown = state.sequence);
  try {
    const { items } = await call("GET", `/auctions/${mine.auction.id}/bids?limit=50`);
    if (mine !== game || wanted !== shown) return;
    $("no-bids").hidden = items.length > 0;
    $("bids").replaceChildren(...items.map((bid) => {
      const row = document.createElement("li");
      const who = document.createElement("span");
      const amount = document.createElement("span");
      const you = bid.bidder_id === mine.player_id;
      row.className = you ? "you" : "";
      who.textContent = you ? "You" : `Bidder ${bid.bidder_id}`;
      amount.textContent = rupees(bid.amount);
      row.append(who, amount);
      return row;
    }));
  } catch {
    shown = -1; // the next update tries again
  }
}

async function escrow(mine, ...wanted) {
  for (let n = 0; n < 60 && mine === game; n++) {
    try {
      const found = await call("GET", `/auctions/${mine.auction.id}/escrow`);
      if (wanted.includes(found.state)) return found.state;
    } catch {} // it does not exist yet, or there was no answer
    await wait(500);
  }
  return "";
}

async function wallet(mine) {
  const { balance } = await call("GET", "/demo/me");
  if (mine === game) $("balance").textContent = rupees(balance);
}

function step(id) {
  $(id).classList.add("done");
}

async function finish(mine) {
  $("bidding").hidden = $("invite").hidden = true;
  $("result").hidden = false;
  $("steps").hidden = $("next").hidden = true;
  document.querySelectorAll("#steps li").forEach((row) => row.classList.remove("done"));
  if (!state.price) return void ($("outcome").textContent = "Nobody bid.");
  const price = rupees(state.price);
  if (state.leader_id !== mine.player_id) {
    return void ($("outcome").textContent = `Sold to somebody else for ${price}.`);
  }
  $("outcome").textContent = `Sold to you for ${price}.`;
  try {
    const held = await escrow(mine, "awaiting_delivery", "releasing", "completed", "failed");
    if (mine !== game) return;
    await wallet(mine);
    if (held === "failed") {
      $("outcome").textContent = `You won at ${price}, but you do not have that much. The sale is cancelled.`;
      return;
    }
    if (!held) throw new Error();
    $("steps").hidden = false;
    step("step-held");
    if (held !== "awaiting_delivery") return paid(mine);
    if (state.status === "shipped") return shipped(mine);
    offer("Ask the seller to ship", async () => {
      await call("POST", `/demo/auctions/${mine.auction.id}/ship`);
      shipped(mine);
    });
  } catch {
    if (mine === game) $("outcome").textContent += " The payment is still being worked on.";
  }
}

function shipped(mine) {
  step("step-shipped");
  offer("Confirm that it arrived", async () => {
    await call("POST", `/auctions/${mine.auction.id}/confirm-delivery`);
    await paid(mine);
  });
}

async function paid(mine) {
  step("step-shipped");
  $("next").hidden = true;
  if ((await escrow(mine, "completed")) && mine === game) step("step-paid");
}

function offer(text, action) {
  const button = $("next");
  button.textContent = text;
  button.hidden = button.disabled = false;
  button.onclick = async () => {
    button.disabled = true;
    try {
      await action();
    } catch {
      button.disabled = false;
      button.textContent = `${text} (try again)`;
    }
  };
}

$("play").onclick = () => begin(new URLSearchParams(location.search).get("auction"));
$("again").onclick = () => begin();
$("bidding").onsubmit = (event) => {
  event.preventDefault();
  const amount = Math.round(Number($("amount").value.replace(/[₹,\s]/g, "")) * 100);
  if (amount > 0 && Number.isSafeInteger(amount)) bid(amount);
  else say("message", "Type an amount, such as 1500.", true);
};
$("copy").onclick = async () => {
  try {
    await navigator.clipboard.writeText(location.href);
    $("copy").textContent = "Copied";
  } catch {
    $("copy").textContent = location.href;
  }
};

// After a reload, go on with the same game. A link from somebody else joins their auction.
const linked = new URLSearchParams(location.search).get("auction");
const saved = JSON.parse(sessionStorage.getItem("game") || "null");
if (saved && String(saved.auction.id) === linked) {
  open(saved);
  wallet(saved).catch(() => leave());
} else if (linked && /^\d+$/.test(linked)) {
  $("play").textContent = "Join this auction";
} else {
  history.replaceState(null, "", location.pathname);
}
