# Automatic hub choice (v35) - design and reference

This file describes how the network picks the best-placed station as its hub, by itself and now and then. It is
written so that someone who did not write the code (a student, or another AI assistant) can understand, test and
debug it without any other help. The code is in `sdr_link.py` (search for `(v35)`; the classes are `AutoHub` on the
hub, `SniffEngine` for a listening turn, `MemberEngine` for hub E while a node runs the hub), `run_station.py`
(flowgraph frequency control, `--auto-hub`), `chat_ui.py` (button, titles), `netsim.py` (geometry model, scenarios
`ah_*`), `radio_emulator.py` (per-station control servers) and `rt_autohub.py` (real-time test). The automatic hub
choice is built on the hub failover of v34: read `docs/FAILOVER.md` first for terms, ranks, role moves and the
acting hub. `docs/DEBUGGING.md` covers everything older.

**It is off unless every PC is started with `--auto-hub`.** It needs `--failover` (the hub role moves with the
failover machinery) and, on the hub, `--auto-gain` (the hub's automatic gain measures the hub's own links).
`run_station.py` refuses `--auto-hub` without them, with a message that says what to add. Without `--auto-hub`,
v35 behaves exactly like v34: every v34 and v33 simulator test prints the same results in both versions (section 12).

```
python run_station.py hub --auto-gain --failover --auto-hub            (hub E)
python run_station.py node --node A --failover --auto-hub              (every node)
   + the same --adaptive-rate --rates ... on every PC if you use adaptive rate (recommended, see section 5)
```

## 1. The idea in one paragraph

In a star, every message crosses the hub, and the network runs at one rate for everybody - so its speed is set by
the **weakest link between the hub and any station**. If the hub sits at one end of the room, its link to the far
end holds everybody back, while a station in the middle would have short links to all. Every 10 minutes, while the
network is quiet, each station in turn takes a **listening turn** of about 10 s: its receiver is retuned to the
uplink frequency (where the stations answer the hub) and its transmitter is parked on a frequency nobody uses, so
it hears every other station's replies and measures how strongly each one arrives. The hub already knows how
strongly it hears every station (its automatic gain keeps that per node). Together this gives the strength of every
pair of stations. The best hub is the station whose weakest link is the strongest; if that is clearly better (6 dB)
than the current hub, the network steps down to its lowest rate and the hub role moves there with the v34 planned
role move. Hub E then stays in the network as a normal member (its user can chat), and the new hub climbs to the
rate its links allow. No flowgraph is restarted for a listening turn, and nothing is lost: turns wait for a quiet
network, and the hub does not send to a station while it listens.

## 2. Names used here

| Name | Meaning |
|---|---|
| path gain (PG) | received level in dBFS minus the receiver's RX gain in dB. The same quantity the hub's automatic gain keeps per node ("level at gain 0 dB", `PeerState.level0`). Higher = stronger link. Typical: -55 (close) to -90 (far) |
| listening turn | ~10 s in which one station listens on the uplink frequency (`SniffEngine`); also called "sniffing" in the logs (`SNIFF`) |
| round | one listening turn of every member station (except the hub), then a decision |
| weakest link of hub h | the lowest PG between h and any other member: the link that would limit the network with h as hub |
| member | a station of the network now: answers polls and is authenticated. Hub E is a member while a node runs the hub (`MemberEngine`) |
| candidate | a station that may be chosen: hub E, the current hub, or a node that hub E named as a successor (only those are accepted by the others, `docs/FAILOVER.md` 4) - and that runs `--auto-hub` |

## 3. What is new on the air (still protocol v6)

Nothing below is sent unless every station runs `--auto-hub`.

### 3.1 POLL: "take a listening turn" (rate field phase 5)

Only in polls addressed to that station, while the hub asks for its turn (at most `SNIFF_ASK_S` = 8 s):

| byte | 40 | 41 | 42 | 43 |
|---|---|---|---|---|
| meaning | stations it should hear: bit n-1 = node n, bit 7 = E | the station asked (its id) | 5 | RX gain to start with, dB |

The hub sends this only when no rate change and no role move is under way (those use the same bytes).

### 3.2 END: two NODEINFO flags (END `sid`, bits 31..24)

