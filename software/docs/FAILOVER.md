# Hub failover (v34) - design and reference

(v35 adds the automatic hub choice on top of this, with `--auto-hub`: see `docs/AUTOHUB.md`. Without `--auto-hub`
everything in this file is exactly as in v34.)

This file describes how the network survives the hub going down. It is written so that someone who did not write
the code (a student, or another AI assistant) can understand, test and debug it without any other help. The code
is in `sdr_link.py` (protocol), `chat_ui.py` / `hub.py` / `file_whatsappRING3.py` (windows), `run_station.py`
(launcher), `netsim.py` (simulator), `radio_emulator.py` + `rt_failover.py` (real-time test). Search the code for
`(v34)` to find every change made for failover. For the rest of the system (v33 and older) read `docs/DEBUGGING.md`.

**Failover is off unless every PC is started with `--failover`.** Without it, v34 behaves exactly like v33: the
simulator gives byte-for-byte the same results for every v33 test with both versions (section 9). `--failover`
also needs the launcher: an app started by hand (not by `run_station.py`) refuses it with a red line, because nothing
could change its flowgraph's frequencies.

## 1. The idea in one paragraph

The network is a polled star with frequency division duplex (FDD): the hub transmits on 3.4 GHz and receives on
1.8 GHz, the nodes do the opposite. Nodes therefore never hear each other - only the hub. When the hub dies, a
node can only take its place by **swapping its two frequencies** (the launcher restarts its flowgraph with
TX 3.4 GHz / RX 1.8 GHz). While the hub is alive it names its successors, in order, and signs that list with its
RSA key (the "endorsement"). When polls stop, successor #1 waits 30 s (#2: 45 s, #3: 60 s) and then becomes the
**acting hub**. The other nodes, which have gone back to the lowest rate by then, hear its polls, check that hub E
endorsed it, authenticate, and carry on; messages that were not confirmed are re-sent automatically. Every
change of hub increases a **term** number; when two hubs are heard, nodes follow the higher one. When the
original hub comes back it first listens; if it hears an acting hub it waits, the acting hub **hands the network
back**, and everyone moves to it. The hub's window also has a button to hand the hub role over on purpose, and
to take it back.

## 2. Names used here

| Name | Meaning |
|---|---|
| E | the original hub (station id `HUB_ID` = 254), started with `run_station.py hub` |
| A, B, C, D | nodes (station ids 1..4) |
| holder | the station that currently runs the hub role (E, or a node acting as hub) |
| acting hub | a node that has taken over the hub role (`ActingHubEngine`) |
| listener | E while it is not the hub: it listens on the node frequencies (`ListenerEngine`) |
| term | 16-bit number, +1 at every change of holder. Stored on every PC, so it keeps growing across restarts |
| rank | position in E's succession list: 1 = first successor. E itself has rank 0 |
| HINF | the signed succession list (a small message, header `HINF`) |
| hub key | precedence of a hub: `(term, -rank)`; the larger one wins. Same term: E (rank 0) beats every node |
| member | a node that follows a hub and is authenticated with it |

## 3. What is new on the air (protocol v6)

All stations must run the same build (the status line shows it; a mismatch gives a red `[Version]` warning).

### 3.1 POLL frames (hub -> nodes)

The 47-byte poll payload is unchanged (it was already full). Two frame fields that were unused carry failover data:

| Field | Before | v34 |
|---|---|---|
| `src` (1 byte) | always 254 (`HUB_ID`) | the **holder**: 254 for E, 1..4 for a node acting as hub |
| `sid` (4 bytes) | always 0 | `NETINFO` = term (bits 31..16) \| rank (15..8) \| flags (7..0). Flag bit 0 = failover on. 0 = failover off (v33 behaviour) |

The rate fields in poll bytes 40..43 get a fourth phase:

| byte 42 (phase) | meaning | byte 41 | byte 43 |
|---|---|---|---|
| 0 | steady | 0 | 0 |
| 1 | rate announce (v27) | target mode code + 1 | 0 |
| 2 | rate go (v27) | target mode code + 1 | countdown, 0.1 s |
| 3 | rate trial (v33) | previous mode code + 1 | seconds left |
| **4** | **role move (v34)**: the hub role moves to the station in byte 41 | **station id** of the new holder | countdown, 0.1 s |
| 5 | (v35, `--auto-hub` only) take a listening turn - `docs/AUTOHUB.md` 3.1 | station id | start gain, dB |

