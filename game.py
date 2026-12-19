import random
import secrets
import time
from aiohttp import web

routes = web.RouteTableDef()

# --------------------------------------------------------------------------- #
# Game config                                                                 #
# --------------------------------------------------------------------------- #
MIN_BET = 1  # player-to-booth limits from MP10: 1..5
MAX_BET = 4  # cap so booth payouts (<=10) stay within MP10 booth limit
SESSION_TTL = 25 * 60  # prune stale sessions after 25 minutes

# memo -> session dict
SESSIONS = {}


# --------------------------------------------------------------------------- #
# Helpers                                                                     #
# --------------------------------------------------------------------------- #
def fresh_deck():
    ranks = ["A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K"]
    suits = ["S", "H", "D", "C"]
    deck = [(r, s) for r in ranks for s in suits]
    
    # Use secrets for better randomization and shuffle multiple times
    import secrets
    for _ in range(3):  # Shuffle 3 times for better randomization
        random.shuffle(deck)
    # Add one more shuffle with secrets-based randomization
    for i in range(len(deck) - 1, 0, -1):
        j = secrets.randbelow(i + 1)
        deck[i], deck[j] = deck[j], deck[i]
    
    return deck


def card_value(rank: str) -> int:
    if rank in ("J", "Q", "K"):
        return 10
    if rank == "A":
        return 11
    return int(rank)


def hand_value(cards):
    total = sum(card_value(r) for r, _ in cards)
    aces = sum(1 for r, _ in cards if r == "A")
    while total > 21 and aces:
        total -= 10
        aces -= 1
    return total


def is_blackjack(cards) -> bool:
    return len(cards) == 2 and hand_value(cards) == 21


def format_hand(cards):
    return [f"{r}{s}" for r, s in cards]


def new_memo() -> str:
    token = secrets.token_hex(4)
    return f"{token}-{int(time.time())}"


def prune_old_sessions() -> None:
    cutoff = time.time() - SESSION_TTL
    stale = [memo for memo, sess in SESSIONS.items() if sess["created"] < cutoff]
    for memo in stale:
        del SESSIONS[memo]


def session_payload(session, reveal_dealer: bool = False) -> dict:
    dealer_hand = session["dealer_cards"]
    if not reveal_dealer:
        dealer_hand_view = dealer_hand[:1] + [("?", "?")]
        dealer_total = None
    else:
        dealer_hand_view = dealer_hand
        dealer_total = hand_value(dealer_hand)
    return {
        "memo": session["memo"],
        "bet": session.get("bet"),
        "player": format_hand(session["player_cards"]),
        "dealer": format_hand(dealer_hand_view),
        "player_total": hand_value(session["player_cards"]),
        "dealer_total": dealer_total,
        "state": session["state"],
        "message": session.get("message", ""),
        "payout": session.get("payout", 0),
        "doubled": session.get("doubled", False),
        "player_name": session.get("player"),  # Player account name
    }


async def fetch_block(client, block_hash: str) -> dict | None:
    """Try to retrieve a block from bc_agent using common parameter names."""
    try:
        # Convert string to int if needed
        block_id = int(block_hash) if isinstance(block_hash, str) else block_hash
        async with client.post("/getlive", data=str(block_id)) as resp:
            data = await resp.json()
            if "error" not in data:
                return data
    except BaseException:
        pass
    return None


def extract_block_fields(data: dict) -> dict:
    # The data might have the change at top level or nested
    block = data.get("change", data.get("block", data))
    return {
        "dst": block.get("dst"),
        "src": block.get("src"),
        "n": block.get("n"),
        "memo": block.get("memo"),
        "hash": block.get("hash"),
    }


async def verify_payment(app, memo: str, block_hash: str, amount: int):
    """
    Return (ok, sender, error).
    ok True when block pays this booth with the matching memo + amount.
    """
    client = app["client"]
    data = await fetch_block(client, block_hash)
    if not data:
        return False, "", "Block not found on chain"
    blk = extract_block_fields(data)
    booth_user = app.get("booth_user", "user2_b")  # Get booth user from app
    if blk["dst"] != booth_user:
        return False, "", "Payment was not sent to this booth"
    if blk["memo"] != memo:
        return False, "", "Memo does not match this session"
    if blk["n"] != amount:
        return False, "", "Ticket amount does not match your bet"
    if not blk.get("src"):
        return False, "", "Could not identify sender"
    return True, blk["src"], ""