| flag | value | meaning |
|---|---|---|
| `NI_SNIFF_ACK` | 0x08 | "my listening turn starts right after this reply" |
| `NI_AUTOHUB` | 0x10 | "this station runs --auto-hub" (it can take turns and be chosen); the hub keeps it for 60 s |

### 3.3 POLL NETINFO flag (POLL `sid`, bits 7..0)

| flag | value | meaning |
|---|---|---|
| `NETINFO_E_MEMBER` | 0x02 | (from an acting hub) hub E is a member of this network. If this hub falls silent, E takes the role back after 25 s, so the successors wait 20 s longer than usual (`E_MEMBER_EXTRA_S`): no race between E and successor #1 |

### 3.4 New messages (sent like any other message, chunked, with ARQ)

| Header | From -> to | Content |
|---|---|---|
| `HMEA` | a station -> the hub, after its turn | the measurements, plain JSON (below) |
| `RLY:` | hub E (member) <-> the acting hub | E's messages: `RLY:` + 1 byte (the other end: destination, or the original sender) + Fernet(E's session key with the acting hub, header + payload) |

`HMEA` example (all values from one turn; `pg` in dB, `q` = quality):

```
{"by":"A","mode":"96 kS/s","dur":9.7,"gains":[60,60],"floors":[-35.4,-35.2],"detect_pg":-89.4,
 "links":{"B":{"pg":-65.9,"q":"ok","n":7,"f":14}},"frames":{"B":14},"err":null,"restored":true}
```

| field | meaning |
|---|---|
| `gains`, `floors` | RX gain and noise floor (dBFS, 20th percentile of the level samples) of the two halves of the turn |
| `links.X.pg` | path gain of station X as heard here; `q`: `ok` (clean reading), `clip` (receiver clipped: X is at least this strong), `weak` (close to the noise: approximate) |
| `links.X.n`, `f` | replies measured / frames of X decoded |
| `detect_pg` | the weakest path gain this turn could have seen: a station that answered the hub during the turn but is missing in `links` is weaker than that (quality `none`) |
| `err` | why the turn could not measure (e.g. the flowgraph cannot be retuned), else null |
| `restored` | the flowgraph's own settings were confirmed back (false: run_station.py was asked to restart the flowgraph) |

## 4. A listening turn, step by step (`SniffEngine`)

1. **Ask.** The hub's `AutoHub` puts phase 5 into its next polls to station X. X answers as usual and sets
   `NI_SNIFF_ACK` in that END; its turn starts when that reply, including the trailing fillers that push it out
   of the SDR's TX buffer, is on the air. When the hub sees the flag - or when X's reply to the request does not
   arrive (it may have confirmed anyway) - it stops polling X for `SNIFF_AWAY_S` = 14.5 s and sends nothing to it.
2. **Retune.** X's app connects to its flowgraph's XML-RPC control (`http://127.0.0.1:18080`, the same server
   the hub's automatic gain uses; `run_station.py --failover` adds it to every flowgraph copy, and v35 adds
   `get/set_rx_freq` and `get/set_tx_freq` to it). It reads the flowgraph's own settings, then sets: RX frequency =
   its own TX frequency (1.8 GHz for a node: the uplink), TX frequency = 2.45 GHz (parked: the ISM band, where
   nobody in this network listens, so its LO leakage harms nobody), RX gain mode manual, RX gain = the hub's hint.
   The frame parser now accepts uplink frames (`RadioLink.request_engine`). Nothing is restarted.
3. **Measure, twice 4 s.** Meanwhile the hub polls the other stations back to back, with at least 0.4 s of quiet
   between two replies and 2 extra lead-in frames. X decodes their replies (the sender is in every frame) and keeps
   the flowgraph's level output (mean power per 5 ms). A reply's level is the median of the strongest samples in a
   window from 0.3 s before its first decoded frame to just after its last; a reply with another sender's reply too
   close is not used. The noise floor is taken out (`10log(10^(L/10) - 10^(F/10))`). PG = level - gain.
   After the first 4 s: if an expected station was not measured well, the second half uses 18 dB more gain; if
   something clipped (and everything was measured), 18 dB less; else the same gain.
4. **Restore.** The flowgraph's own settings go back: frequencies, and the gain mode (normally the SDR's own AGC,
   `fast_attack`). X waits until the control confirms every value (`SNIFF_RESTORE_S` = 4 s). If it cannot confirm
   them, it prints `FLOWGRAPH-STALLED` and `run_station.py` restarts the flowgraph, which then starts with the
   station's normal frequencies and gain mode - a station is never left on the wrong frequency.
