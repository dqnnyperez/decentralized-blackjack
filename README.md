# Blackjack 21 — Carnival on the Blockchain

**CS 340: Computer Systems · Fall 2025 Final Project**

A browser-based blackjack booth built for the CS 340 **Carnival on the Blockchain** project. Players wager carnival tickets through the MP10 blockchain, play a hand against the dealer, and receive ticket payouts based on the result.

The project connects an interactive web application to a **decentralized ticket ledger using SHA-256 hashes and signed transactions**. The game server verifies an actual player-to-booth payment before dealing cards and requests booth-to-player payouts through the local blockchain agent.

> The implemented card game is **blackjack (21)**. The ticket ledger is decentralized across blockchain agents; dealing cards and resolving hands happen on the booth's game server.

## Features

- Single-player blackjack against an automated dealer.
- A fresh 52-card deck for each session.
- Hit, stand, and first-decision double actions.
- Automatic ace adjustment and natural-blackjack detection.
- Initial wagers of **1–4 tickets**.
- Payment verification using a live blockchain block ID, session memo, destination, and amount.
- Automatic payout requests for winning hands and pushes.
- Unique session memos connecting payments, gameplay, and payouts.
- Browser interface with animated cards, a hidden dealer card, and ticket balance updates every five seconds after payment verification.
- Asynchronous HTTP communication and WebSocket-based blockchain peer communication.

## Architecture

The local demonstration uses **three concurrently running processes**:

```text
Player's browser                         Booth browser tab
       |                                        |
       | HTTP                                   | HTTP / JSON
       v                                        v
Player blockchain agent                   Blackjack game server
localhost:34010                           localhost:20258
       |                                        |
       | WebSocket peer communication           | Authenticated HTTP
       +---------------------------------> Booth blockchain agent
                                           localhost:34011
```

The two browser interfaces may be opened as tabs in the same browser. The blockchain agents share transaction information, while the game server communicates with the booth's local agent to verify payments and submit payouts.

| Component | Responsibility |
| --- | --- |
| `game.py` | Game rules, session state, payment verification, payout requests, and embedded HTML/CSS/JavaScript interface |
| `mp10/bc_agent.py` | Account interface, HTTP transaction API, peer connections, and block broadcasting |
| `mp10/blockchain.py` | Block validation, account balances, parent relationships, pending blocks, and active-chain selection |
| `mp10/index.html` | Player and booth ticket-transfer interface |
| `mp10/viewer.html` | Blockchain viewer |
| `mp10/configs/pub.json` | Known accounts, public keys, and peer addresses |
| `mp10/configs/priv_user*.json` | Local test account credentials, private keys, and agent ports |
| `mp10/test_blockchain.py` (local only) | MP10 blockchain tests; excluded from the public upload because the fixtures contain private signing keys |
| `mp10/README-bc_agent.md` | Original course-provided agent instructions |

The existing `game.py.backup` and `game.log` files are not needed to start the application.

## Requirements

- **Python 3.12 or newer.** The MP10 files use the Python 3.12 `type` alias syntax.
- `aiohttp` for the game server, HTTP clients, and blockchain agents.
- `pytest` to run the included MP10 tests.
- A web browser and three terminal sessions.
- Available ports **20258**, **34010**, and **34011** for the local example.

There is no JavaScript build step, Node.js dependency, or separate database. The game interface is embedded in `game.py`.

## Local setup

Private configuration files contain account passcodes and signing keys and are excluded from the public repository. Before starting the agents, obtain the course-provided `priv_user1.json` and `priv_user2.json` test configurations and place them in `mp10/configs/`. The commands below assume those files are available locally; a fresh GitHub clone does not include them. Use matching course-provided public and private configurations.

Run the following from the project root, the directory containing `game.py` and `mp10/`:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install aiohttp pytest
```

Confirm that `python --version` reports Python 3.12 or newer. If your default `python3` is older, create the environment with an installed newer interpreter, such as `python3.12 -m venv .venv`.

### 1. Start the player's blockchain agent

In the first terminal, starting from the project root:

```bash
source .venv/bin/activate
cd mp10
python bc_agent.py -v configs/priv_user1.json
```

This agent listens at **http://localhost:34010**. Open that address and sign in as `user1` using the password printed by the agent.

### 2. Start the booth's blockchain agent

In a second terminal, starting from the project root:

```bash
source .venv/bin/activate
cd mp10
python bc_agent.py -v configs/priv_user2.json
```

This agent listens at **http://localhost:34011** and manages the `user2_b` booth account used in this example.

Run agents from `mp10/`: their default public configuration and HTML file paths are relative to the working directory. Starting the player agent first lets the booth agent connect to it during startup. Warnings about the unused third test agent at port 34012 are expected when it is not running.

### 3. Start the blackjack server

In a third terminal, starting from the project root:

```bash
source .venv/bin/activate
python game.py mp10/configs/priv_user2.json
```

Open **http://localhost:20258** to play.

The game and booth agent must use the **same private configuration**. The game reads the agent port and booth credentials from that file, then creates an authenticated HTTP client for the local agent. The configuration should contain exactly one account ending in `_b`.

The supplied applications serve **HTTP** locally. Use `http://` for these commands and URLs.