### 3.2 END frames (node -> hub)

`sid` (4 bytes, was 0) = `NODEINFO`:

| bits | meaning |
|---|---|
| 31..24 | flags: bit 0 `NI_OTHER_HUB` = "I hear another hub" (the one in bits 23..0); bit 1 `NI_WANTS_BACK` = "I am the original hub E, listening, and I want the hub role back"; bit 2 `NI_MOVE_ACK` = "I heard the role-move announcement for me" (confirmation); (v35, `--auto-hub` only) bit 3 `NI_SNIFF_ACK`, bit 4 `NI_AUTOHUB` - `docs/AUTOHUB.md` 3.2 |
| 23..8 | term of the other hub |
| 7..0 | holder id of the other hub |

A **redirect** is an END a node sends to a *lower* hub that polls it: flag bit 0 set, naming the higher hub it
follows. Only a member of the higher hub sends redirects (section 5.5).

### 3.3 New messages (sent like any other message, chunked, with ARQ)

| Header | From -> to | Content |
|---|---|---|
| `AES:` (changed only with failover) | node -> hub | 256 bytes RSA-encrypted session key (as before) **followed by the node's RSA public key (DER)**. The hub needs the key to endorse the node as a successor. Without `--failover` the message is exactly as in v33 |
| `HINF` | hub -> each node (unicast, after it authenticates, and to every member when the list changes) | UTF-8 JSON, see 3.4 |

### 3.4 HINF - the signed succession list

```json
{"v": 1, "orig": "<sha256 hex of E's public key>", "orig_pub": "<base64 DER of E's public key>",
 "issued": 1793000000, "succ": [["A", "<sha256 hex of A's key>"], ["B", "<sha256 hex of B's key>"]],
 "sig": "<base64 RSA-PSS-SHA256 signature by E>"}
```

* The signature covers `json.dumps({"v", "orig", "issued", "succ"}, sort_keys=True, separators=(",", ":"))`
  (`hinf_signed_part`); `check_hinf` verifies it and that `orig` is the fingerprint of `orig_pub`.
* Only E signs (`make_hinf`). An acting hub forwards E's latest HINF unchanged (it cannot sign as E).
* Who is listed: the authenticated nodes whose public key E knows, at most 4 (`HINF_MAX_SUCC`).
* Order: the first list is sorted by link quality (share of polls answered recently, then letter); after that the
  order is kept unless a node answers clearly more polls (`HINF_REORDER` = 20 points more) than the one before it,
  judged only when both have at least 30 recent polls (`HINF_REORDER_MIN`), so small differences and the few missed
  probes of a node that has just (re)joined do not change the order. A listed node that is away for less than 90 s
  (`HINF_DROP_S`, e.g. while everyone re-authenticates after a hand-back or a restart of E) keeps its place.
* When: the first list waits until every node that answers has authenticated (at most `HINF_FIRST_WAIT_S` 20 s);
  a new list goes out at once when a node joins (or its key changes), otherwise at most once a minute
  (`HINF_MIN_GAP_S`) when the order or the set changes. A node keeps the newest list (largest `issued`).

## 4. Keys and trust

* Every station keeps its RSA key in `failover_state/key_<station>.pem` (created on first start with `--failover`,
  next to `sdr_link.py`, or in the folder given by `--state-dir`; if that path is longer than 180 characters,
  `C:\Users\<you>\SDR_failover_state` is used). So a restarted station keeps its identity.