async def send_payout(app, player: str, memo: str, amount: int) -> dict:
    # Booth payouts must stay within MP10 limits (<=10 tickets).
    amount = min(amount, 10)
    client = app["client"]
    async with client.post("/transfer", json={"dst": player, "n": amount, "memo": memo}) as resp:
        try:
            data = await resp.json()
        except BaseException:
            return {"error": "Unexpected response from bc_agent"}
    return data


def resolve_round(session: dict) -> tuple[str, int]:
    """Determine round result and payout (tickets to send)."""
    bet = session["bet"]
    player_val = hand_value(session["player_cards"])
    dealer_val = hand_value(session["dealer_cards"])

    if player_val > 21:
        return "Bust. House keeps the tickets.", 0
    if dealer_val > 21:
        return "Dealer busts! You win.", bet * 2
    if is_blackjack(session["player_cards"]) and not is_blackjack(session["dealer_cards"]):
        bonus = bet // 2  # 3:2-ish payout, still within booth limit due to MAX_BET
        return "Blackjack! Premium payout.", bet * 2 + bonus
    if player_val > dealer_val:
        return "You beat the dealer!", bet * 2
    if player_val == dealer_val:
        return "Push. Your bet is returned.", bet
    return "Dealer wins. No payout.", 0


# --------------------------------------------------------------------------- #
# Routes                                                                      #
# --------------------------------------------------------------------------- #

@routes.get("/balance/{player}")
async def get_balance(request: web.Request) -> web.Response:
    """Get the current balance for a player from the blockchain."""
    player = request.match_info["player"]
    try:
        client = request.app["client"]
        async with client.get("/balances") as resp:
            balances = await resp.json()
            balance = balances.get(player, 20)  # Default starting balance is 20
            return web.json_response({"player": player, "balance": balance})
    except BaseException as e:
        return web.json_response({"error": str(e)}, status=500)


@routes.get("/session")
async def new_session(_request: web.Request) -> web.Response:
    prune_old_sessions()
    memo = new_memo()
    deck = fresh_deck()
    session = {
        "memo": memo,
        "created": time.time(),
        "deck": deck,
        "player_cards": [],
        "dealer_cards": [],
        "state": "await_payment",
        "doubled": False,
    }
    SESSIONS[memo] = session
    return web.json_response(
        {
            "memo": memo,
            "booth": USER,
            "min_bet": MIN_BET,
            "max_bet": MAX_BET,
            "instructions": "Send tickets to the booth with this memo, then paste the block hash to verify.",
        }
    )


@routes.post("/verify")
async def verify(request: web.Request) -> web.Response:
    try:
        payload = await request.json()
    except BaseException:
        return web.json_response({"error": "Invalid JSON"}, status=400)

    memo = payload.get("memo")
    block_hash = payload.get("block_hash", "").strip()
    amount = payload.get("amount")

    if not memo or memo not in SESSIONS:
        return web.json_response({"error": "Unknown session memo"}, status=400)
    if not block_hash:
        return web.json_response({"error": "Missing block hash"}, status=400)
    try:
        amount_int = int(amount)
    except Exception:
        return web.json_response({"error": "Amount must be an integer"}, status=400)
    if amount_int < MIN_BET or amount_int > MAX_BET:
        return web.json_response({"error": f"Bet must be between {MIN_BET} and {MAX_BET} tickets"}, status=400)

    session = SESSIONS[memo]
    if session["state"] != "await_payment":
        return web.json_response({"error": "Payment already verified for this session"}, status=400)

    ok, sender, err = await verify_payment(request.app, memo, block_hash, amount_int)
    if not ok:
        return web.json_response({"error": err}, status=400)

    deck = session["deck"]
    player_cards = [deck.pop(), deck.pop()]
    dealer_cards = [deck.pop(), deck.pop()]
    session.update(
        {
            "player_cards": player_cards,
            "dealer_cards": dealer_cards,
            "state": "player_turn",
            "bet": amount_int,
            "player": sender,
            "message": "Hit or stand?",
            "block_hash": block_hash,
            "doubled": False,
        }
    )
    if is_blackjack(player_cards):
        session["state"] = "dealer_turn"
        result_msg, payout = resolve_round(session)
        session["state"] = "finished"
        session["message"] = result_msg
        session["payout"] = payout
        if payout > 0:
            bc_result = await send_payout(request.app, sender, memo, payout)
            if "error" in bc_result:
                session["message"] += f" (Payout issue: {bc_result['error']})"
    return web.json_response(session_payload(session, reveal_dealer=session["state"] != "player_turn"))