5. **Report.** X runs its normal engine again (the one the turn interrupted, with everything it had queued; the
   user's messages typed during the turn wait there), resets its "hub not heard" timers (the hub knew it was away)
   and sends `HMEA` to the hub. The hub polls X again after 14.5 s.

A turn is cut short after `SNIFF_MAX_S` = 13 s whatever happens; and 19 s after it started the station is handed
back to its normal engine in any case (with an internal error, too), and if its settings were not confirmed back,
`run_station.py` is asked to restart the flowgraph. A flowgraph without the frequency control (a copy
made by an older `run_station.py`) ends the turn at once with `err` = "cannot change rx_freq/tx_freq" - nothing is
changed then. Hub E as a member takes turns the same way (its flowgraph is a hub copy with the same control).

## 5. The decision (`AutoHub._decide`)

* **Links.** The hub's own row: `level0` of every member from its automatic gain. Every report adds X's row. A
  pair measured in both directions gets the mean of the two (the minimum if they differ by more than 6 dB). The
  antennas and TX settings are the same everywhere, so a link is as strong both ways; the uplink (1.8 GHz) and the
  downlink (3.4 GHz) differ by the same amount for every pair, which does not change the ranking.
* **Score** of candidate h = its weakest link (PG to the member it hears worst). A candidate with a pair not
  measured is not scored.
* **Move** to the best candidate if all of these hold:
  * its score is at least `AH_GAIN_DB` = 6 dB better than the current hub's, where hub E counts `AH_HOME_DB` = 2 dB
    better than measured (so leaving E needs 8 dB, coming back to E 4 dB, node to node 6 dB);
  * its weakest link was measured (quality `ok` or `clip`, not only estimated);
  * the network does not already run at the fastest mode of its `--rates` (a move could not make it faster);
  * the current hub did not itself get the role by a move less than `AH_DWELL_S` = 600 s ago (no ping-pong; the
    decision is taken again with the same measurements when that time is over);
  * no rate change, no role move and no listening turn is under way.
* **How it moves.** With `--auto-hub`, every role move (also "Hand over hub role" and "Take the hub role back")
  happens at the **lowest mode**: the hub steps the network down first (a normal rate step down), waits 8 s, then
  announces the move (v34: 5 s, the new holder confirms). During the announcement the hub polls the new holder
  first, so its confirmation arrives in time. The new hub then climbs as its own links allow. Reason: a node that
  cannot follow the new hub at the old hub's rate would be left out for good (the new hub never knew it).

6 dB is about two rate steps (each doubling of the rate costs 3 dB of margin), or halving the distance in free
space (indoors, with walls, halving the distance gives 8-10 dB).

## 6. Hub E as a member (`MemberEngine`)

When the role moves from E to a node, E becomes a `MemberEngine` instead of the v34 listener:

* it answers the acting hub's polls, authenticates with it (E checks with its own signed list that the acting hub
  is a successor it named) and follows its rate;
* its user can chat: messages to a node go `RLY:` to the acting hub, which decrypts them and sends them on to the
  node encrypted with that node's key - the node shows them "from E (Hub)". A node's messages for "E (Hub)" are
  passed on by the acting hub the same way. Broadcasts work as for any node. Delivery receipts (`✓ Hub has ... -
  forwarding…`, `✓✓ Delivered to B`) work as for a node. These messages are protected with the session keys between
  E and the acting hub and between the acting hub and the node (as every message to or from a hub always was), not
  end to end;
* it takes listening turns;
* it takes the role back when the acting hub falls silent for 25 s (as a listening E does), when the acting hub
  moves the role back to it (a decision of a later round), or when its user presses **Take the hub role back**.

Window title: `... - member (a node runs the hub)`; status line: `Hub E (member) - Node A runs the network (term 2)
at 192 kS/s, authenticated | 'Take the hub role back' makes E the hub again`.

### 6.1 (v36) Messages around a planned move

E needs some 20-45 s after the move to restart on the node frequencies and authenticate with the new hub. Nothing
sent around that time is lost any more (in v35 some was):

