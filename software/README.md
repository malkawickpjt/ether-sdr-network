# v39 – Ether: v38 plus the fixes from the 27 Nov radio tests (28 Nov)

**v39 = v38 + points 17 and 18 below.** Copy the whole folder `v39_ether` to every PC and keep `v38_ether` as the fallback
(both talk to each other - same protocol 8 - but use the same folder on every PC). Make the desktop icon again from this
folder (`python make_desktop_icon.py`). The rest of this file describes v38, which v39 contains.

# v38 – Ether: missed parts sent again, a receiver that loses the hub restarts itself, a leaner frame, packets sized per mode, a faster climb, cleaner windows

**Copy the whole folder `v38_ether` to every PC (keep `v37_reliable` as the fallback).** Updated on 26 Nov (new
frame format): a PC with the copy of 25 Nov cannot talk to the others - copy the folder again everywhere. Run
`python preflight.py hub` / `python preflight.py node --node A` (B, C) on every PC first: `READY`, and the same
`FOLDER FINGERPRINT` everywhere. **For the evaluation read `EVALUATION_RUNBOOK.md`** (one page: set-up, power and
Ethernet settings, placement, commands, order of the demonstration, what to do when something goes wrong).
**To start a station without typing: the Ether desktop icon** (`python make_desktop_icon.py` once per PC, from the
Radioconda Prompt). It opens `launcher.py`: pick the station, check the settings, Start. It shows the exact command.
**To show the radio chain in GNU Radio Companion, open `grc_as_run/`**: the flowgraphs exactly as `run_station.py` runs
them (hub and node, 48k BPSK and 768k QPSK), with its own README. `tranceiver23.grc` is not what runs.

    hub:     python run_station.py hub --band ism --auto-gain --pilot-no-gate --adaptive-rate --rates 48000b,96000b,192000b,192000q,384000q,768000q --samp-rate 48000 --nodes A,B,C
    node A:  python run_station.py node --node A --band ism --pilot --adaptive-rate --rates 48000b,96000b,192000b,192000q,384000q,768000q --samp-rate 48000
    node B, C: the same with --node B / --node C (EVALUATION_RUNBOOK section 3 has the full test-day set); dashboard on the hub PC: python dashboard.py
    3.4 / 1.8 GHz as before 27 Nov (not licence-exempt): --band mobile instead of --band ism on every command (point 7)
    a fixed hub gain instead of auto gain: --rx-gain-mode manual --rx-gain 50 instead of --auto-gain (point 11)
    60-byte packets at every mode (as before 26 Nov): add --packing off to every command (point 5)
    v37's careful climbing: add --rate-policy careful to the hub's command (point 6)

## What v38 changes (from the 2026-11-20 15:25 logs)

1. **A part of a big file that a node missed is sent to that node again** (15:57: node A never got part 2 of the
   video; B and C did). For a broadcast, the sender now learns which nodes got each part (the hub's own record, or
   the hub's receipt to a node, which now names the nodes). The window shows per part `✓ Part 2 of 4 delivered to 3
   of 3 node(s)` or, in orange, `Part 2 of 4 of <file> did not reach Node A - it will be sent again after the last
   part`. After the last part, every missed part goes to the node that missed it (also a node that was offline while
   a part was sent), and the sender ends with `✓ <file>: the missed part arrived - every node has all 4 parts.` - or
   `Node A is still missing part 2 of 4. Send the file to Node A to complete it.` A part that arrives at a node that
   already has the whole file is ignored. The engine reports who got each part; `chat_ui.py` decides what to send
   again, and each part sent again is an ordinary message to that node.
2. **A node that loses the hub's signal at the mode it is running restarts its own receiver at that mode first**
   (15:58: node C stopped decoding one second after the switch to 384k QPSK while the hub stayed there, and searched
   five other modes for 90 s). If the hub was heard at the current mode since the node's last restart and is now
   silent for 6 s, the node restarts its flowgraph at the same mode once (orange `[Rate] Lost the hub's signal at …
   - restarting the receiver.`, then blue `[Rate] Hub heard again.`); only if that does not bring the hub back does it
   search the other modes as in v37. At most every 20 s, and each restart needs the hub heard since the previous one,
   so it cannot loop. Not during a trial (its own watchdog decides), not while the node's SDR delivers nothing, not
   with `--failover`. Any frame of the hub (not only a poll) now counts as "heard at the new mode" after a switch.
3. **The windows are cleaner**: titles `Ether — Hub E` / `Ether — Node A`, the dashboard `Ether — Network`; no build
   numbers in the windows (status lines, start lines, dashboard footer). A different program version on another PC
   is shown as `[Version] Node A runs a different version of the program than the hub. Copy the same program folder
   to every PC.` The build ids stay in the logs (`START build …`, `VERSION …`), where triage and the dashboard
   read them. The start line about received files is one short sentence.
4. **A leaner frame header (26 Nov): 12 bytes instead of 13, so 48 payload bytes in every 60-byte frame instead of
   47** (+2.1 % payload in every mode, both directions: 768k QPSK then carried 256 kbit/s instead of 250.7 - 341 since
   point 5 -, exactly two thirds of the 72 bytes on the air). Destination and source share one byte, 4 bits each (0
   broadcast, 1-14 nodes, 15 the hub; the program keeps 254 for the hub inside): one byte each allowed 253 stations,
   which the network will never have. Every other field is at its minimum (magic 2 B for re-aligning, session id 4 B
   against duplicate ids, index and total 2 + 2 B for 3.1 MB per message, length 1 B). The flowgraph and the radio are
   unchanged (the packet length of the QPSK modes changed later the same day: point 5). The magic numbers became BBAA
   (uplink) / EEAA (downlink), so the two formats can never be confused: a station that hears frames in the old format
   shows once `[Version] Another station runs an older version of the program, which this one cannot understand. Copy
   the same program folder to every PC.` Protocol 7 (8: point 5). The status answers, POLL and END keep their 47-byte
   layouts. A message holds up to 3.1 MB (was 3.08 MB), so file parts are 3.1 MB.
5. **Packets sized per mode (26 Nov, protocol 8): at the QPSK modes up to four 48-byte chunks share one header and
   one CRC, in 204-byte radio packets (216 bytes on the air); the BPSK modes keep one chunk per 60-byte packet.** The
   48-byte chunk stays the unit of ARQ; what changes is how many chunks pay for one set of overheads (8 bytes radio
   header, 4 CRC, 12 ours: 24 per packet, a third of a 72-byte packet). The size comes from a goodput model: goodput =
   payload share x (1 - packet loss), and a longer packet is hit by bit errors more often (loss = 1 - (1 - p)^(bytes/72)
   for a loss p of 72-byte frames). A BPSK mode may run at up to 20 % loss before the network steps down; there the
   best payload is 48-77 bytes, and one chunk is within 2 % of the best. A QPSK mode is only entered at 3 % loss or less
   and left above 8 %; there the best is 170-280 bytes, and four chunks (192) are the optimum at 3-5 % and within 3 %
   of it at 1 %. Payload rates: 192k QPSK 85 kbit/s (was 64), 384k QPSK 171 (128), 768k QPSK 341 (256); BPSK unchanged.
   Simulated, 300 KB at 1 % / 3 % loss, mean of two runs: transfers take 22 % less time in total (768k QPSK hub ->
   node 14.5 -> 9 s, node -> hub 15 -> 11 s, node -> node 28.5 -> 17 s); chat delay unchanged (~1.5 s).
   How a packet is built (`pack_burst`): an item is the usual 12-byte header plus 1-4 chunks of one session with
   consecutive indices (length byte: bits 7-6 = chunks - 1, bits 5-0 = bytes in the last chunk); a one-chunk item is
   exactly the 60-byte frame, so POLL, END and status frames are unchanged; the end of a packet is padded (55 5A
   <length>). Copies never share a packet: chunks sent twice (short messages, the last resends) go as a first pass and
   a second one; the two POLL / END copies each start a packet and stay last. The price: control frames pay for a whole
   packet at the QPSK modes - a poll turn sends 2 packets each way instead of 2 frames (at 192k QPSK 36 ms instead of
   12). The receiver turns every item back into 60-byte frames, so the rest of the program is unchanged. The hub's
   loss limits stay per 72-byte frame: at a packed mode a measured loss is converted (a 216-byte packet is three
   frames long) and the confidence interval counts packets. The launcher sets the length in the QPSK flowgraph copies
   (`flowgraph copy: radio packets of 204 bytes instead of 60`); the packet sync and the pilot estimator follow;
   preflight checks it (`Radio packets of the QPSK modes`). **`--packing off` on every PC** keeps 60-byte packets at
   every mode. Not yet run on the SDRs: compare at the next rehearsal (`EVALUATION_RUNBOOK.md` section 7).
6. **Automatic climbs for throughput (26 Nov, hub `--rate-policy fast`, the default).** The v33-v37 rules ("careful")
   climbed only when every link was nearly loss-free at the current mode (into QPSK: 90 % of polls answered, at most
   3 % uplink loss, downlink report at most 5 %) and blocked a failed QPSK mode for 3 min, doubling to 30. That
   predicts the next mode badly both ways. A loss that does not depend on the rate - node A clipping the hub's
   receiver on 20 Nov, 12-28 % lost - held the network at 192k BPSK, although 768k QPSK chosen by hand held 20
   minutes and carried eight times as much. And a link close to its SNR limit is clean at the current mode and
   collapses one mode up whatever its loss was. Fast: the gate before a step up asks only that every node answers at
   least 85 % of its polls and loses at most 35 %; the trial at the new mode decides, with the same rules for BPSK and
   QPSK: at least 80 % of polls answered, 1.25 x the old mode's goodput, and each node's loss at most 10 points above
   its loss before the step (at least 12 %, at most 35 %) - a bigger jump is the SNR cliff, where the next fade would
   take the node off the network. Step down: a node answers fewer than 75 % of its polls, or loses more than 25 % of
   its frames and lost clearly less (by 10 points) one mode lower (`RATE-KEEP … a slower mode would not help`
   otherwise), or more than 45 %. A failed mode is tried again after 1.5 min (3 min when a node clearly could not
   follow; doubling, max 15 min); after a step down 1 min. Simulated (8 min, 3 nodes, files and chat, the evaluation
   ladder from 48k): A losing 15 % of its packets at every mode - fast 5.3 MB delivered, 282 s at 768k QPSK; careful
   0.2 MB, never above 192k BPSK; nobody offline, no chat lost. A node near its SNR limit: both policies settle where
   it works (192k QPSK). With `--auto-hub`, a role move now ends a running step-up trial and stops further step-ups
   while it waits (the take-back otherwise waited behind trials). `--rate-policy careful` (hub) restores v37.
7. **Frequencies: `--band` (26 Nov).** The default is the pair run since October (`--band mobile`): hub TX 3.4 GHz /
   RX 1.8 GHz, nodes the other way round. Both lie in mobile-network spectrum in Sri Lanka and neither is
   licence-exempt: 3.4 GHz is the lower edge of a 5G operator block (assigned in December 2025), and 1.8 GHz sits in
   the gap between the LTE-1800 uplink (1710-1785 MHz) and downlink (1805-1880 MHz, 5 MHz away). Our transmitters
   put out a few milliwatts indoors. `--band ism` puts both links into the licence-exempt 2.4 GHz band (2400-2483.5
   MHz), in the gaps between the usual Wi-Fi channels: hub TX 2424.5 MHz (between channels 1 and 6), hub RX 2477.5
   MHz (above channel 11), 53 MHz apart; the listening turn of `--auto-hub` still parks at 2450 MHz, 25 MHz from both.
   Why the gap: the hub transmits while it receives, through two antennas a few cm apart and no duplexer filter, so
   its own signal reaches its receiver far stronger than any node; the receiver's filters reject anything more than
   a few MHz from its channel, so tens of MHz should be enough - 1.6 GHz is far more than needed, and costs the
   downlink about 5.5 dB (free-space loss grows with frequency: 20 log10(3.4/1.8)). **Same `--band` on every PC**: a
   station on the other band hears nothing at all (no red line; the second line of `station.log` names the band).
   Not yet run on the SDRs: compare both at the next rehearsal (`EVALUATION_RUNBOOK.md` section 7). The red line
   `This node hears the hub, but the hub does not hear this node` no longer names 1.8 GHz.
8. Smaller: a broadcast that some nodes missed is reported in orange naming them (`Broadcast delivered to 2 of 3
   nodes - Node C did not get it`); a node no longer shows a red `transfer … stopped arriving` for a broadcast it
   heard only in part; the hub no longer starves a node whose replies need a quiet uplink first (`settle`, only with a
   hub that does not run a fixed RX gain: found by the new real-time test); the per-part `File prepared` lines are gone.
9. **A mode that fails twice in a row is not tried again (26 Nov, fast policy).** A node at its signal limit made
   Automatic try the mode above it again and again (1.5 / 3 min, doubling): each try a visible jump up and back and
   10-25 s without that node. Now the second failed trial in a row stops the tries of that mode: orange `[Rate] …
   failed 2 times in a row, so the hub does not try it again by itself: choose 'Automatic' in the Mode menu to let it
   try again …`, the `Mode:` line shows `automatic (… failed twice: not tried again)`, protocol.log `RATE-STOP`.
   Choosing `Automatic` in the hub's `Mode:` menu (also when it is already on Automatic) lets the hub try every
   stopped mode again - for example after moving or turning a node. A trial that passes resets the count. Simulated
   (12 min, 3 nodes, files and chat, 6 seeds each): a node at its SNR limit, a clipping node at 15 % and 25 %, strong
   links - the same data delivered as before, no node offline, no chat lost; the difference shows from the third try
   on (about 10 min into a run). `--rate-policy careful` keeps the v37 behaviour.
10. **A restarted flowgraph window opens behind the chat window.** At every mode change (and every role change or
   fault restart) the launcher starts a new flowgraph, and its window used to cover the chat window. The launcher's
   copies now open the window behind the other windows without taking the focus (Windows `SetWindowPos` to the
   bottom, Qt `WA_ShowWithoutActivating`); the first start of a session still shows it as before. station.log:
   `flowgraph window: opens behind the other windows (start #N)`; the copy lists `quiet window`; preflight checks it
   (`Flowgraph window after a restart`). If it cannot, flowgraph.log says `could not open the flowgraph window
   behind the others` and the window simply appears as before.
11. **Automatic gain: one gain for all nodes when it can (27 Nov, build 23cb92).** `--auto-gain` set the hub's RX
   gain before every turn. That change goes app -> XML-RPC -> flowgraph -> IIO over Ethernet; at the fast modes the
   turns can come quicker, and a reply could start at the previous node's gain. Simulated with the 20 Nov levels (A
   15 dB louder than B and C, 10 min, 3 runs): per-node gains 4.1 / 7.6 / 8.3 MB, one run stuck at 48k; fixed 50 dB
   7.5-7.8 MB. Now, when the nodes' levels lie within 20 dB (`COMMON_SPREAD_DB`), the hub uses ONE gain (the
   strongest node at -10 dBFS, the weakest at -30 dBFS or above) and changes nothing between turns: 8.2 / 8.2 /
   8.5 MB, all at 768k QPSK. A wider spread still gets a gain per node, and once the levels are known the hub window
   says which node is too loud and which `--tx-atten` to give it. protocol.log `GAIN-COMMON …`. Also: with
   `--auto-gain` the hub's flowgraph now starts (and restarts at every mode change) at a fixed 50 dB instead of the
   Pluto's fast_attack AGC, and if automatic gain gives up the hub falls back to that fixed gain.
12. **Starting from a window (27 Nov).** `launcher.py` builds the run_station.py command from a small form (station,
   SDR address, band incl. the Wi-Fi fallback and other frequencies - the nodes get the reverse pair by themselves -,
   automatic or fixed speed, pilot SNR, the hub's nodes and gain, a node's TX attenuation, packing, rate policy), shows
   it, and starts it in its own console (`cmd /k`, so errors stay readable). Settings per PC in
   `station_state/launcher_settings.json`. `make_desktop_icon.py` makes the `Ether` desktop shortcut (radioconda's
   activate.bat, then pythonw launcher.py; icon `ether.ico`), or `Ether.bat` if PowerShell cannot. station.log now says
   `frequencies set by hand (--tx-freq / --rx-freq): this station sends … GHz, listens … GHz` when frequencies are given
   by hand (it named the --band before, which was wrong then).