## How to play

1. Open the blackjack page. It requests a new session and displays the **session memo**, **booth account**, and permitted bet range.
2. Choose an initial bet between **1 and 4 tickets**.
3. In the player's blockchain interface at `http://localhost:34010`, send that amount to **`user2_b`**, copying the session memo exactly.
4. Wait for the transfer to finish, then copy its returned block hash/ID.
5. Return to the game, enter the same bet amount, paste the block ID, and select **Verify Payment & Deal**.
6. Choose **Hit**, **Stand**, or **Double** when available. The game resolves the hand and requests any positive payout automatically.
7. Check the result and ticket balance. Select **New Session** to obtain a new memo before paying for another hand.

Use a player account belonging to a different user than the booth. For example, `user1` can pay `user2_b`; the MP10 rules reject transfers between `user2` and its own booth `user2_b`.

Do not select New Session or refresh the page between payment and verification: the new page/session uses a different memo. Keep the original memo and block ID if you need to inspect a payment.

## Game rules and payouts

Cards 2–10 have their face value. Jacks, queens, and kings count as 10. An ace starts at 11 and becomes 1 as needed to keep the hand from busting. A two-card total of 21 is a natural blackjack.

- **Hit:** Draw one card. A total above 21 immediately loses the round.
- **Stand:** Finish the player's turn. The dealer draws until reaching at least 17, including standing on soft 17.
- **Double:** Available only with the player's original two cards. Double the session's effective bet, draw exactly one card, and finish the hand.
- **Natural blackjack:** Resolve immediately after the initial deal.

For an ordinary, undoubled hand, let `b` be the initial bet:

| Result | Tickets returned to player | Net change after initial payment |
| --- | --- | --- |
| Player busts or dealer wins | `0` | `-b` |
| Equal totals / push | `b` | `0` |
| Player beats dealer or dealer busts | `2 × b` | `+b` |
| Player natural blackjack, dealer not natural | `2 × b + floor(b / 2)` | `b + floor(b / 2)` |

Payouts include the returned wager. For example, an ordinary win on a 4-ticket bet returns 8 tickets, for a net gain of 4. A natural blackjack on that bet returns 10. Odd bets use an integer-rounded blackjack bonus: a 3-ticket blackjack returns 7 tickets.

These are the implemented rules, with a few simplifications:

- Double changes the effective bet in server memory; it **does not collect an additional blockchain payment**.
- Outgoing payout transfers are capped at **10 tickets**. A doubled 4-ticket win computes a 16-ticket payout in the session but sends only 10; the displayed payout can therefore differ from the transfer.
- The result function checks dealer bust before the blackjack premium. A player's higher total wins even when the dealer has a natural blackjack; natural blackjack has no separate dealer priority rule.
- Splitting, insurance, and surrender are not implemented.

## Session and payment lifecycle

```text
await_payment
    |
    | matching live payment verified
    v
player_turn ---- hit / bust --------------------> finished
    |
    | stand or double
    v
dealer_turn ---- resolve and request payout ----> finished
```

A player natural blackjack takes the immediate resolution path after verification.

The server stores sessions in the process-wide `SESSIONS` dictionary, keyed by memo. Each record holds its creation time, deck, hands, state, and, after verification, player account and bet. The browser includes the memo in subsequent action requests so the server can recover the correct hand.

Memos combine a randomly generated token with a timestamp. Sessions older than **25 minutes from creation** are pruned when a new session is requested; cleanup is not a periodic background task. Restarting the game server clears every session.

Before dealing, the game asks the booth agent's `/getlive` endpoint for the submitted block ID. It requires:

1. A block on the agent's current active chain.
2. A destination matching the configured booth.
3. A memo matching the session.
4. An amount matching the selected bet.
5. An identifiable sender, used as the payout destination.

Positive payouts use the same memo as the player's payment and are submitted through the booth agent's authenticated `/transfer` endpoint. Failed payout responses are appended to the round's message.

## SHA-256 and the decentralized ledger

The MP10 implementation uses Python's `hashlib.sha256` to compute a block ID from the block's `change` object. That object contains the previous block ID (`old`), sender (`src`), recipient (`dst`), ticket amount (`n`), and session memo (`memo`). It is serialized as UTF-8 JSON with sorted keys and consistent separators so agents compute the same hash for the same transaction data.