| Message | What happens (v36) | Window line |
|---|---|---|
| a node's (the new hub's) message for E still queued when it takes the role | goes along (`_fo_carry(handover=True)`) and is sent to E once E is a member | node: `[Failover] N message(s) for hub E will be delivered when E is in the network again (as a member, or as the hub).` |
| the new hub's user sends to E before E has joined | waits (up to `E_WAIT_S` 600 s) and goes to E once E is a member | `[Auto hub] Hub E is joining this network as a member - your message waits until it is there.` |
| another node's message for "E (Hub)" reaching the new hub before E has joined | kept at the new hub (`e_hold`) and passed on to E once E is a member; shown at the new hub only if E has not joined within `E_JOIN_S` 120 s (as before) | - |
| hub E's own messages still on their way when it steps back | go along into the member (`_own_unsent`) and are sent again through the new hub once E has authenticated | E: `[Failover] N of your message(s) had not been confirmed when the hub role moved: they are sent again through the new hub as soon as this station has joined its network.` |
| member E's message for a node that has not authenticated with the new hub yet | waits there (up to `E_OUT_WAIT_S` 120 s) | - |
| member E's messages still on their way through the acting hub when E takes the role back (queued, being sent, or taken by the acting hub - `✓ Hub has ... - forwarding…` - but not confirmed yet) | sent again by E as the hub once each node has authenticated (`_become_original`); in v35 they were lost without a word (simulator: up to 30 of 144 messages sent around the take-back) | for the ones the acting hub had taken, E: `[Failover] N of your message(s) had not been confirmed when the hub role came back: they are sent again as soon as the nodes have authenticated.` |