13. **User names (27 Nov, build 80355f).** `--name Falcon` (launcher.py: "Your name") - letters, digits, space . _ -,
   up to 16 characters, not a station letter or "Broadcast". The address stays the station's letter in every frame;
   the name is a label. A node sends its name to the hub once after its login (internal message `NAME`, accepted only
   from an authenticated node); the hub keeps the list, refuses a name another station already uses (letters compared
   without case: the first one keeps it, the other stays a letter and is told so in orange), and sends the list to
   every node (`NMS:`), also to a node that logs in later. The windows show "Falcon (A)", "Orion (hub E)" in the
   messages and the Send To menu, and the window title shows your own name. After a hub restart the names come back
   with the logins. Logs keep the letters (+ a `NAMES …` line). Not carried across a failover / auto-hub move (the
   letters still work). Simulated: `netsim.py --suite v38_names` (seeds 121-124).
14. **Hub failover with the automatic rate (27 Nov, build dd4ae4).** On 27 Nov the network ran at 48 kS/s when hub E
   was stopped. A and B each searched the other five modes for the hub (about 60 s with 5 s flowgraph restarts). Both
   successor waits (30 s and 45 s) ran out during that search, so both took over the moment they got back to 48 kS/s:
   two acting hubs on the same frequencies, which cannot hear each other. Now a successor whose wait has run out goes
   straight back to the lowest mode and stays there, and the head start of each rank is kept there: #1 listens 6 s
   at the lowest mode before it takes over, #2 31 s, #3 56 s. By then #1 is polling and the others join it.
   Simulator: `netsim.py --suite v38` scenario `fo_scan` (before: 3 acting hubs; now: 1, all nodes join it in ~75 s).
15. **`--new-session` (hub, with --failover; launcher: Advanced "New session", ticked by default).** Once hub E has
   named successors, it normally starts by listening up to ~80 s on the node frequencies at every mode, in case a
   node took over while E was off. At the start of a session nobody runs the network, so that wait is wasted:
   `--new-session` makes E the hub at once. Untick it (leave the flag out) only when you restart E during a failover
   test while a node is the acting hub. If it is given by mistake, the hub with the higher term wins and the other
   steps down (simulated: `netsim.py --suite v38_new_session`, one hub again within ~3 min).
16. **A hub whose receiver came back deaf (27 Nov 12:56).** Hub E's SDR dropped off the network for 105 s
   (`READ LINE: -10053`, ping lost). Node B took over after 30 s, as it should. run_station.py restarted E's flowgraph
   every 10 s meanwhile; the one started at 12:57:46, 5 s before the SDR answered ping again, ran and sent polls, but
   its receiver decoded nothing for the next 3 minutes (HEALTH `zmq rx 0 B` although the level showed signals).
   So E never heard node A telling it that B runs the network, and could not hand over or get the role back.
   Now: (a) run_station.py restarts the flowgraph once more 15 s after the SDR is reachable again, if it was started
   before that (station.log `SDR back: the flowgraph was started before the SDR was up again …`); (b) the hub app
   asks for one more restart when nothing at all has been decoded in 60 s after a flowgraph restart, although frames
   were decoded before it (protocol.log `FLOWGRAPH-STALLED (deaf) …`). With the receiver working, E steps down when a
   node reports the acting hub and gets the role back from it (as in `netsim.py --suite failover`, hub_unplugged).
17. **v39 (28 Nov, build cefc45): from the 27 Nov logs, without radio time.**
   (a) Trials of 192k and 384k QPSK failed with `no node answered` although both nodes answered (11:32, 13:34).
   After a mode change the hub almost always misses its first reply, and the first seconds of the trial went to probes
   of absent nodes, so each node had one counted poll. Now absent nodes are not probed in the first 8 s of a trial
   (`TRIAL_NO_PROBES_S`). Simulator `--suite v38`, first_reply (hub deaf 2.5 s after every restart, C and D listed but
   absent): before, a 384k trial failed and the top took 358 s; now no failure, 162-168 s.
   (b) The hub probed C and D, which did not exist, every 3-5 s (13:36 run: 49 and 34 probes in 13 min): energy of the
   previous reply in a probe slot at the search gain was taken for an undecoded reply. Now only a node heard before,
   or listed in `--nodes`, is probed again quickly for that reason.
   (c) Automatic gain: a slot where nothing was decoded and the node seemed much weaker than its known level changed
   its gain at once (13:41: A read 31 dB weaker, gain 67, its next reply clipped). Now that needs a second reading;
   a stronger reading still acts at once.
   (d) launcher defaults = what ran on the radios on 27 Nov: 2424.5 / 2449.5 MHz, ladder up to 384k QPSK (768k QPSK:
   2 of 5 trials failed at once, a run set by hand lost 10-90 s of uplink at a time; it stays available by hand),
   failover on. A saved ladder that was the old default is replaced when the launcher opens.
   Not fixed in software: the SDRs leaving the network (hub 5 times, node A twice on 27 Nov) - see
   `EVALUATION_RUNBOOK.md` sections 1, 2 and 5.
