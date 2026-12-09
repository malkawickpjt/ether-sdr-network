# Every log line of v38, v37 (and v36), where it is written, and the function that writes it

Generated from the v36 source on 2026-11-03 (sdr_link.py, run_station.py, chat_ui.py, hub.py, file_whatsappRING3.py, preflight.py). `…` stands for a value filled in when the line is written (a number, a station, a reason). Use it to look up a line you see in a log: search this file for the fixed words of the line (not for the numbers). The function name tells you where to look in the code; the text after it is the first sentence of that function's own description.

How the files are named in a diag zip: `protocol.log` = the app (sdr_link.py; DEBUG and up; window lines appear there as `MSG ...` with their colour at the end, e.g. `{red}`), `station.log` = the launcher (run_station.py), `flowgraph.log` = the GNU Radio flowgraph's own output plus the `[run_station]` lines of the code run_station.py adds to it, `app_console.log` = the app's console (Python errors appear there too). See AI_DEBUG_GUIDE.md section 2.

## v38: new and changed lines (2026-11-25, build b2cca8)

Window lines (MSG) new in v38: `Part k of n of <file> did not reach Node X - it will be sent again after the last part.` (orange, chat_ui), `✓ Part k of n delivered to h of m [other ]node(s)` (green, chat_ui), `<Node X> will also get part(s) … of <file> after the last part.` (orange: X was offline when earlier parts were sent), `Sending part k of n of <file> to Node X again (…)...`, `✓ <file>: the missed part(s) arrived - every node has all n parts.` (green), `<file>: Node X is still missing part(s) … of n. Send the file to Node X to complete it.` (orange), `Broadcast delivered to h of m nodes - Node X did not get it` (orange, hub and nodes; before: always green), `[Rate] Lost the hub's signal at … - restarting the receiver.` (orange), `[Rate] Hub heard again.` (blue), `[Version] Node X runs a different version of the program than the hub. Copy the same program folder to every PC.` / `[Version] The hub runs a different version of the program than this node. …` (red; before with build numbers). No longer in the windows: `build …` in the status line and the start line, `Node X runs protocol v…` (now in the log only), the per-part `[System] File prepared: …`, and on a node the red `✗ A transfer from … stopped arriving …` for a broadcast it heard only in part.