(v36, 2026-11-03) At a take-back under heavy chat a node could start a second key exchange with the hub while the
first was still under way; the hub's messages sent in between could not be read, and they failed with a red `✗ ...
not sent` at their sender (simulator: 9 of 144 messages in one of 30 runs). Now a node never runs two key exchanges
at once, still reads a message sealed with the key it sent just before (`ENC from E (Hub) read with an earlier session
key of this station (key exchange overlap)`), and a hub asks a node that is online but has no key to authenticate
again (every 15 s while messages for it wait).

A receiver drops a copy it already has (`_is_dup`), so nothing arrives twice. A message that was in flight while
the network stepped down to the lowest rate for the move can still fail with a red `✗ ...` line at its sender - the
known limit of every rate switch since v27. Tested with `python netsim.py --suite handover` (section 12).

## 7. Timing (defaults, `sdr_link.py` constants)

| What | Constant | Value |
|---|---|---|
| first round after a station became the hub | `AH_START_S` | 120 s (a hub that got the role by a move: 510 s, so its first decision falls after its dwell time) |
| a new round every | `AH_ROUND_EVERY_S` | 600 s |
| the network must be quiet (no long transfer, no rate change) before each turn | `AH_IDLE_S` | 5 s |
| gap between two stations' turns | `AH_TURN_GAP_S` | 20 s |
| a round not finished after this is decided with what it has | `AH_ROUND_MAX_S` | 300 s |
| the hub asks a station for its turn at most | `SNIFF_ASK_S` | 8 s |
| a turn: settle / measure / maximum | `SNIFF_SETTLE_S`, `SNIFF_PHASE_S`, `SNIFF_MAX_S` | 0.4 s / 2 x 4 s / 13 s (typical turn: 9.7 s) |
| the hub does not poll a listening station for | `SNIFF_AWAY_S` | 14.5 s |
| quiet between replies during a turn / extra lead-in | `SNIFF_POLL_GAP_S`, `SNIFF_LEAD_EXTRA` | 0.4 s / 2 frames |
| a station's settings must be confirmed back within | `SNIFF_RESTORE_S` | 4 s (else flowgraph restart) |
| a station takes no new turn within | `SNIFF_COOLDOWN_S` | 30 s |
| report expected within | `AH_REPORT_WAIT_S` | 40 s after the turn |
| measurements used for | `AH_MAX_AGE_S` | 1500 s |
| move threshold / E's bonus | `AH_GAIN_DB`, `AH_HOME_DB` | 6 dB / 2 dB |
| a hub that got the role by a move keeps it at least | `AH_DWELL_S` | 600 s |
| successors' extra wait when E is a member | `E_MEMBER_EXTRA_S` | 20 s |

Measured in the simulator (flowgraph restarts 3-7 s): from "Choose best hub now" to the new hub running with
everybody authenticated, about 2-2.5 min with two nodes (two turns of ~10 s, the 20 s gaps, waiting for rate
trials to finish, the step down to the lowest mode, the move). Automatic: first decision about 3 min after the hub
started.

## 8. What to look for in the logs

Every line is in `protocol.log` (prefixes `AUTOHUB` on the hub, `SNIFF` on the listening station, `ENGINE` for
the engine swap). `summary.txt` counts rounds, turns, turns with a problem, decisions to move and to stay, and
has an "auto hub" section with the first and last 60 of these lines.

| Line | Who | Meaning |
|---|---|---|
| `AUTOHUB on (hub run by E, term 1): first link measurements in 120 s ...` | hub | the hub runs the automatic choice |
| `AUTOHUB round N: listening turns for A, B (members A, B, hub E at 96 kS/s)` | hub | a round starts |
| `AUTOHUB waiting for the network to be quiet for 5 s ...` / `waiting until nothing is under way to or from A ...` | hub | the next turn waits (every 30 s while it lasts) |
| `AUTOHUB asking A for a listening turn (start gain 60 dB, it should hear B)` | hub | phase 5 in the polls to A |
| `SNIFF the hub asks for a listening turn ... - confirming in the next reply` | station | request received |
| `SNIFF request from the hub not taken: <why>` | station | e.g. a rate change, or a turn 30 s ago |
| `SNIFF confirmed to the hub (poll seq N): the listening turn starts in 0.48 s` | station | `NI_SNIFF_ACK` sent |
| `AUTOHUB A takes its listening turn (confirmed): not polled for 14.5 s ...` | hub | |
| `ENGINE NodeEngine -> SniffEngine (same flowgraph)` and back | station | the engine swap (RadioLink) |
| `SNIFF retuning: RX 3.400 -> 1.800 GHz, TX 1.800 -> 2.450 GHz (parked), RX gain fast_attack/50 -> manual 60 dB` | station | the flowgraph's settings before and during the turn |
| `SNIFF phase 1 at 60 dB: floor -35.4 dBFS, 800 level samples, frames B:4, B -5.8 dBFS (path -65.8 dB, snr 30, 2 replies)` | station | one half of the turn |
| `SNIFF second half at 60 dB (all measured / not measured well: B / clipped: B)` | station | the second gain |
| `SNIFF the flowgraph's own settings are back (RX 3.400 GHz, TX 1.800 GHz, gain fast_attack)` | station | confirmed through XML-RPC |
| `SNIFF the flowgraph's own settings could not be confirmed ... asking run_station.py to restart the flowgraph` | station | safety net (section 4, step 4) |
| `SNIFF turn over after 9.7 s: B -65.9 dB (ok)` / `... (problem: <why>): ...` | station | result |
| `SNIFF report queued for the hub (194 bytes): {...}` / `AUTOHUB report from A: {...}; the hub heard meanwhile B 7 replies` | both | the `HMEA` message |
| `AUTOHUB links (path gain in dB ...): A-B -66.0 (ok, 2), A-E -65.9 (ok), B-E -74.9 (ok)` | hub | every pair (`, 2` = measured both ways) |
| `AUTOHUB scores: hub A: weakest A-B -66.0 dB; ...; hub E: weakest E-B -74.9 dB (+2 home)` | hub | weakest link per candidate |
| `AUTOHUB decision: the hub role moves from E to A (...)` / `AUTOHUB decision: the hub stays with E - <reason>` | hub | |
| `FAILOVER role move to A (...): the network goes to 48 kS/s first` | hub | step down before the move (section 5) |
| `FAILOVER role move to A announced / confirmed / done` | hub | v34 role move |
| `FAILOVER the role move to A happened after all (its confirmation was lost)` | E | the move's confirmation was lost but A took the role: E becomes a member anyway |
| `AUTOHUB relaying a message from B to E` / `relaying a text from E to B` | acting hub | E's messages (section 6) |
| `AUTOHUB no measurements: the hub's automatic gain is not on (...)` | hub | start hub E with `--auto-gain` |
| `AUTOHUB no station can take a listening turn (... none started with --auto-hub?)` | hub | |
| `AUTOHUB` + traceback / `AUTOHUB switched off after 3 internal errors` | hub | a bug - report it; the network runs on, the hub stays |