@routes.post("/hit")
async def hit(request: web.Request) -> web.Response:
    try:
        payload = await request.json()
    except BaseException:
        return web.json_response({"error": "Invalid JSON"}, status=400)
    memo = payload.get("memo")
    session = SESSIONS.get(memo)
    if not session:
        return web.json_response({"error": "Unknown session"}, status=400)
    if session["state"] != "player_turn":
        return web.json_response({"error": "Round is not accepting hits"}, status=400)

    session["player_cards"].append(session["deck"].pop())
    if hand_value(session["player_cards"]) > 21:
        session["state"] = "finished"
        session["message"] = "Bust. Dealer keeps the bet."
        session["payout"] = 0
    else:
        session["message"] = "Hit or stand?"
    return web.json_response(session_payload(session, reveal_dealer=False))


@routes.post("/double")
async def double_down(request: web.Request) -> web.Response:
    try:
        payload = await request.json()
    except BaseException:
        return web.json_response({"error": "Invalid JSON"}, status=400)
    memo = payload.get("memo")
    session = SESSIONS.get(memo)
    if not session:
        return web.json_response({"error": "Unknown session"}, status=400)
    if session["state"] != "player_turn":
        return web.json_response({"error": "Round is not accepting double"}, status=400)
    if session.get("doubled"):
        return web.json_response({"error": "Already doubled"}, status=400)
    if len(session["player_cards"]) != 2:
        return web.json_response({"error": "Double is only allowed on the first decision"}, status=400)

    session["doubled"] = True
    session["bet"] = session["bet"] * 2  # virtual bet is now double the original
    session["player_cards"].append(session["deck"].pop())
    if hand_value(session["player_cards"]) > 21:
        session["state"] = "finished"
        session["message"] = "Bust after doubling. Dealer keeps the bet."
        session["payout"] = 0
        return web.json_response(session_payload(session, reveal_dealer=True))

    session["state"] = "dealer_turn"
    while hand_value(session["dealer_cards"]) < 17:
        session["dealer_cards"].append(session["deck"].pop())

    result_msg, payout = resolve_round(session)
    session["state"] = "finished"
    session["message"] = result_msg
    session["payout"] = payout
    if payout > 0:
        bc_result = await send_payout(request.app, session["player"], session["memo"], payout)
        if "error" in bc_result:
            session["message"] += f" (Payout issue: {bc_result['error']})"
    return web.json_response(session_payload(session, reveal_dealer=True))


@routes.post("/stand")
async def stand(request: web.Request) -> web.Response:
    try:
        payload = await request.json()
    except BaseException:
        return web.json_response({"error": "Invalid JSON"}, status=400)
    memo = payload.get("memo")
    session = SESSIONS.get(memo)
    if not session:
        return web.json_response({"error": "Unknown session"}, status=400)
    if session["state"] not in ("player_turn", "dealer_turn"):
        return web.json_response({"error": "Round already finished"}, status=400)

    session["state"] = "dealer_turn"
    while hand_value(session["dealer_cards"]) < 17:
        session["dealer_cards"].append(session["deck"].pop())

    result_msg, payout = resolve_round(session)
    session["state"] = "finished"
    session["message"] = result_msg
    session["payout"] = payout
    if payout > 0:
        bc_result = await send_payout(request.app, session["player"], session["memo"], payout)
        if "error" in bc_result:
            session["message"] += f" (Payout issue: {bc_result['error']})"
    return web.json_response(session_payload(session, reveal_dealer=True))