18. **v39 (1 Dec): system messages in their own panel.** The chat window has a box "System messages in their own
   panel" (ticked when it opens). Ticked: every line that starts with a tag - `[System]`, `[Security]` (AES / E2EE),
   `[Rate]` (mode changes), `[Network]`, `[Failover]`, `[Version]`, `[Radio]` ... - goes to a smaller grey panel
   under the chat; the chat keeps the messages, pictures, files and their own lines (✓ Delivered, ✗ failed,
   ✖ cancelled, part progress). Unticked: everything in the chat, as in v38. The panel always keeps every tagged
   line, so ticking the box shows the history; lines already in the chat stay there. Only the window changed
   (`chat_ui.py`): the radio, the protocol and the logs are the same, so a station can mix v39 windows of 28 Nov
   and 1 Dec, but keep the same folder everywhere (preflight fingerprint). Test: `rt_syspanel.py` (also in
   preflight's application test). The other rt_*.py tests start the windows with the box unticked
   (`ETHER_SYS_IN_CHAT=1`, set by rt_compat.py) because they read the system lines from the chat.

Tried and left out: sending a node's short status answer twice in each burst. The simulator showed more resends
with it (big-file suite, 5 seeds), and point 1 covers the case it was meant for.

Tests: `netsim.py --suite v38` (receiver loses lock at a mode set by hand / in automatic; broadcast naming the
missing node; the 12-byte header and the old-format detection), every older suite, the real-time tests including the
new `rt_repair.py` (hub and node broadcasts in 4 parts with a node switched off during part 2) and `rt_frame.py` (the
new frame between the real programs; frames in the old format on the air give the red line once), `netsim.py
--suite v38_packing` (packing rules, every frame back, packed vs unpacked transfer times), `netsim.py --suite
v38_ladder` (fast vs careful policy: a clipping node, a node at its SNR limit; `--rate-policy careful` runs any suite
with the v37 rules) and `rt_pack.py 384000` (the
real programs at a packed QPSK mode: whole 204-byte packets only, items of 4 chunks; `rt_pack.py 384000 off` the
same unpacked). Details:
`docs/AI_DEBUG_GUIDE.md` section 13.

sdr_link.py build `cefc45` (v39; in the logs only; `6ddfb4` was v38 before point 17, `9a90fe` was v38 before point 16, `dd4ae4` was v38 before `--new-session`, `80355f` was v38 before point 14, `23cb92` was v38 before point 13, `eb6f29` before point 11, `875dcc` before point 9; `6d8220` was v38 with packing and the careful rate policy; `06384c` before packing, protocol 7; `56c504` before the `--band` wording;
the first v38 build of 25 Nov was `b2cca8`, kept as `_previous/sdr_link_b2cca8.py`). The v37 sdr_link.py is kept as
`_previous/sdr_link_3dd049.py`.

---

# v37 – reliable joining, modes chosen by hand that stay, a plain dashboard (plus v36 … v33)

**Copy the whole folder `v37_reliable` to every PC (keep the older folders).** Every window's status line must show
`build dbe37d`. Run `python preflight.py hub` / `python preflight.py node --node A` on every PC first.
**The plan for the next SDR day is `TEST_DAY_PLAN.md`** (one page of commands, six tests, what to expect).

Recommended commands (BPSK only - QPSK lost single frames on 2026-11-17):

    hub:      python run_station.py hub --rx-gain-mode manual --rx-gain 50 --adaptive-rate --rates 48000b,96000b,192000b,384000b,768000b --samp-rate 48000 --nodes A,B
    node A:   python run_station.py node --node A --adaptive-rate --rates 48000b,96000b,192000b,384000b,768000b --samp-rate 48000
    (node B the same with --node B; on the hub PC, in a second prompt: python dashboard.py)

**For the final evaluation read `EVALUATION_RUNBOOK.md` first** (one page: set-up, placement check, commands,
order of the demonstration, expected speeds, what to do when something goes wrong).

## What v37 changes (from the 2026-11-17 logs)

1. **A node started late gets in** (on 2026-11-17 it often did not, once not at all).
   * The hub never stays silent on its downlink for more than 1 s: when it has nothing to send, it sends a
     *beacon* (a poll to nobody that carries the current mode). A node therefore always hears an idle hub.
   * `--nodes A,B` on the hub: those nodes are looked for every 3 s while they are away (other letters every 30 s,
     which also saves airtime). Without `--nodes` it behaves as before.
   * A node that does not hear the hub looks at the other modes after 6 s (just started) / 8-10 s (lost it), 4 s per
     mode. It starts where the hub was the last time (remembered in `station_state\last_mode_<letter>.json` for
     2 h), then the lowest mode, then the others from the top. After two rounds it waits 20 s at the lowest mode
     (where a hub starts) and begins again.
   * A node that just lost an automatic hub waits 25 s at the lowest mode first: the hub comes down there when it
     loses a node, and it does not climb again for 90 s while it waits for it.
   * Simulated: a node started 3 min after the hub, while the hub runs at 768k or at a mode set by hand, is in within
     15-25 s.
2. **Modes chosen by hand stay** (hub window, `Mode:`; v36e had it as a trial that nodes left by themselves).
   * Every station goes to the chosen mode and stays; no trial, no automatic step. The window shows
     `now: 192 kS/s BPSK, 31 kbit/s - set by hand`; the nodes `Hub online (192 kS/s, set by hand on the hub)`.
   * The hub tells the nodes the mode was set by hand (bit 7 of poll byte 40), so a node does not treat the switch as
     a trial and, if it loses the hub, looks at the chosen mode first.
   * A node that does not follow is named after 25 s (orange). If no node at all is heard at the chosen mode for
     25 s, the hub goes back to the mode before (orange line) and that mode is blocked for 1 min.
   * `Automatic` gives the choice back to the hub.
3. **Trials are no longer cut short by a node that hears the hub fine** (2026-11-17 11:29 and 14:48): during a trial
   a node now counts every frame of the hub (polls to others, beacons, data), not only polls to itself, and gives up
   after 7 s (was 5 s).
4. **The dashboard is one plain page**: the mode and what the network is doing now, a table of the links, the mode
   and the polls answered over time, the transfers with their speed, and the events (repeats counted, not listed).
   Light colours by default (`--dark` for dark). The details stay in the logs, where `triage.py` reads them.
5. **Too-strong nodes are shown** (from the 2026-11-17 15:09 logs of all three PCs): node B reached the hub at 0 dBFS,
   about 15 dB stronger than at 13:13/14:13, the hub's receiver clipped (fixed gain 50 dB) and many of B's replies
   were lost. The dashboard shows each node's `Level at hub` and an orange line naming the node; `triage.py`
   estimates the levels too (and now lists polls answered per node for runs without `--auto-gain`, which it skipped).
   Keep the nodes at about -25 ... -8 dBFS at the hub (move them, turn antennas, or the hub's `--rx-gain 40`).
6. Smaller fixes: the hub's automatic gain judges a short reply by its strongest samples (it misread short bursts as
   weak and raised the gain); a picture or file the hub forwards waits up to 10 min for a receiver that is away
   (was 25 s); a short message waits 60 s (was 25 s) and 16 unanswered status requests (was 8); the HEALTH line says
   `set-by-hand` when a mode was chosen by hand.

Not done, on purpose: the pilot-based "SNR proposes, trial confirms" rate choice. It needs calibration on the
hardware first (`pilot_report.py` with `--pilot` runs); changing the rate rules the day before a demonstration would
risk what works. `--pilot` itself (v36) is unchanged and optional.

Tests (simulator and real-time emulator, 2026-11-19): all suites of `netsim.py` (v37's 8 new scenarios, the v33-v36
suites) and the real-time tests `rt_*.py` - details at the end of `docs/AI_DEBUG_GUIDE.md` section 12.

---

# v36 – pilot-based SNR on every link, plus v35, v34 and v33

**Copy the whole folder to every PC (a fresh folder `v36_pilot_snr`, keep v35, v34 and v33).** Every window's
status line must show the same `sdr_link.py build` (this folder: `48b903`). Start the hub first. Run `python preflight.py hub` /
`python preflight.py node --node A` on every PC first. **The plan for the next SDR day is `TEST_DAY_PLAN.md` in
this folder** (one file: what v33-v36 added, every test with its commands and what each window should say).

**Nothing changes unless you add `--pilot` on every PC** - except one fix (below): messages around a planned move of
the hub role are no longer lost. The simulator prints exactly the same results with v35 and v36 for every v35, v34
and v33 test.

Read `docs/PILOT.md` for the details (how the estimator works, the formulas, every log line, a symptom table, the
hardware test); `docs/AUTOHUB.md`, `docs/FAILOVER.md`, `docs/DEBUGGING.md` as before.

**New: the dashboard** (`dashboard.py`, `docs/DASHBOARD.md`; the same file was added to the v33, v34 and v35 folders).
On the hub PC, in a second radioconda prompt in this folder: `python dashboard.py` - a live window with the star and
the quality of every link (polls and replies moving along it), the rate over time with every trial, polls answered,
frame loss, gain, throughput, every transfer with its ARQ re-sends, who runs the hub (v34), the measured links and
hub decisions (v35), the SNR of every link and of every frame, EVM and channel taps (v36 `--pilot`), the receive
level with each node's burst, CPU and flowgraph health, every event. It only reads (the station's log files and the
flowgraph's level and pilot broadcasts) and sends nothing, so it cannot disturb the network. `--light` for a
projector, `--replay <run folder or diag zip>` to watch a finished run again, `--screenshot` for the report,
`--selftest` to check it. The demonstration script is section D of `TEST_DAY_PLAN.md`.

### Resend fix, 2026-11-20 night: sdr_link.py build **3dd049** (was dbe37d; all PCs must have it)

From the 14:45 run (hub E, nodes A, B, C; 768 kS/s QPSK set by hand held for 20 minutes; an 11.6 MB video went to
all three nodes in 4 parts at 27-30 KB/s):

* **Whole files were sent twice.** When a round of a transfer ended, the first status that arrived started the next
  round with every chunk a receiver *had not reported yet* - for a receiver whose status was lost or late, the whole
  file. Video part 4: A's status arrived only in part, B's not at all, and the hub re-sent 40,000 of 50,109 chunks
  (80 % extra, about 50 s of air time) although all three nodes had 99.99 % of it. Now a receiver counts for the
  next round only once its status has arrived; until then the hub keeps asking it. (Simulated, 3 nodes, 300 KB
  broadcast at 768k: extra frames 18-72 % -> 11-51 %, time 24-38 s -> 23-31 s.)
* **The last few resends were lost again and again.** Node C's 68 KB picture: 1,465 of 1,483 frames arrived in
  4.5 s, the remaining ones took 10 rounds and 23 s (short bursts between node A's long turns). Now the last 48
  chunks of a resend round, and messages of up to 4 chunks (chat, control), are sent twice (the receiver keeps one).

Everything else is unchanged. The previous sdr_link.py is kept as `_previous/sdr_link_dbe37d.py`: to go back, copy it
over sdr_link.py **on every PC**. Tests: all netsim suites (724 checks) and the real-time tests pass.

### Reliability changes, 2026-11-20 evening (same build dbe37d; `run_station.py`, `chat_ui.py`)

* Hub without `--rx-gain-mode`: run_station.py now uses a fixed RX gain of 50 dB (`manual`, as tested) instead of
  the Pluto's automatic gain, with which the hub decoded nothing on 2026-11-20 13:17. `--rx-gain N` alone now means a
  fixed gain of N dB (before, it was ignored by the automatic gain). `--rx-gain-mode fast_attack` gives the old
  behaviour; `--auto-gain` and `--failover` are unchanged. station.log: `hub: no --rx-gain-mode given - using ...`.
* Big files: one at a time (a second one is refused with an orange line until the first has finished or is
  cancelled). If a part cannot be delivered (`✗ Could not reach the hub`, `✗ Delivery to Node X failed`, `✗ X did
  not receive the message`) the sender stops instead of sending the rest into a dead link, and says `Send the same
  file to X again to continue from part k`; sending the same file (same path, size and time) to the same destination
  then continues from part k (log: `FILE-PARTS ... stopped at part ...`, `... continuing from part k`). A part packed
  while the user cancelled is not sent. Test: `python rt_parts.py 768000`.

### Fixed 2026-11-20 (same build dbe37d; `hub.py`, `run_station.py`): uploads at a quarter to half speed

Seen in the 13:29 and 14:15 hub logs: node uploads ran at 25-45 % of the mode's rate (14:20, A -> hub at 192 kS/s:
966 B/s of about 3,900; 13:51, B -> hub at 768 kS/s: 6,836 B/s of about 15,600), while the hub's downlink ran at
the full rate. Cause: the hub's "settle" pause. When a node misses a poll after another node's turn, the hub waits
up to `SETTLE_MAX` = 3 s of quiet uplink before polling it again after another node - meant for the Pluto's
automatic gain, which needs time to recover after a strong node. Both nodes missed polls now and then, so both
reached 2.5-3 s (`settle time before polling A raised to 3.00 s`, HEALTH `settle=3.0`), and every change of turn
cost 3 s of silence: B's upload was interrupted every ~13 s by a probe of the switched-off node A with 3 s of
quiet before and after it; A's upload at 14:20 by B's routine polls the same way. With `--rx-gain-mode manual`
(the test-day command) the hub's gain never changes, so the pause cannot help: run_station.py now tells the hub app
(environment `SDR_RX_GAIN_FIXED=1`) and the hub sets `SETTLE_MAX` to 0 (protocol.log: `SETTLE off: the hub's RX gain
is fixed`; station.log: `hub RX gain fixed: ...`; HEALTH shows `settle=0.0`). Lost replies are still handled by the
longer lead-in (`lead=10`), as before. Without `--rx-gain-mode manual`, or with `--auto-gain`, nothing changes.
Expected: uploads close to the downlink speed (about 80-90 % of the mode's rate with one uploading node).

Also seen at 14:15: the network ran at 192 kS/s all the time (chosen by hand after 768k did not hold), i.e. at a
quarter of the 768k speed; and node A arrived at the hub at about 0 dBFS (level max +1 dBFS while A sent) - the
hub's receiver clipped, which is why A's (and B's) short replies were lost. Move A further away or turn its antenna.

### Added 2026-11-20 (same build dbe37d, `chat_ui.py`): big files in parts

One message carries at most about 3 MB. **Send File** (and Attach with a non-picture, or a sound longer than 3 MB) now
takes files up to 200 MB: the sender cuts them into parts of about 3 MB and sends them one after another (the next
part starts when the previous one has left this station, i.e. the hub has it). Each part is an ordinary file message
named `~P<id>_<k>of<n>~<name>`, with its own SHA-256, ARQ and progress; `<id>` is the first 12 hex digits of the
SHA-256 of the whole file. The receiver keeps parts in `received_files\parts_<sender>_<id>\`, shows `part k of n
received`, and when all are there joins them, checks the whole file's SHA-256 and saves it like any file (the parts
folder is then removed). Cancel stops the running part and drops the rest. Files stay at the lowest priority (`fil`),
so chat, pictures and sound go first.

Log lines: `FILE-PARTS` (sender, once), `FILE-PART k/n ... -> N bytes to send` (sender), `FILE-PART k/n ... received`
(receiver), `FILE-SAVED ... from n parts, sha256 OK|MISMATCH`. A part that never arrives leaves its folder with the
others: the file can be sent again (same id, the parts already there are overwritten). Test: `python rt_parts.py 768000`.

Speed: 768 kS/s BPSK carries 125 kbit/s of payload = about 0.9 MB/min on air per hop; measured 2026-11-20 hub -> all
1.49 MB in 95 s. A node -> node file crosses the air twice (node -> hub, hub -> node), but the parts overlap (the hub
forwards part k while the node sends part k+1). 768 kS/s QPSK (`768000q` in `--rates`) doubles it if the links hold.
1 MB/s (8 Mbit/s) is about 60 times what this PHY can carry.

## What v36 adds: the SNR of every link, measured with pilots (`--pilot`)

Every frame starts with the same 64 bits (the access code and the length header), so the receiver knows them in
advance - they are pilots - and once a frame passes its CRC, all of its symbols are known. A new block in every
flowgraph copy taps the symbols the Costas loop hands to the decoder and estimates, for every frame, the SNR at the
decision point, the EVM and a short channel impulse response (which separates noise from inter-symbol
interference). It only listens: nothing in the receiver and nothing on the air changes (except three spare bytes in
the nodes' END frames, which carry each node's downlink SNR to the hub).

| What you see | Where |
|---|---|
| `[Pilot] Measuring the SNR of every received frame (...)` once | every window |
| status line `... | SNR up/down: A 19/18, B 12/11 dB` (measured at the hub / reported by the node) | the hub |
| status line `... | SNR from the hub 17 dB` | every node |
| `[Rate] Staying at 96 kS/s, not going up to 192 kS/s: predicted SNR Node B -> hub at 192 kS/s: 5.9 dB (needs >= 7 dB; 8.8 dB now at 96 kS/s)` | the hub, with `--adaptive-rate`, when a faster mode cannot work |
| `PILOT ...` lines every 30 s, `| pilot ...` in every HEALTH line, `snr up ... dn ...` in every RATE-STATS line | protocol.log |
| `[run_station] pilot estimator (60 s): ... frames (... passed the CRC): pilot SNR ..., SINR ..., noise-only SNR ..., ISI ... dB below; channel |h[-2..2]| / |h0| = ...` | flowgraph.log |

**Why it matters:** with `--adaptive-rate`, every step up used to be tried blindly; a try that fails costs 15-25 s
and can lose a message in flight (the known limit since v27). Now the hub predicts the SNR of the next mode (the
noise grows 3 dB per doubling of the rate, the interference does not) and skips modes that cannot work: below 7 dB
(BPSK) or 11 dB (QPSK) frames are lost more often than not. In the simulator, with a node good for 96k but not for
192k: v35 tried 192k three times in 15 min, every try failed and one chat message was lost; v36 never tried it and
delivered everything. And the logs now hold the SNR next to the frame loss of every mode: `python pilot_report.py
<a log folder or diag zip>` turns them into **frame-loss-vs-SNR curves of the real radios** (CSV + table, a plot if
matplotlib is installed).

Run it (on every PC, together with the other options you use):
```
hub PC:     python run_station.py hub --auto-gain --pilot --adaptive-rate --rates 48000,96000,192000,384000,768000
node PCs:   python run_station.py node --node A --pilot --adaptive-rate --rates 48000,96000,192000,384000,768000
```
(`--failover` / `--auto-hub` can be added as before.) `station.log` of every PC: `flowgraph copy ... contains:
..., pilot estimator`; `flowgraph.log`: `pilot estimator: per-frame SNR on tcp://127.0.0.1:5558 (..., self-test
passed: ...)`. **`--pilot-no-gate`** instead of `--pilot`: the same measurements and displays, but the rate decisions
stay exactly as in v35 (to collect the loss of every mode at its SNR, or to show the SNR while testing v33-v35).

**Testing on the SDRs:** T6 in `TEST_DAY_PLAN.md` (SNR in every window, SNR vs TX attenuation, the gate, the
waterfall curves) and section 9 of `docs/PILOT.md`.

**Tested without radios:** the estimator alone on synthetic frames with GNU Radio's exact bit mapping (SINR within
0.3 dB from 6 to 30 dB with and without inter-symbol interference, every carrier ambiguity, any chunking, the same
frames as the packet sync bit for bit, no false frames in noise, 3-7 % of one CPU core at 768 kS/s); the flowgraph
copies `run_station.py` writes (BPSK and QPSK) built under a GNU Radio stand-in, publishing over real ZMQ;
`run_station.py` started with `--pilot` as hub and as node; `python netsim.py --suite pilot` (8 scenarios: report,
gate, the same without `--pilot` for comparison, `--pilot-no-gate`, QPSK not tried, unhindered climb with strong
links, failover, auto hub); `python rt_pilot.py` (the real windows against the emulator, with the stand-ins and with `RT_REAL=1`).
Without `--pilot` every older suite prints the same as v35. Nothing of v33-v36 has run on the SDRs yet.

**Fixed in v36 (2026-11-03): messages around a planned move of the hub role** (the *Hand over hub role* button, or
the automatic hub choice). In v35 a message for E that was still waiting at the node taking the role was dropped
(`[Failover] 1 message(s) for hub E could not be delivered (hub E is gone).`), hub E's own messages still on their
way when it stepped back were lost without a word, and so were a member E's messages still on their way through the
acting hub when E took the role back (in the simulator up to 30 of 144 messages sent around the take-back). Now they
go along and arrive once E is in the network again - as a member (`--auto-hub`) or as the hub after *Take the hub
role back*; messages the other nodes send to E while it joins wait for it at the new hub; at the take-back E sends
its unconfirmed messages again. New window lines: `[Failover] N message(s) for hub E will be delivered when E is in
the network again ...`, `[Auto hub] Hub E is joining this network as a member - your message waits until it is
there.`, `[Failover] N of your message(s) had not been confirmed when the hub role moved (came back): they are sent
again ...`. Details: docs/AUTOHUB.md 6.1; test: `python netsim.py --suite handover`. Also fixed: at a take-back
under heavy chat two overlapping key exchanges could make some of the hub's messages unreadable (they failed with a
red line) - AUTOHUB.md 6.1.

**New for debugging without us (2026-11-03): `triage.py`, `docs/AI_DEBUG_GUIDE.md`, `docs/LOG_LINES.md`.** After a
test that went wrong: `python triage.py <the diag zips of every PC>` writes `triage_report.txt` - findings first (each
pointing to a section of the guide), the set-up of every PC, PC/SDR/flowgraph problems, the network, rate, failover,
auto hub and pilot events, every chat message followed from sender to receiver, the red/orange lines, and one
timeline of all PCs on the hub's clock (it measures how far the PCs' clocks differ, from the polls). The guide is
written for an AI assistant (or a student) with only the logs: what each file and line means, what is normal, symptom
-> cause -> action, what may be changed. LOG_LINES.md lists every line the programs can write and the function that
writes it. The logs got what this needs: `USER ...` for every action of a window's user, a fingerprint `| msg
xxxxxx` on every send / delivery / re-send / relay of a user message (the same at every station), the colour of
every window line (`MSG ... {red}`), the PC's clock and time zone in sysinfo.txt, the failover state in the zip.

### What is new under the hood (details in docs/PILOT.md)

* `run_station.py`: `PILOT_CODE` (the estimator `_PilotCore` + the GNU Radio sink block, its self-test), `add_pilot`
  (connects it to the Costas loop that feeds the decoder), `--pilot`, the copy check, summary counters + section.
* `sdr_link.py`: `PilotStats`, `LinkEngine.on_pilot` (per sender), the node's report in END bytes 38-40, the hub's
  `pilot_link` / `pilot_gate` (`pilot_predict`, `PILOT_MIN_DB`), status lines, PILOT / HEALTH / RATE-STATS logging,
  RadioLink's SUB socket on port 5558.
* `netsim.py` / `radio_emulator.py`: a model of the estimator (SNR from the margin model); `rt_pilot.py`;
  `pilot_report.py`; `preflight.py` checks port 5558, runs the estimator's self-test on that PC's numpy, builds the
  copies with it, simulates a pilot run, and `--app-test` also runs `rt_pilot.py`.

---

# v35 – the network chooses its best-placed hub by itself (automatic hub choice), plus v34 and v33

## What v35 adds: automatic hub choice (`--auto-hub`)

The network runs at one rate for everybody, so its speed is set by the weakest link between the hub and any station.
If the hub sits at one end of the room, a station in the middle would make every link short. Every 10 minutes, while
the network is quiet, each station takes a **listening turn** of about 10 s: its flowgraph is retuned (no restart)
to receive the uplink frequency, where the other stations answer the hub, and it measures how strongly it hears each
of them. The hub knows its own links from its automatic gain. The station whose weakest link is the strongest becomes
the hub - if that is clearly better (6 dB; 8 dB to leave hub E) and the network is not already at its fastest mode.

| What you see | Where |
|---|---|
| `[Auto hub] Measuring how well this station hears the others (about 10 s; messages wait meanwhile).` then `[Auto hub] Listening turn done: hears B -66 dB.` | each node, in turn |
| `[Auto hub] Links measured (weakest link with hub E: E-B -75 dB; with hub A: A-B -66 dB). The hub role moves to Node A: its weakest link is 9 dB stronger.` (or `The hub stays: <reason>`) | the hub |
| the network steps down to the lowest rate, the role moves (v34 planned move), A's title `- ACTING HUB`, E's title `- member (a node runs the hub)`; then A's network climbs as high as its links allow | all |
| hub E stays in the network as a member: its user chats with everybody through the acting hub; **Take the hub role back** makes it the hub again | E |
| button **Choose best hub now** on the station that runs the hub: measure now and decide | the hub |

Run it (on every PC):
```
hub PC:     python run_station.py hub --auto-gain --failover --auto-hub --adaptive-rate --rates 48000,96000,192000,384000
node PCs:   python run_station.py node --node A --failover --auto-hub --adaptive-rate --rates 48000,96000,192000,384000
```
(`--adaptive-rate` is what makes a better hub pay off as speed; without it the choice still makes the links stronger.)
The launcher gives every flowgraph copy the frequency control the listening turns use (`station.log`: `flowgraph copy
... contains: ..., frequency control`).

**Demonstration:** put E at one end, A in the middle and B at the far end (or something absorbing between E and B).
Start all three, let the rate settle, press **Choose best hub now** on E: about 2 minutes later A runs the network and
the rate climbs. Chat from E to B (through A). Then **Take the hub role back** on E.

**Testing on the SDRs:** T5 in section 10 of `docs/DEBUGGING.md` and section 10 of `docs/AUTOHUB.md`, after the v34
tests T0-T4. `summary.txt` has an "auto hub" section and counters (rounds, turns, decisions).

**Tested without radios:** `python netsim.py --suite autohub` (10 scenarios with a geometry model where every pair of
stations has its own signal level and margin: the move to the middle station and the rate climb that follows,
staying put when E is best, moving back when the stations move, the button, waiting for a transfer, old flowgraph
copies, the acting hub dying, take-back, four stations, no auto gain - all pass with seeds 1-6), and
`python rt_autohub.py`: the real windows, RadioLink threads and XML-RPC flowgraph control against the radio emulator
(start, button, two listening turns, step down, move, chat in every direction, take-back) - with the stand-in
libraries and, with `RT_REAL=1`, with the real PyQt5 5.15.9 / pyzmq 26.3.0 as on the lab PCs. `run_station.py` itself
was run as hub and as node with `--failover --auto-hub` under a GNU Radio stand-in: the flowgraph process serves the
frequency control and a listening turn's retune and restore went through it. Every older simulator and real-time test
passes unchanged. Nothing of v33-v35 has run on the SDRs yet.

### What is new under the hood (details in docs/AUTOHUB.md)

* `run_station.py`: the flowgraph's XML-RPC control (added with `--failover` / `--auto-gain`) also offers
  `get/set_rx_freq` and `get/set_tx_freq`, calling the flowgraph's own GRC setters; `--auto-hub` option and checks.
* `sdr_link.py`: `SniffEngine` (a listening turn: retune, two gains, levels per reply, restore with confirmation,
  report `HMEA`), `AutoHub` (rounds, link table, decision), `MemberEngine` (E as a member, its messages relayed with
  `RLY:`), poll phase 5, END flags `NI_SNIFF_ACK` / `NI_AUTOHUB`, POLL flag `NETINFO_E_MEMBER`; with `--auto-hub`
  every role move happens at the lowest mode.
* `chat_ui.py`: the **Choose best hub now** button, the member title.
* `preflight.py`: checks the frequency control with this PC's flowgraph, simulates a listening turn and a move;
  `--app-test` also runs `rt_autohub.py`.

---

# v34 – the network survives the hub going down (hub failover), plus v33

**Copy the whole folder to every PC (a fresh folder, keep v33).** Every window's status line must show the same
`sdr_link.py build`; a PC with another build gets a red `[Version]` warning. Start the hub first.

**Before the SDR time, run the preflight check on every PC** (radioconda Python, from this folder):
```
python preflight.py hub                  (hub PC)        python preflight.py node --node A      (node PCs)
python preflight.py hub --app-test       (once, on any one PC: also runs the real windows against a simulated radio)
```
It ends with `READY` or says exactly what to fix (missing package, port held by an old flowgraph, SDR not answering,
folder not writable, files that differ between PCs). The `FOLDER FINGERPRINT` it prints must be the same on every PC.

**Nothing changes unless you add `--failover` on every PC.** Without it v34 is v33: the simulator gives exactly the
same results with both versions for every v33 test. So test v33's rate behaviour first (section "Testing" below),
then add `--failover`.

Two documents explain everything without needing to ask anyone:
* `docs/FAILOVER.md` – the failover design, the new fields on the air, the timers, every log line.
* `docs/DEBUGGING.md` – how the whole system (v33 and v34) works, what is in the logs, symptoms and their causes,
  how to test without radios, and a hardware test plan. Written so that a classmate or another AI assistant can
  debug a run from the `logs\diag_*.zip` files alone.

## What v34 adds: hub failover (`--failover`)

| Situation | What happens |
|---|---|
| The hub is running | It names its successors (best links first) in a list signed with its RSA key and sends it to every node: `[Failover] Hub E named this node successor #1 ...` |
| The hub dies (PC off, app closed, SDR unplugged) | The nodes go to the lowest rate. After 30 s without polls, successor #1 restarts its flowgraph with the hub's frequencies (TX 3.4 GHz / RX 1.8 GHz) and runs the network: `[Failover] No hub heard for a while - this node now runs the network (term 2).` Its title ends with `- ACTING HUB`. If #1 is gone too, #2 takes over after 45 s, #3 after 60 s |
| The other nodes | hear the new hub, check that hub E named it (a node with another key is refused: `[Security] Not connecting ...`), authenticate, and carry on. Messages the old hub had not confirmed are re-sent automatically; copies that had arrived already are dropped. The acting hub's own user keeps chatting as Node A |
| The hub comes back | It first listens on the node frequencies (title `- listening`). It finds the acting hub, asks for the role back, and the acting hub hands the network over within ~30-50 s. Every change of hub raises a "term" number; when two hubs are heard, the nodes follow the higher one and tell the lower one to step back |
| On purpose | The hub's window has a **Hand over hub role** button (to successor #1) and then **Take the hub role back** – good for a demonstration without pulling cables |
| A node whose receiver fails | It hears nobody and takes over, but it cannot hear the others: they go back to the real hub after 30 s, and the broken node gives up and waits longer before it tries again |

Run it (on every PC, together with any other options you use, e.g. `--adaptive-rate --rates ...`):
```
hub PC:     python run_station.py hub --auto-gain --failover
node PCs:   python run_station.py node --node A --failover            (B likewise)
```
With `--failover` the launcher decides from the hub's saved state whether it starts as the hub at once (first start,
or back within 20 s) or first listens on the node frequencies for a node that runs the network (`failover:` line in
`station.log`); it restarts a station's flowgraph with the other frequencies whenever the app asks for it
(`ROLE-SWITCH` in `station.log`), and puts the gain control into the nodes' flowgraph copies so an acting hub uses
automatic gain too. Each PC keeps its RSA key and the failover state in `failover_state\` next to the program (delete
that folder on **every** PC to start afresh). Once that folder exists, the hub listens about 12 s at every start
(plus ~13 s per extra mode of `--rates`) before it polls - its window says so. `--failover` only works through
`run_station.py` (an app started by hand says so in red and runs without failover).

**Demonstration:** start all three with `--failover`, chat, then close the hub's window. After about 30 s node A says
it runs the network, B joins it, chat goes on between A and B. Start the hub again: about half a minute later it runs
the network again. Then show the two buttons.

**Testing on the SDRs** (after the v33 tests): section 10 of `docs/DEBUGGING.md` (T0 preflight, T1-T2 v33 rates, T3
planned hand-over, T4 hub crash), with what each window should say. Upload `logs\diag_*.zip` of every PC as always; `summary.txt` now has a failover
section and counters (takeovers, hub changes, role moves, redirects, refused, re-sent).

**Tested without radios:** `python netsim.py --suite failover` (15 scenarios: takeover, hand-back, quick restart,
planned hand-over, chain of two failures, split brain, impostor key, failover off, with adaptive rate, deaf node,
automatic gain at E and at the acting hub, hub SDR unplugged, node SDR unplugged, `--failover` forgotten on one PC;
all pass with seeds 1-9) and the real windows against the radio emulator (`rt_test.py`, `rt_adaptive.py`,
`rt_autogain.py`, `rt_failover.py`) - with the stand-in libraries and, with `RT_REAL=1`, with the real PyQt5 5.15.9 /
pyzmq 26.3.0 / cryptography 44.0.2 / numpy 2.2.3 on Python 3.12, the versions installed on the lab PCs. Nothing of
v33 or v34 has run on the SDRs yet: T0-T4 are the first hardware runs.

---

# v33 – every step up is a trial, QPSK last

(Everything in this section is also in v34. The v33 folder itself shows `sdr_link.py build ff588d`; v34 shows its own
build - the same on every PC.)

## What v33 changes (from the 2026-10-15 12:27 logs of the hub, A and B)

| Seen on the SDRs | v33 |
|---|---|
| QPSK lost about 1 in 4 polls at B (BPSK: 3%). The lead-in before every burst was counted in frames, and a QPSK frame is half as long, so every receiver had half the time to lock on. | The lead-in lasts as long at QPSK as at BPSK, and the default goes from 2 to 3 frames. |
| After every switch the new flowgraph starts with the SDR's own AGC; the hub read B 12 dB too weak, set 60 dB and clipped B's replies - only 3 of 9 decoded (12:41). | After a switch the hub reconnects its gain control at once and ignores level readings until manual gain is confirmed. The simulator reproduces the old error (12.9 dB) and shows 0.3 dB now. |
| A failed step up cost 27 s and both nodes went offline; node A then searched QPSK rates for 35 s while the hub sat at 192k BPSK. | **Every step up is a trial** (below): a bad step is undone within 15-25 s without anyone going offline. A node that loses the hub now waits at the lowest rate (where the hub goes) instead of searching blindly. |
| QPSK is the less reliable chain. | **QPSK comes last:** the network climbs through all BPSK rates first. QPSK is used only above the fastest BPSK rate, needs nearly perfect links to be tried (95% of polls answered, at most 1% loss), and stays blocked 15 min after a failure (then 30, 60). A QPSK rate that BPSK already reaches (e.g. 192k QPSK = 384k BPSK) is left out. |
| B reported "more than 10% downlink loss" while it answered every poll (it lost single copies to its own transmitter). | Downlink loss now counts polls of which **no** copy arrived; that measure no longer holds or drops the rate for nothing. |
| Node A could not save a 517 KB file: its folder path is 270 characters, over the Windows limit. | Received files go to `C:\Users\<you>\SDR_received_files` when the program folder's path is that long; long names are shortened. The chat shows the link as before. |

### Rate rules: BPSK quick and tolerant, QPSK strict

BPSK is judged by **what it delivers**. The ARQ repeats lost frames, so a faster BPSK rate with some loss still
carries more: 768k with 15% frame loss delivers about 106 kbit/s, against 63 at 384k without loss. Only the polls
must stay reliable, because a lost poll costs a slot timeout and chat latency. QPSK stays strict, as before.

| | BPSK step | QPSK step |
|---|---|---|
| tried when the current rate shows (last 20 s and the whole stay, up to 1 min) | >= 90% of polls answered, <= 5% of frames lost | >= 95%, <= 1% |
| trial length | 15 s | 20 s |
| the trial passes with | >= 80% of polls answered, <= 20% of frames lost | >= 85%, <= 5% |
| the network steps down (two checks 5 s apart) | < 75% of polls answered or > 20% of frames lost | < 80% or > 5% |
| blocked after a failed trial | 1.5 min (3 min if it clearly did not work), doubling up to 15 min | 15 min, doubling up to 1 h |
| blocked after stepping down for loss / losing a node there | 1 min / 2 min, doubling | 15 min |

A rate that passes a trial starts its block count afresh. Decisions use **statistical confidence**: when 15 s of
idle traffic (about 30 frames per node) cannot tell "a little above the limit" from "a little below", the trial goes
on (up to 60 s) instead of failing a good rate by bad luck. A step down likewise needs clear evidence, so a lossy
but useful rate is not left because one 20-s window looked bad.

The trial fails **at once** if no node answers after 6 s, if a node that answered misses 3 polls in a row, if a node
answers fewer than 60% of 6+ polls, or if (after half the trial) a node clearly loses more than twice the allowed share
of frames. A node that hears nothing from the hub for 5 s during a trial goes back to the old rate **by itself** (and
the hub goes back when its polls go unanswered), so a rate that does not work in one direction cannot strand anyone.
After a trial has passed, a node that goes offline takes the network back to the lowest rate so it can rejoin; a node
that loses the hub above the lowest rate goes there after 12 s (20 s at the lowest rate).

### What an observer sees

1. Links clean for 20 s: `[Rate] Switching the network to 384 kS/s (every link clean: A 100% of polls answered, 0.0%
   of frames lost; B ...) - waiting for every node to confirm...`
2. Everyone switches together (about 5 s): `[Rate] Trying 384 kS/s (62.7 kbit/s): every node must answer reliably
   for 15 s, otherwise the network goes back to 192 kS/s by itself.` The node status lines say `on trial`.
3. Either `[Rate] 384 kS/s confirmed after 15 s (A 13/13 polls answered, 0.0% of 28 frames lost; B ...)`, and the next
   step follows about 10 s later; or `[Rate] 768 kS/s QPSK did not hold up: Node B missed 3 polls in a row. Back to
   768 kS/s now; 768 kS/s QPSK is tried again in 15 min at the earliest.`
4. When links get worse: `[Rate] Switching the network to 384 kS/s (Node B lost 35% of its frames) ...`

Typical times (simulated): 192k -> 384k -> 768k BPSK in about 80 s; a node whose link collapses at 768k takes the
network down within 15-20 s and is back after 11-20 s; at 384k with 12% loss the network stays there (it carries more
than 192k); when the link is good again the network is back at 768k within about 1-2 min.

### For the demonstration

Start all three with `--rates 192000,384000,768000` (add `768000q` on top if QPSK should be shown). Chat or send a
picture while the network climbs. Then make one node's link worse - move it away, turn its antenna, put a hand or a
metal box over it - and the network steps down; restore it and the network climbs back. Every step and the reason for
it appears in the chat windows (`[Rate] ...`).

Simulated (netsim, same code), v32 -> v33:

| QPSK case | v32 | v33 |
|---|---|---|
| marginal (1 in 8 frames lost, like 2026-10-15) | 60 s at QPSK before going back | back after 22-25 s, nobody offline, nothing lost |
| hub hears no node at QPSK (B at 12:41) | 33 s, both nodes offline, 3 chat messages lost, nodes deaf for 30 s | back after 13-15 s, nobody offline, nothing lost, nodes deaf for 8 s |
| nodes hear nothing at QPSK | 33 s, both nodes offline, nodes deaf for 65 s | back after 14 s, nobody offline, nothing lost, nodes deaf for 22 s |

## Testing (same options on every PC; hub first, then the nodes)

**1. BPSK climb with trials (about 5 min).** 384k and 768k BPSK have not run on the SDRs since v30, so this
shows which BPSK rates the links carry:
```
hub PC:     python run_station.py hub --auto-gain --adaptive-rate --rates 192000,384000,768000
node PCs:   python run_station.py node --node A --adaptive-rate --rates 192000,384000,768000      (B likewise)
```
Chat now and then, send a picture or a file. Watch for `Trying ...` / `confirmed` / `did not hold up`.

**2. QPSK on top of the fastest BPSK rate that was confirmed in step 1.** If 768k was confirmed:
```
--rates 192000,384000,768000,768000q
```
If the network stopped at 384k: `--rates 192000,384000,384000q`. (A QPSK rate that a listed BPSK rate already
reaches is left out with a note in the log.)

Node A's link is the weakest (its RX antenna): while A is online the hub only steps up when A's links are clean too,
and every time A drops out the network goes back to the lowest rate. Fixing A's antenna lets the network climb.
If A stays weak, adding `96000` at the start of `--rates` gives the network a slower rate to fall back to.

Close the windows normally and upload `logs\diag_*.zip` from every PC. `summary.txt` now counts the trials
(started / passed / failed / nodes that went back by themselves).

---

## Earlier notes (v32)

**Use this for QPSK** (instead of v31). **Updated 2026-10-15: `sdr_link.py build 49e52c` - copy the whole folder again to EVERY PC** (all three must
log the same build). The launcher's flowgraph copies are as before, so check `station.log`: every QPSK copy must say `contains: ... QPSK carrier
pre-correction`. BPSK copies are exactly as in v30 (which worked on 2026-10-15). **Do not use `--rx-mf`** (v31's
matched filter + Gardner receiver decoded nothing on the SDRs, even at -7 dBFS).

**QPSK receiver (v32):** a second Costas loop (order 4) before the symbol sync, so the Mueller & Muller timing
detector that works with BPSK sees a phase-corrected signal. Without it (v28/v29) QPSK decisions are coin flips
whenever the carrier phase is near 45 degrees. Modelled: clean from about 12 dB per sample at any phase, with
frequency and clock offsets and weak amplitudes - the same as BPSK today. Not yet run on the SDRs.

## Testing, in this order (same options on every PC; hub first, then the nodes)

**1. QPSK on its own (about 3 minutes):**
```
hub PC:     python run_station.py hub --auto-gain --samp-rate 192000 --modulation qpsk
node PCs:   python run_station.py node --node A --samp-rate 192000 --modulation qpsk          (B likewise)
```
Status lines `192 kS/s QPSK | Online: A*, B*`; chat both ways; a file A->B.

**2. Adaptive with QPSK steps** (BPSK 192k -> QPSK 192k -> QPSK 384k; each step after about 30-40 s of clean links):
```
hub PC:     python run_station.py hub --auto-gain --adaptive-rate --rates 192000,192000q,384000q
node PCs:   python run_station.py node --node A --adaptive-rate --rates 192000,192000q,384000q
```
A switch to QPSK shows `[Rate] Now running at 192 kS/s QPSK`. If QPSK is too lossy the hub goes back to BPSK by
itself and blocks that step for a while.

**Rate rules in build 49e52c (2026-10-15):**
- **A node goes offline at any rate above the lowest one in `--rates`:** the hub takes the whole network straight
  back to that lowest rate (192k BPSK with the step-2 command) and climbs again with the nodes still online. The
  lost node looks for the hub at the lowest rate first and rejoins there. The rate it was lost at is blocked for
  5 min (10 min the next time, doubling up to 1 h).
- **Faster climb:** a step up needs 30 s of clean links (it was 120 s), and the first check comes 30 s after a switch
  (was 90 s). The hub needs 30 frames from each node; with little traffic it judges over 60 or 120 s instead. Going
  from the lowest to the highest of three rates takes about 1.5-2 min.
- **Kept from before:** every node lost soon after a step up -> back to the previous rate at once; nobody heard for 30 s
  -> lowest rate; no step up for 30 s after a node joins; a node whose own SDR stops delivering samples waits for it
  instead of scanning rates.

Close the windows normally and upload `logs\diag_*.zip` from every PC.

---

## Earlier notes (v31)


**Use this instead of v28/v29.** Copy the whole folder to every PC (a fresh folder). Every console must show
`sdr_link.py build ef41b5`. It does everything v30 does (BPSK adaptive rate) and adds QPSK, fixed or automatic.

## Why QPSK did not work, and what changed (found 2026-10-14)

The receiver generated from your `.grc` finds the symbol timing **before** it corrects the carrier phase (symbol
sync, then Costas loop), and its timing detector (Mueller & Muller) works with symbol decisions. Its input
therefore has an arbitrary, slowly turning carrier phase. With QPSK, whenever that phase is near 45 degrees every
decision is a coin flip and the timing loop locks at the wrong point. A sample-by-sample model of the chain, with
GNU Radio's own detector formulas and loop gains and your flowgraph's settings, gives **about 2 of 3 QPSK symbols
wrong at any signal level** - QPSK as in v28/v29 could not work. (BPSK has the same weak spot only within about
0.15 rad of 90 degrees, which is why it works - mostly: averaged over phases it needs about 10 dB per sample to be
clean.) The receiver also has no matched filter, which costs another ~5 dB.

**v31's QPSK flowgraphs get the textbook receiver:** a matched filter (root raised cosine, the transmitter's own
pulse, 45 taps, scaled so everything after it sees the same amplitude) between the FLL and the symbol sync, and the
**Gardner** timing detector, which uses no decisions and does not care about the carrier phase. Same loops, same
interpolator, same Costas loop and decoder. Modelled: QPSK clean from about 6 dB per sample, with 4x the frequency
offset and 100 ppm clock offset, locked within 400 symbols (less than the lead-in). `station.log` lists
`matched filter + Gardner timing` among each QPSK copy's contents.

**BPSK flowgraphs stay exactly as they worked**, unless you add **`--rx-mf`**: the same receiver improvement for
BPSK (modelled: clean from about 4 dB instead of 10 dB - the margin the higher rates need). It only changes that
PC's receiver, so it can be tried on one PC at a time, and mixed with PCs without it.

On 2026-10-13 the QPSK try also had the v27/v29 bugs below (no level output, no auto gain) and node B's different
flowgraph. QPSK has never run on your SDRs with this receiver: test it in this order, and upload the zips if a step
fails.

## Testing, in this order (same options on every PC; hub first, then the nodes)

**1. QPSK on its own, fixed rate (about 3 minutes).**
```
hub PC:     python run_station.py hub --auto-gain --samp-rate 192000 --modulation qpsk
node PCs:   python run_station.py node --node A --samp-rate 192000 --modulation qpsk          (B likewise)
```
Check: status lines `192 kS/s QPSK | Online: A*, B*`; chat both ways; a file A->B. The flowgraph's constellation
plot shows 4 points.

**1a. Only if step 1 fails: the QPSK link test** (radio only, no protocol; one node at a time; node first):
```
node A PC:  python run_station.py node --node A --test --samp-rate 192000 --modulation qpsk --frame-stats
hub PC:     python run_station.py hub --test --node A --samp-rate 192000 --modulation qpsk --frame-stats -- --count 20
```
The hub prints `RESULT ... answered n/20 | downlink loss ... | uplink loss ...` after ~45 s (stop the node with
Ctrl+C). Repeat with `--modulation bpsk` for comparison and upload both pairs of zips.

**2. Adaptive modulation** (BPSK steps, then QPSK at the top):
```
hub PC:     python run_station.py hub --auto-gain --adaptive-rate --rates 192000,384000,768000,768000q
node PCs:   python run_station.py node --node A --adaptive-rate --rates 192000,384000,768000,768000q
```
For a quick look at a BPSK -> QPSK switch alone, use `--rates 192000,192000q` (one step, after ~2 min of chat).
A switch to QPSK shows `[Rate] Now running at 768 kS/s QPSK` and status lines `768 kS/s QPSK`.

**3. If BPSK links get lossy at 384k / 768k** (or the hub says it stays because of losses), add `--rx-mf` to the
command on the PC whose receiver loses frames (the hub for the uplink, the node for the downlink), or on all PCs.


### What went wrong on 2026-10-13 (v27, and also in that day's v28/v29), and what is fixed

1. **The level output and the gain control were missing from every flowgraph copy.** That day's receiver-freeze
   fix starts its code with the same marker line the launcher uses to see "level output already added", so the
   launcher skipped adding it. Result: `[Gain] Automatic receive gain is OFF ... does not answer on 18080`, and
   no signal-level data on any station. **Fixed:** each addition has its own marker and goes into the flowgraph
   class itself (not into the first `__init__` in the file). The launcher also checks every copy it writes:
   `station.log` lists what each copy contains (`... contains: level output, gain control, fixed packet sync`), and
   anything missing is a red `ERROR` line.
2. **After the first rate switch nothing happened any more.** The apps decide that a switch is complete when the
   level data stops and comes back. With no level data at all, the 25-second safety limit was never reached (a
   check in front of it was always true). So on 2026-10-13 every station waited for ever at 384 kS/s and the hub
   stopped polling. **Fixed:** the time limit is checked first; without any level output the switch completes after
   8 s; the "No data from the flowgraph" alarm stays quiet for 10 s after a switch.
3. **Node B ran a different flowgraph** (generated from the edited `.grc`: MMSE resampler, 20 MHz bandwidth -
   `station.log` warned). **Fixed:** the folder also carries the flowgraph that worked as
   `tranceiver_v23_worked.py` (GRC's Generate never writes that name). The launcher uses it whenever
   `tranceiver.py` is not that file, and says so. (`--flowgraph tranceiver.py` to run another one on purpose.)
4. **Step-up limits** (already in the 2026-10-13 evening v27): at least 20 frames per node in 2 minutes, at most
   3 % lost each way, at least 90 % of polls answered. The hub says what holds it back (gray `[Rate] Staying at
   ...` line, `RATE-HOLD` in `protocol.log`).

The receiver-freeze fix itself worked on 2026-10-13: no freezes, and it recovered 21 frames with damaged headers
that GNU Radio's block would have lost. At 192 kS/s a 654-chunk image went through in 8.9 s with no resends.

---

## Earlier notes (v29)

**Order: v24 → v25 → v26 → v27 → v28 → v29.** Each folder is complete and independent; the older ones stay as they
were. Every PC must run the same folder (the hub shows a red `[Version]` line otherwise).

v29 adds one thing to v28: with `--adaptive-rate`, the ladder the hub climbs can now contain **QPSK steps** as well,
so the network can also switch between BPSK and QPSK by itself. Nothing changes unless you put a QPSK rate into
`--rates` (a `q` after the number). Without `--adaptive-rate`, v29 behaves exactly like v28.

## Update 2026-10-13: the receiver no longer freezes

The first hardware runs (v24, 2026-10-13) showed the hub's and node A's receivers freezing for ~40 s:
`block repack_bits_bb is requesting more input data than we can provide`. Cause: GNU Radio's
`correlate_access_code_bb_ts` takes each packet's length from its header. A damaged header whose two copies still
match (32,832 bytes on the hub, 16,448 on node A, instead of 64) makes the next block wait for a packet that can never
fit its buffer, and reception stops for good. Shorter wrong lengths make the receiver silently deaf for up to 5 s.
The cause is in the generated flowgraph, so every earlier version has it.

- **Fixed packet sync.** The launcher now replaces that one block in its copy of the flowgraph with a small block
  that knows our frames are always 64 bytes. It only accepts headers close to that length and always cuts exactly
  64 bytes, so it can never freeze or go deaf. A frame whose header has a few bit errors is now recovered (the CRC
  still checks every frame). The output is the same as before: tested bit for bit against a model of GNU Radio's block,
  and at 18 Mbit/s, far more than the 0.4 Mbit/s of 768 kS/s QPSK. At start-up it tests itself
  (`[run_station] packet sync: fixed 64-byte frames (self-test passed)` in the flowgraph console); if anything is wrong,
  the flowgraph uses GNU Radio's block as before. Once a minute it reports how many frames it found and how many had a
  damaged header. `--gr-sync` brings back GNU Radio's block if the new one ever misbehaves (it only changes that PC's
  receiver, so it need not be the same on every PC).
- **Faster recovery anyway.** If GNU Radio ever prints that "requesting more input data" error again, the launcher
  restarts the flowgraph at once (about 5 s) instead of waiting ~40 s for the samples to stop.
- **Fewer false alarms at the hub.** "Nothing decoded for 6 s" appeared at the hub whenever it was probing the absent
  nodes C and D. The hub now shows it only after 20 s (nodes that stop answering get their own "is offline" line); the
  protocol log still records it at 6 s. Nodes are unchanged.
- **Why the rate does not go up.** On 2026-10-13 the network stayed at 192 kS/s with no visible errors. The hub
  only steps up when, over the last 2 minutes, every node answered at least 95 % of its polls, lost at most 1 % of
  its frames in both directions, and sent at least 60 frames. It now says which of these held it back: a gray
  `[Rate] Staying at 192 kS/s, not going up to 384 kS/s: Node A answered 88% of its polls (needs 95%)` line in the
  hub window (at most every 5 min), and a `RATE-HOLD` line every 30 s in `protocol.log`.
- `summary.txt` now counts RX chain freezes (should be 0) and the packet sync reports.

The flowgraph is unchanged: `tranceiver.py` in this folder is the one that worked on 2026-10-08 (md5 `de5446…`).
**Do not press Generate in GRC** (see v25).

| File | What it is |
|---|---|
| `sdr_link.py` | Shared link layer. **New:** the rate control works with modes (rate + BPSK/QPSK) |
| `chat_ui.py` | The chat window, shared by the hub and the nodes |
| `hub.py`, `file_whatsappRING3.py` | Hub app, node app |
| `run_station.py` | Launcher. **New:** `--rates` accepts QPSK steps (`768000q`); one flowgraph copy per step |
| `linktest.py` | Radio link test hub ↔ one node |
| `radio_emulator.py`, `netsim.py` | Emulator and simulator (`netsim.py --suite mode`) |
| `tranceiver.py`, `tranceiver23.grc` | Copies of your v23 flowgraph (the `.py` is the one that worked) |

---

## New in v29 (2026-10-12): automatic modulation

```
hub PC:     python run_station.py hub --adaptive-rate --rates 48000,96000,192000,384000,768000,768000q
node PCs:   python run_station.py node --node A --adaptive-rate --rates 48000,96000,192000,384000,768000,768000q
```
- In `--rates`, a `q` after a rate means QPSK and a `b` means BPSK. Without a letter, it is the `--modulation`
  (BPSK unless you give `--modulation qpsk`). **The same list on every PC.**
- The hub climbs the steps in order of speed, each one twice as fast as the one before and needing about 3 dB more
  signal, with exactly the rules of v27 (2 clean minutes to step up, two bad checks to step down, blocking of steps
  it had to leave, the safety nets). A switch to or from QPSK is a flowgraph restart like any other.
- **Two steps of the same speed:** QPSK at a rate is as fast as BPSK at twice that rate and needs about the same
  signal. If your list has both (e.g. `96000` and `48000q`), only the BPSK one is used – it is the chain that has
  been proven on your SDRs. QPSK is the way up **beyond 768 kS/s BPSK**, or the choice for a narrow channel:
  `--rates 48000,48000q,96000q,192000q` climbs with half the bandwidth of the BPSK ladder.
- Recommended start: the BPSK rates that passed v26's link test, plus `768000q` once QPSK has passed v28's link test.
- Everything you see and every log line is as in v27, with the mode in the text (`768 kS/s QPSK`); the flowgraph
  copies are called `tranceiver_station_<name>_<rate>b.py` / `..._<rate>q.py` (in the zip: `flowgraph_used_768000q.py`).
- Messages between the hub and the nodes changed (the mode is coded in 4 bits instead of 3), so **v29 does not work
  together with v27 or v28** – the red `[Version]` line says so.

### Also new in v29

- The launcher no longer hides an error while it reads the app's or the flowgraph's output: the first three are written
  to `station.log` as `INTERNAL: ...` (and counted in `summary.txt`). Found that way during the tests: a bug in this
  version's own switch handling that would have made it follow only the first switch – fixed before delivery.

### Test plan for v29 (after v27 and v28 work)

1. **BPSK ladder, as in v27**, now with v29 on every PC: `--adaptive-rate --rates 48000,96000,192000` – it must behave
   as v27 did.
2. **Add a QPSK step on top**: the BPSK rates that passed v26's link test, plus the fastest of them again with a `q`,
   e.g. `--rates 48000,96000,192000,192000q` if 192k was the fastest BPSK rate that passed, or
   `--rates 48000,96000,192000,384000,768000,768000q`. QPSK at 192k is as fast as BPSK at 384k with half the
   bandwidth and half the CPU: it can work where 384k BPSK did not because of the PC or the bandwidth – not where
   the signal was too weak. Watch the status line reach the QPSK step, or step back if QPSK does not hold there.
3. **A narrow ladder**: `--rates 48000,48000q,96000q,192000q` – climbs in QPSK with half the bandwidth.

### Simulated results (2026-10-12)

Build f31ebc.
- Ladder BPSK 48 → 768 + QPSK 768, strong links: five steps up in about 11 minutes, ending at 768 kS/s QPSK (251
  kbit/s); all 90 chat messages and a 200 KB file sent during the climb delivered, nobody offline.
- Node C 20 dB weaker than the others (enough for 768k BPSK, not for 768k QPSK): QPSK tried, left within about a
  minute, blocked, tried once more 10 minutes later; the network stays at 768 kS/s BPSK; all 188 messages delivered.
- Narrow ladder 48 → 48q → 96q → 192q: climbs to 192 kS/s QPSK.
- Real apps against the emulator, switching BPSK 48 → BPSK 96 → QPSK 96 (flowgraph restarts and ZeroMQ reconnects
  included): all messages and a picture delivered, nobody offline.
- The launcher: copies for a mixed ladder (BPSK 48–768 + QPSK 768) from your real `tranceiver.py`, each with the
  right modulation; switching between BPSK and QPSK copies on the app's request.
- Everything from v24–v28 passes unchanged, with BPSK and with QPSK.

---

## New in v28 (2026-10-12): `--modulation qpsk`

```
hub PC:     python run_station.py hub --modulation qpsk --samp-rate 96000
node PCs:   python run_station.py node --node A --modulation qpsk --samp-rate 96000
```

| Rate | BPSK payload | QPSK payload | Signal width (both) |
|---|---|---|---|
| 48 kS/s | 7.8 kbit/s | 15.7 kbit/s | 16 kHz |
| 96 kS/s | 15.7 kbit/s | 31.3 kbit/s | 32 kHz |
| 192 kS/s | 31.3 kbit/s | 62.7 kbit/s | 65 kHz |
| 384 kS/s | 62.7 kbit/s | 125 kbit/s | 130 kHz |
| 768 kS/s | 125 kbit/s | **251 kbit/s** | 259 kHz |

QPSK at a rate needs about the same signal as BPSK at twice that rate (both 3 dB more than BPSK at the rate), but
uses half the bandwidth and half the CPU. And at 768 kS/s it is the only way to go faster.

### What the launcher changes for QPSK (each change is listed in `station.log`)

It does what GNU Radio's own modulator/demodulator pair (`generic_mod` / `generic_demod`) does for differential
QPSK. This was checked against the GNU Radio 3.10.12 source and a bit-for-bit model of these blocks:
- the constellation (it feeds both the modulator and the decoder): BPSK → GNU Radio's *DQPSK* constellation. Its
  points are in phase order and the bits are Gray-coded before the differential encoder, so the receiver's
  four-fold phase ambiguity cancels out, just as BPSK's two-fold one does today;
- the symbol sync keeps Mueller & Muller (the one that works), with a QPSK slicer: with four points it even works at
  any carrier phase;
- Costas loop order 2 → 4; differential decoder 2 → 4; symbol map `[0,1]` → `[0, 1, 3, 2]`;
- a new block that splits every symbol into its two bits, between the symbol map and the access-code correlator.

Everything else stays as it is: frame format, CRC, filters, gains, rates. The launcher refuses to start if the
flowgraph does not look exactly as expected.

**The preamble changes too.** The filler frames before and after every burst were `0x55` bytes. With differential
QPSK that becomes one pure tone, which would pull the receiver's frequency lock off during every preamble. With QPSK
they are fixed pseudo-random bytes instead (a flat spectrum; checked: nothing in them looks like the access code).

### Test plan for v28 (after v26/v27 work with BPSK)

1. **Link test with QPSK**, one node at a time, as in section 0a, at the rates that passed with BPSK:
   ```
   hub PC:     python run_station.py hub --test --node A --modulation qpsk --samp-rate 48000 --frame-stats -- --count 20
   node A PC:  python run_station.py node --node A --test --modulation qpsk --samp-rate 48000 --frame-stats
   ```
   Compare the `RESULT` line and the frame statistics with the BPSK test at the same rate. Expect QPSK to work
   wherever BPSK works at twice the rate.
2. **Normal use with QPSK** at the highest rate that passed for every node: chat, a picture, a file, as in section
   1a. Check the status lines: `Hub online (96 kS/s QPSK)`.
3. *(Optional)* `--adaptive-rate` with `--modulation qpsk` on every PC, as in the v27 test plan.

If QPSK fails where BPSK works, upload the zips: `flowgraph.log` (frame statistics: detected vs passed CRC) and the
constellation plot (a screenshot of the flowgraph window: four clouds for QPSK) tell what goes wrong.

### Simulated results (2026-10-12)

Build 55e76e.
- **Bit-exact model** of the GNU Radio blocks involved (ported from the 3.10.12 source): with QPSK every bit comes
  out right at any carrier phase (also 90°, 180°, 270° – the ambiguity the differential code removes) and with a
  frequency offset, through a Costas loop modelled on GNU Radio's. Bit errors at 12 dB signal-to-noise: QPSK
  1.5·10⁻⁴, close to BPSK at 9 dB (1.1·10⁻⁴): QPSK needs about 3 dB more, as expected.
- **The launcher's QPSK copies** of your real `tranceiver.py` (with stand-in GNU Radio modules), at every rate, also
  with `--auto-gain`, `--frame-stats` and `--adaptive-rate`: every block gets the expected arguments and the blocks
  are connected as intended (map → 2-bit unpacker → correlator). BPSK copies unchanged.
- **netsim with QPSK**: the whole suite, files at 192k, load at 768k, the adaptive-rate scenarios – all pass. The
  largest file (2.9 MB) at 768k QPSK in 250 s (BPSK: 329 s); 1 MB at 48k QPSK in 11 minutes (BPSK: 25). A node
  13.5 dB weaker: the network settles at 96k QPSK (as fast as 192k BPSK, half the bandwidth).
- **Real apps against the emulator** with QPSK at 48k and 192k, with `--auto-gain`, and with adaptive rate: all pass.
  Everything passes unchanged with BPSK.

**Not yet run on your SDRs.** The simulations model air time and loss, not the radio waveform. The waveform side
is covered by the bit-exact model and the checked flowgraph patches. On the hardware, it is the link test that decides.

---

## New in v27 (2026-10-12): `--adaptive-rate`

```
hub PC:     python run_station.py hub --adaptive-rate --rates 48000,96000,192000
node PCs:   python run_station.py node --node A --adaptive-rate --rates 48000,96000,192000
```
- **The same `--rates` on every PC**, and only rates that passed the v26 link test (section 0a). Add higher rates
  once these work. The network starts at the lowest rate in the list (or at `--samp-rate`, if given).
- `--auto-gain` (hub) and the other options work as before and can be combined with it.
- Every time the rate changes, each station's flowgraph is stopped and started again at the new rate (the launcher
  prepares and checks a copy for every rate when it starts). Its plot window therefore closes and opens again.

### How the hub decides

Every 10 s the hub works out for each node, from what it already exchanges with it:
- **uplink frame loss** – every reply now says how many frames the node sent; the hub counts what arrived;
- **downlink frame loss** – every node counts the poll copies it hears (each poll is sent twice) and reports it;
- **reply rate** – the share of polls the node answered.

| | When |
|---|---|
| **One step up** | every node present had less than 1 % loss both ways and answered at least 95 % of its polls for the last 2 minutes (at least 60 frames measured); the previous switch was at least 2 minutes ago; the new rate was not left recently |
| **One step down** | a node has more than 5 % loss (at least 3 frames) or answers fewer than 80 % of its polls in two checks in a row (10 s apart) – or fewer than 50 % in one check |
| **Back at once** | a node is lost within about a minute after a step up |
| **Not again for a while** | a rate the network had to leave: 10 minutes, then 20, 40, up to 1 hour |

### How a switch happens (about 10 s without traffic)

1. The hub announces the new rate in its polls. Every node that can follow confirms it in its replies.
2. When every node present has confirmed (after 4 s at the earliest), the hub sends a "go" three times and stops
   polling for a second.
3. Every station switches: the app closes its connections to the flowgraph and asks the launcher for the flowgraph
   at the new rate; the launcher stops the old one and starts the new one (`station.log`: `RATE-SWITCH ...`).
4. The hub gives the nodes 15 s before an unanswered poll counts, so nobody is shown offline. Chats, pictures and
   files that were under way simply continue (they are kept and resent where needed).

If a node does not confirm a step **up** (for example it was started without `--adaptive-rate`), the hub cancels
it (orange `[Rate]` line naming the node) and does not try again for 2 minutes, then 4, 8, ... A step **down** goes
ahead anyway – the node with the bad link may well be the one that cannot confirm.

### Safety nets

- A node that heard the announcement but missed the "go" follows on its own after 6 s of silence.
- A node that hears nothing for 20 s looks for the hub at the other rates (9 s each; first the announced rate, then
  the previous one, then the lowest). This is also how nodes find a **restarted hub** (it starts at the lowest rate
  again; about a minute) and how a **restarted node** finds the network.
- A hub that hears no node at all for 25 s after a switch goes back to the previous rate, then to the lowest.
- Stations at different rates cannot hear each other at all, so all of this only needs the polls – no extra traffic.

### What you see

- The status line shows the rate: `48 kS/s | Online: ...   |   rate 48 kS/s adaptive` at the hub,
  `Hub online (48 kS/s)` at the nodes; during a switch `SWITCHING to ...`; while a node searches
  `Hub not heard - looking for it at ...`.
- A blue `[Rate]` line in every chat window for each switch, with the reason; orange for a cancelled switch or a
  search.

### Logging (what to upload: the `logs\diag_*.zip` of every PC, as always)

- `protocol.log`: `RATE-STATS` every 10 s at the hub – the numbers behind every decision; `RATE-ANNOUNCE`,
  `RATE-GO`, `RATE-CANCEL`, `RATE-SWITCH` (with the time the new flowgraph needed), `RATE-SCAN`, `blocked for`, and
  `RATE-REQUEST` (the app closing and reopening its flowgraph connections).
- `station.log`: `RATE-SWITCH ... stopping the flowgraph` / `... started (x s after the request)`.
- `summary.txt`: counts of switches, cancels and searches, every rate event, the last `RATE-STATS` lines.
- `flowgraph_used_<rate>.py`: the copy for every rate; `sysinfo.txt`: `adaptive rate ON, rates ...`.

### Also new in v27 (with or without `--adaptive-rate`)

- **`--auto-gain`:** after a node's reply, the hub now waits for the second copy of that reply's END frame before it
  sets the gain for the next node. Before, the gain change often destroyed that copy (in the simulations about 100
  lost frames per run; now none). Nothing changes without `--auto-gain`.
- **Restarting a flowgraph on Windows:** ZeroMQ binds its ports exclusively there, and a port whose connection was
  closed from the flowgraph's side can stay blocked for minutes. Before a rate switch the app therefore closes its
  connections first. If a port is blocked anyway (e.g. after a crash), `station.log` says
  `the flowgraph could not open its network port` and the launcher keeps trying.

### Test plan for v27 (after v26 works at fixed rates)

1. **Know your rates.** v26 section 0a: which rates pass the link test for every node.
2. **Two rates.** All stations with `--adaptive-rate --rates 48000,96000`. Chat now and then. After about 2
   minutes the hub announces 96 kS/s and every station switches within about 10 s; chat continues. All status
   lines show 96 kS/s.
3. **More rates.** The same with every rate that passed step 1, e.g. `--rates 48000,96000,192000,384000`. Send a
   ~300 KB file while the network climbs: it must arrive (check `received_files`).
4. **A link gets bad.** Move one node much further away (or start it with `--tx-atten 30`): within about 30 s the
   hub steps down, naming that node. Bring it back: after the 10 minutes block the hub tries the higher rate again.
5. **Restarts.** At a higher rate, close and restart the hub's launcher: the nodes find it again (about a minute).
   Then restart one node's launcher: it finds the network.
6. *(Optional)* Start one node without `--adaptive-rate`: the hub reports the cancelled switch and stays at the
   lowest rate.

Upload the zips from every PC after each step that does not do what is described.

### Simulated results (netsim / emulator, 2026-10-12, build 6e8455)

- Strong links: 48 → 96 → 192 → 384 → 768 kS/s in about 10 minutes, only steps up, nobody offline, all 77 chat
  messages delivered (median 0.7 s, slowest 10 s, during a switch), a 150 KB file sent before the climb arrived
  intact across the switches.
- Node C 13.5 dB weaker than the others: the network climbs to 192k, tries 384k, comes back to 192k about a
  minute later and blocks 384k for 10 minutes; all 188 messages delivered, C never offline.
- B misses the "go": it follows 5 s after the hub, never offline. Hub restart at 192k: the nodes found it at 48k
  in 49 s. Node restart: it found the network at 192k in 58 s. One node without `--adaptive-rate`: no switch,
  two cancels in 10 minutes. With `--auto-gain` (nodes 20 dB apart): climbs to 768k, automatic gain stays ON.
- Real apps against the emulator (the ZeroMQ close/reopen and the flowgraph restarts included): 48 → 96 →
  192 kS/s, all 36 chat messages and a picture sent at 96k delivered, nobody offline.
- The launcher: copies for all five rates built from your real `tranceiver.py` with stand-in GNU Radio modules,
  every block got the expected values; switches between them on request (also with `--auto-gain`).
- Everything from v24–v26 passes unchanged (netsim at 48/192/768k, the largest file at 768k, real-time app tests at
  48/192k, all automatic-gain scenarios – now without the lost END copies).

**Not yet run on your SDRs.** The thresholds (1 % / 5 % loss, 2 minutes) are first guesses; the `RATE-STATS` lines
in the logs will show how your links behave, and they can be adjusted.

---

## 0. New in v26 (2026-10-12): `--samp-rate`

```
python run_station.py hub --samp-rate 192000            (hub PC)
python run_station.py node --node A --samp-rate 192000  (every node PC: the same number)
```

| `--samp-rate` | Payload rate | Frame | 1 MB file (one hop, quiet network) | Signal width | Noise margin vs 48k |
|---|---|---|---|---|---|
| 48000 (default, as tested) | 7.8 kbit/s | 48 ms | ~25 min | 16 kHz | – |
| 96000 | 15.7 kbit/s | 24 ms | ~13 min | 32 kHz | −3 dB |
| 192000 | 31.3 kbit/s | 12 ms | ~6.5 min | 65 kHz | −6 dB |
| 384000 | 62.7 kbit/s | 6 ms | ~3.5 min | 130 kHz | −9 dB |
| 768000 | 125 kbit/s | 3 ms | ~1.6 min | 259 kHz | −12 dB |

"Noise margin": each doubling spreads the same transmit power over twice the bandwidth, so the signal-to-noise
ratio per bit drops by 3 dB. Close together (a few metres) that rarely matters; across rooms it decides which rate
works. Chat gets only a little faster (it waits for its turn in the polling, not for air time); files get most of
the gain (simulated: 960 KB node→node in 142 s at 768k with other traffic; the largest file, 2.9 MB, in 330 s).

**What the launcher changes in its copy of the flowgraph** (each change is listed in `station.log`, and the run
stops with an error rather than start a flowgraph it could not change):
- `samp_rate` (the receive resampler, the AGC, FLL, symbol sync and Costas loop all follow it by themselves);
- the transmit resampler: interpolation 16 → 768000 / rate (it was a fixed number);
- the transmit low-pass filter: 20 kHz / 2 kHz transition → scaled with the rate (fixed numbers before; at 192k
  it would have cut the signal);
- the Pluto TX bandwidth: 200 kHz → 1.6 × the signal width when that is more (384k: 210 kHz, 768k: 420 kHz).

It then starts the app with the flowgraph's real rate, symbol rate and buffer sizes, so app and flowgraph always
agree. (This also protects you if someone changes `samp_rate` in GRC.) Checked against your real
`tranceiver.py` for every rate with stand-in GNU Radio modules: every block gets the expected values.

**Other options** (same on all PCs):
- `--tx-buffer 16384`: a smaller Pluto TX buffer. The end of every burst needs filler frames to push the last
  frames out of this buffer; at 768k the default 32768 samples cost 17 frames (51 ms) per burst, 16384 halves it.
  Try it at 384k and 768k, with the link test.
- `--rx-buffer 16384`: a smaller RX buffer, i.e. less delay before received frames reach the app.
- `--frame-stats`: the flowgraph prints every 10 s how many frames it detected and how many passed the CRC
  (`flowgraph.log`, and in `summary.txt`). Frames that are detected but fail the CRC were damaged on the air: the
  clearest sign that a rate is too fast for a link.

**New logging:** `cpu.log` (CPU of the flowgraph and the app every 10 s; once a minute also in `station.log`;
100 % = one core, GNU Radio uses several), the flowgraph changes in `station.log`, the rate in every status line
(`Hub online (192 kS/s)` / `192 kS/s | Online: ...`), `RESULT` lines from the link test, frame statistics.

## 0a. Finding the fastest rate your links carry (do this before using a new rate)

For each node, one at a time, at one rate at a time, starting at 96000:
```
hub PC:     python run_station.py hub --test --node A --samp-rate 96000 --frame-stats -- --count 20
node A PC:  python run_station.py node --node A --test --samp-rate 96000 --frame-stats
```
After ~45 s the hub prints a summary ending in
`RESULT rate 96 kS/s | answered 20/20 | downlink loss 0.5 % | uplink loss 1.0 % | 20 probes / 20 replies per burst`.
Close both windows (the zips are written as usual) and note the line. A rate is good for a node when:
- all bursts were answered;
- downlink and uplink loss are both below about 2 %;
- the frame statistics in both `summary.txt` files show few CRC failures (below about 2 % while the test runs);
- `station.log` shows no `Unable to refill/push buffer`, and the flowgraph CPU in `cpu.log` stays well below the
  number of cores × 100 %.

Go up one rate at a time (96k → 192k → 384k → 768k) until a node fails, then repeat for the next node. The
network's rate is the highest rate that **every** node passed (the far node decides). Then run normally with it:
```
python run_station.py hub --samp-rate <rate>           (add --auto-gain if you use it)
python run_station.py node --node A --samp-rate <rate>
```
and repeat the v25 tests (section 1a), now with bigger files. If anything is worse than at 48k, go back one rate.
Upload the zips of every test either way: they hold the measurements for v27's automatic rate choice.

## 1. New in v25 (2026-10-12): files and priorities

### Sending files: zip, video, documents, anything

| Button | What it sends |
|---|---|
| **Send** | Text. Tick **Urgent** first to send it ahead of everything else (shown red, the receiver's window flashes) |
| **📎 Attach** | A picture: scaled to 640 px and shown in the chat (as before). A sound: played on arrival (as before). **Anything else is now sent as a file** (before: "Could not read that image") |
| **📁 File** | Any file exactly as it is: zip, video, PDF, a picture in full quality |
| **✖ Cancel my transfers** | Appears while you are sending something long. Stops your files, pictures and sounds; the receiver is told |

- The receiver saves the file in **`received_files`** inside the version folder, as
  `<date>_<time>_from_<sender>_<name>`, and the chat shows **open** and **folder** links. The file's SHA-256 is
  checked; a damaged file would be saved as `….CORRUPT` with a red note (this should never happen).
- Text-like files (logs, CSV, source code) are compressed automatically (LZMA), often to a tenth. Zip, video,
  JPEG are not compressible and go as they are.
- **Limit: 2.9 MB per file after compression** (65,520 chunks of 47 bytes: the protocol's session size). For more,
  split it into parts (e.g. a multi-part zip).
- **How long it takes.** The app tells you before it sends and asks first if it will take more than a minute:

| File (after compression) | 48 kS/s (now) | 192 kS/s | 768 kS/s |
|---|---|---|---|
| 50 KB (a photo in full quality) | ~1.3 min | ~20 s | ~5 s |
| 300 KB | ~8 min | ~2 min | ~30 s |
| 1 MB | ~25 min | ~6.5 min | ~1.6 min |
| 2.9 MB (the limit) | ~75 min | ~19 min | ~5 min |

  Faster sample rates come in v26. These times assume the network is otherwise quiet; other transfers share the
  air time (see priorities).
- Chat keeps working during a file transfer: chat messages always go first.
- Cancel works until the receiver has the file. A node→node file can be cancelled even when the hub already has
  all of it and is still forwarding it.

### Priority-based message handling

Every message has a class, carried in its session id, so every hop handles it the same way. The hub can do this
even for end-to-end encrypted messages that it cannot read:

| Class | What | How it is treated |
|---|---|---|
| control | key exchange, receipts, acknowledgements | first, always |
| urgent | anything you send with **Urgent** ticked | before all other messages; the hub polls that node first |
| text | chat | before pictures, sounds and files |
| audio | sound messages | 4× the share of a file |
| image | pictures | 2× the share of a file |
| file | files | always keeps moving, never starved |

- **Short messages** (up to 12 frames queued, e.g. any chat line) go out strictly by class, then by age.
- **Long transfers share** what is left by weighted round-robin: when a picture and a file go out together, the
  picture gets two thirds of the air time and the file one third. Simulated: a picture started 20 s *after* a
  file to the same node arrived first, 75 s before the file.
- **The uplink, too.** Each node reports its most important waiting class to the hub. A node with an urgent message
  is polled before all others. Among nodes with long transfers, one with a voice message or picture gets its turn
  earlier and for longer than one that only has files.

### Under the hood (for reading the logs)

- **Large-file ARQ (SNACK).** The receiver now reports what is missing either as a bitmap (344 chunks per frame) or
  as a list of missing chunks, whichever covers more. A 2.9 MB file that misses only a few chunks needs one status
  frame instead of 191, and the hub always grants enough room for the status. In v24, at 48 kS/s, a status that did
  not fit into one reply (over ~18,000 chunks, 0.8 MB) made the sender resend everything beyond that point. Simulated,
  1 MB node→node at 48 kS/s and 3 % loss: 24 min in v25, 31 min in v24.
- A receiver of a long transfer (≥ 1000 chunks) may be away for up to 120 s (was 25 s) before the transfer fails.
- Protocol v3: priority class in bits 28–30 of every session id; END byte 41 = best waiting class, 42 = best class
  of a long transfer, 43 bit 0 = urgent waiting; new ARQ frames SNACK (7) and CANCEL (8).

### More logging

`protocol.log` on every station now has:

| Line | Meaning |
|---|---|
| `TX-NEW <sid> <class> A->B via E: N chunks (file) 'name'` | a transfer starts on this hop |
| `TX-PROG` / `RX-PROG` | every 30 s for transfers over 200 chunks: %, round, queue, missing per receiver |
| `TX-END <sid> ... ok=B failed=- , N chunks, M frames sent (x% extra), R rounds, T s, B/s` | a transfer finished |
| `RX-NEW`, `RX-DONE ... in T s, B/s` | the same for incoming transfers |
| `DELIVER file from A: N bytes` | handed to the app |
| `FILE-PACKED`, `FILE-SAVED '<name>' ... sha256 ... OK -> <path>` | file prepared at the sender / saved at the receiver |
| `TX-CANCEL`, `RX-CANCEL` | cancelled, and how far it had got |
| `RX-IDLE-DROP`, `TX-TIMEOUT`, `TX ... offline for N s - giving up` | why a transfer failed |
| HEALTH: `queued txt=a/b img=c/d fil=e/f` | frames queued / sessions per class; the hub also shows `uplink pending A:frames/urgent/class` |

`summary.txt` counts transfers started, failed, cancelled, dropped and files saved, and lists the transfer lines
(control traffic left out). `station.log` starts with the flowgraph's samp_rate, TX resampler, TX bandwidth and md5.

## 1a. Test plan for v25 (after v24 works)

Same set-up and commands as for v24 (section 5), from this folder on every PC:
```
hub PC:     python run_station.py hub            (or hub --auto-gain if that worked in v24)
node PCs:   python run_station.py node --node A  (B, C, D likewise)
```
1. **Baseline.** Chat in all directions, as in v24. The status line must show the same `build` on all PCs.
2. **Urgent.** Tick Urgent on node A, send to B: B shows it red with `[URGENT]`, its window flashes.
3. **Small file.** From A to B with **📁 File**: a zip of about 50 KB (~1.5 min). B: click **open**; the file must
   open normally. Then a text or log file of a few hundred KB with **📎 Attach**: it should be compressed and quick.
4. **Chat during a file.** A sends a ~300 KB file to B (~8 min). Meanwhile chat between all stations, and send a
   picture from C to B: the chat must stay quick and the picture must arrive before the file.
5. **Two files at once.** A → B and the hub → C at the same time, plus chat.
6. **Cancel.** Start a ~300 KB file, wait until B shows its progress, then **✖ Cancel my transfers** on the sender.
   Both sides must say so, and nothing is saved at B.
7. **A video.** A short clip of ~1 MB (~25 min), if the time allows.

Close the apps normally at the end and upload the `logs\diag_*.zip` from every PC. The received files are in each
PC's `received_files` folder; you need not upload them.

## 1b. New in v24 (2026-10-10)

**Automatic receive gain at the hub (opt-in: `run_station.py hub --auto-gain`).** The hub always knows which
node answers next, because it sent the poll. With `--auto-gain` it sets its own RX gain *for that node* just
before the reply arrives, instead of letting the Pluto AGC react after the burst has started (that is what
lost node A on 2026-10-08). It learns each node's level from that node's replies. It checks itself at start-up,
and if anything about it does not work, the hub goes back to the Pluto's own AGC, exactly as without
`--auto-gain`. You do not need to regenerate the flowgraph: the launcher adds the small pieces it needs.
See section 3b.

**Diagnostics for every station.** Each zip now also has a one-page `summary.txt`, the PC's software versions,
the SDR's own report (`iio_info`), the network settings, the exact flowgraph file that ran, and the received
signal level every 10 s. See "What is in the zip" in section 3a.

**The protocol now copes with what went wrong on 2026-10-08, automatically:**
- A node whose replies are missed gets a longer lead-in (up to 10 filler frames). If that is not enough, the
  hub keeps the uplink quiet for up to 3 s before polling it.
- A node that just dropped out is re-probed every 2 s for a minute, so it comes back quickly.
- Replies that arrive after the hub stopped waiting widen that node's reply window (orange message; no
  `--slack` needed).
- Every 30 s the hub compares the nodes' reply rates. If one node is much worse than another, it says so in
  plain words (near-far, weak link) and what to do.
- Hub and nodes exchange a build ID. A PC with a different `sdr_link.py` gets a red `[Version]` warning.
- `run_station.py` checks before starting: the right Python (GNU Radio, PyQt5, zmq, cryptography), the files
  it needs, and the SDR answering ping.
- After an SDR stream error (`Unable to refill buffer`, the IIO 10054 reset), GNU Radio stops streaming
  while its window stays open: the frozen plots of 2026-10-08. The launcher now ends such a flowgraph after
  8 s and starts it again. Before, it only restarted flowgraphs that had exited.
- Every flowgraph now also reports its received signal level (mean power every 5 ms, on local port 5557). The
  app uses it as a heartbeat. If the samples stop for 12 s while the window is still open (a silent freeze),
  the app says so in red and the launcher restarts the flowgraph. When nothing is decoded but samples do
  arrive, the alarm now says "the other side is not transmitting / out of range", not "flowgraph crashed".
- Clicking into a console window on Windows (QuickEdit) pauses its output. That could have stalled the
  flowgraph behind the launcher. The launcher now switches QuickEdit off and never waits for its console.
- If the hub app restarts while it still holds a message for another node, that message's sender gets an
  orange warning to send it again, instead of waiting for a ✓✓ that will never come.

## 2. Background: why the hub froze and relays were unreliable

Under emulation, the original code reproduced both symptoms: two nodes → 1,957 uplink collisions and no peer messages delivered; one node → the hub's transmit backlog stuck at the 60 s cap I set. Whether your real freeze was the blocking ZMQ send, the thread race, or both, I can't tell from here.

1. **Python assumed frames took 1.5–2 ms on air. They take 48 ms.** Each 60-byte frame becomes 72 bytes on air (4-byte access code, 2×16-bit length, 60-byte payload, 4-byte CRC). At 48 kS/s with sps 4 that's 12 kbaud BPSK, so 576 symbols = **48 ms**. `TX_DELAY = 0.0015` meant the hub pushed data ~30× faster than the radio could send it. The surplus silently queued in the PUSH socket (2000 messages), the flowgraph's PULL socket (1000) and the GNU Radio buffers, which adds up to minutes of airtime. Every poll and ACK went out minutes late. When the queues filled, `tx_socket.send()` blocked the routing thread forever. **That is the freeze.** In emulation of the original code, the hub's TX backlog climbed to 60 s within about 75 s, even with one node.
2. **The hub's poll wait (0.35 s) was shorter than a poll round trip (~0.5–0.6 s).** So the hub nearly always polled the next node while the previous one was still answering. **One node has nobody to collide with, which is why that case worked.** With two nodes, the emulator counted 1,957 destroyed frames in 200 s, and no peer-to-peer message arrived. A node with data could also send up to 500 frames (24 s) after a single poll.
3. **Each poll was sent twice and nodes answered both copies.** That doubled uplink traffic and produced a second burst that collided with the next node.
4. **Any node's idle reply, and any received chunk, ended the hub's current wait.** Late replies from earlier polls made the hub poll faster and faster, which fed problem 1.
5. **A thread race could kill a TX thread.** The GUI thread deleted `tx_sessions[sid]` on an ACK while the TX thread was building frames from it. The resulting `KeyError` ended the thread silently, and that node never transmitted again.
6. **The RX loop busy-spun at 100% CPU** whenever 1–59 leftover bytes sat in its buffer, which happened after every preamble frame.
7. **Relays were end-to-end per frame, with fragile ARQ:**
   - B's NACKs had to travel B→hub→A.
   - The poller favoured whoever was last *sent* data, so it polled B and starved A.
   - The absent nodes C and D cost a full timeout every round.
   - The `missing` list only ever grew, so every timeout resent the whole file.
   - NACKs reset the retry counter, so retries were effectively unbounded.
   - Receivers NACKed dead sessions forever.
8. **Flowgraph:** the receiver's Mueller & Muller timing detector ran before the Costas loop with no matched filter. Its gain goes to zero as the residual carrier phase drifts through 90°, which loses timing lock mid-burst. The Pluto source also tagged every buffer with a stray `packet_len`.

## 2a. What the design does

**Airtime pacing.** Python models when each pushed frame will actually leave the antenna and never runs more than ~0.3 s ahead. The ZMQ and GR queues stay empty, so every poll leaves within 0.3 s. The send is non-blocking and can never freeze the thread.

**Deterministic uplink (FDD star).**
- The downlink is one stream that the hub owns.
- A node transmits **only** after a POLL addressed to it, sends **at most the grant** in the poll (counted in frames), and closes with an END frame that echoes the poll's sequence number. Duplicate poll copies are ignored.
- The hub polls the next node only after that END arrives, or after the worst-case window for the grant expires.
- **Two nodes are never on the uplink at once.** That held in every simulation: 1–8 nodes, up to 10% frame loss, extra unmodelled latency, and Python stalls of up to 0.4 s.

**Scheduler.**
- Short traffic goes first: chat, ACKs, key exchange, and status replies for downlink sessions. Bulk senders share a rotation that targets about 7 s.
- Idle nodes still get a short poll every ≥4 s, capped at 25% of the uplink, so a new chat message never waits for an image to finish.
- Absent nodes are probed every 8 s when the network is quiet, and at least every 30 s when it's busy.
- Each node's END reports its pending and urgent queue sizes.

**Hop-by-hop selective-repeat ARQ.**
- The sender sends a round, then pulls status: the hub asks inside POLLs, and a node lists waiting sessions in its END.
- The receiver answers ACK, UNKNOWN, or NACK bitmaps covering 344 chunks per frame.
- A session ends only on an explicit ACK, so any lost control frame heals itself. There are no wall-clock ARQ guesses.

**Relay.**
- The hub ACKs the uplink hop itself and forwards each chunk as soon as it arrives (cut-through), so both hops overlap.
- When the destination ACKs, the sender gets a receipt: ✓ means "hub has it", ✓✓ means "delivered to B", ✗ means "B unreachable".
- Broadcasts are tracked per receiver, so you see "delivered to n of m".

**One engine thread owns all protocol state.** The GUI only posts commands and receives Qt signals, so the race in problem 5 can't happen.

**Crypto: the same scheme, made robust.**
- **Unchanged:** RSA-OAEP handshake with the hub; peer-to-peer Fernet keys.
- **Smaller:** Fernet tokens are sent as raw bytes (−25% airtime) and public keys as DER (7 chunks instead of 10).
- **Restarts:** a hub or node restart is detected through a boot "epoch" carried in POLL and END frames, which triggers re-authentication.
- **No lost messages after a peer restarts:** a peer that can't decrypt asks the sender to re-key and resend exactly those messages, matched by token hash.
- **Conflicts:** if both peers request a key at once, the lower node ID generates it.

## 3. Running it

1. **Flowgraph** (`tranceiver23.grc`). TX and RX frequencies are parameters. Check their defaults: the
   `tranceiver.py` in your v23 folder defaults to the *node's* frequencies (TX 1.8 GHz, RX 3.4 GHz). Run it with
   `--tx-freq 3400000000 --rx-freq 1800000000` on the hub and `--tx-freq 1800000000 --rx-freq 3400000000` on the
   nodes. `run_station.py` always passes both, so with the launcher you need not think about it.

   Start the flowgraph first.
2. **Hub PC:** `python hub.py`
3. **Each node PC:** `python file_whatsappRING3.py --node A` (or omit `--node` to get the dialog)
4. The bottom status line shows link state. On the hub it lists online nodes (`*` = authenticated) and who holds the uplink. On a node it shows hub online/authenticated, the uplink queue, and E2EE peers.

**All PCs must run the same `sdr_link.py`.** The hub warns if a node runs a different protocol version.

**Speed:** use `run_station.py ... --samp-rate <rate>` (section 0). It adapts the flowgraph copy and tells the app
the flowgraph's rate, symbol rate and buffer sizes. If you start the apps by hand instead, give them the same
values as the flowgraph (all PCs): `--samp-rate`, `--sps`, `--bps`, `--usrp-rate`, `--tx-buffer`, `--rx-buffer`.

**Debug log:** add `--log hub.log` (or `node.log`).

## 3a. Recommended: run each station with diagnostics (`run_station.py`)

The launcher uses the `tranceiver.py` in this folder (a copy of the one that worked; if it is missing, the one in
the `v23` folder next to it). Do not regenerate it. From this folder:

```
python run_station.py hub                    # hub PC
python run_station.py hub --auto-gain        # hub PC, with automatic per-node gain (section 3b)
python run_station.py node --node A          # node A's PC (B, C, D likewise)
```

The launcher:
- starts the flowgraph with the right frequencies for the role, so you don't edit the `.grc` on node PCs;
- starts the app;
- records the flowgraph console (IIO errors, crashes);
- pings the SDR every second;
- restarts the flowgraph automatically if it crashes.

When you close the app window it writes **`logs\diag_<station>_<time>.zip`**. Upload that zip from every PC.
The zip is also refreshed every 60 s, so it exists even if the window is killed.

**What is in the zip:**

| File | What it tells |
|---|---|
| `summary.txt` | Read this first: restarts, stream errors, offline events, gain and link messages, the last HEALTH lines |
| `station.log` | The launcher's own events: starts, restarts, ping losses, warnings |
| `protocol.log` | The app's detailed log: every poll and reply, gain decisions, a HEALTH line every 10 s with per-node counters and the received signal level |
| `flowgraph.log`, `app_console.log` | Everything the flowgraph and the app printed (IIO errors, tracebacks) |
| `ping.log` | The SDR's ping, every second |
| `sysinfo.txt`, `network.txt` | Python / GNU Radio / library versions, the builds of all files, the settings used, `ipconfig /all` |
| `sdr_info_start.txt`, `sdr_info_end.txt` | The SDR's own report (`iio_info`): firmware, gain mode and gains, rates. Taken before the flowgraph starts and after it stops |
| `flowgraph_used.py` | The exact flowgraph that ran (with the launcher's additions) |
| `protocol_crash.txt` | Normally empty. If the app crashes hard, or its protocol engine stops for 15 s, the stack of every thread is written here (and the hub/node window shows a red `[Internal]` line). The flowgraph prints the same kind of dump into `flowgraph.log` if it crashes |

**Reading a HEALTH line** (every 10 s in `protocol.log`, on every station):
- `zmq rx/tx ... B`: bytes from/to the flowgraph in the last 10 s. 0 rx for a long time means nothing was decoded.
- `level med/p90/max ... dBFS`: the received signal on this station's RX, before decoding. Bursts well above the
  median mean somebody is transmitting. `level NONE` means no samples at all: the flowgraph is not running.
- Hub, per node: polls, replies, missed, late, frames, lead-in, settle, extra slack, when last heard and, with
  `--auto-gain`, the gain and reply level for that node.
- Node: when the hub was last heard, authenticated or not, polls for us, replies, late polls, unanswered probes.
- `app cpu N% engine work max M ms`: the app's CPU use and its slowest round of work. More than about 50 ms
  means the PC is too busy.

Options:
- `--sdr-ip` if the SDR is not at 192.168.1.10.
- `--tx-freq` / `--rx-freq` to calibrate a node.
- App options go after `--`, for example `python run_station.py node --node A -- --slack 0.9`.

The apps also log on their own: each run writes `logs\<app>_<time>.log`, with a HEALTH line every 10 s, and raises a red alarm in the chat window if the flowgraph stops delivering data. The window status line shows `build xxxxxx`; it must be the same on every PC.

**Files per PC:**

| File | Where |
|---|---|
| `sdr_link.py`, `chat_ui.py`, `run_station.py`, `README.md` | Every PC (the same `sdr_link.py` everywhere: check `build xxxxxx`) |
| `tranceiver.py` | Every PC, in this folder (it is included). The same file everywhere: `station.log` shows its md5 |
| `hub.py` | Hub PC |
| `file_whatsappRING3.py` | Node PCs |

Simplest: copy the whole folder to every PC.
| `linktest.py` | Every PC, when you run link tests |

### Near-far / receiver gain tuning
Nodes at different distances arrive at the hub at very different levels. With the default automatic
gain (`fast_attack`), each burst from a strong, near node turns the hub's gain down, and the next reply
from a far node is then lost. That is what made node A drop on 2026-10-08.

Three ways to handle it, best first:
1. `--auto-gain` on the hub (section 3b): the hub picks the gain per node by itself.
2. A fixed manual gain that suits every node (below). Enough when the nodes' levels differ by less than
   ~20 dB, e.g. 0.5 m vs 1.5 m.
3. More `--tx-atten` on the nodes that are close to the hub.

**Finding a fixed gain.** The launcher can set `--rx-gain`, `--tx-atten`, `--agc-max-gain`, `--agc-rate` and
the gain mode. Your generated `tranceiver.py` has these as fixed numbers (RX gain 70, TX attenuation 5, AGC
rate 1e-4, AGC max gain 2), not as parameters, so the launcher writes the values you give into its working
copy and logs each change in `station.log`. Put the nodes where they will really be, then on the hub try for
example:

```
python run_station.py hub --test --node A --rx-gain-mode manual --rx-gain 40 --agc-max-gain 50 --agc-rate 1e-3 -- --count 20
python run_station.py node --node A --test          (on node A's PC, at the same time)
```

Repeat with `--node B` (and B's PC running its test), then with `--rx-gain` 30 / 50 / 60. Pick the gain at
which every node has low uplink loss. Then run normally with the same options:
`python run_station.py hub --rx-gain-mode manual --rx-gain <best> --agc-max-gain 50 --agc-rate 1e-3`.
If no single gain suits both the nearest and the farthest node, raise `--tx-atten` on the near node(s).

## 3b. Automatic receive gain at the hub (`--auto-gain`)

**What it does.** Only the polled node transmits in its slot. Before each poll the hub sets its RX gain
(manual mode) to the value it has learned for that node. After the slot it measures the reply's level and
updates that node's value, aiming at −10 dBFS (`--gain-target`). A node it has not heard yet is searched at
50 dB, then 70, 35 and 15 dB. The level is measured even when frames could not be decoded, so a clipped
or very weak node is found within a few polls.

**What it needs: nothing to install or regenerate.** The launcher runs `tranceiver_station_<name>.py`, a copy
of your generated flowgraph, written next to it:
- On every station it adds a signal-level output: mean power over 5 ms on local ZMQ port 5557. It only
  reads samples; the radio chain itself is unchanged.
- With `hub --auto-gain` it also adds a gain control on 127.0.0.1:18080 (XML-RPC). Through it the hub app
  can switch the Pluto's RX between its own AGC and manual gain, and set the gain, while the flowgraph runs.

The flowgraph starts in its own gain mode (the Pluto's `fast_attack` AGC). When the app reaches the gain
control and sees level data, it:
1. switches the RX to manual at 50 dB (or your `--rx-gain`);
2. runs a self-test: it holds the uplink quiet for about 3 s and measures the noise floor at 70 dB and at
   0 dB. If the noise does not move, the gain changes are not reaching the SDR. A burst on the uplink during
   the measurement makes it measure again;
3. then turns automatic gain ON.

**Whenever automatic gain cannot work, the hub goes back to the Pluto's AGC**, the same as without
`--auto-gain`. That covers a failed self-test, a lost gain control, missing level data, or an internal
error. If an addition fails to start, the flowgraph still runs normally and prints
`[run_station] WARNING ...`.

**How to run it.**
```
python run_station.py hub --auto-gain
python run_station.py node --node A            (nodes as usual)
```

**What you see.**
- `[Gain] Automatic receive gain is ON ... Self-test passed: the noise floor moved N dB ...`, a few seconds after
  the start.
- `[Gain] Node A: replies arrive at -6 dBFS with RX gain 35 dB; the hub now uses 31 dB for Node A.`, once per node.
- The status line shows each node's gain, e.g. `Online: A* 23 dB, B* 14 dB | auto gain ON`.
- The HEALTH lines in the protocol log show `gain=` and `level=` per node.

**Expect low gains.** Nodes a metre or two away are strong. For SDRs that close, the right gain is probably
somewhere around 10–30 dB, and the first polls at 50 dB will show up as clipped. The hub then walks the gain
down within a few polls, and BPSK usually still decodes while clipped.

**Built-in safety checks.**
- If the flowgraph cannot be reached, sends no level data, or fails the self-test, an orange
  `[Gain] Automatic receive gain is OFF: ...` names the reason. The hub then uses the SDR's own AGC.
- Short interruptions, such as a flowgraph restart after an IIO reset, are ridden out. The gain is applied
  again when the flowgraph is back.
- A single odd measurement is not trusted until a second one confirms it.
- If the level never rises above some value even when the gain goes up, the receiver is saturating there.
  The hub learns that full-scale level and aims 12 dB below it, with an orange message. This protects against
  a different sample scaling than expected.

**Not yet verified on your hardware.** Changing the Pluto's gain while it streams over Ethernet is standard
(it is what a GRC gain slider does), but it has not run on your setup yet. That is why it is opt-in. See the
checklist in section 5.

## 3c. Troubleshooting

| You see | Do this |
|---|---|
| `[Version] ... runs a different sdr_link.py` | Copy the same `sdr_link.py` to every PC. The `build` in the status lines must match |
| `[Gain] ... OFF: the flowgraph does not answer` | Start the hub with `run_station.py hub --auto-gain`, not GRC. Look for `[run_station] WARNING` in `flowgraph.log` |
| `[Gain] ... OFF: ... did not change the received level` | The gain changes do not reach the SDR. The hub runs on the Pluto's AGC; upload the zips |
| `[Radio] The flowgraph stopped delivering samples` | The flowgraph froze; the launcher restarts it. If it keeps happening, check the SDR's Ethernet link and power |
| `[Radio] Nothing decoded for N s, although the SDR delivers samples` | The other side is not transmitting, or out of range, or on another frequency |
| `[Link] Only N% of Node X's replies reach the hub` (auto gain off) | Near-far: use `--auto-gain`, or a fixed `--rx-gain-mode manual --rx-gain ...` |
| `[Link] ... although automatic gain is on` | Node X is too weak even at its gain: check its antenna, distance, frequency and `--tx-atten` |
| A far node fails at high gain although its level looks fine | Strong signals outside our channel can overload the receiver at high gain (mobile networks use 1805–1880 MHz, next to our 1.8 GHz uplink). Cap the gain with `-- --gain-max 55`, or move the far node closer |
| `[Radio] No data from the flowgraph` | The flowgraph crashed or froze: the launcher restarts it. Check the SDR's Ethernet |
| Station console: `the flowgraph failed N times in a row` | The SDR is unreachable: power, Ethernet cable, `ping 192.168.1.10` |
| Replies late (orange "the hub now waits N s longer") | Nothing; it adapts. If it happens constantly, close other heavy programs on that PC |
| Status line `Hub not heard (this node runs 192 kS/s ...)` while the hub runs | The PCs run different `--samp-rate`: use the same on all |
| `ERROR: cannot switch ... to --samp-rate` in the station console | The flowgraph is not the expected one (`station.log` says which). Use the `tranceiver.py` of this folder |
| At a higher rate: more `polls that timed out`, CRC failures in the frame statistics | That rate is too fast for this link (distance, antennas): go back one rate (section 0a) |
| `✗ ... is too large to send` | Over 2.9 MB after compression: split it into parts (multi-part zip) |
| A file transfer is slow | Expected at 48 kS/s: see the table in section 1. Other transfers share the air time; chat still goes first |
| `✗ A transfer from X stopped arriving ... and was dropped` | Nothing new for 150 s (sender offline or cancelled without the cancel arriving). Send it again |
| A received file shows `CHECKSUM WRONG` | Should never happen: upload the zips from both PCs (the file's sha256 is in `FILE-PACKED` / `FILE-SAVED`) |
| Anything else | Close the app, then upload the `logs\diag_*.zip` from every PC |

### Receiver timing recovery
Your original `digital_symbol_sync_xx_0_mm` (Mueller & Muller) is the active block; it was verified on hardware
on 2026-10-08. `digital_symbol_sync_xx_0` (polyphase matched filter + ML detector) is an untuned experiment that
failed on hardware - keep it disabled. Never enable both. The Pluto source `len_tag_key` is now empty.
Use `linktest.py` (hub <-> one node, no protocol) to measure loss and latency of the radio link itself.

## 4. Testing without radios

```
python radio_emulator.py --loss 0.02
python hub.py
python file_whatsappRING3.py --node A --tx tcp://127.0.0.1:6555 --rx tcp://127.0.0.1:6556
python file_whatsappRING3.py --node B --tx tcp://127.0.0.1:7555 --rx tcp://127.0.0.1:7556
```

To try the automatic gain without radios: `python radio_emulator.py --levels A:-62,B:-40` and
`python hub.py --auto-gain`. Node A is then 22 dB weaker than B at the hub. The emulator provides the
level output and the gain control the same way the launcher adds them to the real flowgraph.

`python netsim.py` runs the full test suite in seconds (needs only `cryptography`); `--suite files` the v25 file and priority tests, `--suite big` the largest-file tests. Options: `--nodes 4 --loss 0.1 --duration 600 --big 20000 --tx-extra 0.06 --rx-extra 0.04`.

### Results (48 kS/s, simulated)

- **Collisions:** zero uplink collisions in every run.
- **Delivery:** all messages delivered, with no duplicates and no sessions left hanging after an hour of mixed traffic.
- **Text latency at 5% loss (4 nodes, chat and images):** median 1.3 s, 90th percentile ~4 s.
- **Text latency at 10% loss with 20 KB images:** median ~3 s, 90th percentile ~10 s.
- **8 KB image A→B through the hub:** ~14 s, against 8.2 s of airtime per hop.
- **Automatic gain (v24), 2 nodes, 7 minutes of chat:** all messages delivered, no node offline. Tested with
  levels 12 dB apart, 35 dB apart, and with one node so strong that it clips at 50 dB. With 4 nodes 33 dB
  apart, 10% frame loss and images: 94/94 delivered. A node that suddenly drops by 18 dB, or jumps by 35 dB,
  is re-learned within a few polls. For comparison, one fixed gain with levels 35 dB apart: 81/82 delivered,
  median latency 3.4 s instead of 1.1 s.
- **v25 files and priorities** (`python netsim.py --suite files`, `--suite big`; 3 % loss):
  - 60 KB file A→B and 30 KB hub→C at the same time, a picture started 20 s later, chat throughout: everything
    intact (SHA-256 checked); the picture arrived ~75 s before the file; chat latency 0.4–6 s.
  - A file, a picture and a voice message, 15 KB each, uploaded by three nodes at once: voice after ~43 s,
    picture ~55 s, file ~71 s; chat from a fourth node 0.7–8 s.
  - The largest possible file (3,079,306 bytes = 65,520 chunks) node→node at 768 kS/s: intact after 334 s
    (197 s air time per hop); 1 MB node→hub at 48 kS/s: intact after 25 min (17 min air time).
  - Cancel by a node, by the hub, and after the hub already had the whole file: everything cleaned up on all
    stations, the receivers told, chat working afterwards.
  - All v24 tests give the same results; with 8 nodes chat latency is slightly lower than in v24
    (90th percentile 15 s instead of 20 s).
- **v26 rates** (the full suite, file tests with sizes scaled to the rate, 3 % loss): all pass at 48, 96, 192, 384
  and 768 kS/s. Chat latency in the load test: median 1.5 s at 48k, 0.5–0.7 s at 96k–768k. The real apps against the
  emulator in real time at 384k and 768k, with and without automatic gain: all pass, the app's CPU stays below 10 %.
  The link test against the emulator measures the emulated 2 % loss at every rate.
- **Robustness:**
  - nodes joining late;
  - a node restarting, including stale E2EE keys;
  - the hub restarting;
  - an absent destination, which gives a "✗ not delivered" receipt.

**Not yet run on your SDRs.** The latency margins assume typical Pluto/GNU Radio behaviour. If the hub log shows many `poll_miss` while nodes are clearly up, raise `react_max`, `tx_start_max` or `rx_lat_max` in `PhyParams`.

## 5. Checklist for the first run with the SDRs

**Before you start.** Copy this folder next to the `v23` folder on every PC. It contains the `tranceiver.py`
that worked. Open the radioconda prompt and `cd` into it. Run every command from that prompt. (These are the
v24 steps; run them in the v24 folder first. For v25 continue with section 1a, for v26 with section 0a.)

**Step 1: baseline, without automatic gain.** Place the nodes within about 0.5 m of the hub, which is the
setup that worked on 2026-10-08.
```
hub PC:     python run_station.py hub
node PCs:   python run_station.py node --node A      (and --node B)
```
Check:
- the station console shows the same `sdr_link.py build` on all PCs;
- the hub shows A and B online with `*`;
- chat works A→B, B→A, and with the hub.

If this step fails, upload the `logs\diag_*.zip` from every PC.

**Step 2: near-far, still without automatic gain.** Move node A to 1.5 m, as on 2026-10-08. A may still drop
out now and then, but the hub should bring it back within seconds. It may also show an orange `[Link]` advice
line. Note what you see.

**Step 3: automatic gain.** Close the hub window, then start it again with:
```
python run_station.py hub --auto-gain
```
Check, in this order:
1. The station console shows `[run_station] level output ...` and `[run_station] RX gain control ...`.
2. Within about 10 s the hub window shows `[Gain] Automatic receive gain is ON ... Self-test passed`, then one
   `[Gain] Node X: ...` line per node. If it shows `... is OFF: ...` instead, the hub carries on with the
   Pluto's AGC. Note the reason and continue with step 4.
3. The status line shows a gain per node, with A's gain higher than B's.
4. A at 1.5 m stays online. Chat and an image A→B work.

**Step 4: try to break it.**
- Move the nodes around.
- Switch a node's app off and on again.
- Unplug the hub SDR's Ethernet cable for 10 s, then plug it back in. If the flowgraph reports a stream error
  or exits, the station console shows it being stopped and restarted, and the hub window then shows
  `[Gain] Automatic receive gain is ON again`. Nodes come back online by themselves. If the flowgraph freezes
  without any message, the app notices that the samples stopped and the launcher restarts it within about
  20 s.

**If automatic gain misbehaves,** start the hub without `--auto-gain` again. Nothing else changes. Upload
the zips from every PC either way, so the logs (gains and levels per node) can be checked. Close the app
windows normally, so the final zip includes the SDR report taken after the session (`sdr_info_end.txt`).