The hub's status line ends with `| auto hub: next check in 8 min` (or `asking A`, `listening turn of A`,
`measuring (next: B)`); HEALTH lines carry the same. A listening station's status line says `Measuring links
(listening turn, 4 s) - messages wait until it ends`. The window of the station that runs the hub has the button
**Choose best hub now** (measure now; the decision follows, the dwell time does not apply to it).

## 9. Symptoms -> causes -> what to check

| Symptom | Likely cause | Check |
|---|---|---|
| no `AUTOHUB` lines at all | `--auto-hub` missing on that PC, or `--failover` missing | `station.log` "starting app:" line has `--failover --auto-hub`; protocol.log `AUTOHUB on for E` |
| `AUTOHUB no measurements: the hub's automatic gain is not on` | hub E without `--auto-gain`, or its gain self-test failed | `[Gain]` lines in E's window (docs/DEBUGGING.md 3.5) |
| turns end at once: `cannot change rx_freq/tx_freq` | the flowgraph copy was made by an older `run_station.py` | `station.log`: "flowgraph copy ... contains: ... frequency control"; use the v35 folder on every PC |
| `the flowgraph's control ... is not reachable` | the copy has no XML-RPC server (no `--failover` on that node) | as above, "gain control" |
| `SNIFF phase ...: ... no reply measured` but frames decoded | level output missing or too slow | `--watch-levels` in the app's start line; HEALTH "level ..." |
| a station never measures another one (`none` in the links) | they are too far apart for the current rate (correct) - or the start gain was far off | its `SNIFF phase` lines: floor, gain, frames |
| `settings not confirmed back - flowgraph restart` | the XML-RPC calls did not complete in 4 s (PC overloaded?) | flowgraph.log around that time; the station is back after the restart (5-8 s) |
| the role moves back and forth | measurements inconsistent by more than 10 dB between rounds | the `AUTOHUB links` lines of the rounds; moving people/doors change links; raise `AH_GAIN_DB` |
| the role never moves although a station is clearly better | the network already runs at its fastest mode, or the gain is under 8 dB from E | the `decision: the hub stays ... - <reason>` line says which |
| a node "is offline" during a turn | its turn took longer than 14.5 s (should not happen) | its `SNIFF turn over after N s` |
| E's messages do not arrive while a node is hub | E not authenticated with the acting hub | E's status line ("authenticated"); `endorsement OK: Node A was named successor by hub E` in E's log |

## 10. Test on the hardware (after the v34 tests of docs/DEBUGGING.md section 10)

1. **Preflight on every PC:** `python preflight.py hub` / `python preflight.py node --node A` - all OK (it checks
   the files, packages, ports and runs a short simulation of a listening turn).
2. **Start** with the commands at the top (hub first). Hub window: `[Gain] Automatic receive gain is ON`, nodes
   authenticated. `station.log` of every PC: `flowgraph copy ... contains: level output, gain control, frequency
   control, ...`.
3. **Place the stations in a line**: E at one end, A in the middle, B at the far end (e.g. 3 m apart; or put
   something that absorbs between E and B). Wait for the rate to settle (`[Rate]` lines).
4. Press **Choose best hub now** on E. Expect on A, then B: `[Auto hub] Measuring how well this station hears the
   others (about 10 s ...)` and `[Auto hub] Listening turn done: hears B -66 dB` (numbers vary). The nodes'
   `flowgraph.log` should show no IIO errors during the turn; `protocol.log`: `SNIFF ... settings are back`.
5. E's window: `[Auto hub] Links measured (...). The hub role moves to Node A ...` (or `The hub stays: <reason>`),
   then the step down, the role move, A's window `- ACTING HUB`, E's `- member (a node runs the hub)`.
6. Chat E -> B, B -> E, E -> A, broadcast from E; send a picture from E to B.
7. Press **Take the hub role back** on E: E runs the network again (all at the lowest mode first).
8. Place E in the middle and press **Choose best hub now** again: `The hub stays: E is already the best hub`.
9. Leave it running 15 minutes with some chat: rounds every 10 min, no station offline, nothing lost.
10. Zip the logs (close the windows): `diag_*.zip` from every PC. `summary.txt` -> "auto hub" section.