# --------------------------------------------------------------------------- #
# front-end                                                                   #
# --------------------------------------------------------------------------- #
INDEX_HTML = r"""
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Blackjack 21 | CS340 Carnival Booth</title>
  <style>
    * { margin: 0; padding: 0; box-sizing: border-box; }
    
    @keyframes dealCard {
        0% {
            transform: translateX(-200px) translateY(-100px) rotate(-15deg);
            opacity: 0;
        }
        60% {
            transform: translateX(10px) translateY(5px) rotate(2deg);
        }
        100% {
            transform: translateX(0) translateY(0) rotate(0deg);
            opacity: 1;
        }
    }
    
    @keyframes flipCard {
        0% {
            transform: rotateY(0deg);
        }
        50% {
            transform: rotateY(90deg);
        }
        100% {
            transform: rotateY(0deg);
        }
    }
    
    @keyframes winPulse {
        0%, 100% {
            transform: scale(1);
            box-shadow: 0 0 20px rgba(212,175,55,0.5);
        }
        50% {
            transform: scale(1.05);
            box-shadow: 0 0 40px rgba(212,175,55,0.8);
        }
    }
    
    @keyframes shake {
        0%, 100% { transform: translateX(0); }
        25% { transform: translateX(-10px); }
        75% { transform: translateX(10px); }
    }
    
    body {
        font-family: 'Arial', sans-serif;
        background: radial-gradient(ellipse at center, #1a472a 0%, #0d2818 100%);
        min-height: 100vh;
        display: flex;
        justify-content: center;
        align-items: center;
        padding: 10px;
    }
    #container {
        background: linear-gradient(180deg, #2a2a2a 0%, #1a1a1a 100%);
        border-radius: 10px;
        box-shadow: 0 15px 50px rgba(0,0,0,0.8), inset 0 1px 0 rgba(255,255,255,0.1);
        max-width: 900px;
        width: 100%;
        overflow: hidden;
    }
    h1 {
        background: linear-gradient(90deg, #d4af37 0%, #f4e5b0 50%, #d4af37 100%);
        color: #1a1a1a;
        text-align: center;
        padding: 12px;
        margin: 0;
        font-size: 1.6em;
        text-shadow: 0 2px 4px rgba(0,0,0,0.3);
        font-weight: 900;
        letter-spacing: 2px;
        border-bottom: 2px solid #b8960f;
    }
    #game {
        background: radial-gradient(ellipse at center, #0f6b3a 0%, #0a4d29 100%);
        padding: 20px 15px;
        position: relative;
        box-shadow: inset 0 0 100px rgba(0,0,0,0.4);
    }
    #game::before {
        content: '';
        position: absolute;
        top: 0; left: 0; right: 0; bottom: 0;
        background: 
            repeating-linear-gradient(0deg, transparent, transparent 2px, rgba(0,0,0,0.03) 2px, rgba(0,0,0,0.03) 4px),
            repeating-linear-gradient(90deg, transparent, transparent 2px, rgba(0,0,0,0.03) 2px, rgba(0,0,0,0.03) 4px);
        pointer-events: none;
    }
    .hand {
        margin: 12px 0;
        padding: 12px;
        background: rgba(0,0,0,0.2);
        border-radius: 8px;
        border: 1px solid rgba(255,255,255,0.1);
        position: relative;
        z-index: 1;
    }
    .hand h3 {
        margin-bottom: 8px;
        color: #f4e5b0;
        font-size: 1.1em;
        text-shadow: 0 2px 8px rgba(0,0,0,0.8);
        font-weight: 700;
        letter-spacing: 1px;
    }
    .cards {
        display: flex;
        gap: 10px;
        flex-wrap: wrap;
        min-height: 90px;
    }
    .card {
        display: inline-flex;
        flex-direction: column;
        align-items: center;
        justify-content: space-between;
        width: 65px;
        height: 90px;
        background: linear-gradient(180deg, #ffffff 0%, #f5f5f5 100%);
        border: 1px solid #ccc;
        border-radius: 8px;
        font-size: 20px;
        font-weight: 900;
        box-shadow: 
            0 6px 12px rgba(0,0,0,0.6),
            inset 0 1px 0 rgba(255,255,255,0.8),
            inset 0 -1px 0 rgba(0,0,0,0.1);
        transition: transform 0.3s ease, box-shadow 0.3s ease;
        padding: 6px 5px;
        position: relative;
        animation: dealCard 0.5s ease-out;
    }
    .card::before {
        content: '';
        position: absolute;
        top: 3px; left: 3px; right: 3px; bottom: 3px;
        border: 1px solid rgba(0,0,0,0.05);
        border-radius: 8px;
        pointer-events: none;
    }
    .card:hover {
        transform: translateY(-8px) rotate(2deg);
        box-shadow: 0 12px 24px rgba(0,0,0,0.7);
    }
    .card.flip {
        animation: flipCard 0.6s ease-in-out;
    }
    .card.red { color: #d32f2f; }
    .card.black { color: #1a1a1a; }
    .card-rank {
        font-size: 18px;
        font-weight: 900;
        line-height: 1;
        align-self: flex-start;
    }
    .card-suit {
        font-size: 30px;
        line-height: 1;
    }
    .actions {
        display: flex;
        gap: 12px;
        justify-content: center;
        flex-wrap: wrap;
        margin-top: 15px;
        position: relative;
        z-index: 1;
    }
    button {
        padding: 10px 24px;
        font-size: 14px;
        font-weight: 800;
        border: 2px solid rgba(0,0,0,0.3);
        border-radius: 50px;
        cursor: pointer;
        transition: all 0.2s;
        text-transform: uppercase;
        letter-spacing: 1px;
        box-shadow: 0 4px 0 rgba(0,0,0,0.3), 0 6px 15px rgba(0,0,0,0.4);
        position: relative;
        top: 0;
    }
    button:hover:not(:disabled) {
        top: 2px;
        box-shadow: 0 4px 0 rgba(0,0,0,0.3), 0 6px 15px rgba(0,0,0,0.4);
    }
    button:active:not(:disabled) {
        top: 6px;
        box-shadow: 0 0 0 rgba(0,0,0,0.3), 0 2px 10px rgba(0,0,0,0.4);
    }
    button:disabled {
        opacity: 0.4;
        cursor: not-allowed;
    }
    #hit { 
        background: linear-gradient(180deg, #4caf50 0%, #388e3c 100%);
        color: white;
        text-shadow: 0 2px 4px rgba(0,0,0,0.4);
    }
    #stand { 
        background: linear-gradient(180deg, #f44336 0%, #c62828 100%);
        color: white;
        text-shadow: 0 2px 4px rgba(0,0,0,0.4);
    }
    #restart { 
        background: linear-gradient(180deg, #d4af37 0%, #b8960f 100%);
        color: #1a1a1a;
        text-shadow: 0 1px 2px rgba(255,255,255,0.3);
    }
    #status {
        text-align: center;
        font-size: 1.1em;
        margin: 12px 0;
        padding: 10px;
        background: rgba(0,0,0,0.3);
        border: 2px solid rgba(212,175,55,0.5);
        border-radius: 8px;
        font-weight: 700;
        color: #f4e5b0;
        text-shadow: 0 2px 8px rgba(0,0,0,0.8);
        min-height: 40px;
        display: flex;
        align-items: center;
        justify-content: center;
        position: relative;
        z-index: 1;
        transition: all 0.3s ease;
    }
    #status.win {
        animation: winPulse 1s ease-in-out infinite;
        color: #4caf50;
        border-color: #4caf50;
    }
    #status.lose {
        animation: shake 0.5s ease-in-out;
        color: #f44336;
        border-color: #f44336;
    }
    #balance-display {
        text-align: center;
        font-size: 1.1em;
        margin: 12px 0;
        padding: 10px;
        background: linear-gradient(90deg, #d4af37 0%, #f4e5b0 50%, #d4af37 100%);
        color: #1a1a1a;
        border-radius: 8px;
        font-weight: 900;
        box-shadow: 0 3px 10px rgba(212,175,55,0.4), inset 0 1px 0 rgba(255,255,255,0.5);
        letter-spacing: 1px;
        position: relative;
        z-index: 1;
    }
    #payment-form {
        background: linear-gradient(180deg, #2a2a2a 0%, #1a1a1a 100%);
        border: 2px solid #d4af37;
        border-radius: 10px;
        padding: 15px;
        margin: 10px;
    }
    #payment-form h2 {
        color: #f4e5b0;
        margin-bottom: 12px;
        font-size: 1.3em;
        text-align: center;
        letter-spacing: 1.5px;
    }
    #payment-form input {
        width: 100%;
        padding: 10px;
        margin: 8px 0;
        border: 2px solid #444;
        background: #1a1a1a;
        color: #f4e5b0;
        border-radius: 6px;
        font-size: 14px;
    }
    #payment-form input:focus {
        outline: none;
        border-color: #d4af37;
        box-shadow: 0 0 10px rgba(212,175,55,0.3);
    }
    #payment-form button {
        width: 100%;
        margin-top: 18px;
    }
    #error {
        color: #ff6b6b;
        background: rgba(255,107,107,0.15);
        border: 2px solid #ff6b6b;
        padding: 16px;
        border-radius: 10px;
        margin: 18px;
        display: none;
        font-weight: 600;
    }
</style>
</head>
<body>
  <div id="container">
    <h1>BLACKJACK 21</h1>
    
    <div id="balance-display">
      Your Balance: <span id="playerBalance">--</span> tickets
    </div>

    <div id="payment-form">
      <h2>Start New Game</h2>
      <p style="text-align: center; color: #aaa; margin-bottom: 20px;">Session Memo: <strong id="memo" style="color: #f4e5b0;">loading...</strong></p>
      <p style="text-align: center; color: #aaa; margin-bottom: 20px;">Booth: <strong id="booth" style="color: #f4e5b0;">loading...</strong></p>
      <p style="text-align: center; color: #aaa; margin-bottom: 20px;">Bet Range: <strong id="range" style="color: #f4e5b0;">-</strong></p>
      
      <input id="bet" type="number" min="1" placeholder="Enter bet amount (1-4 tickets)" />
      <input id="blockHash" placeholder="Paste block hash from your wallet" />
      
      <button id="restart" onclick="verifyPayment()">Verify Payment & Deal</button>
      <button id="restart" onclick="startSession()" style="background: linear-gradient(180deg, #666 0%, #444 100%);">New Session</button>
      
      <div id="error"></div>
    </div>

    <div id="game">
      <div id="status">Place your bet and verify payment to start</div>
      
      <div class="hand">
        <h3>Dealer</h3>
        <div class="cards" id="dealerHand"></div>
        <p style="color: #f4e5b0; margin-top: 10px;">Total: <span id="dealerTotal">-</span></p>
      </div>

      <div class="hand">
        <h3>You</h3>
        <div class="cards" id="playerHand"></div>
        <p style="color: #f4e5b0; margin-top: 10px;">Total: <span id="playerTotal">-</span></p>
      </div>

      <div class="actions">
        <button id="hit" onclick="hit()" disabled>Hit</button>
        <button id="stand" onclick="stand()" disabled>Stand</button>
        <button id="double" onclick="doubleDown()" disabled style="background: linear-gradient(180deg, #ff9800 0%, #e68900 100%); color: white; text-shadow: 0 2px 4px rgba(0,0,0,0.4);">Double</button>
      </div>
    </div>
  </div>

  <script>
    let currentMemo = null;
    let minBet = 0;
    let maxBet = 0;

    async function startSession() {
      disableActions();
      setMessage("Requesting new session...", false);
      try {
        const res = await fetch("/session");
        const data = await res.json();
        currentMemo = data.memo;
        minBet = data.min_bet;
        maxBet = data.max_bet;
        document.getElementById("memo").innerText = data.memo;
        document.getElementById("booth").innerText = data.booth;
        document.getElementById("range").innerText = `${minBet} - ${maxBet} tickets`;
        document.getElementById("bet").value = minBet;
        setMessage("Send tickets from wc_agent, then paste the resulting block hash.", false);
      } catch (err) {
        setMessage("Could not start session: " + err, true);
      }
    }

    function setMessage(msg, isError) {
      const el = document.getElementById("status");
      el.innerText = msg || "Place your bet and verify payment to start";
      
      // Remove all animation classes
      el.classList.remove("win", "lose");
      
      if (isError) {
        el.style.borderColor = "#ff6b6b";
        el.style.color = "#ff6b6b";
        el.classList.add("lose");
      } else if (msg && (msg.toLowerCase().includes("win") || msg.toLowerCase().includes("blackjack"))) {
        el.style.borderColor = "#4caf50";
        el.style.color = "#4caf50";
        el.classList.add("win");
      } else if (msg && (msg.toLowerCase().includes("lose") || msg.toLowerCase().includes("bust"))) {
        el.style.borderColor = "#f44336";
        el.style.color = "#f44336";
        el.classList.add("lose");
      } else {
        el.style.borderColor = "rgba(212,175,55,0.5)";
        el.style.color = "#f4e5b0";
      }
    }

    function formatCard(cardStr, index = 0) {
      if (cardStr === '??') return '<div class="card black" style="animation-delay: ' + (index * 0.15) + 's;"><span class="card-rank">?</span><span class="card-suit">?</span></div>';
      
      const suitMap = { 'S': '♠', 'H': '♥', 'D': '♦', 'C': '♣' };
      const rank = cardStr.slice(0, -1);
      const suitLetter = cardStr.slice(-1);
      const suit = suitMap[suitLetter] || suitLetter;
      const color = (suitLetter === 'H' || suitLetter === 'D') ? 'red' : 'black';
      
      return `<div class="card ${color}" style="animation-delay: ${index * 0.15}s;"><span class="card-rank">${rank}</span><span class="card-suit">${suit}</span></div>`;
    }

    function renderHands(data) {
      document.getElementById("playerHand").innerHTML = data.player.map((card, i) => formatCard(card, i)).join("");
      document.getElementById("dealerHand").innerHTML = data.dealer.map((card, i) => formatCard(card, i)).join("");
      document.getElementById("playerTotal").innerText = data.player_total ?? "-";
      document.getElementById("dealerTotal").innerText = data.dealer_total ?? "??";
      setMessage(data.message || "", false);

      const playing = data.state === "player_turn";
      const canDouble = playing && data.player && data.player.length === 2 && !data.doubled;
      
      document.getElementById("hit").disabled = !playing;
      document.getElementById("stand").disabled = !playing;
      document.getElementById("double").disabled = !canDouble;
      
      // Update balance after game state changes
      if (window.currentPlayer && data.state !== "player_turn") {
        setTimeout(updateBalance, 500);
      }
    }

    async function verifyPayment() {
      if (!currentMemo) {
        setMessage("No active session. Click 'New Session' first.", true);
        return;
      }
      const blockHash = document.getElementById("blockHash").value.trim();
      const amount = parseInt(document.getElementById("bet").value, 10);
      
      if (!blockHash) {
        setMessage("Please enter a block hash", true);
        return;
      }
      
      setMessage("Verifying payment...", false);
      try {
        const res = await fetch("/verify", {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({ memo: currentMemo, block_hash: blockHash, amount })
        });
        const data = await res.json();
        if (!res.ok || data.error) {
          setMessage(data.error || "Verification failed", true);
          return;
        }
        
        setMessage("Payment verified! Game started.", false);
        
        // Track the player for balance updates
        if (data.player_name) {
          window.currentPlayer = data.player_name;
          // Immediately fetch and display balance
          const balRes = await fetch(`/balance/${data.player_name}`);
          const balData = await balRes.json();
          if (balData.balance !== undefined) {
            document.getElementById("playerBalance").innerText = balData.balance;
          }
        }
        
        renderHands(data);
      } catch (err) {
        setMessage("Verification error: " + err, true);
      }
    }

    async function hit() {
      if (!currentMemo) return;
      const res = await fetch("/hit", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({ memo: currentMemo })
      });
      const data = await res.json();
      if (!res.ok || data.error) {
        setMessage(data.error || "Hit failed", true);
        return;
      }
      renderHands(data);
      if (window.currentPlayer) {
        setTimeout(updateBalance, 300);
      }
    }

    async function stand() {
      if (!currentMemo) return;
      const res = await fetch("/stand", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({ memo: currentMemo })
      });
      const data = await res.json();
      if (!res.ok || data.error) {
        setMessage(data.error || "Stand failed", true);
        return;
      }
      renderHands(data);
      if (window.currentPlayer) {
        setTimeout(updateBalance, 300);
      }
    }

    async function doubleDown() {
      if (!currentMemo) return;
      const res = await fetch("/double", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({ memo: currentMemo })
      });
      const data = await res.json();
      if (!res.ok || data.error) {
        setMessage(data.error || "Double failed", true);
        return;
      }
      renderHands(data);
      if (window.currentPlayer) {
        setTimeout(updateBalance, 300);
      }
    }

    function disableActions() {
      document.getElementById("hit").disabled = true;
      document.getElementById("stand").disabled = true;
      document.getElementById("double").disabled = true;
    }

    async function updateBalance() {
      if (window.currentPlayer) {
        try {
          const res = await fetch(`/balance/${window.currentPlayer}`);
          const data = await res.json();
          if (data.balance !== undefined) {
            document.getElementById("playerBalance").innerText = data.balance;
          }
        } catch (e) {
          console.error("Failed to fetch balance:", e);
        }
      }
    }

    startSession();
    
    // Update balance every 5 seconds
    setInterval(async () => {
      if (window.currentPlayer) {
        try {
          const res = await fetch(`/balance/${window.currentPlayer}`);
          const data = await res.json();
          if (data.balance !== undefined) {
            document.getElementById("playerBalance").innerText = data.balance;
          }
        } catch (e) {
          console.error("Failed to fetch balance:", e);
        }
      }
    }, 5000);
  </script>
</body>
</html>
"""