| level | line | written by | meaning |
|---|---|---|---|
| WARNING | `RATE-RELOCK: hub not heard for … s at … (heard there until … s ago) - restarting this node's receiver at the same mode before searching the others` | sdr_link.py `NodeEngine._relock_due` | node: the hub was heard at this mode since the node's last restart and has been silent for 6 s: the flowgraph is restarted at the same mode (a `RATE-SWITCH X -> X (restarting the receiver after losing the hub's signal)` and `RATE-REQUEST` follow) |
| INFO | `RATE-RELOCK: receiver running again at …` | sdr_link.py `LinkEngine._switched` | node: the restarted flowgraph is up (no `[Rate] Now running at` line for a restart at the same mode) |
| WARNING | `RATE-RELOCK: hub heard again at …, … s after the restart` | sdr_link.py `NodeEngine._relock_found` | node: it worked. No such line and a `RATE-SCAN: hub not heard …` instead: the hub really was gone or at another mode - the search runs as in v37 |
| WARNING | `VERSION node X: sdr_link.py build …, protocol v… - the hub: build …, protocol v…` / `VERSION the hub: … - this node: …` | sdr_link.py `HubEngine._on_end` / `NodeEngine._on_poll` | the two PCs run different sdr_link.py files (the window line `[Version] …` goes with it) |
| WARNING | `VERSION node X runs protocol v… (hub v…)` / `VERSION the hub runs protocol v… (this node v…)` | same | the protocol numbers differ too |
| WARNING | `VERSION N frames in the old frame format (v37, or v38 before 26 Nov) received: another station runs an older sdr_link.py (this one: build …, protocol v7)` | sdr_link.py `LinkEngine.on_old_format` (from `FrameParser.old` in `RadioLink`) | since 26 Nov (build 56c504, protocol 7) the frame has a 12-byte header and the magic numbers BBAA / EEAA; at least 5 frames with AABB / AAEE at a frame start were seen. The two versions cannot talk at all. Window: red `[Version] Another station runs an older version of the program, which this one cannot understand. …` (once) |
| INFO | `FILE-PART k/n of '<name>' (id …): broadcast reached A,B[; to send again: part k to X, parts j,k to Y]` | chat_ui.py `_parts_broadcast_report` | sender of a broadcast big file: who got part k; the parts queued for nodes that miss them |
| INFO | `FILE-PART k/n (id …): delivery report after the file was stopped or finished - ignored` | chat_ui.py `_parts_delivery` | a report that came after the sender gave up waiting (or the user cancelled) |
| WARNING | `FILE-PARTS '<name>' (id …): no delivery report for [...] after … s - not waiting longer` | chat_ui.py `_parts_next` | sender: the receipt of a part never came (the hub's two receipt copies lost, or the hub restarted); the file is finished without it |
| INFO | `FILE-PARTS '<name>' (id …): all n parts handed over[; sent again: part k to X OK\|FAILED, …]` | chat_ui.py `_parts_finish` | sender: done, with what was sent again and whether it arrived (before: without the second part) |
| INFO | `FILE-PART k/n of '<name>' from <src>: the file is already complete here - ignored` | chat_ui.py `_save_part` | receiver: a part sent again although this node had it (its status had not reached the hub) |

Changed frame (26 Nov, build 56c504, protocol 7): header 12 bytes (destination and source share one byte, 4 + 4 bits: 0 broadcast, 1-14 nodes, 15 hub), payload 48 bytes (was 47), magic BBAA uplink / EEAA downlink (was AABB / AAEE). Speeds in the windows and in `TX-END … B/s` rise by 2.1 %; `RX-DONE … chunks` count 48-byte chunks.

New in station.log (26 Nov, build 06384c): `frequencies --band mobile|ism: hub TX … GHz / RX … GHz, nodes the other way round` (second line of every run; run_station.py `Station.run`) and `band …` in the `settings` line of sysinfo.txt. Changed window line (red): `[Network] This node hears the hub, but the hub does not hear this node (… discovery polls, no reply received). Check this node's TX antenna and attenuation, the same --band on every PC, and the hub's RX.` (before: named 1.8 GHz).

Packets (26 Nov, build 6d8220, protocol 8): protocol.log `START build … | <phy> | slack … lead … | packing QPSK modes: 4 chunks per 204-byte packet | args …` (`packing off` with `--packing off`); the PHY text of a packed mode reads `QPSK, … baud, 9.0 ms/packet of 4 chunks, 170.67 kbit/s payload`. station.log (run_station.py `Station._write_copy`): `flowgraph copy: radio packets of 204 bytes instead of 60 (v38: up to 4 chunks under one header and one CRC)` for every QPSK copy, then `packet sync: fixed 208-byte frames …` and the pilot estimator's `frames of 208 bytes`; sysinfo.txt `receiver … --packing on|off`. preflight: `Radio packets of the QPSK modes (v38: 4 chunks per 204-byte packet)` with an OK/FAIL line. Rate decisions (`RATE …`, `RATE-TRIAL …`): at a packed mode the uplink loss shown is per 72-byte frame (converted from the packets).

Rate policy (26 Nov, hub `--rate-policy fast|careful`, default fast): protocol.log START `… | packing … | rate policy fast | args …`; `RATE-ANNOUNCE a -> b: every node answers its polls: A 100% of polls answered, 15.2% of frames lost; …` (fast; careful still says `every link clean`); `RATE-TRIAL m started (from p; nodes …): 20 s, needs >= 80% of polls answered and <= A 25%, B 12% of frames lost` (fast: one limit per node = its loss before + 10 points, at least 12 %, at most 35 % and the goodput limit); `RATE-KEEP Node A loses 22% of its frames at m, but lost 18% at p too: a slower mode would not help` (info, at most once a minute per node); `RATE-TRIAL m: ended - the hub role moves to X (at the lowest mode)` (--auto-hub). sysinfo.txt `receiver … --rate-policy fast|careful`.

Stop after two failed tries (26 Nov, build eb6f29, fast policy): protocol.log `RATE-STOP m failed 2 times in a row: not tried again until 'Automatic' is chosen` (warning, hub; dashboard event `m failed twice in a row …`); window (orange) `[Rate] m did not hold up: …. Back to p now. It failed 2 times in a row, so the hub does not try it again by itself: choose 'Automatic' in the Mode menu to let it try again (for example after moving a node), or choose a mode by hand.`; `Mode:` line `… - automatic (m failed twice: not tried again)`; on `Automatic`: `RATE-MANUAL automatic rate again (now p) - m may be tried again` and window `[Rate] Automatic: the hub chooses the rate again (now p); it may try m again.`

User names (27 Nov, build 80355f, `--name`): protocol.log `NAMES E=Orion, A=Falcon` (warning, hub and nodes, at every change) / `NAME from X ignored: not authenticated` / `NAMES from the hub unreadable`. Hub window: gray `[Name] Node A is Falcon.`; orange `[Name] Node B asked for the name Falcon, which Node A already uses: it stays Node B.` Node window: gray `[Name] The others see you as Falcon (A).`; orange `[Name] Falcon is already used by Node A, so the others see you as Node B. Choose another name in the Ether window to change it.`; at start orange `[Name] 'x' cannot be used as a name (…)`. Internal messages: NAME (node → hub, the name in ASCII), NMS: (hub → node, JSON {"n": {id: name}, "r": {id: refused name}}).

Frequencies by hand (27 Nov, run_station.py): station.log `frequencies set by hand (--tx-freq / --rx-freq): this station sends X GHz, listens Y GHz` instead of `frequencies --band …` when --tx-freq/--rx-freq are given (launcher.py: Wi-Fi fallback or other frequencies).

One gain for all (27 Nov, build 23cb92, `--auto-gain`): protocol.log `GAIN-COMMON one gain for every node: G dB (levels within S dB)` / `GAIN-COMMON gain set per node again (levels S dB apart)` / `… (a node's level is not known)`. Window (gray, at most every 10 min, once the levels are settled 30 s): `[Gain] Node X arrives S dB louder than Node Y, so the hub changes its RX gain before every turn. If the network stays below the fast modes, move Node X further away or start it with --tx-atten N.` Console/station.log: `hub: --auto-gain - the flowgraph starts at a fixed 50 dB until the automatic gain takes over`.

Flowgraph window (26 Nov, run_station.py): station.log `flowgraph window: opens behind the other windows (start #N)` before every start after the first; `flowgraph copy … contains: …, quiet window`; ERROR `… has no quiet window although it should - a restarted flowgraph window may cover the chat window`; WARNING `no single 'tb.show()' in the flowgraph's main() - a restarted flowgraph window may cover the chat window`. flowgraph.log `[run_station] flowgraph window opened behind the other windows` or `[run_station] WARNING: could not open the flowgraph window behind the others: …`. preflight: `Flowgraph window after a restart (v38: opens behind the chat window)` OK/WARN.

Changed data: the hub's forward receipt (`ARQ_DELIVERED` / `ARQ_FAILED` to the sender of a forwarded message) has 7 bytes instead of 3: destination, nodes reached, nodes sent to, then two 16-bit masks (bit `id-1` per node) of the nodes reached and the nodes it was sent to. A v37 node reads only the first 3 bytes.

## v37: new and changed lines (2026-11-19)

The tables below this section were generated from the v36 source; these lines are new in v37 (the other lines are unchanged, their line numbers moved). Window lines (MSG) of v37: `[Rate] … chosen: the network switches to it and stays there …`, `[Rate] Automatic: the hub chooses the rate again (now …).`, `[Rate] Node … has not been heard at … for … s - it may not work at this mode …` (orange), `[Rate] No node could follow to … - back to ….` (orange), `[Rate] Hub not heard for … s at … - looking for it at the other modes (…), … s each.` (orange), `[Rate] Found the hub at ….` (blue).

| level | line | written by | meaning |
|---|---|---|---|
| WARNING | `RATE-MANUAL the user chose … (now …)` | sdr_link.py:2801 `set_manual` | hub: a mode was chosen in the hub window; it is kept (no trials, no automatic steps) |
| WARNING | `RATE-MANUAL automatic rate again (now …)` | sdr_link.py:2782 `set_manual` | hub: `Automatic` chosen |
| WARNING | `RATE-MANUAL going to … without confirmation from …` | sdr_link.py:3004 `check` | hub: the chosen mode goes ahead after 12 s; that node follows by its search |
| WARNING | `RATE-MANUAL …: … not heard since the switch (… s)` | sdr_link.py:2830 `_manual_watch` | hub: a node did not follow the chosen mode for 25 s (window orange) |
| WARNING | `RATE-MANUAL no node heard at … for … s after the switch - back to …` | sdr_link.py:2819 `_manual_watch` | hub: nobody followed - back to the mode before, the chosen one blocked 1 min |
| WARNING | `RATE-TRIAL …: ended - the user chose …` | sdr_link.py:2796 `set_manual` | hub: a trial running when a mode was chosen by hand |
| WARNING | `RATE-SCAN: hub not heard for … s at …[ (not heard since this node started)] - looking at … (… s each[, … s at … first])` | sdr_link.py:5876 `_scan_start` | node: the search for the hub starts |
| WARNING | `RATE-SCAN: no hub in … rounds (… s) - waiting … s at …, then the next round` | sdr_link.py:5898 `_scan_next` | node: two rounds without the hub - it waits at the lowest mode |
| WARNING | `RATE-SCAN: found the hub at … after … s` | sdr_link.py:5223 `_on_poll` | node: in (window blue `[Rate] Found the hub at ….`) |
| WARNING | `RATE-MEMORY the hub ran at … … min ago[, set by hand]: looked at first if it is not heard here` | sdr_link.py:5922 `_mode_load` | node at start: the mode remembered from the last run (station_state\\last_mode_<letter>.json) |
| WARNING | `--nodes: … is not a node letter (…) - ignored` | sdr_link.py:8594 `_health` | hub: a wrong letter in `--nodes` |

Changed: `HEALTH <mode>[ adaptive][ set-by-hand][ SWITCHING][ SCANNING] | ...` - `set-by-hand` (v37) when the hub's mode was chosen by hand (on a node: when the hub said so). On a node `hub heard N s ago` now counts any frame of the hub, the beacons included. `USER rate choice: <mode|automatic>` (chat_ui.py `rate_chosen`) is written when the hub window's `Mode:` chooser is used.

## protocol.log (255 lines)

**--adaptive-rate**

| level | line | written by | |
|---|---|---|---|
| WARNING | `--adaptive-rate needs the flowgraph's level output (run_station.py adds it and passes --watch-levels) - adaptive rate OFF` | sdr_link.py:8173 `rates_from_args` | (v27) The rates this station may switch between with --adaptive-rate, or None (fixed rate). |

**--rates:**

| level | line | written by | |
|---|---|---|---|
| WARNING | `--rates: … - ignored` | sdr_link.py:8184 `rates_from_args` | (v27) The rates this station may switch between with --adaptive-rate, or None (fixed rate). |

**adaptive**

| level | line | written by | |
|---|---|---|---|
| WARNING | `adaptive rate needs one of the ladder rates …, but this station runs at … - adaptive OFF` | sdr_link.py:8189 `rates_from_args` | (v27) The rates this station may switch between with --adaptive-rate, or None (fixed rate). |
| INFO | `adaptive rate: …` | sdr_link.py:7713 `RadioLink.enable_adaptive` | (v27) the engine may switch between these modes; run_station.py restarts the flowgraph for it |
| WARNING | `adaptive rate: … left out - BPSK reaches that speed, and QPSK is only used beyond the fastest BPSK rate (v33)` | sdr_link.py:7716 `RadioLink.enable_adaptive` | (v27) the engine may switch between these modes; run_station.py restarts the flowgraph for it |

**AUTOHUB**

| level | line | written by | |
|---|---|---|---|
| ERROR+traceback | `AUTOHUB` | sdr_link.py:3917 `HubEngine._ah_service` | (v35) automatic hub choice: link measurements and the decision (AutoHub) |
| ERROR+traceback | `AUTOHUB (…)` | sdr_link.py:3296 `HubEngine._ah_call` | (v35) the automatic hub choice is optional: an error in it must never stop the polling (3 errors: off) |
| WARNING | `AUTOHUB a message from E for … cannot be relayed (not online / not authenticated)` | sdr_link.py:5776 `ActingHubEngine._relay_from_e` | E sent a message through this hub: 'RLY:' + destination + Fernet(E's key, header + payload) |
| WARNING | `AUTOHUB a message from E for … could not be decrypted - dropped` | sdr_link.py:5757 `ActingHubEngine._relay_from_e` | E sent a message through this hub: 'RLY:' + destination + Fernet(E's key, header + payload) |
| WARNING | `AUTOHUB a message from E for … dropped: … did not authenticate within … s` | sdr_link.py:5999 `ActingHubEngine._fo_resend` | custody: this node's messages that the old hub had not confirmed, once their receiver is here. |
| INFO | `AUTOHUB a message from E for … waits until … has authenticated here` | sdr_link.py:5773 `ActingHubEngine._relay_from_e` | E sent a message through this hub: 'RLY:' + destination + Fernet(E's key, header + payload) |
| INFO | `AUTOHUB a message from … for E is kept until E has joined (… bytes) \| msg …` | sdr_link.py:5809 `ActingHubEngine._deliver_app` | (in class ActingHubEngine: A node that runs the network after the hub failed (docs/FAILOVER.md 5.2).) |
| WARNING | `AUTOHUB a relayed message from … could not be decrypted (key with the acting hub changed?) - dropped` | sdr_link.py:6342 `MemberEngine._deliver_app` | (in class MemberEngine: (v35) Hub E while a node runs the network because the hub role was handed to it - by the automatic hub choice or by E's user (docs/AUTOHUB.md 6).) |
| WARNING | `AUTOHUB asking … for a listening turn (start gain … dB, it should hear …)` | sdr_link.py:7053 `AutoHub._start_turn` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| ERROR+traceback | `AUTOHUB decision` | sdr_link.py:6963 `AutoHub.service` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| ERROR+traceback | `AUTOHUB decision` | sdr_link.py:7104 `AutoHub._end_round` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| WARNING | `AUTOHUB decision: the hub role moves from … to … (…; …; … dB counting hub E's bonus, … needed)` | sdr_link.py:7216 `AutoHub._decide` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| WARNING | `AUTOHUB decision: the hub stays with … - …` | sdr_link.py:7208 `AutoHub._decide` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| WARNING | `AUTOHUB links (path gain in dB, higher = stronger; quality, estimates): …` | sdr_link.py:7168 `AutoHub._decide` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| WARNING | `AUTOHUB listening turn of …: …` | sdr_link.py:7093 `AutoHub._turn_done` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| WARNING | `AUTOHUB measuring now (asked for by the user)` | sdr_link.py:6939 `AutoHub.cmd_now` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| WARNING | `AUTOHUB move to … dropped: it is not online any more` | sdr_link.py:7229 `AutoHub._retry_move` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| WARNING | `AUTOHUB move to … dropped: the network was busy (rate change) for 60 s` | sdr_link.py:7237 `AutoHub._retry_move` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| WARNING | `AUTOHUB no decision: …` | sdr_link.py:7179 `AutoHub._decide` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| WARNING | `AUTOHUB no report from … within … s after its listening turn` | sdr_link.py:7082 `AutoHub._turn_tick` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| WARNING | `AUTOHUB on (hub run by …, term ……): first link measurements in … s, then every … s; the role moves if the weakest link gets … dB stronger (hub E counts … dB stronger)` | sdr_link.py:6794 `AutoHub.__init__` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| WARNING | `AUTOHUB on for … (--auto-hub)` | sdr_link.py:8106 `failover_from_args` | (v34) the station's failover settings (None without --failover). |
| INFO | `AUTOHUB passing on a kept message from … to E (… bytes) \| msg …` | sdr_link.py:6010 `ActingHubEngine._fo_resend` | custody: this node's messages that the old hub had not confirmed, once their receiver is here. |
| INFO | `AUTOHUB relaying a message from … to E (… bytes) \| msg …` | sdr_link.py:5824 `ActingHubEngine._deliver_app` | (in class ActingHubEngine: A node that runs the network after the hub failed (docs/FAILOVER.md 5.2).) |
| INFO | `AUTOHUB relaying a … from E to … (… bytes) \| msg …` | sdr_link.py:5786 `ActingHubEngine._relay_e_out` | E's message for `target`: encrypted with target's key with this hub, sent as from E (Hub) |
| WARNING | `AUTOHUB report from … ignored: not authenticated` | sdr_link.py:6918 `AutoHub.on_report` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| INFO | `AUTOHUB report from … ignored: this hub does not run --auto-hub` | sdr_link.py:3363 `HubEngine._deliver_app` |  |
| WARNING | `AUTOHUB report from …: …; the hub heard meanwhile …` | sdr_link.py:6923 `AutoHub.on_report` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| WARNING | `AUTOHUB round … finished…: …` | sdr_link.py:7099 `AutoHub._end_round` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| WARNING | `AUTOHUB round …: listening turns for … (members …, hub … at …)` | sdr_link.py:7031 `AutoHub._start_round` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| WARNING | `AUTOHUB scores: …` | sdr_link.py:7175 `AutoHub._decide` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| ERROR | `AUTOHUB switched off after 3 internal errors (see above) - the hub stays where it is` | sdr_link.py:3299 `HubEngine._ah_call` | (v35) the automatic hub choice is optional: an error in it must never stop the polling (3 errors: off) |
| ERROR | `AUTOHUB switched off after 3 internal errors (see above) - the hub stays where it is` | sdr_link.py:3920 `HubEngine._ah_service` | (v35) automatic hub choice: link measurements and the decision (AutoHub) |
| WARNING | `AUTOHUB the dwell time is over: deciding again with the last measurements` | sdr_link.py:6959 `AutoHub.service` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| WARNING | `AUTOHUB unreadable report from …: …` | sdr_link.py:6915 `AutoHub.on_report` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| WARNING | `AUTOHUB …` | sdr_link.py:6803 `AutoHub._note` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| WARNING | `AUTOHUB …` | sdr_link.py:8096 `failover_from_args` | (v34) the station's failover settings (None without --failover). |
| WARNING | `AUTOHUB … did not confirm the listening turn within … s (… request polls)` | sdr_link.py:7069 `AutoHub._turn_tick` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| WARNING | `AUTOHUB … takes its listening turn (…): not polled for … s; the others are polled with … s of quiet between replies` | sdr_link.py:7062 `AutoHub._away` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| WARNING | `AUTOHUB …'s listening turn is over: polled again, waiting for its report` | sdr_link.py:7078 `AutoHub._turn_tick` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |

**automatic**

| level | line | written by | |
|---|---|---|---|
| ERROR+traceback | `automatic gain (…)` | sdr_link.py:3275 `HubEngine._ag_call` | Automatic gain is optional: an error in it must never stop the polling. |

**could**

| level | line | written by | |
|---|---|---|---|
| ERROR+traceback | `could not print the rate request` | sdr_link.py:7668 `RadioLink.announce_rate` | (v27) the request itself: run_station.py reads this line from our console. |
| ERROR+traceback | `could not print the role request` | sdr_link.py:7659 `RadioLink.announce_role` | (v34) the role request itself: run_station.py reads this line ("ROLE-SWITCH hub 192000 1") |

**data**

| level | line | written by | |
|---|---|---|---|
| WARNING | `data from the flowgraph is back` | sdr_link.py:7984 `RadioLink._health` | (in class RadioLink: Runs an engine against the flowgraph's ZeroMQ ports.) |

**deliver**

| level | line | written by | |
|---|---|---|---|
| ERROR+traceback | `deliver` | sdr_link.py:3634 `HubEngine._on_data` |  |
| ERROR+traceback | `deliver` | sdr_link.py:4806 `NodeEngine.on_rx` |  |
| ERROR+traceback | `deliver (local)` | sdr_link.py:3625 `HubEngine._on_data` |  |

**DELIVER**

| level | line | written by | |
|---|---|---|---|
| INFO | `DELIVER …… from ……: … bytes \| msg …` | sdr_link.py:1831 `LinkEngine._deliver_plain` | (in class LinkEngine: Protocol state machine.) |

**dropped**

| level | line | written by | |
|---|---|---|---|
| INFO | `dropped poll seq …: … s after reception (react_max …)` | sdr_link.py:5524 `NodeEngine._respond` |  |

**ENC**

| level | line | written by | |
|---|---|---|---|
| INFO | `ENC from … read with an earlier session key of this station (key exchange overlap)` | sdr_link.py:1744 `LinkEngine._handle_enc` | (in class LinkEngine: Protocol state machine.) |

**END**

| level | line | written by | |
|---|---|---|---|
| DEBUG | `END from … seq … after … s (grant …)` | sdr_link.py:3578 `HubEngine._on_end` |  |

**engine**

| level | line | written by | |
|---|---|---|---|
| ERROR+traceback | `engine input` | sdr_link.py:7858 `RadioLink._engine_loop` | (in class RadioLink: Runs an engine against the flowgraph's ZeroMQ ports.) |
| ERROR+traceback | `engine service` | sdr_link.py:7865 `RadioLink._engine_loop` | (in class RadioLink: Runs an engine against the flowgraph's ZeroMQ ports.) |
| INFO | `engine … started (epoch …, protocol v…, build …)` | sdr_link.py:1305 `LinkEngine.__init__` | (in class LinkEngine: Protocol state machine.) |

**ENGINE**

| level | line | written by | |
|---|---|---|---|
| WARNING | `ENGINE … -> … (same flowgraph)` | sdr_link.py:7617 `RadioLink.request_engine` | (v35) Called in the engine thread: this station runs `new` from now on with the SAME flowgraph (a listening turn and back - the engine retunes the flowgraph through it... |

**FAILOVER**

| level | line | written by | |
|---|---|---|---|
| ERROR+traceback | `FAILOVER (hub)` | sdr_link.py:4314 `HubEngine.service` |  |
| ERROR+traceback | `FAILOVER (node)` | sdr_link.py:5621 `NodeEngine.service` |  |
| WARNING | `FAILOVER a message from … for this node could not be decrypted (key unknown here)` | sdr_link.py:5937 `ActingHubEngine._deliver_local` | a message for this node (as a node): the node-to-node key exchange and end-to-end encryption |
| WARNING | `FAILOVER acting hub … running (term …, rank …) at …` | sdr_link.py:5956 `ActingHubEngine._fo_service` | (in class ActingHubEngine: A node that runs the network after the hub failed (docs/FAILOVER.md 5.2).) |
| ERROR+traceback | `FAILOVER cannot create … - keeping the state in memory only` | sdr_link.py:647 `FailoverStore.__init__` | (in class FailoverStore: (v34) What a station keeps across restarts: its RSA key (key_<station>.pem), the pinned key of the original hub, the latest succession list an... |
| WARNING | `FAILOVER cannot read the key … (…: …) - making a new one (the other stations will only accept it after hub E has named this station again)` | sdr_link.py:679 `FailoverStore.private_key` | this station's RSA key, the same after every restart (so the others still recognise it) |
| WARNING | `FAILOVER cannot read … (…: …) - starting afresh` | sdr_link.py:660 `FailoverStore.__init__` | (in class FailoverStore: (v34) What a station keeps across restarts: its RSA key (key_<station>.pem), the pinned key of the original hub, the latest succession list an... |
| ERROR+traceback | `FAILOVER cannot save the key …` | sdr_link.py:690 `FailoverStore.private_key` | this station's RSA key, the same after every restart (so the others still recognise it) |
| WARNING | `FAILOVER cannot save … (…) - kept in memory, saved again with the next change` | sdr_link.py:718 `FailoverStore.set` | (in class FailoverStore: (v34) What a station keeps across restarts: its RSA key (key_<station>.pem), the pinned key of the original hub, the latest succession list an... |
| INFO | `FAILOVER duplicate from … dropped (… bytes, first copy … s ago, before the hub change) \| msg …` | sdr_link.py:1403 `LinkEngine._is_dup` | (v34) a message re-sent after a hub change may have arrived through the old hub already: True = drop it. |
| WARNING | `FAILOVER E asks for the hub role back (user)` | sdr_link.py:6118 `ListenerEngine.on_cmd` | (in class ListenerEngine: The original hub E while it does not run the network (docs/FAILOVER.md 5.3); its flowgraph runs on the node frequencies.) |
| WARNING | `FAILOVER E becomes the hub (term …) at once: …` | sdr_link.py:775 `original_hub_at_start` | (v34) hub E with --failover, started as the hub at once (e_start_plan said 'hub') |
| WARNING | `FAILOVER E becomes the hub (term …) at …: …` | sdr_link.py:6257 `ListenerEngine._become_original` | (in class ListenerEngine: The original hub E while it does not run the network (docs/FAILOVER.md 5.3); its flowgraph runs on the node frequencies.) |
| WARNING | `FAILOVER E heard a hub run by … (term …) while listening - waiting for the role to come back` | sdr_link.py:6147 `ListenerEngine._fo_takeover_check` | (in class ListenerEngine: The original hub E while it does not run the network (docs/FAILOVER.md 5.3); its flowgraph runs on the node frequencies.) |
| WARNING | `FAILOVER E listens for an acting hub before taking the role: …` | sdr_link.py:6191 `ListenerEngine._plan_init` | (in class ListenerEngine: The original hub E while it does not run the network (docs/FAILOVER.md 5.3); its flowgraph runs on the node frequencies.) |
| WARNING | `FAILOVER E was down for … s` | sdr_link.py:6188 `ListenerEngine._plan_init` | (in class ListenerEngine: The original hub E while it does not run the network (docs/FAILOVER.md 5.3); its flowgraph runs on the node frequencies.) |
| WARNING | `FAILOVER E was down for … s only: listening at …` | sdr_link.py:6183 `ListenerEngine._plan_init` | (in class ListenerEngine: The original hub E while it does not run the network (docs/FAILOVER.md 5.3); its flowgraph runs on the node frequencies.) |
| WARNING | `FAILOVER E: … - becoming the hub at once` | sdr_link.py:6172 `ListenerEngine._plan_init` | (in class ListenerEngine: The original hub E while it does not run the network (docs/FAILOVER.md 5.3); its flowgraph runs on the node frequencies.) |
| INFO | `FAILOVER endorsement OK: hub E (key …...)` | sdr_link.py:5035 `NodeEngine._fo_endorsed` | the hub sent its public key (PUB:): may this node authenticate with it? |
| WARNING | `FAILOVER endorsement OK: Node … was named successor by hub E` | sdr_link.py:5041 `NodeEngine._fo_endorsed` | the hub sent its public key (PUB:): may this node authenticate with it? |
| WARNING | `FAILOVER gain control stopped: … does not set the RX gain (the flowgraph keeps its own gain mode)` | sdr_link.py:7643 `RadioLink._install` | (v34) make `e` the engine of this link (a role change) |
| WARNING | `FAILOVER HINF from E accepted (issued …, successors …): my rank …` | sdr_link.py:4920 `NodeEngine._set_hinf` |  |
| WARNING | `FAILOVER HINF issued (term …): successors …` | sdr_link.py:3984 `HubEngine._fo_issue_hinf` | E: name the successors (authenticated nodes whose key we know), best link first, and sign the list |
| WARNING | `FAILOVER HINF refused: …` | sdr_link.py:4933 `NodeEngine._on_hinf` |  |
| WARNING | `FAILOVER hub change: the network is run by …, term … (was …, term …)` | sdr_link.py:4982 `NodeEngine._fo_poll` | a poll arrived: which hub sent it, and does this node follow that hub? False = ignore the poll |
| WARNING | `FAILOVER hub E did not join within … s: … kept message(s) for E are shown here` | sdr_link.py:6016 `ActingHubEngine._fo_resend` | custody: this node's messages that the old hub had not confirmed, once their receiver is here. |
| WARNING | `FAILOVER hub E is back and asks for the hub role` | sdr_link.py:5979 `ActingHubEngine._fo_service` | (in class ActingHubEngine: A node that runs the network after the hub failed (docs/FAILOVER.md 5.2).) |
| WARNING | `FAILOVER key of the original hub E pinned (…...)` | sdr_link.py:4941 `NodeEngine._on_hinf` |  |
| WARNING | `FAILOVER key of the original hub E pinned at first contact (…...)` | sdr_link.py:5034 `NodeEngine._fo_endorsed` | the hub sent its public key (PUB:): may this node authenticate with it? |
| INFO | `FAILOVER key of … loaded (…, fingerprint …)` | sdr_link.py:675 `FailoverStore.private_key` | this station's RSA key, the same after every restart (so the others still recognise it) |
| INFO | `FAILOVER new key of … saved (…, fingerprint …)` | sdr_link.py:687 `FailoverStore.private_key` | this station's RSA key, the same after every restart (so the others still recognise it) |
| ERROR | `FAILOVER no platform to switch roles - … stays as it is` | sdr_link.py:1391 `LinkEngine.change_role` | Hand this station over to `new` (an engine for another role). |
| WARNING | `FAILOVER NOT ENDORSED: Node … runs the hub, but hub E did not name it (…) - connecting anyway` | sdr_link.py:5046 `NodeEngine._fo_endorsed` | the hub sent its public key (PUB:): may this node authenticate with it? |
| WARNING | `FAILOVER re-sending a … to … (the hub changed before confirming it) \| msg …` | sdr_link.py:5284 `NodeEngine._fo_flush_resend` |  |
| WARNING | `FAILOVER re-sending a … to … (the old hub had not confirmed it) \| msg …` | sdr_link.py:6035 `ActingHubEngine._fo_resend` | custody: this node's messages that the old hub had not confirmed, once their receiver is here. |
| WARNING | `FAILOVER redirect received from …: it follows the hub run by … (term …), which outranks this one (…, term …)` | sdr_link.py:3871 `HubEngine._on_nodeinfo` |  |
| WARNING | `FAILOVER redirect sent to the hub run by … (term …): this node follows the one run by … (term …)` | sdr_link.py:4974 `NodeEngine._fo_poll` | a poll arrived: which hub sent it, and does this node follow that hub? False = ignore the poll |
| WARNING | `FAILOVER REFUSED the hub run by …: … - its polls are ignored from now on` | sdr_link.py:5058 `NodeEngine._fo_refuse` |  |
| WARNING | `FAILOVER role move for this station dropped: its announcement stopped` | sdr_link.py:5114 `NodeEngine._fo_tick` | every service call. |
| WARNING | `FAILOVER role move to … (…): the network goes to … first` | sdr_link.py:4006 `HubEngine._start_role_move` |  |
| WARNING | `FAILOVER role move to … announced (…): term … -> … at …` | sdr_link.py:4014 `HubEngine._start_role_move` |  |
| WARNING | `FAILOVER role move to … cancelled: no confirmation` | sdr_link.py:4049 `HubEngine._role_move_tick` |  |
| WARNING | `FAILOVER role move to … done: this station steps back` | sdr_link.py:4042 `HubEngine._role_move_tick` |  |
| WARNING | `FAILOVER role move to … dropped: …` | sdr_link.py:4025 `HubEngine._fo_move_wish` | (v35) a role move waits for the network to reach the lowest mode (see _start_role_move) |
| WARNING | `FAILOVER role move: the hub role comes to this station in … s - confirming` | sdr_link.py:5335 `NodeEngine._on_rate_fields` |  |
| WARNING | `FAILOVER role move: … confirmed` | sdr_link.py:3882 `HubEngine._on_nodeinfo` |  |
| WARNING | `FAILOVER ROLE-SWITCH … -> … as … at … (…)` | sdr_link.py:1386 `LinkEngine.change_role` | Hand this station over to `new` (an engine for another role). |
| WARNING | `FAILOVER sending a … to hub E now that it is a member of this network \| msg …` | sdr_link.py:6028 `ActingHubEngine._fo_resend` | custody: this node's messages that the old hub had not confirmed, once their receiver is here. |
| INFO | `FAILOVER state of … loaded from …: …` | sdr_link.py:655 `FailoverStore.__init__` | (in class FailoverStore: (v34) What a station keeps across restarts: its RSA key (key_<station>.pem), the pinned key of the original hub, the latest succession list an... |
| WARNING | `FAILOVER step down: …` | sdr_link.py:4055 `HubEngine._fo_step_down` |  |
| WARNING | `FAILOVER takeover in … s (rank …) unless a hub is heard` | sdr_link.py:5200 `NodeEngine._fo_takeover_check` |  |
| WARNING | `FAILOVER takeover in … s (rank …): listening at 48 kS/s first in case a successor ranked higher has taken over` | sdr_link.py `NodeEngine._fo_takeover_check` | (v38, 27 Nov) with the automatic rate, successor #1 listens 6 s at the lowest mode before it takes over, #2 31 s, #3 56 s: so only one becomes the acting hub |
| WARNING | `FAILOVER no hub heard for the successor's wait: back to 48 kS/s, where an acting hub starts` | sdr_link.py `NodeEngine._scan_tick` | (v38, 27 Nov) a successor stops searching the other modes once its wait has run out |
| station.log | `failover: hub E starts as the hub at once (--new-session: no node runs the network)` | run_station.py `Station.failover_start_role` | (v38) the hub skipped listening for an acting hub |
| WARNING | `FLOWGRAPH-STALLED (deaf): the flowgraph restarted … s ago and delivers samples, but its receiver has decoded nothing since - asking for a restart` | sdr_link.py `RadioLink._check_deaf` | (v38) hub only, once per flowgraph start; run_station.py restarts the flowgraph |
| station.log | `SDR back: the flowgraph was started before the SDR was up again - restarting it once so the SDR is set up afresh` | run_station.py `Station._sdr_back_restart` | (v38) 15 s after `SDR … reachable again` (when it was down > 10 s) |
| WARNING | `FAILOVER the hub run by … (term …) has not heard this node for … s (only discovery probes) while the hub run by … (term …) is still heard - going back to that one, ignoring the first for … s` | sdr_link.py:5089 `NodeEngine._fo_deaf_check` | (v34) this node follows a new hub but has not been let in for HUB_PROVE_S while it still hears another hub: the new one probably cannot hear the nodes - go back to the... |
| WARNING | `FAILOVER the hub run by … is heard again and no other hub is - trying it again` | sdr_link.py:4960 `NodeEngine._fo_poll` | a poll arrived: which hub sent it, and does this node follow that hub? False = ignore the poll |
| WARNING | `FAILOVER the new hub role wants level data, but this station has no level connection (started without --watch-levels) - automatic gain stays OFF` | sdr_link.py:7632 `RadioLink._install` | (v34) make `e` the engine of this link (a role change) |
| WARNING | `FAILOVER the role move to … happened after all (its confirmation was lost)` | sdr_link.py:4081 `HubEngine._fo_retire` | give the hub role up: E becomes a listener, an acting hub becomes its node again |
| WARNING | `FAILOVER the stored succession list is not used: …` | sdr_link.py:764 `load_stored_hinf` | (v34) E's last signed succession list, from its state file, into a hub engine |
| WARNING | `FAILOVER the stored succession list is not used: …` | sdr_link.py:4911 `NodeEngine._fo_load` | first service with failover: what this station kept from an earlier run |
| WARNING | `FAILOVER this station's own SDR delivers no samples - no takeover while it is so` | sdr_link.py:5213 `NodeEngine._fo_own_sdr_ok` | (v34) does this station's own SDR deliver samples (level output)? While it does not, no takeover; and when it delivers again, the "no hub heard" countdown starts afres... |
| WARNING | `FAILOVER this station's own SDR delivers samples again - the takeover countdown starts afresh` | sdr_link.py:5218 `NodeEngine._fo_own_sdr_ok` | (v34) does this station's own SDR deliver samples (level output)? While it does not, no takeover; and when it delivers again, the "no hub heard" countdown starts afres... |
| WARNING | `FAILOVER …` | sdr_link.py:3862 `HubEngine._fo_note` | log a FAILOVER line at most every `every` seconds per key |
| WARNING | `FAILOVER …` | sdr_link.py:8099 `failover_from_args` | (v34) the station's failover settings (None without --failover). |
| WARNING | `FAILOVER … message(s) for hub E kept: they go to E once it is in the network again` | sdr_link.py:5241 `NodeEngine._fo_carry` | what the acting hub takes over from this node: keys, queued and unconfirmed messages, the list. |
| WARNING | `FAILOVER … message(s) for hub E not delivered: E has not been in this network for … s` | sdr_link.py:6052 `ActingHubEngine._fo_resend` | custody: this node's messages that the old hub had not confirmed, once their receiver is here. |
| WARNING | `FAILOVER … message(s) of this station go out once the nodes have authenticated (… of them the acting hub had taken but not confirmed)` | sdr_link.py:6253 `ListenerEngine._become_original` | (in class ListenerEngine: The original hub E while it does not run the network (docs/FAILOVER.md 5.3); its flowgraph runs on the node frequencies.) |
| WARNING | `FAILOVER … message(s) of this station still on their way go along (…)` | sdr_link.py:4096 `HubEngine._fo_retire` | give the hub role up: E becomes a listener, an acting hub becomes its node again |
| WARNING | `FAILOVER … sent an unreadable public key` | sdr_link.py:3377 `HubEngine._deliver_app` |  |
| WARNING | `FAILOVER … unconfirmed message(s) will be re-sent through the new hub` | sdr_link.py:5279 `NodeEngine._fo_custody` | (v34) a new hub: messages the old hub had but did not confirm are sent again once authenticated |
| WARNING | `FAILOVER …: … - this node becomes the hub (term …, rank …)` | sdr_link.py:5259 `NodeEngine._fo_become_hub` |  |

**flowgraph**

| level | line | written by | |
|---|---|---|---|
| WARNING | `flowgraph control call failed: …` | sdr_link.py:7466 `FlowgraphControl._run` | (in class FlowgraphControl: Changes flowgraph settings while it runs, through the XML-RPC server that run_station.py --auto-gain adds to the hub flowgraph (get/set_rx_... |
| INFO | `flowgraph control … not available: …` | sdr_link.py:7406 `FlowgraphControl._run` | (in class FlowgraphControl: Changes flowgraph settings while it runs, through the XML-RPC server that run_station.py --auto-gain adds to the hub flowgraph (get/set_rx_... |
| INFO | `flowgraph control … ok: …` | sdr_link.py:7423 `FlowgraphControl._run` | (in class FlowgraphControl: Changes flowgraph settings while it runs, through the XML-RPC server that run_station.py --auto-gain adds to the hub flowgraph (get/set_rx_... |
| WARNING | `flowgraph control: set_…(…) took … ms` | sdr_link.py:7448 `FlowgraphControl._run` | (in class FlowgraphControl: Changes flowgraph settings while it runs, through the XML-RPC server that run_station.py --auto-gain adds to the hub flowgraph (get/set_rx_... |
| WARNING | `flowgraph did not accept … bytes on …` | sdr_link.py:7730 `RadioLink._send` | (in class RadioLink: Runs an engine against the flowgraph's ZeroMQ ports.) |
| WARNING | `flowgraph refused set_…(…): …` | sdr_link.py:7441 `FlowgraphControl._run` | (in class FlowgraphControl: Changes flowgraph settings while it runs, through the XML-RPC server that run_station.py --auto-gain adds to the hub flowgraph (get/set_rx_... |
| WARNING | `flowgraph … is …, expected … (flowgraph restarted?) - re-applying` | sdr_link.py:7458 `FlowgraphControl._run` | (in class FlowgraphControl: Changes flowgraph settings while it runs, through the XML-RPC server that run_station.py --auto-gain adds to the hub flowgraph (get/set_rx_... |

**FLOWGRAPH-STALLED:**

| level | line | written by | |
|---|---|---|---|
| WARNING | `FLOWGRAPH-STALLED: no samples from the flowgraph for … s - asking for a restart` | sdr_link.py:7942 `RadioLink._check_stall` | The flowgraph's level output (one value per 5 ms, also when nothing is received) flowed and then stopped: GNU Radio has stalled (e.g. |

**gain**

| level | line | written by | |
|---|---|---|---|
| INFO | `gain changes take … ms: … extra lead-in frame(s) for replies` | sdr_link.py:2474 `AutoGain._check_latency` | (in class AutoGain: Hub: sets its own receive gain for each node just before that node answers.) |
| WARNING | `gain range …..… clipped to 0..71 dB (Pluto RX gain range)` | sdr_link.py:8233 `phy_from_args` |  |
| WARNING | `gain self-test skipped: …` | sdr_link.py:2395 `AutoGain._test_skip` | (in class AutoGain: Hub: sets its own receive gain for each node just before that node answers.) |
| INFO | `gain self-test: noise floor … dBFS at … dB, … dBFS at … dB (difference … dB)` | sdr_link.py:2448 `AutoGain._selftest` | Noise floor at maximum and minimum gain with nobody transmitting. |
| INFO | `gain self-test: waiting for a quiet uplink` | sdr_link.py:2352 `AutoGain.check` | Every 0.5 s: follow the flowgraph's state, start the self-test, tell the user about changes. |
| INFO | `gain self-test: … - …` | sdr_link.py:2386 `AutoGain._test_again` | A measurement was disturbed (a burst on the uplink): measure again, a few times at most. |

**gain:**

| level | line | written by | |
|---|---|---|---|
| INFO | `gain: flowgraph restarted - levels are not used until manual gain is confirmed again` | sdr_link.py:2515 `AutoGain.restarted` | (v33) the hub's flowgraph was restarted (rate switch) |
| INFO | `gain: no signal from … in … slots - searching its level again` | sdr_link.py:2577 `AutoGain._evaluate` | (in class AutoGain: Hub: sets its own receive gain for each node just before that node answers.) |
| DEBUG | `gain: … reply at … dBFS with gain …… -> level0 …, next gain …` | sdr_link.py:2619 `AutoGain._update` | (in class AutoGain: Hub: sets its own receive gain for each node just before that node answers.) |
| DEBUG | `gain: … slot seq … not used for its level (RX gain mode not confirmed manual)` | sdr_link.py:2548 `AutoGain._evaluate` | (in class AutoGain: Hub: sets its own receive gain for each node just before that node answers.) |

**HEALTH**

| level | line | written by | |
|---|---|---|---|
| INFO | `HEALTH … \| zmq rx … B tx … B dropped-sends … \| … \| ………` | sdr_link.py:8014 `RadioLink._health` | (in class RadioLink: Runs an engine against the flowgraph's ZeroMQ ports.) |

**late**

| level | line | written by | |
|---|---|---|---|
| INFO | `late reply from …: … s after the slot deadline` | sdr_link.py:3477 `HubEngine.on_rx` |  |

**lead-in**

| level | line | written by | |
|---|---|---|---|
| INFO | `lead-in for … raised to … after an unanswered poll` | sdr_link.py:4200 `HubEngine._end_slot` |  |
| INFO | `lead-in for … shortened to …` | sdr_link.py:4189 `HubEngine._end_slot` |  |

**level**

| level | line | written by | |
|---|---|---|---|
| ERROR+traceback | `level evaluation` | sdr_link.py:2535 `AutoGain.service` | (in class AutoGain: Hub: sets its own receive gain for each node just before that node answers.) |

**logging**

| level | line | written by | |
|---|---|---|---|
| ERROR+traceback | `logging a user action` | sdr_link.py:385 `log_user_command` | (v36) one protocol.log line for every action of this window's user (sending, buttons) - the time of each action is then in the logs, not only in the notes of the test day |

**MSG**

| level | line | written by | |
|---|---|---|---|
| INFO | `MSG ……` | sdr_link.py:1450 `LinkEngine.sys` | (in class LinkEngine: Protocol state machine.) |

**NO**

| level | line | written by | |
|---|---|---|---|
| WARNING | `NO DATA from the flowgraph for … s (flowgraph crashed/frozen or SDR link down?)` | sdr_link.py:7970 `RadioLink._health` | (in class RadioLink: Runs an engine against the flowgraph's ZeroMQ ports.) |
| WARNING | `NO FRAMES for … s although the flowgraph delivers samples (…)` | sdr_link.py:7964 `RadioLink._health` | (in class RadioLink: Runs an engine against the flowgraph's ZeroMQ ports.) |

**noise**

| level | line | written by | |
|---|---|---|---|
| WARNING | `noise floor at maximum gain is high (… dBFS): strong interference near …?` | sdr_link.py:2464 `AutoGain._selftest` | Noise floor at maximum and minimum gain with nobody transmitting. |

**not**

| level | line | written by | |
|---|---|---|---|
| INFO | `not sent (… bytes): the flowgraph is being restarted at another rate` | sdr_link.py:7721 `RadioLink._send` | (in class RadioLink: Runs an engine against the flowgraph's ZeroMQ ports.) |

**on_engine**

| level | line | written by | |
|---|---|---|---|
| ERROR+traceback | `on_engine` | sdr_link.py:7651 `RadioLink._install` | (v34) make `e` the engine of this link (a role change) |

**PILOT**

| level | line | written by | |
|---|---|---|---|
| WARNING | `PILOT no records from the flowgraph's pilot estimator on … although frames arrive (… messages) - is its copy made with --pilot? (station.log 'contains: ... pilot estimator', flowgraph.log 'pilot estimator')` | sdr_link.py:7899 `RadioLink._pilot_check` | (v36) --pilot: say once when the SNR readings start, and once if frames arrive but no readings do |
| INFO | `PILOT reading the flowgraph's pilot estimator on …` | sdr_link.py:7540 `RadioLink.start` | (in class RadioLink: Runs an engine against the flowgraph's ZeroMQ ports.) |

**POLL**

| level | line | written by | |
|---|---|---|---|
| DEBUG | `POLL -> … seq … grant … lead … status-req …, waiting … s` | sdr_link.py:3818 `HubEngine._start_slot` |  |
| DEBUG | `POLL for us seq … grant …` | sdr_link.py:4877 `NodeEngine._on_poll` |  |

**rate**

| level | line | written by | |
|---|---|---|---|
| ERROR+traceback | `rate control` | sdr_link.py:4294 `HubEngine.service` |  |
| ERROR+traceback | `rate request` | sdr_link.py:1351 `LinkEngine._apply_rate` | Use another mode (rate, bps) from now on: new air-time model, and ask for the flowgraph to be restarted in it. |

**RATE-ANNOUNCE**

| level | line | written by | |
|---|---|---|---|
| WARNING | `RATE-ANNOUNCE heard: the hub wants … - confirming` | sdr_link.py:5358 `NodeEngine._on_rate_fields` |  |
| WARNING | `RATE-ANNOUNCE … -> …: …` | sdr_link.py:2787 `RateControl._announce` | (in class RateControl: (v27) The hub's choice of the network rate, from the frame loss it measures (uplink) and the nodes report (downlink).) |

**RATE-CANCEL**

| level | line | written by | |
|---|---|---|---|
| WARNING | `RATE-CANCEL …: no confirmation from …` | sdr_link.py:2822 `RateControl.check` | (in class RateControl: (v27) The hub's choice of the network rate, from the frame loss it measures (uplink) and the nodes report (downlink).) |

**RATE-GO**

| level | line | written by | |
|---|---|---|---|
| WARNING | `RATE-GO heard: switching to … in … s` | sdr_link.py:5363 `NodeEngine._on_rate_fields` |  |
| INFO | `RATE-GO poll seq …` | sdr_link.py:3840 `HubEngine._send_go` | (v27) a poll to nobody that tells every node to switch rate (all nodes hear every poll) |
| WARNING | `RATE-GO …: confirmed by …` | sdr_link.py:2796 `RateControl._go` | (in class RateControl: (v27) The hub's choice of the network rate, from the frame loss it measures (uplink) and the nodes report (downlink).) |

**RATE-HOLD**

| level | line | written by | |
|---|---|---|---|
| INFO | `RATE-HOLD …` | sdr_link.py:3013 `RateControl.check` | (in class RateControl: (v27) The hub's choice of the network rate, from the frame loss it measures (uplink) and the nodes report (downlink).) |

**RATE-SPARE** (v36c, 2026-11-17)

| level | line | written by | |
|---|---|---|---|
| WARNING | `RATE-SPARE <mode>: not stepping down for Node C (<reasons>) - it takes no part in the transfer running now (A,B)` | sdr_link.py `RateControl.check` | a weak node that is not the source, destination or receiver of an image/file/audio transfer running now does not move the network down; it stays online and is judged again 10 s after the transfers end (at most one line per node per 30 s) |
| WARNING | `RATE-SPARE Node C went offline at <mode>, but it takes no part in the transfer running now (A,B): the network stays at <mode> until the transfer ends` | sdr_link.py `RateControl.check` | the usual 'back to the lowest mode so it can rejoin' is postponed until the transfer ends |
| WARNING | `RATE-SPARE Node C lost after the step up to <mode>, but it takes no part in the transfer running now (...)` | sdr_link.py `RateControl.check` | the same for the rollback right after a step up |

**RATE-MANUAL** (v36e)

| level | line | written by | |
|---|---|---|---|
| WARNING | `RATE-MANUAL the user chose <mode> (now <mode>)` / `RATE-MANUAL automatic rate again (now <mode>)` | sdr_link.py `RateControl.set_manual` | the hub window's `Rate:` chooser; a chosen mode is kept, nothing automatic |
| WARNING | `RATE-MANUAL no node heard at <mode> for N s` | sdr_link.py `RateControl.check` | at most once a minute: the chosen mode does not work - choose a lower one or Automatic |
| WARNING | `USER rate choice: <mode or automatic>` | chat_ui.py `rate_chosen` | the click itself |

**RATE-REQUEST**

| level | line | written by | |
|---|---|---|---|
| WARNING | `RATE-REQUEST …: closing the connections to the flowgraph, then asking run_station.py for the flowgraph in that mode` | sdr_link.py:7581 `RadioLink.request_rate` | (v27) Called in the engine thread: ask run_station.py (it reads our console) to restart the flowgraph at another rate. |

**RATE-REQUEST:**

| level | line | written by | |
|---|---|---|---|
| INFO | `RATE-REQUEST: connected to the flowgraph ports again (waiting for the new flowgraph)` | sdr_link.py:7706 `RadioLink._rx_rate_requests` | (v27, rx thread) handle rate requests: True while the receive sockets are disconnected. |

**RATE-SCAN**

| level | line | written by | |
|---|---|---|---|
| WARNING | `RATE-SCAN held: no samples from our own SDR - waiting for it, not searching other rates` | sdr_link.py:5424 `NodeEngine._rate_service` | True while the node cannot take part (switching, or waiting for the moment to switch). |

**RATE-SCAN:**

| level | line | written by | |
|---|---|---|---|
| WARNING | `RATE-SCAN: found the hub at …` | sdr_link.py:4869 `NodeEngine._on_poll` |  |
| WARNING | `RATE-SCAN: hub not heard for … s at … - waiting at …, looking at … in between` | sdr_link.py:5440 `NodeEngine._rate_service` | True while the node cannot take part (switching, or waiting for the moment to switch). |

**RATE-STATS**

| level | line | written by | |
|---|---|---|---|
| INFO | `RATE-STATS … (last … s): …` | sdr_link.py:2924 `RateControl.check` | (in class RateControl: (v27) The hub's choice of the network rate, from the frame loss it measures (uplink) and the nodes report (downlink).) |

**RATE-SWITCH**

| level | line | written by | |
|---|---|---|---|
| WARNING | `RATE-SWITCH … -> … (…): restarting the flowgraph` | sdr_link.py:1346 `LinkEngine._apply_rate` | Use another mode (rate, bps) from now on: new air-time model, and ask for the flowgraph to be restarted in it. |

**RATE-SWITCH:**

| level | line | written by | |
|---|---|---|---|
| INFO | `RATE-SWITCH: flowgraph at … is up after … s` | sdr_link.py:1432 `LinkEngine._switch_progress` | While the flowgraph restarts: True = still switching. |
| WARNING | `RATE-SWITCH: no level output to watch - assuming the flowgraph at … runs after … s` | sdr_link.py:1428 `LinkEngine._switch_progress` | While the flowgraph restarts: True = still switching. |
| WARNING | `RATE-SWITCH: no sign of the flowgraph restart after … s - carrying on` | sdr_link.py:1421 `LinkEngine._switch_progress` | While the flowgraph restarts: True = still switching. |

**RATE-TRIAL**

| level | line | written by | |
|---|---|---|---|
| WARNING | `RATE-TRIAL … FAILED after … s: … (…) - back to …` | sdr_link.py:3193 `RateControl._trial_fail` | (in class RateControl: (v27) The hub's choice of the network rate, from the frame loss it measures (uplink) and the nodes report (downlink).) |
| WARNING | `RATE-TRIAL … passed after … s: …` | sdr_link.py:3171 `RateControl._trial_pass` | (in class RateControl: (v27) The hub's choice of the network rate, from the frame loss it measures (uplink) and the nodes report (downlink).) |
| WARNING | `RATE-TRIAL … started (from …; nodes …): … s, needs >= …% of polls answered and <= …% of frames lost` | sdr_link.py:3062 `RateControl._trial_start` | (in class RateControl: (v27) The hub's choice of the network rate, from the frame loss it measures (uplink) and the nodes report (downlink).) |
| WARNING | `RATE-TRIAL …: not clear yet (…) - the trial goes on (up to … s)` | sdr_link.py:3160 `RateControl._trial_check` | (in class RateControl: (v27) The hub's choice of the network rate, from the frame loss it measures (uplink) and the nodes report (downlink).) |

**RATE-TRIAL:**

| level | line | written by | |
|---|---|---|---|
| WARNING | `RATE-TRIAL: hub not heard for … s at … during its trial - back to …` | sdr_link.py:5407 `NodeEngine._rate_service` | True while the node cannot take part (switching, or waiting for the moment to switch). |
| WARNING | `RATE-TRIAL: the hub kept … - trial over` | sdr_link.py:5350 `NodeEngine._on_rate_fields` |  |

**RATE:**

| level | line | written by | |
|---|---|---|---|
| INFO | `RATE: adaptive, ladder …, starting at …` | sdr_link.py:4284 `HubEngine.service` |  |
| WARNING | `RATE: going down to … without confirmation from …` | sdr_link.py:2816 `RateControl.check` | (in class RateControl: (v27) The hub's choice of the network rate, from the frame loss it measures (uplink) and the nodes report (downlink).) |
| WARNING | `RATE: the hub announced … and has not been heard for … s - missed its 'go', following` | sdr_link.py:5392 `NodeEngine._rate_service` | True while the node cannot take part (switching, or waiting for the moment to switch). |
| WARNING | `RATE: … blocked for … s (…)` | sdr_link.py:2704 `RateControl._block` | (in class RateControl: (v27) The hub's choice of the network rate, from the frame loss it measures (uplink) and the nodes report (downlink).) |
| INFO | `RATE: … confirmed the switch to …` | sdr_link.py:2763 `RateControl.on_end_fields` | (in class RateControl: (v27) The hub's choice of the network rate, from the frame loss it measures (uplink) and the nodes report (downlink).) |

**refused**

| level | line | written by | |
|---|---|---|---|
| WARNING | `refused to send … bytes (limit …)` | sdr_link.py:2022 `LinkEngine.on_cmd` | (in class LinkEngine: Protocol state machine.) |

**reply**

| level | line | written by | |
|---|---|---|---|
| DEBUG | `reply to seq …: … frames (grant …, lead …) sent … ms after the poll arrived` | sdr_link.py:5609 `NodeEngine._respond` |  |
| WARNING | `reply window for … widened by … s (automatic)` | sdr_link.py:3481 `HubEngine.on_rx` |  |

**restore**

| level | line | written by | |
|---|---|---|---|
| ERROR+traceback | `restore gain` | sdr_link.py:2282 `AutoGain._restore` | Put the RX back the way the flowgraph had it: its own gain mode (normally the Pluto's AGC). |

**ROLE-REQUEST**

| level | line | written by | |
|---|---|---|---|
| WARNING | `ROLE-REQUEST … at …: closing the connections to the flowgraph, then asking run_station.py for the flowgraph with the … frequencies` | sdr_link.py:7600 `RadioLink.request_role` | (v34) Called in the engine thread: this station changes role (failover). |

**rx**

| level | line | written by | |
|---|---|---|---|
| INFO | `rx disconnect …: …` | sdr_link.py:7683 `RadioLink._rx_rate_requests` | (v27, rx thread) handle rate requests: True while the receive sockets are disconnected. |
| ERROR+traceback | `rx loop` | sdr_link.py:7788 `RadioLink._rx_loop` | (in class RadioLink: Runs an engine against the flowgraph's ZeroMQ ports.) |
| ERROR+traceback | `rx reconnect …` | sdr_link.py:7704 `RadioLink._rx_rate_requests` | (v27, rx thread) handle rate requests: True while the receive sockets are disconnected. |
| DEBUG | `rx … from … idx …/… …` | sdr_link.py:3437 `HubEngine.on_rx` |  |

**RX**

| level | line | written by | |
|---|---|---|---|
| INFO | `RX gain back to … dB (…)` | sdr_link.py:2280 `AutoGain._restore` | Put the RX back the way the flowgraph had it: its own gain mode (normally the Pluto's AGC). |
| INFO | `RX gain mode -> manual (automatic gain)` | sdr_link.py:2339 `AutoGain.check` | Every 0.5 s: follow the flowgraph's state, start the self-test, tell the user about changes. |
| INFO | `RX gain mode back to … (…)` | sdr_link.py:2277 `AutoGain._restore` | Put the RX back the way the flowgraph had it: its own gain mode (normally the Pluto's AGC). |

**RX-CANCEL**

| level | line | written by | |
|---|---|---|---|
| INFO | `RX-CANCEL … from … (…)` | sdr_link.py:3508 `HubEngine._on_cancel` | A node cancelled its session: forget what arrived and stop forwarding it. |
| INFO | `RX-CANCEL … from … (…)` | sdr_link.py:4822 `NodeEngine._on_cancel` |  |

**RX-DONE**

| level | line | written by | |
|---|---|---|---|
| INFO | `RX-DONE … … from … (hop …): … chunks in … s…` | sdr_link.py:1709 `LinkEngine._rx_data` | Store a chunk. |

**RX-IDLE-DROP**

| level | line | written by | |
|---|---|---|---|
| WARNING | `RX-IDLE-DROP … from … (hop …): nothing new for … s, … of … chunks` | sdr_link.py:1886 `LinkEngine._housekeeping` | (in class LinkEngine: Protocol state machine.) |

**RX-NEW**

| level | line | written by | |
|---|---|---|---|
| INFO | `RX-NEW … … from … (hop …) to …: … chunks` | sdr_link.py:1694 `LinkEngine._rx_data` | Store a chunk. |

**RX-PROG**

| level | line | written by | |
|---|---|---|---|
| INFO | `RX-PROG … from … (hop …): … of … chunks, last chunk … s ago` | sdr_link.py:1916 `LinkEngine._housekeeping` | (in class LinkEngine: Protocol state machine.) |

**settle**

| level | line | written by | |
|---|---|---|---|
| INFO | `settle time before polling … raised to … s` | sdr_link.py:4204 `HubEngine._end_slot` |  |
| INFO | `settle time for … reduced to … s` | sdr_link.py:4185 `HubEngine._end_slot` |  |

**slot**

| level | line | written by | |
|---|---|---|---|
| INFO | `slot … seq … grant … timed out after … s (heard=…)` | sdr_link.py:4165 `HubEngine._end_slot` |  |

**SNIFF**

| level | line | written by | |
|---|---|---|---|
| ERROR+traceback | `SNIFF` | sdr_link.py:6476 `SniffEngine.service` | (in class SniffEngine: (v35) A station's listening turn (docs/AUTOHUB.md 4).) |
| WARNING | `SNIFF confirmed to the hub (poll seq …): the listening turn starts in … s` | sdr_link.py:5606 `NodeEngine._respond` |  |
| ERROR+traceback | `SNIFF could not hand the station back` | sdr_link.py:6509 `SniffEngine.service` | (in class SniffEngine: (v35) A station's listening turn (docs/AUTOHUB.md 4).) |
| ERROR+traceback | `SNIFF could not hand the station back` | sdr_link.py:6752 `SniffEngine._finish` | (in class SniffEngine: (v35) A station's listening turn (docs/AUTOHUB.md 4).) |
| ERROR+traceback | `SNIFF could not start the listening turn` | sdr_link.py:5163 `NodeEngine._sniff_tick` | True = the listening turn starts now (this engine is suspended) |
| WARNING | `SNIFF engine for …: start gain … dB (range …..…), expecting …` | sdr_link.py:6415 `SniffEngine.__init__` | (in class SniffEngine: (v35) A station's listening turn (docs/AUTOHUB.md 4).) |
| ERROR+traceback | `SNIFF finish` | sdr_link.py:6503 `SniffEngine.service` | (in class SniffEngine: (v35) A station's listening turn (docs/AUTOHUB.md 4).) |
| WARNING | `SNIFF listening turn #… starts (start gain … dB): RX on this station's own TX frequency, TX parked at … GHz` | sdr_link.py:5155 `NodeEngine._sniff_tick` | True = the listening turn starts now (this engine is suspended) |
| INFO | `SNIFF measuring at … dB from … s` | sdr_link.py:6577 `SniffEngine._step` | (in class SniffEngine: (v35) A station's listening turn (docs/AUTOHUB.md 4).) |
| WARNING | `SNIFF phase … at … dB: floor … dBFS, … level samples, frames …, ……` | sdr_link.py:6682 `SniffEngine._close_phase` | the levels of every reply heard at this gain (docs/AUTOHUB.md 4.3) |
| ERROR+traceback | `SNIFF report` | sdr_link.py:5184 `NodeEngine._sniff_resume` | the listening turn is over: this engine runs again and sends the hub what it measured |
| ERROR+traceback | `SNIFF report` | sdr_link.py:6736 `SniffEngine._finish` | (in class SniffEngine: (v35) A station's listening turn (docs/AUTOHUB.md 4).) |
| WARNING | `SNIFF report queued for the hub (… bytes): …` | sdr_link.py:5182 `NodeEngine._sniff_resume` | the listening turn is over: this engine runs again and sends the hub what it measured |
| WARNING | `SNIFF request dropped: the hub stopped asking before this station could confirm` | sdr_link.py:5148 `NodeEngine._sniff_tick` | True = the listening turn starts now (this engine is suspended) |
| WARNING | `SNIFF request from the hub not taken: …` | sdr_link.py:5138 `NodeEngine._sniff_asked` | the hub asks for a listening turn (poll phase 5). |
| ERROR+traceback | `SNIFF restore` | sdr_link.py:6484 `SniffEngine.service` | (in class SniffEngine: (v35) A station's listening turn (docs/AUTOHUB.md 4).) |
| WARNING | `SNIFF retuning: RX … -> … GHz, TX … -> … GHz (parked), RX gain …/… -> manual … dB` | sdr_link.py:6563 `SniffEngine._step` | (in class SniffEngine: (v35) A station's listening turn (docs/AUTOHUB.md 4).) |
| INFO | `SNIFF second half at … dB (…)` | sdr_link.py:6705 `SniffEngine._second_gain` | weak links matter most (the weakest link decides): more gain if an expected station was not measured well, less only if something clipped and everything was measured |
| WARNING | `SNIFF the flowgraph's own settings are back (RX … GHz, TX … GHz, gain …)` | sdr_link.py:6597 `SniffEngine._step` | (in class SniffEngine: (v35) A station's listening turn (docs/AUTOHUB.md 4).) |
| ERROR | `SNIFF the flowgraph's own settings could not be confirmed within … s - asking run_station.py to restart the flowgraph (it starts with this station's normal frequencies)` | sdr_link.py:6603 `SniffEngine._step` | (in class SniffEngine: (v35) A station's listening turn (docs/AUTOHUB.md 4).) |
| WARNING | `SNIFF the hub asks for a listening turn (start gain … dB) - confirming in the next reply` | sdr_link.py:5141 `NodeEngine._sniff_asked` | the hub asks for a listening turn (poll phase 5). |
| ERROR | `SNIFF the listening turn did not end by itself (state …) - handing the station back and asking run_station.py to restart the flowgraph` | sdr_link.py:6489 `SniffEngine.service` | (in class SniffEngine: (v35) A station's listening turn (docs/AUTOHUB.md 4).) |
| WARNING | `SNIFF turn cut short after … s (state …)` | sdr_link.py:6536 `SniffEngine._step` | (in class SniffEngine: (v35) A station's listening turn (docs/AUTOHUB.md 4).) |
| WARNING | `SNIFF turn over after … s…: …` | sdr_link.py:6740 `SniffEngine._finish` | (in class SniffEngine: (v35) A station's listening turn (docs/AUTOHUB.md 4).) |

**START**

| level | line | written by | |
|---|---|---|---|
| INFO | `START build … \| … \| … \| slack … react_max … lead … \| args …` | sdr_link.py:8235 `phy_from_args` |  |

**thread**

| level | line | written by | |
|---|---|---|---|
| WARNING | `thread …: …` | sdr_link.py:8161 `dump_threads` | Write every thread's current stack to the crash file and the log (diagnosing a freeze). |

**tx**

| level | line | written by | |
|---|---|---|---|
| INFO | `tx disconnect: …` | sdr_link.py:7588 `RadioLink.request_rate` | (v27) Called in the engine thread: ask run_station.py (it reads our console) to restart the flowgraph at another rate. |
| INFO | `tx disconnect: …` | sdr_link.py:7610 `RadioLink.request_role` | (v34) Called in the engine thread: this station changes role (failover). |
| ERROR+traceback | `tx finished handler` | sdr_link.py:1673 `LinkEngine._check_done` | (in class LinkEngine: Protocol state machine.) |
| ERROR+traceback | `tx reconnect` | sdr_link.py:7832 `RadioLink._engine_loop` | (in class RadioLink: Runs an engine against the flowgraph's ZeroMQ ports.) |

**TX**

| level | line | written by | |
|---|---|---|---|
| WARNING | `TX …: receiver … offline for … s - giving up on it` | sdr_link.py:4272 `HubEngine._session_timers` |  |

**TX-CANCEL**

| level | line | written by | |
|---|---|---|---|
| INFO | `TX-CANCEL … (forward of …'s …)` | sdr_link.py:3514 `HubEngine._on_cancel` | A node cancelled its session: forget what arrived and stop forwarding it. |
| INFO | `TX-CANCEL … (the hub is forwarding it to …)` | sdr_link.py:2060 `LinkEngine.cancel_transfers` | The user cancelled: stop every long transfer this station started (not ones it only forwards). |
| INFO | `TX-CANCEL … … …->… at …% (by the user)` | sdr_link.py:2051 `LinkEngine.cancel_transfers` | The user cancelled: stop every long transfer this station started (not ones it only forwards). |

**TX-END**

| level | line | written by | |
|---|---|---|---|
| INFO | `TX-END … … …->…: ok=… failed=…, … chunks, … frames sent (…% extra), … rounds, … s…` | sdr_link.py:1665 `LinkEngine._check_done` | (in class LinkEngine: Protocol state machine.) |

**TX-NEW**

| level | line | written by | |
|---|---|---|---|
| INFO | `TX-NEW … … …->… via …: … chunks………` | sdr_link.py:1488 `LinkEngine._register_tx` | (in class LinkEngine: Protocol state machine.) |

**TX-PROG**

| level | line | written by | |
|---|---|---|---|
| INFO | `TX-PROG … … …->…: …%, round … …, queue …, missing …, sent … frames` | sdr_link.py:1909 `LinkEngine._housekeeping` | (in class LinkEngine: Protocol state machine.) |

**TX-TIMEOUT**

| level | line | written by | |
|---|---|---|---|
| WARNING | `TX-TIMEOUT … …->…: older than … s - failing it` | sdr_link.py:1902 `LinkEngine._housekeeping` | (in class LinkEngine: Protocol state machine.) |

**USER**

| level | line | written by | |
|---|---|---|---|
| INFO | `USER command …` | sdr_link.py:383 `log_user_command` | (v36) one protocol.log line for every action of this window's user (sending, buttons) - the time of each action is then in the logs, not only in the notes of the test day |
| INFO | `USER send …… to …: … bytes… \| msg …` | sdr_link.py:379 `log_user_command` | (v36) one protocol.log line for every action of this window's user (sending, buttons) - the time of each action is then in the logs, not only in the notes of the test day |

**WATCHDOG:**

| level | line | written by | |
|---|---|---|---|
| WARNING | `WATCHDOG: the protocol engine has not run for … s (thread alive: …) - stacks follow` | sdr_link.py:7809 `RadioLink._watchdog` | If the engine thread stops going round its loop (deadlock, endless loop, a call that never returns), record where every thread is, tell the user, and keep watching. |
| WARNING | `WATCHDOG: the protocol engine runs again` | sdr_link.py:7819 `RadioLink._watchdog` | If the engine thread stops going round its loop (deadlock, endless loop, a call that never returns), record where every thread is, tell the user, and keep watching. |

## window + protocol.log (MSG) (122 lines)

**[Auto hub]**

| level | line | written by | |
|---|---|---|---|
| INFO | `[Auto hub] Already measuring - the decision follows when every station has had its turn.` | sdr_link.py:6932 `AutoHub.cmd_now` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| INFO gray | `[Auto hub] Hub E is joining this network as a member - your message waits until it is there.` | sdr_link.py:5856 `ActingHubEngine.send_user` | (in class ActingHubEngine: A node that runs the network after the hub failed (docs/FAILOVER.md 5.2).) |
| INFO red | `[Auto hub] Internal error - automatic hub choice is OFF until this station restarts (the network runs on normally).` | sdr_link.py:3921 `HubEngine._ah_service` | (v35) automatic hub choice: link measurements and the decision (AutoHub) |
| INFO blue | `[Auto hub] Links measured (…). The hub role moves to …: its weakest link is … dB stronger.` | sdr_link.py:7218 `AutoHub._decide` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| INFO gray | `[Auto hub] Links measured (…). The hub stays: ….` | sdr_link.py:7210 `AutoHub._decide` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| INFO gray | `[Auto hub] Listening turn done: ….` | sdr_link.py:6745 `SniffEngine._finish` | (in class SniffEngine: (v35) A station's listening turn (docs/AUTOHUB.md 4).) |
| INFO gray | `[Auto hub] Measuring how well this station hears the others (about … s; messages wait meanwhile).` | sdr_link.py:5157 `NodeEngine._sniff_tick` | True = the listening turn starts now (this engine is suspended) |
| INFO | `[Auto hub] Measuring the links now (… listening turn… of about 10 s each, while the network is idle) - the decision follows.` | sdr_link.py:6940 `AutoHub.cmd_now` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| INFO orange | `[Auto hub] No automatic hub choice: this hub's automatic receive gain is not on (…), and it measures the hub's own links.` | sdr_link.py:7014 `AutoHub._start_round` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| INFO | `[Auto hub] No decision yet: this hub's own links are not all measured.` | sdr_link.py:7181 `AutoHub._decide` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| INFO orange | `[Auto hub] No station can measure its links (start every station with --auto-hub).` | sdr_link.py:7026 `AutoHub._start_round` | (in class AutoHub: (v35) The hub's automatic hub choice (docs/AUTOHUB.md).) |
| INFO | `[Auto hub] Start every station with run_station.py ... --failover --auto-hub for the automatic hub choice.` | sdr_link.py:4117 `HubEngine.on_cmd` |  |
| INFO | `[Auto hub] This is hub E - pick another destination.` | sdr_link.py:6310 `MemberEngine.send_user` | (in class MemberEngine: (v35) Hub E while a node runs the network because the hub role was handed to it - by the automatic hub choice or by E's user (docs/AUTOHUB.md 6).) |

**[Failover]**

| level | line | written by | |
|---|---|---|---|
| INFO blue | `[Failover] Asking for the hub role back...` | sdr_link.py:6119 `ListenerEngine.on_cmd` | (in class ListenerEngine: The original hub E while it does not run the network (docs/FAILOVER.md 5.3); its flowgraph runs on the node frequencies.) |
| INFO | `[Failover] Busy (a rate change is under way) - try again in a few seconds.` | sdr_link.py:4133 `HubEngine._cmd_handover` | (v34) the user asked to hand the hub role over (to successor #1, if it is online) |
| INFO blue | `[Failover] Hub E is back - handing the network back to it in a few seconds.` | sdr_link.py:5980 `ActingHubEngine._fo_service` | (in class ActingHubEngine: A node that runs the network after the hub failed (docs/FAILOVER.md 5.2).) |
| INFO gray | `[Failover] Hub E named this node successor #…: if the hub fails, this node takes over after … s without it.` | sdr_link.py:4923 `NodeEngine._set_hinf` |  |
| INFO gray | `[Failover] Hub E runs the network (term …) - …. If it fails, the node it names takes over.` | sdr_link.py:776 `original_hub_at_start` | (v34) hub E with --failover, started as the hub at once (e_start_plan said 'hub') |
| INFO blue | `[Failover] Hub E runs the network (term …). (…)` | sdr_link.py:6258 `ListenerEngine._become_original` | (in class ListenerEngine: The original hub E while it does not run the network (docs/FAILOVER.md 5.3); its flowgraph runs on the node frequencies.) |
| INFO gray | `[Failover] If this hub fails, … take… over (in this order).` | sdr_link.py:3985 `HubEngine._fo_issue_hinf` | E: name the successors (authenticated nodes whose key we know), best link first, and sign the list |
| INFO | `[Failover] Listening for about … s whether a node runs the network already...` | sdr_link.py:6193 `ListenerEngine._plan_init` | (in class ListenerEngine: The original hub E while it does not run the network (docs/FAILOVER.md 5.3); its flowgraph runs on the node frequencies.) |
| INFO orange | `[Failover] No successor is online to take the hub role.` | sdr_link.py:4135 `HubEngine._cmd_handover` | (v34) the user asked to hand the hub role over (to successor #1, if it is online) |
| INFO blue | `[Failover] Node … runs the network (term …). Hub E waits for it to hand the network back.` | sdr_link.py:6149 `ListenerEngine._fo_takeover_check` | (in class ListenerEngine: The original hub E while it does not run the network (docs/FAILOVER.md 5.3); its flowgraph runs on the node frequencies.) |
| INFO orange | `[Failover] Not sent: …, and hub E is only listening. Use 'Take the hub role back' first.` | sdr_link.py:6110 `ListenerEngine.send_user` | (in class ListenerEngine: The original hub E while it does not run the network (docs/FAILOVER.md 5.3); its flowgraph runs on the node frequencies.) |
| INFO gray | `[Failover] Re-sending your … to … (the hub changed before it confirmed delivery).` | sdr_link.py:5286 `NodeEngine._fo_flush_resend` |  |
| INFO gray | `[Failover] Re-sending your … to … (the old hub had not confirmed delivery).` | sdr_link.py:6037 `ActingHubEngine._fo_resend` | custody: this node's messages that the old hub had not confirmed, once their receiver is here. |
| INFO | `[Failover] Start every station with --failover to hand the hub role over.` | sdr_link.py:4125 `HubEngine._cmd_handover` | (v34) the user asked to hand the hub role over (to successor #1, if it is online) |
| INFO orange | `[Failover] Stepping back: ….` | sdr_link.py:4056 `HubEngine._fo_step_down` |  |
| INFO blue | `[Failover] The hub role moves to … in … s (…).` | sdr_link.py:4016 `HubEngine._start_role_move` |  |
| INFO blue | `[Failover] The network is now run by … (term …).` | sdr_link.py:4985 `NodeEngine._fo_poll` | a poll arrived: which hub sent it, and does this node follow that hub? False = ignore the poll |
| INFO | `[Failover] This node runs the network now - pick another destination.` | sdr_link.py:5860 `ActingHubEngine.send_user` | (in class ActingHubEngine: A node that runs the network after the hub failed (docs/FAILOVER.md 5.2).) |
| INFO | `[Failover] This station is not the hub at the moment.` | sdr_link.py:6122 `ListenerEngine.on_cmd` | (in class ListenerEngine: The original hub E while it does not run the network (docs/FAILOVER.md 5.3); its flowgraph runs on the node frequencies.) |
| INFO blue | `[Failover] … - this node now runs the network (term …). Chat goes on as before; the other nodes join in a few seconds.` | sdr_link.py:5261 `NodeEngine._fo_become_hub` |  |
| INFO orange | `[Failover] … claims the hub role but does not answer this node - staying with ….` | sdr_link.py:5094 `NodeEngine._fo_deaf_check` | (v34) this node follows a new hub but has not been let in for HUB_PROVE_S while it still hears another hub: the new one probably cannot hear the nodes - go back to the... |
| INFO orange | `[Failover] … did not confirm - this station stays the hub.` | sdr_link.py:4050 `HubEngine._role_move_tick` |  |
| INFO orange | `[Failover] … message(s) for hub E could not be delivered (hub E is gone).` | sdr_link.py:5249 `NodeEngine._fo_carry` | what the acting hub takes over from this node: keys, queued and unconfirmed messages, the list. |
| INFO orange | `[Failover] … message(s) for hub E were not delivered: E has not been in this network for … min.` | sdr_link.py:6054 `ActingHubEngine._fo_resend` | custody: this node's messages that the old hub had not confirmed, once their receiver is here. |
| INFO gray | `[Failover] … message(s) for hub E will be delivered when E is in the network again (as a member, or as the hub).` | sdr_link.py:5243 `NodeEngine._fo_carry` | what the acting hub takes over from this node: keys, queued and unconfirmed messages, the list. |
| INFO blue | `[Failover] … now runs the network.` | sdr_link.py:4043 `HubEngine._role_move_tick` |  |
| INFO gray | `[Failover] … of your message(s) had not been confirmed when the hub role came back: they are sent again as soon as the nodes have authenticated.` | sdr_link.py:6261 `ListenerEngine._become_original` | (in class ListenerEngine: The original hub E while it does not run the network (docs/FAILOVER.md 5.3); its flowgraph runs on the node frequencies.) |
| INFO gray | `[Failover] … of your message(s) had not been confirmed when the hub role moved: they are sent again ….` | sdr_link.py:4098 `HubEngine._fo_retire` | give the hub role up: E becomes a listener, an acting hub becomes its node again |

**[Gain]**

| level | line | written by | |
|---|---|---|---|
| INFO | `[Gain] Node …: replies arrive at … dBFS with RX gain … dB; the hub now uses … dB for Node ….` | sdr_link.py:2623 `AutoGain._update` | (in class AutoGain: Hub: sets its own receive gain for each node just before that node answers.) |

**[Internal]**

| level | line | written by | |
|---|---|---|---|
| INFO red | `[Internal] The protocol engine stopped for … s - please close the app and upload the diagnostics zip.` | sdr_link.py:7813 `RadioLink._watchdog` | If the engine thread stops going round its loop (deadlock, endless loop, a call that never returns), record where every thread is, tell the user, and keep watching. |
| INFO red | `[Internal] …` | sdr_link.py:7859 `RadioLink._engine_loop` | (in class RadioLink: Runs an engine against the flowgraph's ZeroMQ ports.) |
| INFO red | `[Internal] …` | sdr_link.py:7866 `RadioLink._engine_loop` | (in class RadioLink: Runs an engine against the flowgraph's ZeroMQ ports.) |

**[Network]**

| level | line | written by | |
|---|---|---|---|
| INFO | `[Network] Authenticating with Hub...` | sdr_link.py:4647 `NodeEngine._hub_auth` |  |
| INFO | `[Network] Hub restarted - re-authenticating.` | sdr_link.py:5486 `NodeEngine._hub_restarted` |  |
| INFO | `[Network] Node … is offline.` | sdr_link.py:4218 `HubEngine._end_slot` |  |
| INFO | `[Network] Node … is online.` | sdr_link.py:3449 `HubEngine.on_rx` |  |
| INFO | `[Network] Node … restarted.` | sdr_link.py:3583 `HubEngine._node_restarted` |  |
| INFO orange | `[Network] Replies from Node … arrived … s after the hub stopped waiting. The hub now waits … s longer for … (automatic, no restart needed).` | sdr_link.py:3482 `HubEngine.on_rx` |  |
| INFO red | `[Network] This node hears the hub, but the hub does not hear this node (… discovery polls, no reply received). Check this node's TX frequency (…), antenna/attenuation, and the hub's RX.` | sdr_link.py:4889 `NodeEngine._on_poll` |  |
| INFO red | `[Network] This PC answered polls too slowly (… ms, limit … ms) and skipped them. Close other heavy programs, or restart hub AND nodes with a larger --react-max.` | sdr_link.py:5526 `NodeEngine._respond` |  |

**[Pilot]**

| level | line | written by | |
|---|---|---|---|
| INFO gray | `[Pilot] Measuring the SNR of every received frame (its first 64 bits are known in advance, and the whole frame once its CRC passes) - the status line shows it; docs/PILOT.md.` | sdr_link.py:7893 `RadioLink._pilot_check` | (v36) --pilot: say once when the SNR readings start, and once if frames arrive but no readings do |
| INFO orange | `[Pilot] No SNR readings from the flowgraph although frames arrive: its copy may lack the estimator (station.log: 'contains: ... pilot estimator'). Everything else works as before.` | sdr_link.py:7902 `RadioLink._pilot_check` | (v36) --pilot: say once when the SNR readings start, and once if frames arrive but no readings do |

**[Radio]**

| level | line | written by | |
|---|---|---|---|
| INFO red | `[Radio] Flowgraph is not accepting data on … - is it running?` | sdr_link.py:7734 `RadioLink._send` | (in class RadioLink: Runs an engine against the flowgraph's ZeroMQ ports.) |
| INFO red | `[Radio] No data from the flowgraph for … s - check its console (crashed? SDR connection lost?)` | sdr_link.py:7972 `RadioLink._health` | (in class RadioLink: Runs an engine against the flowgraph's ZeroMQ ports.) |
| INFO red | `[Radio] Nothing decoded for … s, although the SDR delivers samples. The other side is not transmitting, or out of range, or on another frequency, or runs another --samp-rate (this station: …).` | sdr_link.py:7977 `RadioLink._health` | (in class RadioLink: Runs an engine against the flowgraph's ZeroMQ ports.) |
| INFO red | `[Radio] The flowgraph stopped delivering samples … s ago - it is being restarted (if you started it with run_station.py).` | sdr_link.py:7943 `RadioLink._check_stall` | The flowgraph's level output (one value per 5 ms, also when nothing is received) flowed and then stopped: GNU Radio has stalled (e.g. |

**[Rate]**

| level | line | written by | |
|---|---|---|---|
| INFO blue | `[Rate] Found the hub again at ….` | sdr_link.py:4870 `NodeEngine._on_poll` |  |
| INFO orange | `[Rate] Hub not heard for … s - waiting for it at … (where the network goes when a node is lost), looking at the other rates now and then.` | sdr_link.py:5442 `NodeEngine._rate_service` | True while the node cannot take part (switching, or waiting for the moment to switch). |
| INFO blue | `[Rate] Now running at … (…, …).` | sdr_link.py:1442 `LinkEngine._switched` | (in class LinkEngine: Protocol state machine.) |
| INFO orange | `[Rate] Switch to … cancelled: … did not confirm (not started with --adaptive-rate, or does not hear the hub well).` | sdr_link.py:2824 `RateControl.check` | (in class RateControl: (v27) The hub's choice of the network rate, from the frame loss it measures (uplink) and the nodes report (downlink).) |
| INFO blue | `[Rate] Switching the network to … (…) - waiting for every node to confirm...` | sdr_link.py:2788 `RateControl._announce` | (in class RateControl: (v27) The hub's choice of the network rate, from the frame loss it measures (uplink) and the nodes report (downlink).) |
| INFO orange | `[Rate] The hub is not heard at … - going back to … with it.` | sdr_link.py:5409 `NodeEngine._rate_service` | True while the node cannot take part (switching, or waiting for the moment to switch). |
| INFO blue | `[Rate] Trying … (…): every node must answer reliably for … s, otherwise the network goes back to … by itself.` | sdr_link.py:3066 `RateControl._trial_start` | (in class RateControl: (v27) The hub's choice of the network rate, from the frame loss it measures (uplink) and the nodes report (downlink).) |
| INFO gray | `[Rate] …` | sdr_link.py:3020 `RateControl.check` | (in class RateControl: (v27) The hub's choice of the network rate, from the frame loss it measures (uplink) and the nodes report (downlink).) |
| INFO green | `[Rate] … confirmed after … s (…) - the network stays at …, ….` | sdr_link.py:3172 `RateControl._trial_pass` | (in class RateControl: (v27) The hub's choice of the network rate, from the frame loss it measures (uplink) and the nodes report (downlink).) |
| INFO orange | `[Rate] … did not hold up: …. Back to … now; … is tried again in … at the earliest.` | sdr_link.py:3196 `RateControl._trial_fail` | (in class RateControl: (v27) The hub's choice of the network rate, from the frame loss it measures (uplink) and the nodes report (downlink).) |

**[Security]**

| level | line | written by | |
|---|---|---|---|
| INFO orange | `[Security] A message from Node … could not be read here (its key is not known on this node) - please ask … to send it again.` | sdr_link.py:5939 `ActingHubEngine._deliver_local` | a message for this node (as a node): the node-to-node key exchange and end-to-end encryption |
| INFO orange | `[Security] A message from … could not be read (the key with the acting hub changed) - please ask for it again.` | sdr_link.py:6344 `MemberEngine._deliver_app` | (in class MemberEngine: (v35) Hub E while a node runs the network because the hub role was handed to it - by the automatic hub choice or by E's user (docs/AUTOHUB.md 6).) |
| INFO orange | `[Security] A succession list that hub E did not sign was ignored (…).` | sdr_link.py:4934 `NodeEngine._on_hinf` |  |
| INFO red | `[Security] An encrypted message from … could not be decrypted (keys were reset). Please ask … to resend.` | sdr_link.py:1809 `LinkEngine._held_timers` | (in class LinkEngine: Protocol state machine.) |
| INFO red | `[Security] Bad key exchange from ….` | sdr_link.py:3370 `HubEngine._deliver_app` |  |
| INFO blue | `[Security] E2EE Channel Locked with Node ….` | sdr_link.py:4708 `NodeEngine._deliver_app` |  |
| INFO blue | `[Security] E2EE Channel Locked with Node ….` | sdr_link.py:5925 `ActingHubEngine._deliver_local` | a message for this node (as a node): the node-to-node key exchange and end-to-end encryption |
| INFO blue | `[Security] E2EE channel with Node … established.` | sdr_link.py:4692 `NodeEngine._deliver_app` |  |
| INFO blue | `[Security] E2EE channel with Node … established.` | sdr_link.py:5910 `ActingHubEngine._deliver_local` | a message for this node (as a node): the node-to-node key exchange and end-to-end encryption |
| INFO blue | `[Security] Hub Connection Authenticated (AES Secured).` | sdr_link.py:4726 `NodeEngine._on_tx_finished` |  |
| INFO | `[Security] Negotiating key with …...` | sdr_link.py:4599 `NodeEngine.send_user` |  |
| INFO | `[Security] Negotiating key with …...` | sdr_link.py:5876 `ActingHubEngine.send_user` | (in class ActingHubEngine: A node that runs the network after the hub failed (docs/FAILOVER.md 5.2).) |
| INFO blue | `[Security] Node … Authenticated.` | sdr_link.py:3379 `HubEngine._deliver_app` |  |
| INFO blue | `[Security] Node … is a successor endorsed by hub E - authenticating.` | sdr_link.py:5042 `NodeEngine._fo_endorsed` | the hub sent its public key (PUB:): may this node authenticate with it? |
| INFO orange | `[Security] Node … runs the network, but hub E never named it as a successor - connecting anyway.` | sdr_link.py:5048 `NodeEngine._fo_endorsed` | the hub sent its public key (PUB:): may this node authenticate with it? |
| INFO red | `[Security] Not connecting to the hub run by …: ….…` | sdr_link.py:5064 `NodeEngine._fo_refuse` |  |
| INFO | `[Security] Waiting for the key with the acting hub...` | sdr_link.py:6319 `MemberEngine.send_user` | (in class MemberEngine: (v35) Hub E while a node runs the network because the hub role was handed to it - by the automatic hub choice or by E's user (docs/AUTOHUB.md 6).) |
| INFO | `[Security] … has not authenticated yet - message queued.` | sdr_link.py:3335 `HubEngine.send_user` |  |

**[System]**

| level | line | written by | |
|---|---|---|---|
| INFO | `[System] …… prepared: … in … chunks (~… on air per hop at …).` | sdr_link.py:2108 `LinkEngine._announce` | (in class LinkEngine: Protocol state machine.) |

**[Version]**

| level | line | written by | |
|---|---|---|---|
| INFO red | `[Version] Node … runs … sdr_link.py than the hub (node build …, hub build …). Copy the same sdr_link.py to every PC.` | sdr_link.py:3530 `HubEngine._on_end` |  |
| INFO red | `[Version] The hub runs … sdr_link.py than this node (hub build …, this node …). Copy the same sdr_link.py to every PC.` | sdr_link.py:4852 `NodeEngine._on_poll` |  |

**Hub**

| level | line | written by | |
|---|---|---|---|
| INFO red | `Hub runs protocol v… (this node v…) - update it!` | sdr_link.py:4858 `NodeEngine._on_poll` |  |

**No**

| level | line | written by | |
|---|---|---|---|
| INFO orange | `No nodes are online - broadcast not sent.` | sdr_link.py:3325 `HubEngine.send_user` |  |
| INFO orange | `No nodes are online - broadcast not sent.` | sdr_link.py:5865 `ActingHubEngine.send_user` | (in class ActingHubEngine: A node that runs the network after the hub failed (docs/FAILOVER.md 5.2).) |

**Node**

| level | line | written by | |
|---|---|---|---|
| INFO red | `Node … runs protocol v… (hub v…) - update it!` | sdr_link.py:3537 `HubEngine._on_end` |  |

**Nothing**

| level | line | written by | |
|---|---|---|---|
| INFO | `Nothing to cancel (short messages cannot be cancelled).` | sdr_link.py:2079 `LinkEngine.cancel_transfers` | The user cancelled: stop every long transfer this station started (not ones it only forwards). |

**…**

| level | line | written by | |
|---|---|---|---|
| INFO orange | `…` | sdr_link.py:2299 `AutoGain.disable` | (in class AutoGain: Hub: sets its own receive gain for each node just before that node answers.) |
| INFO | `…` | sdr_link.py:2359 `AutoGain.check` | Every 0.5 s: follow the flowgraph's state, start the self-test, tell the user about changes. |
| INFO orange | `…` | sdr_link.py:2373 `AutoGain.check` | Every 0.5 s: follow the flowgraph's state, start the self-test, tell the user about changes. |
| INFO | `…` | sdr_link.py:2405 `AutoGain._after_test` | Test done: automatic gain is ON from the very next poll. |
| INFO orange | `…` | sdr_link.py:2644 `AutoGain._saw_ceiling` | Two signs of saturation at about the same level, and nothing ever measured above it: that level is the receiver's full scale as the flowgraph reports it (protects agai... |
| INFO orange | `…` | sdr_link.py:4381 `HubEngine._check_links` | Per-node reply statistics -> plain-language advice (near-far, weak link). |

**⚠**

| level | line | written by | |
|---|---|---|---|
| INFO orange | `⚠ The hub restarted before it confirmed your … (sent … s ago). It may not have arrived - please send it again if it matters.` | sdr_link.py:5495 `NodeEngine._hub_restarted` |  |

**✓**

| level | line | written by | |
|---|---|---|---|
| INFO green | `✓ Broadcast delivered to … of … node(s)` | sdr_link.py:3416 `HubEngine._on_tx_finished` |  |
| INFO green | `✓ Delivered to Hub` | sdr_link.py:4742 `NodeEngine._on_tx_finished` |  |
| INFO green | `✓ Delivered to Node …` | sdr_link.py:3419 `HubEngine._on_tx_finished` |  |
| INFO gray | `✓ Hub has … - forwarding…` | sdr_link.py:4746 `NodeEngine._on_tx_finished` |  |
| INFO gray | `✓ Hub has … for … - forwarding…` | sdr_link.py:6360 `MemberEngine._on_tx_finished` | (in class MemberEngine: (v35) Hub E while a node runs the network because the hub role was handed to it - by the automatic hub choice or by E's user (docs/AUTOHUB.md 6).) |

**✓✓**

| level | line | written by | |
|---|---|---|---|
| INFO green | `✓✓ Broadcast delivered to … of … other node(s)` | sdr_link.py:4763 `NodeEngine._on_receipt` |  |
| INFO green | `✓✓ Delivered to …` | sdr_link.py:4766 `NodeEngine._on_receipt` |  |

**✖**

| level | line | written by | |
|---|---|---|---|
| INFO gray | `✖ Cancelled before it started: … to ….` | sdr_link.py:2070 `LinkEngine.cancel_transfers` | The user cancelled: stop every long transfer this station started (not ones it only forwards). |
| INFO gray | `✖ Cancelled: … to … (the hub was forwarding it).` | sdr_link.py:2062 `LinkEngine.cancel_transfers` | The user cancelled: stop every long transfer this station started (not ones it only forwards). |
| INFO gray | `✖ Cancelled: … to … (……ent).` | sdr_link.py:2054 `LinkEngine.cancel_transfers` | The user cancelled: stop every long transfer this station started (not ones it only forwards). |
| INFO gray | `✖ … cancelled a transfer (…% had arrived).` | sdr_link.py:3517 `HubEngine._on_cancel` | A node cancelled its session: forget what arrived and stop forwarding it. |
| INFO gray | `✖ … cancelled a transfer to you (…% had arrived).` | sdr_link.py:4825 `NodeEngine._on_cancel` |  |

**✗**

| level | line | written by | |
|---|---|---|---|
| INFO red | `✗ A transfer from … stopped arriving (……eceived) and was dropped.` | sdr_link.py:1889 `LinkEngine._housekeeping` | (in class LinkEngine: Protocol state machine.) |
| INFO red | `✗ Could not reach the hub - message to … not sent.` | sdr_link.py:4740 `NodeEngine._on_tx_finished` |  |
| INFO red | `✗ Could not reach the hub - message to … not sent.` | sdr_link.py:6356 `MemberEngine._on_tx_finished` | (in class MemberEngine: (v35) Hub E while a node runs the network because the hub role was handed to it - by the automatic hub choice or by E's user (docs/AUTOHUB.md 6).) |
| INFO red | `✗ Could not set up a secure channel with … - message not sent.` | sdr_link.py:1923 `LinkEngine._housekeeping` | (in class LinkEngine: Protocol state machine.) |
| INFO red | `✗ Delivery to Node … failed` | sdr_link.py:3421 `HubEngine._on_tx_finished` |  |
| INFO red | `✗ Too large to send: … (limit …).` | sdr_link.py:2023 `LinkEngine.on_cmd` | (in class LinkEngine: Protocol state machine.) |
| INFO red | `✗ … did not answer the key exchange - message not sent.` | sdr_link.py:4627 `NodeEngine._ensure_key` |  |
| INFO red | `✗ … did not receive the message (offline?)` | sdr_link.py:4768 `NodeEngine._on_receipt` |  |

## station.log (65 lines)

**adaptive**

| level | line | written by | |
|---|---|---|---|
|  | `adaptive rate (v33): … left out - QPSK is only used above the fastest BPSK rate, and BPSK already reaches that speed` | run_station.py:1728 `Station.fg_script` | The flowgraph copy to run. |
|  | `adaptive rate: flowgraph copies prepared for …; starting at …` | run_station.py:1724 `Station.fg_script` | The flowgraph copy to run. |

**app**

| level | line | written by | |
|---|---|---|---|
|  | `app exited (code …)` | run_station.py:2355 `Station.run` |  |

**Ctrl+C**

| level | line | written by | |
|---|---|---|---|
|  | `Ctrl+C - stopping` | run_station.py:2357 `Station.run` |  |

**ERROR:**

| level | line | written by | |
|---|---|---|---|
|  | `ERROR: --samp-rate / buffer sizes / --adaptive-rate / --modulation need the flowgraph copy - not starting` | run_station.py:2302 `Station.run` |  |
|  | `ERROR: cannot read the rate in: …` | run_station.py:1684 `Station._pump` | Copy a child's output to its log. |
|  | `ERROR: cannot read the role request in: …` | run_station.py:1675 `Station._pump` | Copy a child's output to its log. |
|  | `ERROR: the app asked for the … role at …, but there is no flowgraph copy for that mode (have: …)` | run_station.py:2041 `Station.switch_role` | (v34) Stop the flowgraph and start it again with the frequencies of `role` (failover), in mode `rate`. |
|  | `ERROR: the app asked for …, but there is no flowgraph copy for it (have: …)` | run_station.py:2004 `Station.switch_rate` | (v27) Stop the flowgraph and start the copy for `rate` (asked for by the app, which keeps running and has already closed its connections to the flowgraph ports). |
|  | `ERROR: the flowgraph copy … has no … although it should - …` | run_station.py:1884 `Station.check_copy` | (v30) Look into the finished copy for every addition it should have. |
|  | `ERROR: this Python (…) is missing: …. Start run_station.py from the radioconda prompt (the Python that runs GNU Radio).` | run_station.py:2221 `Station.preflight` | Catch the set-up mistakes that cost us time before: wrong Python, stale files, SDR unreachable. |
|  | `ERROR: …` | run_station.py:2291 `Station.run` |  |
|  | `ERROR: … missing next to run_station.py (copy the whole … folder)` | run_station.py:2228 `Station.preflight` | Catch the set-up mistakes that cost us time before: wrong Python, stale files, SDR unreachable. |
|  | `ERROR: … not found - open tranceiver23.grc in GRC and press Generate (F5)` | run_station.py:2258 `Station.run` |  |

**failover:**

| level | line | written by | |
|---|---|---|---|
|  | `failover: hub E starts as the hub at once (…)` | run_station.py:1623 `Station.failover_start_role` | (v34) hub with --failover: does hub E start as the hub at once ('hub'), or on the node frequencies to listen for an acting hub first ('listen')? The same rule as the a... |
|  | `failover: hub E starts on the node frequencies and listens for an acting hub first (…)` | run_station.py:1625 `Station.failover_start_role` | (v34) hub with --failover: does hub E start as the hub at once ('hub'), or on the node frequencies to listen for an acting hub first ('listen')? The same rule as the a... |

**flowgraph**

| level | line | written by | |
|---|---|---|---|
|  | `flowgraph copy (--rx-mf): …` | run_station.py:1785 `Station._write_copy` | A copy of the generated flowgraph with: another sample rate / buffer sizes if asked (v26); the RX gain mode switched if asked (GRC cannot parametrise it); the level ou... |
|  | `flowgraph copy … contains: …` | run_station.py:1894 `Station.check_copy` | (v30) Look into the finished copy for every addition it should have. |
|  | `flowgraph copy: frame statistics added (flowgraph.log, every 10 s)` | run_station.py:1791 `Station._write_copy` | A copy of the generated flowgraph with: another sample rate / buffer sizes if asked (v26); the RX gain mode switched if asked (GRC cannot parametrise it); the level ou... |
|  | `flowgraph copy: …` | run_station.py:1773 `Station._write_copy` | A copy of the generated flowgraph with: another sample rate / buffer sizes if asked (v26); the RX gain mode switched if asked (GRC cannot parametrise it); the level ou... |
|  | `flowgraph copy: …` | run_station.py:1780 `Station._write_copy` | A copy of the generated flowgraph with: another sample rate / buffer sizes if asked (v26); the RX gain mode switched if asked (GRC cannot parametrise it); the level ou... |
|  | `flowgraph copy: …` | run_station.py:1830 `Station._write_copy` | A copy of the generated flowgraph with: another sample rate / buffer sizes if asked (v26); the RX gain mode switched if asked (GRC cannot parametrise it); the level ou... |
|  | `flowgraph copy: …` | run_station.py:1844 `Station._write_copy` | A copy of the generated flowgraph with: another sample rate / buffer sizes if asked (v26); the RX gain mode switched if asked (GRC cannot parametrise it); the level ou... |
|  | `flowgraph …: …` | run_station.py:2265 `Station.run` |  |

**FLOWGRAPH**

| level | line | written by | |
|---|---|---|---|
|  | `FLOWGRAPH EXITED with code … (0x…)…` | run_station.py:1972 `Station.watch_fg` |  |

**INTERNAL:**

| level | line | written by | |
|---|---|---|---|
|  | `INTERNAL: error while reading the … output (…: …) - reading on` | run_station.py:1696 `Station._pump` | Copy a child's output to its log. |

**not**

| level | line | written by | |
|---|---|---|---|
|  | `not restarting (--no-restart)` | run_station.py:1977 `Station.watch_fg` |  |

**NOTE:**

| level | line | written by | |
|---|---|---|---|
|  | `NOTE: tranceiver.py here is not the one that worked (md5 …, probably regenerated in GRC) - running … instead` | run_station.py:2269 `Station.run` |  |

**note:**

| level | line | written by | |
|---|---|---|---|
|  | `note: … was saved after … was generated, so the two may differ. The launcher runs … (the generated file). Only press Generate in GRC if you changed the .grc on purpose and want to test that change.` | run_station.py:2281 `Station.run` |  |

**RATE-SWITCH**

| level | line | written by | |
|---|---|---|---|
|  | `RATE-SWITCH … -> … (asked for by the app): stopping the flowgraph` | run_station.py:2012 `Station.switch_rate` | (v27) Stop the flowgraph and start the copy for `rate` (asked for by the app, which keeps running and has already closed its connections to the flowgraph ports). |

**RATE-SWITCH:**

| level | line | written by | |
|---|---|---|---|
|  | `RATE-SWITCH: flowgraph for … started (… s after the request; switch #…)` | run_station.py:2032 `Station.switch_rate` | (v27) Stop the flowgraph and start the copy for `rate` (asked for by the app, which keeps running and has already closed its connections to the flowgraph ports). |

**restarting**

| level | line | written by | |
|---|---|---|---|
|  | `restarting flowgraph (restart #…)` | run_station.py:1996 `Station.watch_fg` |  |

**ROLE-SWITCH**

| level | line | written by | |
|---|---|---|---|
|  | `ROLE-SWITCH … -> … at … (asked for by the app): stopping the flowgraph; new frequencies TX … GHz / RX … GHz` | run_station.py:2049 `Station.switch_role` | (v34) Stop the flowgraph and start it again with the frequencies of `role` (failover), in mode `rate`. |

**ROLE-SWITCH:**

| level | line | written by | |
|---|---|---|---|
|  | `ROLE-SWITCH: flowgraph started as … (… s after the request; role switch #…)` | run_station.py:2071 `Station.switch_role` | (v34) Stop the flowgraph and start it again with the frequencies of `role` (failover), in mode `rate`. |

**RX**

| level | line | written by | |
|---|---|---|---|
|  | `RX gain mode forced to '…' (…)` | run_station.py:2317 `Station.run` |  |

**SDR**

| level | line | written by | |
|---|---|---|---|
|  | `SDR … NOT RESPONDING to ping` | run_station.py:2113 `Station.ping_loop` |  |
|  | `SDR … reachable again after … s` | run_station.py:2104 `Station.ping_loop` |  |

**sdr_link.py**

| level | line | written by | |
|---|---|---|---|
|  | `sdr_link.py build … - must be the same on every PC` | run_station.py:2234 `Station.preflight` | Catch the set-up mistakes that cost us time before: wrong Python, stale files, SDR unreachable. |

**starting**

| level | line | written by | |
|---|---|---|---|
|  | `starting app: …` | run_station.py:2150 `Station.start_app` |  |
|  | `starting flowgraph: …` | run_station.py:1937 `Station.start_fg` |  |

**station**

| level | line | written by | |
|---|---|---|---|
|  | `station …, python …, …` | run_station.py:2253 `Station.run` |  |

**the**

| level | line | written by | |
|---|---|---|---|
|  | `the flowgraph could not open its network port: it is still in use (by a flowgraph that did not end, or one that ended moments ago). It is restarted until the port is free; if this lasts, close all python windows of this station and start again.` | run_station.py:1688 `Station._pump` | Copy a child's output to its log. |
|  | `the flowgraph failed … times in a row within 30 s of starting - check the SDR (power, Ethernet cable, ping …); retrying every … s` | run_station.py:1984 `Station.watch_fg` |  |
|  | `the flowgraph's receive chain froze (…) - restarting it now` | run_station.py:1661 `Station._pump` | Copy a child's output to its log. |
|  | `the SDR stream stopped and the flowgraph did not exit - stopping it so it can be restarted` | run_station.py:1954 `Station.watch_fg` |  |

**WARNING:**

| level | line | written by | |
|---|---|---|---|
|  | `WARNING: --adaptive-rate needs the level output, which could not be added - this station runs at a fixed … kS/s (the hub will not switch the network while it is there)` | run_station.py:2309 `Station.run` |  |
|  | `WARNING: --adaptive-rate: only one rate is usable - running at a fixed rate` | run_station.py:2313 `Station.run` |  |
|  | `WARNING: --rx-mf: … - this BPSK copy keeps the receiver as generated` | run_station.py:1787 `Station._write_copy` | A copy of the generated flowgraph with: another sample rate / buffer sizes if asked (v26); the RX gain mode switched if asked (GRC cannot parametrise it); the level ou... |
|  | `WARNING: --… ignored: … has no … parameter and no fixed value to change` | run_station.py:1825 `Station._write_copy` | A copy of the generated flowgraph with: another sample rate / buffer sizes if asked (v26); the RX gain mode switched if asked (GRC cannot parametrise it); the level ou... |
|  | `WARNING: could not check the Python modules (…) - continuing` | run_station.py:2215 `Station.preflight` | Catch the set-up mistakes that cost us time before: wrong Python, stale files, SDR unreachable. |
|  | `WARNING: could not check the Python modules (…) - continuing` | run_station.py:2219 `Station.preflight` | Catch the set-up mistakes that cost us time before: wrong Python, stale files, SDR unreachable. |
|  | `WARNING: could not find the RX gain mode in … - it keeps the mode set in GRC ('Gain Mode (RX1)')` | run_station.py:1804 `Station._write_copy` | A copy of the generated flowgraph with: another sample rate / buffer sizes if asked (v26); the RX gain mode switched if asked (GRC cannot parametrise it); the level ou... |
|  | `WARNING: could not prepare a copy of the flowgraph (…) - running … unchanged (no level output, no automatic gain, gain mode as set in GRC)` | run_station.py:2295 `Station.run` |  |
|  | `WARNING: could not read the failover state (…: …) - the hub listens first` | run_station.py:1620 `Station.failover_start_role` | (v34) hub with --failover: does hub E start as the hub at once ('hub'), or on the node frequencies to listen for an acting hub first ('listen')? The same rule as the a... |
|  | `WARNING: no flowgraph copy for … (…) - adaptive rate leaves it out` | run_station.py:1718 `Station.fg_script` | The flowgraph copy to run. |
|  | `WARNING: the SDR at … does not answer ping. Check its Ethernet cable / IP address (continuing anyway).` | run_station.py:2237 `Station.preflight` | Catch the set-up mistakes that cost us time before: wrong Python, stale files, SDR unreachable. |
|  | `WARNING: …` | run_station.py:2272 `Station.run` |  |
|  | `WARNING: … - running without frame statistics` | run_station.py:1793 `Station._write_copy` | A copy of the generated flowgraph with: another sample rate / buffer sizes if asked (v26); the RX gain mode switched if asked (GRC cannot parametrise it); the level ou... |
|  | `WARNING: … - the flowgraph keeps GNU Radio's packet correlator` | run_station.py:1832 `Station._write_copy` | A copy of the generated flowgraph with: another sample rate / buffer sizes if asked (v26); the RX gain mode switched if asked (GRC cannot parametrise it); the level ou... |
|  | `WARNING: … - the flowgraph runs without the level output…` | run_station.py:1838 `Station._write_copy` | A copy of the generated flowgraph with: another sample rate / buffer sizes if asked (v26); the RX gain mode switched if asked (GRC cannot parametrise it); the level ou... |
|  | `WARNING: … - the flowgraph runs without the pilot estimator (no SNR readings)` | run_station.py:1847 `Station._write_copy` | A copy of the generated flowgraph with: another sample rate / buffer sizes if asked (v26); the RX gain mode switched if asked (GRC cannot parametrise it); the level ou... |

**…**

| level | line | written by | |
|---|---|---|---|
|  | `… (of one core; … cores)` | run_station.py:2196 `Station.cpu_loop` | CPU use of the flowgraph and the app, every 10 s into cpu.log, every 60 s into station.log: whether this PC keeps up (GNU Radio uses several cores; 100 % = one core). |
|  | `… = … written into the flowgraph copy (… has no … parameter)` | run_station.py:1819 `Station._write_copy` | A copy of the generated flowgraph with: another sample rate / buffer sizes if asked (v26); the RX gain mode switched if asked (GRC cannot parametrise it); the level ou... |
|  | `… added to …` | run_station.py:2319 `Station.run` |  |
|  | `… says: …` | run_station.py:1654 `Station._pump` | Copy a child's output to its log. |

## flowgraph.log (17 lines)

**[run_station]**

| level | line | written by | |
|---|---|---|---|
|  | `[run_station] frame statistics on (every 10 s)` | run_station.py:781 `(code inside every flowgraph copy)` |  |
|  | `[run_station] frame stats (10 s): … detected, … passed CRC, … failed CRC (…%)` | run_station.py:776 `(code inside every flowgraph copy)` |  |
|  | `[run_station] level output on tcp://127.0.0.1:5557 (mean power per 5 ms)` | run_station.py:150 `(code inside every flowgraph copy)` |  |
|  | `[run_station] packet sync (60 s): … frames found, … of them with a damaged header` | run_station.py:1016 `(code inside every flowgraph copy)` |  |
|  | `[run_station] packet sync: fixed …-byte frames (self-test passed)` | run_station.py:1043 `(code inside every flowgraph copy)` |  |
|  | `[run_station] pilot estimator (60 s): …; … % of one CPU core…` | run_station.py:1422 `(code inside every flowgraph copy)` |  |
|  | `[run_station] pilot estimator: per-frame SNR on … (…, self-test passed: …)` | run_station.py:1438 `(code inside every flowgraph copy)` |  |
|  | `[run_station] RX gain + frequency control on http://127.0.0.1:18080` | run_station.py:217 `(code inside every flowgraph copy)` |  |
|  | `[run_station] WARNING: could not add the frame statistics:` | run_station.py:784 `(code inside every flowgraph copy)` |  |
|  | `[run_station] WARNING: could not add the level output:` | run_station.py:160 `(code inside every flowgraph copy)` |  |
|  | `[run_station] WARNING: could not start the gain control:` | run_station.py:220 `(code inside every flowgraph copy)` |  |
|  | `[run_station] WARNING: fixed packet sync not available (…) - using GNU Radio` | run_station.py:1046 `(code inside every flowgraph copy)` |  |
|  | `[run_station] WARNING: fixed packet sync not available (…) - using GNU Radio` | run_station.py:1054 `(code inside every flowgraph copy)` |  |
|  | `[run_station] WARNING: packet sync error: …` | run_station.py:1031 `(code inside every flowgraph copy)` |  |
|  | `[run_station] WARNING: pilot estimator error: …` | run_station.py:1430 `(code inside every flowgraph copy)` |  |
|  | `[run_station] WARNING: pilot estimator not available (…)` | run_station.py:1449 `(code inside every flowgraph copy)` |  |
|  | `[run_station] WARNING: pilot estimator not available (…) - the flowgraph runs without it` | run_station.py:1442 `(code inside every flowgraph copy)` |  |

## app_console.log (5 lines)

**[sdr_link]**

| level | line | written by | |
|---|---|---|---|
|  | `[sdr_link] FLOWGRAPH-STALLED: listening turn could not restore the frequencies` | sdr_link.py:6606 `SniffEngine._step` | (in class SniffEngine: (v35) A station's listening turn (docs/AUTOHUB.md 4).) |
|  | `[sdr_link] FLOWGRAPH-STALLED: listening turn did not end by itself` | sdr_link.py:6495 `SniffEngine.service` | (in class SniffEngine: (v35) A station's listening turn (docs/AUTOHUB.md 4).) |
|  | `[sdr_link] FLOWGRAPH-STALLED: no samples from the SDR for … s` | sdr_link.py:7947 `RadioLink._check_stall` | The flowgraph's level output (one value per 5 ms, also when nothing is received) flowed and then stopped: GNU Radio has stalled (e.g. |
|  | `[sdr_link] RATE-SWITCH … …` | sdr_link.py:7666 `RadioLink.announce_rate` | (v27) the request itself: run_station.py reads this line from our console. |
|  | `[sdr_link] ROLE-SWITCH … … …` | sdr_link.py:7657 `RadioLink.announce_role` | (v34) the role request itself: run_station.py reads this line ("ROLE-SWITCH hub 192000 1") |

## console (7 lines)

**(report**

| level | line | written by | |
|---|---|---|---|
|  | `(report saved to …)` | preflight.py:527 `main` |  |

**[station]**

| level | line | written by | |
|---|---|---|---|
|  | `[station] could not write …: …` | run_station.py:2547 `Station.bundle` |  |
|  | `[station] Diagnostics saved to: … Upload this file (one per PC). If this window was closed early, the zip from the last minute is there too.` | run_station.py:2550 `Station.bundle` |  |
|  | `[station] NOTE: tranceiver.py in this folder is not the one that worked on 2026-10-08 (it was probably regenerated in GRC) - using … instead. Use --flowgraph tranceiver.py to run it anyway.` | run_station.py:342 `find_flowgraph` | tranceiver.py next to this file; if it is not here, the one in the v23 folder next to this folder (where GRC generated it), else the newest one in another sibling fold... |
|  | `[station] tranceiver.py is not in this folder - using … (copy it here to use another one)` | run_station.py:367 `find_flowgraph` | tranceiver.py next to this file; if it is not here, the one in the v23 folder next to this folder (where GRC generated it), else the newest one in another sibling fold... |
|  | `[station] …` | run_station.py:1637 `Station.ev` |  |

**[…]**

| level | line | written by | |
|---|---|---|---|
|  | `[…] …` | run_station.py:1651 `Station._pump` | Copy a child's output to its log. |


## Added 2026-11-20 (build dbe37d): big files in parts, no settle pauses with a fixed hub gain

| Line (protocol.log / station.log of the app) | Meaning |
|---|---|
| `SETTLE off: the hub's RX gain is fixed (--rx-gain-mode manual), ...` (protocol.log, hub.py) | the hub never pauses between the nodes' turns (2026-11-20) |
| `hub RX gain fixed: the app polls the nodes without 'settle' pauses` (station.log) | run_station.py passed SDR_RX_GAIN_FIXED=1 to the hub app |
| `FILE-PARTS '<name>': N bytes in n parts of up to P bytes, id <12 hex>, to <dest>` | sender: a file over ~3 MB is sent in n parts, one after another |
| `FILE-PARTS '<name>' ... stopped at part k of n (<why>); can continue from part j` | sender: a part could not be delivered; the same file to the same destination continues at part j |
| `FILE-PARTS '<name>' (id ...): all n parts handed over` / `... cancelled at part k of n` | sender: done / the user cancelled |
| `hub: no --rx-gain-mode given - using a fixed RX gain of 50 dB ...` (station.log) | run_station.py chose the tested fixed hub gain |
| `FILE-PART k/n of '<name>' (id ...): R bytes -> S bytes to send` | sender: part k packed and handed to the link (S < R when LZMA helped) |
| `FILE-PART k/n of '<name>' from <src> received (h of n here)` | receiver: part k kept in `received_files\parts_<src>_<id>\` |
| `FILE-PART k/n ... checksum wrong - not kept` | receiver: that part was damaged; send the file again |
| `FILE-SAVED '<name>' from <src>: N bytes from n parts, sha256 OK\|MISMATCH -> <path>` | receiver: all parts joined; MISMATCH = saved as `.CORRUPT` |

Each part is an ordinary `FIL:` transfer (TX-NEW/PROG/END, RX-NEW/DONE) labelled `<name> (part k of n)` on the
sender; its file name on the air is `~P<id>_<k>of<n>~<name>`.