If step 4 shows `cannot change` or `not reachable`: section 9. If a node's `flowgraph.log` shows IIO errors at the
retune, the flowgraph restarts by itself and the node is back in a few seconds; send the zip.

## 11. Limits

* Measurements need a quiet network for a few seconds; during long transfers no turn starts (they wait).
* A station's own transmit power and antenna count in its links (that is what decides a link anyway). With
  different `--tx-atten` on different PCs the choice still follows the real received strengths.
* The measured strengths of different SDRs can differ by 1-2 dB (gain calibration); the 6 dB threshold covers it.
* The choice optimises the weakest link (the network's common rate), not the total throughput of uneven traffic.
* While a node runs the hub, E's messages are encrypted hop by hop (E <-> hub, hub <-> node), not end to end.
* A chat message to a node that cannot follow a rate step up can fail while that trial runs (since v27, also
  without `--auto-hub`).
* Fixed in v36 (2026-11-03): messages around a planned move are no longer lost - see section 6.1. (In v35 a message
  for E still queued at the node taking the role was dropped with `[Failover] N message(s) for hub E could not be
  delivered (hub E is gone).`, hub E's own messages still on their way were lost without a word, and so were a member
  E's messages still on their way through the acting hub when E took the role back.)

## 12. How it was tested (and how to test it again)

* (v36) `python netsim.py --suite handover [--seed N]` - every station sends to every other at 18 moments from the
  automatic decision to E having joined as a member (108 messages): all arrive at their receiver, none twice, none
  shown at another station, no "could not be delivered" line (seeds 1-3); the same around a hand-over without
  `--auto-hub` (E listens, then takes the role back): nothing is lost without a window line; and around **Take the
  hub role back** with `--auto-hub` (144 messages at 24 moments from the button to E running the network again):
  all arrive, none twice (v35 lost 21 and 30 of them without a word in two of the three runs).

* `python netsim.py --suite autohub [--seed N] [--echo]` - 10 scenarios with a geometry model (every pair of
  stations its own level and margin, from their positions): `moves` (E-A-B in a line: the role moves to A, E
  becomes a member, the rate climbs from E's 96k to 768k, every station <-> every station, a 30 kB file from E to
  B, A's own later round keeps A), `stays` (E in the middle: two rounds, no move, chat delivered, nobody offline),
  `back` (B is carried to the other side of E: after A's dwell time the role moves back to E), `manual` (the
  button: measuring starts at once), `busy` (a 60 kB transfer: the turns wait), `old_flowgraph` (copies without the
  frequency control: turns end at once, nothing retuned), `acting_dies` (A dies: E takes the role back, B follows
  E), `takeback` (the button on E; the move goes via the lowest mode so B can follow), `four` (E, A, B, C: all 6
  pairs), `no_autogain`. All pass with seeds 1-6 (83 checks each). One scenario: `--suite ah_moves`.
* The flowgraph copy `run_station.py` writes was run under a GNU Radio stand-in and driven through the real
  `FlowgraphControl`: `set_rx_freq` / `set_tx_freq` reach the Pluto source and sink (`set_frequency(1800000000)`,
  `set_frequency(2450000000)`) and are put back; `preflight.py` repeats the copy check with each PC's own flowgraph.
* `run_station.py` was started as hub E (`--auto-gain --failover --auto-hub`) and as node A (`--failover
  --auto-hub`) with the GNU Radio stand-in and a stand-in app: `station.log` lists `frequency control` in the copy,
  the flowgraph prints `RX gain + frequency control on http://127.0.0.1:18080`, the app gets `--auto-hub`, and the
  app's `FlowgraphControl` read the start values, retuned (RX 1.8 GHz, TX 2.45 GHz, manual gain) and restored them
  through the running flowgraph process.
* `python rt_autohub.py` - the real windows with `--failover --auto-hub` and adaptive rate (48k/96k/192k) against
  the radio emulator in real time (~6 min), with a separate XML-RPC flowgraph control and level output for every
  station: start, "Choose best hub now", two listening turns through the real `FlowgraphControl`, the move at the
  lowest mode, chat in every direction, "Take the hub role back". `RT_REAL=1` runs it with the real PyQt5 / pyzmq.
* With `--auto-hub` off, every v34 failover scenario and every v33 suite prints the same in v34 and v35 apart from
  the build id.