@routes.get("/")
async def index(_request: web.Request) -> web.Response:
    return web.Response(text=INDEX_HTML, content_type="text/html")


# --------------------------------------------------------------------------- #
# Boilerplate to connect to bc_agent                                          #
# --------------------------------------------------------------------------- #
async def asyncstartup(app: web.Application) -> None:
    """Run after the app exists and the asyncio system is functional."""
    import aiohttp

    auth = aiohttp.BasicAuth(login=app["booth_user"], password=app["booth_pass"])
    app["client"] = aiohttp.ClientSession(f"http://localhost:{app['booth_port']}", auth=auth)


async def asyncshutdown(app):
    """Cleanup and prepare to exit."""
    await app["client"].close()


if __name__ == "__main__":
    # parse command-line arguments
    import argparse
    import json
    import pathlib

    parser = argparse.ArgumentParser()
    parser.add_argument("config", type=pathlib.Path, help="the private config file used by bc_agent.py on the same server")
    args = parser.parse_args()

    # load the blockchain contact info
    try:
        with open(args.config) as src:
            pconf = json.load(src)
        PORT = pconf["port"]
        USER = None
        for u, p in pconf["passcodes"].items():
            if u.endswith("_b"):
                if USER is None:
                    USER, PASS = u, p
                else:
                    raise LookupError("Config file ambiguous with multiple booths")
    except BaseException as ex:
        print("ERROR: Invalid config file")
        print(ex)
        quit(1)

    app = web.Application()
    app["booth_user"] = USER
    app["booth_pass"] = PASS
    app["booth_port"] = PORT
    app.on_startup.append(asyncstartup)
    app.on_shutdown.append(asyncshutdown)
    app.add_routes(routes)

    web.run_app(app, host="0.0.0.0", port=20258)