* `failover_state/state_<station>.json` holds: `orig` (the pinned fingerprint of E's key), `hinf` (the latest list),
  `hinf_issued` (E only: it has named successors at least once), `term` (highest term seen), `alive` (E only:
  wall-clock time, written every 10 s while E is the hub, cleared when E gives the role up - tells E at its next start
  how long it was down). Saving retries a few times (a virus scanner may hold the file for a moment) and otherwise
  keeps the state in memory until the next save; a damaged state file is reported and ignored (E then starts as at
  its first start; its key is in the separate `.pem` file).
* A node **pins** E's key the first time it authenticates with E or receives a valid HINF (trust on first use).
  Later HINFs and E's `PUB:` must match it.
* When a node authenticates with a hub (it receives the hub's public key in `PUB:`), it checks the holder named in
  the polls (`_fo_endorsed`):
  * holder E: the key must be the pinned key (if one is pinned);
  * holder = node S: if the HINF lists S, the key must match the listed fingerprint. A mismatch is **refused**
    (`[Security] Not connecting to the hub run by ...`): somebody claims to be S. If S is not listed (old list) or no
    HINF is known, the node connects but warns (`NOT ENDORSED`).
  * A refused hub is ignored from then on: its polls are not answered and do not stop the takeover countdown, so
    the next successor can take over.
* Node-to-node end-to-end keys (KREQ/KREP, Fernet) do not involve the hub and survive every failover.
* **Resetting:** to start afresh, delete the `failover_state` folder on **every** PC (or on none). If only E's is
  deleted, E gets a new key and every node refuses it ("its key is not the key of hub E that this node knows"); the
  red message names the folder to delete on that node.

## 5. State machines

### 5.1 Node (`NodeEngine`)

```
            polls heard                       no poll for 12 s (above the lowest rate) / 20 s (at it)
 [member] ----------------> [member] ------------------------------------------> [searching: waits at the
    ^                                                                               lowest rate, v33]
    | poll with a higher hub key, or a new holder: "hub change"                          |
    |   -> re-authenticate (endorsement check), re-send unconfirmed messages             | still no poll for
    +--------------------------------------------------------------------------------- + 30 s (rank 1), 45 s
                                                                                         | (rank 2), ... and this
                                                                                         v node is in the HINF
                                                                                  [TAKEOVER: becomes acting hub]
```

* A node follows the hub with the highest key `(term, -rank)` it hears (`_fo_poll`). Polls from a lower hub are not
  answered, except: if the lower hub polls this node and the higher hub demonstrably hears this node (it is a member
  there, or the higher hub has already polled it with a grant), it answers at most every 5 s with a redirect END.
* **Takeover** (`_fo_takeover_check`): only a node listed in the HINF; only if it heard a hub at least once since it
  started; only at the lowest mode of `--rates` (where every lost station waits); not while its own SDR delivers
  no samples (level output) - and when its SDR delivers again, the countdown starts afresh (the hub was not heard
  because this node's own radio was dead, `_fo_own_sdr_ok`); not within the cooldown after it gave up an acting role. Wait = `TAKEOVER_BASE_S` 30 s +
  `TAKEOVER_STEP_S` 15 s x (rank - 1), counted from the last poll heard from any (not refused/ignored) hub. New
  term = highest term seen + 1.
* **A new hub that cannot hear the nodes** (`_fo_deaf_check`): a node that follows a new hub but for 30 s
  (`HUB_PROVE_S`) got only discovery probes from it - at least 3 (`DEAF_MIN_PROBES`), all answered, and never a poll
  with a grant, so that hub does not hear it - while it still hears another hub, goes back to the other hub and
  ignores the new one for 180 s (`DEAF_IGNORE_S`). This covers a node whose own receiver failed: it hears nobody,
  takes over with a higher term, and would otherwise pull everyone away from a working hub E. The ignoring ends early
  when the hub it went back to is no longer heard (better that hub than none), and while it lasts the node does not
  count down to a takeover (a hub is audible).
* Custody (`_fo_custody`, `_fo_flush_resend`): at a hub change, every message this node sent that the old hub had
  accepted but never confirmed as delivered (and that is at most 5 min old) is sent again once the node has
  authenticated with the new hub (`[Failover] Re-sending your text to B ...`). The receiver drops a copy it already
  has (`_is_dup`: same sender and content within `DEDUP_S` 300 s, only if a hub change happened since).

### 5.2 Acting hub (`ActingHubEngine`, a `HubEngine`)

* On air it is the hub (`HUB_ID` as address, `MAGIC_HUB`), polls carry `src` = its node id and its term/rank.
* Its own user keeps the node identity: messages from its window go out with `src` = its node id (encrypted with the
  node-to-node keys it already had); messages for its node id are delivered to its window; messages the nodes send
  to "E (Hub)" also arrive there. It cannot send to "E (Hub)" or to itself.
* It carries over from the node (`_fo_carry`): node-to-node keys, queued messages, unconfirmed messages (re-sent to
  each receiver when it is online again), the HINF. Messages for E that were queued are dropped with a notice
  after a takeover (E fell silent). (v36) After a planned hand-over they go along instead: they wait (up to 600 s)
  and reach E when it joins as a member (`--auto-hub`, AUTOHUB.md 6.1) or when it takes the role back (they are
  carried back into the node and sent once it has authenticated with E). Hub E's own messages still on their way
  when it hands the role over are sent again when it runs the hub again (or through the new hub as a member); when
  a member E takes the role back, its messages still on their way through the acting hub are sent again by E as
  the hub (AUTOHUB.md 6.1).
* It starts at the lowest rate of `--rates` and climbs like any hub (v33 rules). With `--failover`, run_station.py
  puts the gain control into every flowgraph copy and passes `--hub-auto-gain` to node apps, so an acting hub uses
  automatic gain like E with `--auto-gain` (self-test first; if the gain control does not answer it says
  `[Gain] Automatic receive gain is OFF ...` and uses the SDR's own AGC, which also works). When a station gives the
  hub role up, its gain control stops at once (`FAILOVER gain control stopped`), so the restarted flowgraph keeps its
  own gain mode as a node or listener.
* It forwards E's latest HINF to every node that authenticates.
* It **steps down** (back to node):
  * when a node tells it (redirect) that it hears a hub with a higher key (5 min cooldown for a new takeover);
  * when no node has answered for 60 s (`DESERTED_S`; successor #2 waits 20 s longer, #3 40 s, so of two acting
    hubs that cannot hear each other the lower-ranked one yields first). Cooldown 5 min, doubling every time this
    happens again (10, 20 min, at most 1 h): such a node may have a broken receiver.
* It **hands the network back** to E (section 5.4) 5 s after E, listening, answered its probe with the "wants the
  hub role back" flag.

### 5.3 Original hub E (`hub.py`, `ListenerEngine` then `HubEngine`)

```
 run_station.py hub --failover reads failover_state/state_E.json (e_start_plan) BEFORE it starts the flowgraph:
   | never named successors        -> HUB at once  (flowgraph on the hub frequencies, hub.py --start-role hub)
   | down < 20 s (state 'alive')   -> HUB at once  (no node can have taken over yet; E wins a tie)
   | otherwise                     -> flowgraph on the NODE frequencies, hub.py --start-role listen:
   |    down 20-60 s               -> LISTEN 12 s at the lowest mode
   |    down longer / unknown      -> LISTEN 12 s at the lowest mode, then 9 s at every other mode (fastest first)
   v
 [LISTEN] --no hub heard--> [HUB, term = highest term known + 1]
     | an acting hub heard                         |  redirect from a node that is a member of a higher hub
     v                                             v
 [LISTENER: answers that hub's probes with "wants back"] <--
     | role move announced for E (poll phase 4), countdown 0         | acting hub silent 25 s (E_RECLAIM_S)
     v                                                               v
 [HUB, term = acting hub's term + 1]                           [HUB, term + 1]
```

E never gives up the hub role because nobody answers (unlike an acting hub): nodes may simply not be started yet.
While E listens, its window refuses to send (`Not sent: ... hub E is only listening`). While E's own SDR delivers
no samples, its listening and its reclaim timer wait. **At the start of a new session** (the PCs were off for hours)
E therefore listens first: about 12 s, plus about 13 s per extra mode of `--rates` - its window says how long.

### 5.4 Role move (hand-back, or the buttons)

1. The holder H puts phase 4 into its polls for 5 s (`ROLE_ANNOUNCE_S`): byte 41 = new holder X, byte 43 =
   countdown.
2. X (a node, or E listening) sets bit 2 ("heard the announcement") in the `NODEINFO` of its ENDs.
3. Countdown 0: if X confirmed, H restarts in its new role (acting hub -> node; E -> listener) and X restarts as hub
   with term = H's term + 1. If X did not confirm within 5 s more, H cancels and stays hub. X drops the move itself
   if the announcement stopped more than 2.5 s before the countdown ended.
4. The other nodes see polls from X with a higher term: hub change, re-authentication, as above.

Planned hand-over: E's window has **Hand over hub role** (to the first successor that is online). E then listens and
does **not** ask for the role back by itself; **Take the hub role back** asks the acting hub to move it back.

(v35) With `--auto-hub` on every PC, three things differ (`docs/AUTOHUB.md` 5 and 6): after a planned move E is
not a listener but a **member** of the acting hub's network (`MemberEngine`: it authenticates, and its user can
chat); every role move happens at the **lowest mode** (the network steps down first, then the 5 s announcement,
during which the hub polls the new holder first); and an acting hub with E as a member sets `NETINFO_E_MEMBER`
(POLL `sid` flag 0x02), so that if it falls silent E reclaims the role after 25 s and the successors wait 20 s longer
than usual. If the holder cancelled a move for lack of confirmation but the new holder took the role anyway, E (after
the redirect) becomes a member too, as after a confirmed move.

### 5.5 Split brain (two hubs at once)

It can happen when two successors cannot hear each other, or when E comes back while it cannot hear the acting hub.
Both hubs transmit on 3.4 GHz (their bursts collide at the nodes, so everything is slower while it lasts). A node
that hears both follows the higher key; once the higher hub has polled it with a grant (or it is a member there), it
redirects the lower one when the lower one polls it; the lower hub steps down (an
acting hub becomes a node; E becomes a listener, remembers the higher term, and later gets the role back by
hand-back or reclaims it with a still higher term). Redirects come only from nodes the higher hub hears, so a hub that
cannot hear the nodes (5.1) can never make a working hub step down. If no node hears both, the two halves are separate networks
- that is correct behaviour.

## 6. Timing (defaults, `sdr_link.py` constants)

| What | Constant | Value |
|---|---|---|
| E listens before it becomes hub | `LISTEN_FIRST_S`, `LISTEN_PEEK_S` | 12 s at the lowest mode (+ 9 s per other mode if down > 60 s) |
| E back this quickly: no listening | `E_SKIP_LISTEN_S` | 20 s |
| E back this quickly: lowest mode only | `E_QUICK_S` | 60 s |
| E listening, acting hub silent: E takes the role | `E_RECLAIM_S` | 25 s |
| successor #r takes over after no poll for | `TAKEOVER_BASE_S` + (r-1) x `TAKEOVER_STEP_S` | 30 s + 15 s per rank |
| acting hub with no node answering steps down after | `DESERTED_S` + `DESERTED_STEP_S` x (r-1, at most 2) | 60 s (+20 s per rank) |
| no new takeover after a step-down | `TAKEOVER_COOLDOWN_S` | 300 s (doubles after each deserted acting role, max 1 h) |
| a new hub must poll this node with a grant within | `HUB_PROVE_S` | 30 s (else, if the old hub is still heard, back to it) |
| ... (only after this many of its probes were answered) | `DEAF_MIN_PROBES` | 3 |
| ... and is then ignored for | `DEAF_IGNORE_S` | 180 s (less if the other hub disappears) |
| role-move announcement / extra wait for the confirmation | `ROLE_ANNOUNCE_S`, `ROLE_CONFIRM_WAIT_S` | 5 s / 5 s |
| acting hub hands back after E asked | `HANDBACK_DELAY_S` | 5 s |
| redirect END to a lower hub at most every | `REDIRECT_EVERY_S` | 5 s |
| "I hear another hub" reported for | `OTHER_HUB_KEEP_S` | 10 s |
| a node forgets the hub it followed after | `FOLLOW_TIMEOUT_S` | 20 s without its polls |
| duplicate check after a hub change | `DEDUP_S` | 300 s |
| E notes it is alive every | `ALIVE_EVERY_S` | 10 s |

Measured (simulator and real-time emulator with the real windows; flowgraph restart 2.5-7 s):

| Event | Time |
|---|---|
| hub E killed -> successor #1 runs the hub role | 30 s after the last poll (+ its flowgraph restart) |
| hub E killed -> the other nodes are members of the acting hub | 34-48 s |
| E restarted after 1-4 min -> E runs the network again (hand-back) | 30-51 s |
| "Hand over hub role" -> successor runs the network | 9-23 s |
| "Take the hub role back" -> E runs the network | 25-37 s |
| E restarted 8 s after a crash -> E is the hub again, no takeover | 12-15 s after the crash |
| a deaf node takes over while E runs -> the others are back with E | 47-80 s after its takeover (its polls collide with E's meanwhile) |

## 7. What to look for in the logs

Every line below is in `protocol.log` (prefix `FAILOVER`), and `summary.txt` has a "failover" section with the
first 80 of them plus the launcher's `ROLE-SWITCH` lines. Every orange/blue `[Failover]` / `[Security]` chat line is
also in `protocol.log` as `MSG ...`.

| Line | Who | Meaning |
|---|---|---|
| `key of E loaded ... / new key of A saved ...` | all | the station's RSA key from `failover_state` |
| `state of A loaded from ...` | all | what the station kept from its last run |
| `E becomes the hub (term N) at once: no successor was ever named, ...` / `... down for N s only, ...` | E | started as the hub at once (run_station.py decided, section 5.3) |
| `E listens for an acting hub before taking the role: 48 kS/s 12 s, ...` | E | the listening plan |
| `E becomes the hub (term N) at ...: <why>` | E | E runs the network |
| `E heard a hub run by A (term N) while listening - waiting for the role to come back` | E | an acting hub exists |
| `HINF issued (term N): successors A, B` | E | a new signed list |
| `HINF from E accepted (issued ..., successors A, B): my rank 1` | nodes | the node stored the list |
| `HINF refused: ...` | nodes | a list that E did not sign (or not with the pinned key) |
| `key of the original hub E pinned (at first contact)` | nodes | trust on first use |
| `takeover in 12 s (rank 1) unless a hub is heard` | nodes | countdown, every 10 s while it runs |
| `this station's own SDR delivers no samples - no takeover while it is so` / `... delivers samples again - the takeover countdown starts afresh` | nodes, E | own radio dead: no takeover / reclaim meanwhile |
| `TAKEOVER: no hub heard for 30 s - this node becomes the hub (term N, rank 1)` | node | this node takes over |
| `HAND-OVER: the hub role was handed to this station - ...` | node | a role move to this node |
| `ROLE-SWITCH NodeEngine -> ActingHubEngine as hub at 48 kS/s (...)` | all | the engine changes; the launcher restarts the flowgraph |
| `acting hub A running (term N, rank 1) at 48 kS/s` | acting hub | its flowgraph runs |
| `hub change: the network is run by A, term N (was E, term M)` | nodes | the node follows a new hub |
| `endorsement OK: hub E / Node A was named successor by hub E` | nodes | key check passed |
| `NOT ENDORSED: Node B runs the hub, but hub E did not name it (...) - connecting anyway` | nodes | old/no list |
| `REFUSED the hub run by A: <why> - its polls are ignored from now on` | nodes | key mismatch |
| `the hub run by A (term N) has not heard this node for 30 s ... - going back to that one` | nodes | deaf new hub (5.1) |
| `the hub run by E is heard again and no other hub is - trying it again` | nodes | the ignoring of a "deaf" hub ended early (5.1) |
| `redirect sent to the hub run by A ...` / `redirect received from B ...` | node / hub | split brain resolution |
| `B also hears a hub run by A (term N) - lower than this one; it will step down` | hub | the other hub will yield |
| `step down: <why>` | hub | an acting hub (or E) gives the role up |
| `hub E is back and asks for the hub role` | acting hub | hand-back starts in 5 s |
| `role move to E announced / confirmed / done / cancelled` | holder | section 5.4 |
| `role move: the hub role comes to this station in 5.0 s - confirming` | new holder | section 5.4 |
| `N unconfirmed message(s) will be re-sent through the new hub` / `re-sending a text to B ...` | nodes | custody |
| `duplicate from A dropped (...)` | receivers | a re-sent copy that had arrived already |
| `gain control stopped: NodeEngine does not set the RX gain ...` | former hub | it gave the hub role up; its flowgraph keeps its own gain mode |
| `cannot save .../state_X.json (...) - kept in memory` / `cannot read ... - starting afresh` | all | a state file problem (section 4) |
| `--failover works only when the station is started with run_station.py ... - failover is OFF` | all | the app was started by hand |
| `FAILOVER (hub)` / `FAILOVER (node)` + traceback | all | a bug in the failover code (the rest keeps running) - report it |

`station.log` (launcher): at the start of the hub `failover: hub E starts as the hub at once (...)` or `failover: hub
E starts on the node frequencies and listens for an acting hub first (...)`; for every role change `ROLE-SWITCH node
-> hub at 48 kS/s (asked for by the app): stopping the flowgraph; new frequencies TX 3.400 GHz / RX 1.800 GHz`, then
`ROLE-SWITCH: flowgraph started as hub (... role switch #1)`.
`summary.txt` counts: role switches, takeovers, hub changes seen, role moves done, redirects, hubs refused, messages
re-sent, step-downs, deaf new hubs.

The window title says `- ACTING HUB` (node) or `- listening` (E), the status line starts with
`ACTING HUB (Node A, term 2) | ...` / `Hub = Node A (term 2), Hub online ...` / `Hub E LISTENING - Node A runs the
network ...` / `Hub E (term 3) | ...`.

## 8. Things failover does not do (limits)

* Nodes cannot talk to each other without a hub (FDD): between the hub's failure and the takeover (~35-50 s) there
  is no network. Messages to E sent while E is down are dropped with a notice; everything else is kept and re-sent.
* An acting hub has only its own link quality: if it is the weakest station, the network runs slower.
* A transfer in progress through the dead hub restarts from the beginning through the new hub (the message is sent
  again as a whole, if it is at most 5 min old).
* Stations that cannot hear each other form separate networks (correct, but not one network).
* `--failover` on only some PCs: nothing breaks. Without it on E, nobody takes over (E never names successors).
  Without it on a node, the others fail over as usual; that node takes no part (it is never named) and simply joins
  the new hub, which it sees as "the hub restarted". Best: every PC with it, or none.
* The endorsement protects against a node claiming to be another node or E (wrong key). It does not stop a listed
  successor with its genuine key from taking over too early - that is what the timers and the "deaf hub" rule are
  for.

## 9. How it was tested (and how to test it again)

* `python netsim.py --suite failover [--seed N] [--echo]` - 15 scenarios (`--echo` prints the FAILOVER lines):
  `takeover`, `handback`, `quick_restart`, `planned`, `chain` (E then A fail; B takes over), `split` (E cannot hear
  A), `impostor` (A takes over with a wrong key), `off` (no `--failover`: no takeover, no failover data on air),
  `rates` (adaptive rate before, during and after the takeover and the hand-back), `deaf` (a node with a dead
  receiver takes over while E runs), `autogain` (the recommended `hub --auto-gain --failover`: gain ON after every
  role change), `autogain_acting` (the acting hub runs its own automatic gain), `hub_unplugged` (E's SDR unplugged
  for 70 s while its app runs), `node_unplugged` (successor #1's SDR unplugged: it must not take over), `mixed`
  (`--failover` forgotten on one PC). One scenario: `--suite fo_split`. All pass with seeds 1-9.
* `python rt_failover.py` - the real windows (hub.py with `--auto-gain`, two file_whatsappRING3.py) with `--failover`
  against the radio emulator in real time (~4 min): start, hand over, take back, E dies, A takes over, E returns,
  hand-back - with E's automatic gain checked after every change. `RT_REAL=1` runs it (and the other `rt_*.py`) with
  the real PyQt5 and pyzmq instead of the stand-ins in `fakes/`: tested with PyQt5 5.15.9, pyzmq 26.3.0 (libzmq
  4.3.5), cryptography 44.0.2, numpy 2.2.3 on Python 3.12 - the versions in the lab PCs' `sysinfo.txt` of 2026-10-15.
  `python preflight.py hub --app-test` runs exactly this on a lab PC's own Python.
* With failover off, every v33 simulator suite (`basic`, `media`, `churn`, `files`, `rate`, `rate --bps 2`, `mode`,
  `v33 --seed 3`, `load`) prints exactly the same in v33 and v34 apart from the build id.
* The launcher was run with stand-in flowgraphs for every command of the test plan (`docs/DEBUGGING.md` section 10):
  `run_station.py hub --failover` starts the hub's flowgraph on the frequencies `e_start_plan` chose (also with a
  damaged state file), every `ROLE-SWITCH` line from the app restarts it with the swapped frequencies, also across
  rate switches; `run_station.py node --failover` adds the gain control and passes `--hub-auto-gain`.