The resulting **256-bit SHA-256 digest** is represented as an integer. It identifies the block, is used by the transaction-signing and verification code, and lets later blocks reference their predecessor. SHA-256 is a hash function; it does not encrypt or conceal the transaction fields. The block ID copied from the player's wallet is the identifier the game submits to `/getlive` when verifying payment.

The ledger is decentralized because multiple agents keep local copies of the transaction history, validate received blocks, and exchange them with peers over WebSockets. Ticket accounting is replicated across those agents rather than stored only by the blackjack server. The participating accounts and peer addresses come from the course configuration, making this a configured classroom network.

### How this resembles Monero

At an architectural level, this project shares several ideas with **Monero**: peers exchange transaction information, nodes maintain and validate a shared blockchain, cryptographic signatures authorize transfers, and users interact with the network through a wallet or agent. Both illustrate how a ledger can be maintained across multiple machines. Monero describes its network as decentralized in its [official FAQ](https://www.getmonero.org/get-started/faq/).

The comparison has clear limits:

| Aspect | This CS 340 project | Monero |
| --- | --- | --- |
| Purpose | Transfer classroom carnival tickets and support game booths | Transfer the XMR cryptocurrency |
| Participants | Accounts and peers supplied through configuration | A public decentralized network |
| Transaction visibility | Sender, recipient, amount, and memo are visible in transaction records | Privacy mechanisms conceal senders, recipients, and amounts |
| Chain selection | Greatest block height, with smaller block ID breaking ties; no mining | Distributed consensus through proof-of-work mining |
| Game execution | Blackjack runs on the booth server | Monero supplies a payment network; this project does not integrate with it |

Monero's [official introduction](https://www.getmonero.org/get-started/what-is-monero/) explains its transaction privacy, and its [mining overview](https://www.getmonero.org/get-started/mining/) describes proof-of-work consensus. This project demonstrates shared blockchain concepts but does not implement Monero's privacy protocol or consensus algorithm. The use of SHA-256 here is a detail of the MP10 implementation, not a claim that the project uses Monero's hashing or mining design.

## HTTP interface

All game endpoints are served on port **20258**. POST request bodies use JSON.

| Method | Route | Request / purpose |
| --- | --- | --- |
| `GET` | `/` | Serve the blackjack interface |
| `GET` | `/session` | Create a session; return memo, booth account, bet limits, and instructions |
| `GET` | `/balance/{player}` | Return the player's balance from the booth agent, using 20 for an omitted account |
| `POST` | `/verify` | Verify payment and deal: `{"memo":"…","block_hash":"…","amount":2}` |
| `POST` | `/hit` | Draw a card: `{"memo":"…"}` |
| `POST` | `/stand` | Resolve the dealer's turn: `{"memo":"…"}` |
| `POST` | `/double` | Double the effective bet and draw once: `{"memo":"…"}` |

Gameplay responses include the memo, effective bet, player/dealer cards and totals, state, message, computed payout, doubled flag, and player account. While concealed, the dealer's second card is represented as `??` and its total is `null`.

The game calls the blockchain agent's `/getlive`, `/balances`, and `/transfer` endpoints. The agents also expose `/chain`, `/view`, and `/ws` for chain inspection and peer communication. Block IDs are large integers: copy their complete decimal string rather than converting them into JavaScript numbers.

## Computer Systems concepts

This project applies several CS 340 topics in one running application:

- **Client/server communication:** The browser sends HTTP requests to the game, and the game makes separate requests to the blockchain agent.
- **Asynchronous I/O:** `aiohttp` and `async`/`await` handle network operations; agents use background tasks for peer communication.
- **Distributed state:** Each blockchain agent maintains its own view of transactions and exchanges blocks with peers over WebSockets.
- **Branch handling:** The ledger selects the greatest-height chain, breaking equal-height ties by the smaller block ID. Blocks with missing parents are queued until their dependencies arrive.
- **Application protocols:** JSON defines payment, gameplay, and peer-message formats. A shared memo links otherwise independent requests and transfers.
- **Authentication and integrity:** The game authenticates to the local agent with HTTP Basic authentication; the MP10 ledger uses signed blocks and SHA-256 hashes to validate transaction records.
- **Resource lifecycle:** The game creates a reusable HTTP client at startup and closes it during shutdown.

The blockchain records ticket transfers; it does not execute the blackjack rules or store the deck and hands. Players rely on the booth server to run the game and request the appropriate payout.

## Testing and demonstration

The MP10 test file is retained locally and excluded from the public upload because it contains private signing-key fixtures. To run the tests in a fresh clone, first obtain `test_blockchain.py` from your course materials and place it in `mp10/`.

Run the locally available MP10 tests from the project root after activating the environment:

```bash
cd mp10
python -m pytest -q
```

Alternatively, run `make test` from `mp10/`. The suite covers empty-chain behavior, block creation, account balances, branch selection, out-of-order blocks, paid-state rules, and invalid blocks. It does not test the browser game end to end.

For a manual demonstration:

1. Start both agents and the game using the commands above.
2. Confirm that the game displays a memo, booth account, and bet limits.
3. Submit a matching payment and verify that cards are dealt.
4. Exercise hit, stand, and double across separate hands.
5. Inspect positive payout transactions and confirm their recipient and memo match the original payment.
6. Request a new session and confirm its memo changes.
7. Confirm an incorrect memo, amount, destination, or unavailable block is rejected before gameplay begins.
8. Compare the player's displayed balance with the blockchain interface.

Open **http://localhost:34010/view** or **http://localhost:34011/view** to inspect the chain. A successful HTTP response alone does not demonstrate the full payment/gameplay/payout workflow.

## Rubric alignment and VM checkoff

The supplied assignment specifies an in-person checkoff, with the game running on the student's VM at port **20258**, and both project and MP10 code present on the VM.

| Assignment criterion | Implementation or required action |
| --- | --- |
| Game runs on port 20258 throughout checkoff | `game.py` binds to `0.0.0.0:20258`; keep the game and booth agent running |
| Player-to-booth then booth-to-player transfers share a memo | Payment verification checks the session memo; positive payout requests reuse it |
| Different memo for each game session | `/session` generates a fresh random token and timestamp |
| Some sessions award more tickets than others | Losses, pushes, ordinary wins, and blackjack premiums have different results |
| Game includes player actions | Hit, stand, and double affect the hand |
| Uploaded project code matches the checkoff version | Submit the same files used to run the demonstration |
| Student plays enough other booths | Complete this participation requirement separately during the carnival |

**Checkoff detail to resolve:** Losing rounds currently finish without submitting a zero-ticket return transfer. The rubric calls for player-to-booth then booth-to-player sequences, and the assignment permits a return amount of zero. To demonstrate that sequence for every completed hand, the implementation would need to submit a zero-ticket payout for losses as well. This README documents the current behavior; it does not change the game.

For VM use, replace the sample accounts and peer addresses with the course-provided configuration. Run the booth agent and game on the same VM with the same private configuration, allow access to port 20258 through the course environment's network settings, and visit `http://<vm-hostname>:20258`. The local test configuration uses `localhost` peers and is intended for the local demonstration.

## Current limitations

- Game sessions and ledger state are held in memory. There is no disk-backed recovery; agents can retrieve available history from running peers on startup.
- There is no automatic refund for abandoned or expired paid sessions.
- Payout errors appear in the result message, but there is no persistent retry queue or separate payout-confirmation record.
- Payment verification reflects the agent's active chain at verification time; it is not a guarantee against later branch changes.
- The game API identifies sessions by memo and does not add a separate player-login layer.
- Concurrent action requests for the same session are not protected by per-session locks.
- The supplied account files are course test fixtures. Use the appropriate course credentials for the actual VM booth.
- Double-down accounting and the 10-ticket transfer cap behave as described in the rules section.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| Syntax error at a `type` declaration | Use Python 3.12 or newer in all three terminals |
| `ModuleNotFoundError: aiohttp` | Activate the environment and install `aiohttp` with that environment's Python |
| Missing configuration or HTML files | Run `bc_agent.py` from `mp10/` with the `configs/` paths shown above |
| Agent reports an unavailable peer | An unused third agent may be absent; for required peers, check processes, ports, and public configuration |
| Payment block not found | Wait for the transfer to finish, copy the complete ID, and confirm both agents are connected |
| Memo, amount, or destination mismatch | Compare the original payment against the current session's exact displayed values |
| Transfer reports `Not authorized` | Use a player account different from the owner of the destination booth |
| Payout issue appears in the result | Check the booth agent terminal, shared configuration, and transfer response |
| Balance remains `--` | The game identifies the player after successful payment verification |
| Unknown session after restarting | Sessions are in memory; restarting removes them |
| Port already in use | Stop the previous instance before starting another process on that port |

## Course context and attribution

This project implements the Fall 2025 CS 340 **Carnival on the Blockchain** assignment using the MP10 ticket ledger. The supplied `bc_agent.py` identifies itself as course-staff-provided code. The game integrates that agent with the blackjack interface and server-side game logic. The original agent instructions remain in `mp10/README-bc_agent.md`.
