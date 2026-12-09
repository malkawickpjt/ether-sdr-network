# AI debugging guide - for an assistant that has only the logs (v38, also v33-v37)

**Who this is for.** You are an AI assistant (or a student) helping a team whose SDR network misbehaved on a test day.
The people who wrote the software are not available. You have: this guide, the other documents in `docs/`, the
diagnostics zips of the PCs, and the report of `triage.py`. This guide tells you, step by step, what to read, what
each line means, what is normal, and what to tell the students to do. Follow it in order. **Do not guess**: every
statement you make must point to a log line (station, file, time) or to a section of these documents.

Contents: 0 rules - 1 the system on one page - 2 what is in a diag zip - 3 the procedure - 4 set-up checks -
5 problems (5.1-5.11; 5.10 = v37: late joining, modes chosen by hand; 5.11 = v38: missed parts, receiver restarts) -
6 what normal looks like (numbers) - 7 the most important log lines - 8 following one message - 9 what may be changed,
what not - 10 the answer template - 11 older versions - 12 how v37 was tested - 13 what v38 changed and how it was
tested.
Companions: `LOG_LINES.md` (every line the programs can write, with the function that writes it), `DEBUGGING.md`
(the longer human guide), `FAILOVER.md`, `AUTOHUB.md`, `PILOT.md`, `DASHBOARD.md`, `../TEST_DAY_PLAN.md` (what was
supposed to happen in each test, with the expected window lines).

---

## 0. Rules for the assistant

1. **Ask for the zips of every PC of the same run** (`logs\diag_hub_<time>.zip`, `logs\diag_nodeA_<time>.zip`,
   `logs\diag_nodeB_<time>.zip`). One PC's logs are not enough: most problems only show when the hub's view is
   compared with the node's view of the same minutes.
2. **Run `triage.py` first** (section 3, step 1). If you cannot run Python, ask the students to run it on a PC
   (`python triage.py logs` in the v36 folder) and to paste `triage_report.txt`.
3. **Ask for the exact commands** each PC was started with (or read them in the zips: `sysinfo.txt` line `command`,
   protocol.log `START ... args {...}`) and for the clock time of what they did (the logs of the current v36 also record
   every button press and every message: `USER ...` lines).
4. **Never** suggest regenerating `tranceiver.py` from `tranceiver23.grc` in GNU Radio Companion, editing a file on one
   PC only, or deleting `failover_state\` on one PC only (section 9).
5. Prefer changing **command-line options** (section 9) over changing code. If code must change, say which function
   (`LOG_LINES.md` names the function that writes each line) and that the same folder must then go to every PC.
6. Separate **facts** (quoted log lines) from **conclusions**. Give the most likely cause first, then what would
   prove or disprove it (a line to look for, a test to run).
7. When the logs are from v33, v34 or v35 (or the earlier v36 builds `f9671d` / `9e2200`), some lines described here do not exist
   (section 11). Do not conclude "nothing happened" from a missing line type.

## 1. The system on one page

* **Stations**: hub **E** and nodes **A**, **B** (C, D exist in the software but are not used). One PC + one SDR
  (ANTSDR E200, Pluto firmware, Ethernet, address 192.168.1.10 on every PC - each SDR is on its own cable) per station.
  Windows 11, radioconda Python 3.12, GNU Radio 3.10.
* **Frequencies (FDD)**: the hub transmits on 3.4 GHz and receives on 1.8 GHz; nodes the other way round. Nodes
  never hear each other: everything goes through the hub.
* **MAC: polled star.** The hub polls one node at a time (`POLL -> A seq N grant G`); a node only transmits in answer
  to a poll (up to G frames, then an END frame). No collisions by design.
* **Frames**: 60 bytes (12-byte header: magic, session id, chunk index/total, length, destination and source in one
  byte of 4 + 4 bits; 48 data bytes - since 26 Nov 2026, build 56c504; before: 13-byte header, 47 data bytes, magic
  AABB/AAEE), on the air with access code + length header + CRC32. **ARQ**: a message is cut into chunks (a session `sid`); the receiver
  acknowledges what it has; missing chunks are sent again ("rounds").
* **Security**: each node exchanges an AES key with the hub (`REQ` -> `PUB` -> `AES`, "authenticated"); messages
  between two nodes are additionally encrypted end to end (`KREQ`/`KREP`, "E2EE with B").
* **Modes / rates** (v27-v33): baseband 48, 96, 192, 384, 768 kS/s, BPSK (QPSK optional), 4 samples per symbol;
  48 kS/s BPSK = 8.0 kbit/s of payload (7.8 before 26 Nov). With `--adaptive-rate` the hub moves the **whole network** between modes;
  every step up is a **trial** (15 s BPSK, 20 s QPSK) that is undone if any node answers badly.
* **Failover** (v34, `--failover`): the hub names successors (normally A then B). If no poll is heard for 30 s,
  successor #1 restarts its flowgraph with the hub's frequencies and runs the network as **acting hub**. Buttons on E:
  **Hand over hub role**, **Take the hub role back**.
* **Automatic hub choice** (v35, `--auto-hub`): every 10 min while quiet, stations take short **listening turns** to
  measure each other; the role moves to the best-placed station (weakest link >= 6 dB stronger). Hub E then stays in
  the network as a **member** (its messages are relayed through the acting hub).
* **Pilot SNR** (v36, `--pilot`): the flowgraph measures the SNR of every received frame from the known symbols; the
  app shows and logs it, and does not try a faster mode whose predicted SNR is too low.
* **Programs per PC**: `run_station.py` (the launcher: writes a flowgraph copy, starts the flowgraph and the app,
  restarts them, writes the logs and the zip) -> the flowgraph copy (GNU Radio; ZMQ: 5555 bytes in, 5556 frames out,
  5557 receive level, 5558 pilot records; XML-RPC 18080 gain/frequency control) and the app (`hub.py` or
  `file_whatsappRING3.py`, window `chat_ui.py`, all protocol in `sdr_link.py`).
* **Build id**: first 6 hex of the sha256 of `sdr_link.py`, in every window's status line and in `START build xxxxxx`.
  It must be the same on every PC.

## 2. What is in a diag zip (one per PC, `logs\diag_<station>_<yyyymmdd_hhmmss>.zip`)

The launcher refreshes it every 60 s and at the end, so it exists even if a window was killed. Times in all files are
the **PC's local clock, without date**; the PCs' clocks differ (triage.py estimates by how much, section 3).

| File | Written by | Contents | Read it for |
|---|---|---|---|
| `summary.txt` | launcher, at the end | counters, warnings, the app's START line, network/gain/rate/failover/auto-hub/pilot excerpts, last HEALTH lines | a one-minute overview of one PC |
| `protocol.log` | the app (`sdr_link.py`), DEBUG and up | every protocol event (polls, sessions, rate, failover...), every window line as `MSG <text> {colour}`, `HEALTH` every 10 s, `USER` for every user action | almost everything |
| `station.log` | the launcher | flowgraph copy contents, flowgraph starts/exits/restarts, `RATE-SWITCH`/`ROLE-SWITCH` restarts and how long they took, SDR ping problems, CPU every 60 s, `ERROR:` lines | PC / SDR / flowgraph problems |
| `flowgraph.log` | the flowgraph (GNU Radio), via the launcher | IIO (SDR stream) errors, `O`/`U` letters (overflow/underflow), tracebacks, `[run_station]` lines of the additions (packet sync, gain control, pilot estimator self-test and 60-s summaries) | SDR link, receiver, estimator |
| `app_console.log` | the app's console | Python errors of the app, `[sdr_link] RATE-SWITCH ...` requests to the launcher | crashes |
| `cpu.log` | launcher | CPU of flowgraph and app every 10 s (% of one core) | overload |
| `ping.log` | launcher | ping of the SDR every second | Ethernet / SDR power |
| `sysinfo.txt`, `network.txt` | launcher | command line, Python, builds of every file, settings, PC clock and time zone; `ipconfig /all` | set-up |
| `sdr_info_start.txt`, `sdr_info_end.txt` | launcher (`iio_info`) | the SDR's own settings before and after | gain mode, rates |
| `flowgraph_used.py`, `flowgraph_used_<mode>.py` | launcher | the exact flowgraph copies that ran | what the receiver was |
| `protocol_crash.txt` | the app | normally one header line; stacks of all threads if the app crashed or its engine stopped for 15 s | hangs |
| `failover_state/state_<X>.json` (v36, after build 9e2200) | the app | term, succession list, pinned key fingerprint at the end (no private keys) | failover |
| `triage_report.txt` | `triage.py` (not in the zip; next to it) | this guide's step 1 | start here |

## 3. The procedure

**Step 1 - triage.** In the v36 folder: `python triage.py logs\diag_hub_X.zip logs\diag_nodeA_Y.zip logs\diag_nodeB_Z.zip`
(or `python triage.py logs` for the newest run of every station). It writes `triage_report.txt`. Its sections:

| Report section | What it holds |
|---|---|
| FINDINGS | the automatic checks, most serious first: `PROBLEM` (must be explained), `WARNING` (look at it), `NOTE`. Each ends with `[guide N]` = the section of this guide to read |
| 1. What was read | per station: files, build, the clock offset to the hub's clock ("-7.43 s (from 282 polls, spread 0.01 s)": add it to that PC's times to get hub time; about 0.1 s of it is the radio latency, normal) |
| 2. Set-up | options of every PC (from START), flowgraph copy contents, the app command |
| 3. Problems of the PCs, SDRs and programs | counts and first time of: errors, tracebacks, IIO errors, flowgraph exits/restarts, ping failures, O/U letters, CPU |
| 4. Network | per station: online/offline events; at the hub per node: polls, replies (%), missed, late, frames, RX gain, level |
| 5. Rate | the hub's switches, trials (passed / FAILED with reason), holds (why it did not go up), nodes' searches |
| 6. Failover / auto hub | role changes, hub changes, kept/dropped messages, auto-hub rounds, link tables, decisions |
| 7. Pilot SNR | the last SNR of every link and mode, the estimator's self-test |
| 8. Messages | every user message by its fingerprint: delivered (how fast), late, shown at the wrong station, failed with a red line, or **LOST without a word** |
| 9. Red and orange lines | what the users saw as failures or warnings, first time and how often |
| TIMELINE | one list of the important events of all stations on the hub's clock |

**Step 2 - findings.** For every `PROBLEM`, go to the section named in `[guide N]`, confirm it with the raw lines
named there (in every station's file, around the same hub time), and decide whether it explains what the students
saw. Then the `WARNING`s.

**Step 3 - the students' symptom.** If the findings do not explain what they report, use the symptom index:

| They say | Go to |
|---|---|
| "a node never connected / never authenticated" | 5.1, then 5.2 |
| "nodes keep going offline", "the hub keeps saying online/offline" | 5.2 |
| "the window froze", "the flowgraph window closed", "IIO error", "Unable to refill buffer" | 5.3 |
| "it never went faster", "it went faster and immediately back", "stuck SWITCHING" | 5.4 |
| "a message / picture / file did not arrive", "arrived twice", "arrived at the wrong window" | 5.5 (follow it: section 8) |
| "A did not take over", "B did not follow A", "E never got the role back", "two hubs" | 5.6 |
| "the hub role never moved", "listening turns failed", "no decision" | 5.7 |
| "no SNR shown", "SNR looks wrong", "stays at a low rate although the SNR is high" | 5.8 |
| "red [Internal] line", "the app crashed" | 5.9 |
| "different build", "Version warning" | 4.1 |

**Step 4 - confirm with raw lines.** Open the stations' `protocol.log` (and `station.log`, `flowgraph.log`) at the
hub times from the report (subtract each PC's offset: report section 1). Quote the lines that prove the cause.

**Step 5 - answer** with the template of section 10.

## 4. Set-up checks

### 4.1 The same build on every PC

Fact: `START build xxxxxx` in each protocol.log (report sections 1 and 2). Different ids = different `sdr_link.py`
files: the stations may not understand each other, and nothing else can be concluded reliably. Known ids:
`ff588d` v33, `7cfddc` v34, `b76260` v35, `48b903` v36 (last v36 build; `f9671d`, `9e2200`, `bb4243`, `636adc`,
`796c25` = earlier v36 builds), `dbe37d` v37 (folder `v37_reliable`, 2026-11-20 morning), `3dd049` v37 with the
resend fix (2026-11-20 evening), `b2cca8` first v38 build (25 Nov, 47-byte payload), `56c504` v38 with the 12-byte
header (folder `v38_ether`, 26 Nov). A station of 56c504 and one of an older build cannot understand each other at all
(different frame format): the newer one shows `[Version] Another station runs an older version of the program …` and
logs `VERSION … frames in the old frame format …`. Since v38 the windows do not show the build;
a mismatch shows as the red window line `[Version] … runs a different version of the program …` and the log line
`VERSION …` with both ids. **Action**: copy the same folder (for the evaluation `v38_ether`) to every PC (the whole
folder, never single files), check `python preflight.py hub` / `node --node A` shows the same `FOLDER FINGERPRINT`
on every PC, repeat the test.

### 4.2 The same options on every PC

Fact: `START ... args {...}` (report section 2). These must be equal on every PC: `rates` (the `--rates` list),
`adaptive_rate`, `bps` (`--modulation`), `failover`, `auto_hub`, `pilot`, and `samp_rate` when not adaptive. Only
the hub has `auto_gain` (`--auto-gain`). A mismatch looks like "hub not heard", a dead link at one rate, or a node that
ignores the failover. **Action**: start every PC with the same command line apart from `hub` / `node --node X` and
`--auto-gain` (the commands are in TEST_DAY_PLAN.md section 3).

### 4.3 The flowgraph copies

Fact: station.log `flowgraph copy ... contains: level output, gain control, frequency control, fixed packet sync,
pilot estimator` (what is listed depends on the options) and any `ERROR: the flowgraph copy ... has no <X> although it
should - <consequence>`. The consequence is in the line itself (e.g. "automatic gain stays OFF", "this station cannot
take listening turns"). Cause: `tranceiver.py` is not the flowgraph of 2026-10-08, or the folder is old. **Action**:
same folder on every PC; never regenerate the flowgraph in GRC.

## 5. Problems

Every subsection: **means** - **evidence** (exact text to search, file, station) - **causes** (most likely first) -
**do**.

### 5.1 A one-way link: the node hears the hub, the hub does not hear the node (or the other way)

* **Means**: one direction of a hub-node link does not work.
* **Evidence**: node `MSG [Network] This node hears the hub, but the hub does not hear this node` (orange); node
  HEALTH `hub heard 0.4s ago, auth=no, polls-for-us=N replies=N` growing while the hub's HEALTH for that node shows
  `X:off polls=N replies=0`; hub `slot X seq N grant N timed out ... (heard=False)`. The opposite case: the node's
  HEALTH `hub heard never` / `Hub not heard for N s` while the hub polls it.
* **Causes**: uplink (node TX 1.8 GHz -> hub RX): the node's TX antenna/port, `--tx-atten` too high, distance, the hub's
  RX gain (without `--auto-gain` near-far problems). Downlink (hub TX 3.4 GHz -> node RX): the hub's TX port, the
  node's RX antenna. Swapped frequencies on one PC (station.log `starting flowgraph: ... --tx-freq ... --rx-freq ...`:
  a node must transmit 1800000000 and receive 3400000000). Different `--samp-rate`/`--modulation` (4.2).
* **Do**: check the antennas on the right ports (TX/RX) of both SDRs, bring the stations closer, compare the two
  stations' commands; run the link test of docs/TEST_DAY_PLAN_v33-v36.md T0c for that node.

### 5.2 Weak or unstable links: nodes go offline and come back, polls unanswered

* **Means**: the hub misses replies of a node often enough to declare it offline (or a trial fails).
* **Evidence**: hub `MSG [Network] Node X is offline.` / `is online.` repeatedly; report section 4: `answered N%`
  below 90 %; hub `[Link]` lines (`Only N% of Node X's replies reach the hub`); HEALTH `level=-NNdBFS` for that node
  below about -35 dBFS (weak) or above -3 dBFS (clipping); RX gain at its maximum (70 dB) = far/weak; node HEALTH
  `late-polls=N` or hub `late reply from X` = the node PC answered too late (CPU, see 5.3).
* **Causes**: distance / obstacles / antenna; one SDR transmitting much stronger than the other (near-far; use
  `--auto-gain` on the hub); a busy PC; at higher rates simply a rate too fast for that link (the adaptive rate should
  step down by itself, 5.4).
* **Do**: move the stations closer or remove the obstacle; `--tx-atten 10..20` on a node that is very close to the
  hub; check that the hub runs `--auto-gain` (`[Gain] Automatic receive gain is ON` in the hub's window); close other
  programs on a PC with `late` polls.
* **Too strong (clipping) without `--auto-gain`** (real case, 2026-11-17 15:09, hub at a fixed 50 dB): node B arrived
  at the hub at about 0 dBFS (HEALTH `p90 -0.1 max +0.8 dBFS` in windows where B sent hundreds of frames), about 15 dB
  stronger than at 13:13 and 14:13 (about -15 dBFS; triage section 4 estimates it) - B or an antenna had been moved. The hub then often decoded
  nothing of B's short replies (`slot B ... timed out (heard=False)` while B's own log says it answered every poll,
  HEALTH `max +1.2 dBFS` in those windows), and at 384k QPSK a 23 KB picture took 67 s instead of about 6 s. Evidence:
  hub HEALTH `max` at or above -1 dBFS in many windows (triage: `receive level reached ... the receiver clips`); the
  dashboard (v37) shows `Level at hub ... CLIPS` for that node and an orange line naming it. Short peaks near 0 dBFS
  right after a node's flowgraph starts (no frames in that window) are harmless. **Do**: move that node further away
  or turn its antenna; or restart the hub with `--rx-gain 40`; fine is about -25 ... -8 dBFS at the hub.
* **Short replies of one node lost, long bursts fine** (found in all 2026-11-17 runs, analysed 2026-11-20): compare
  the hub's `POLL -> X seq S` / `END from X seq S` / `slot X seq S ... timed out (heard=False)` with the node's own
  `reply to seq S: N frames`. Short replies (N <= 5) of one node were lost entirely in 10-30 % of the slots (morning:
  node A 20-27 %, node B 3-9 %; afternoon: node B 14-20 %, node A 1-2 %), more often while the hub's downlink was
  quiet. That node's long uploads lost 0-1 % of their frames and always ended with an END. A longer lead-in (up to
  10) did not cure it. The lost replies never arrived later, and the node's SDR answered pings normally. The cause is
  not known: probably the hub's receiver locking onto short bursts of that node (frequency offset or level), not
  the software. Effect: polls answered 70-85 % for that node, so the rate does not step up (RATE-HOLD `Node X
  answered 73% of its polls`), and sometimes `Node X is offline` for a few seconds. Messages are not lost (ARQ).
  **Do**: try another position or antenna direction for that node; report which node, and when.

### 5.3 PC, SDR and flowgraph problems

* **Means**: the radio part or a program stopped working for a while.
* **Evidence and meaning**:
  * flowgraph.log `Unable to refill buffer` / `Unable to push buffer` / Windows socket errors `10053`, `10054`,
    `10060`: the Ethernet link to the SDR dropped. The launcher stops and restarts the flowgraph (station.log
    `the SDR stream stopped ...`, `FLOWGRAPH EXITED`, `restarting flowgraph (restart #N)`). A few per day: tolerable.
    Repeated: cable, switch, PC network adapter power saving, SDR power supply.
  * station.log `SDR 192.168.1.10 NOT RESPONDING to ping` / `reachable again after N s`: the SDR or its cable;
    `ping.log` has every second.
  * station.log `the flowgraph failed N times in a row within 30 s of starting`: the SDR is not reachable or another
  program holds it.
  * station.log / flowgraph.log `could not open its network port`, `Address in use`: an old flowgraph or app still
    runs (close all python windows; Task Manager -> end `python.exe`).
  * many `O` / `U` letters in flowgraph.log (report section 3 counts them): the PC cannot keep up (cpu.log, report
    "CPU ... max N%") or the Ethernet is congested. A few are harmless.
  * cpu.log flowgraph above ~90 % of one core: the PC is too slow at that rate (close programs; lower rate).
  * protocol.log `FLOWGRAPH-STALLED`, `NO DATA from the flowgraph for N s`, window `[Radio] The flowgraph stopped
    delivering samples`: the flowgraph froze; the launcher restarts it.
  * window `[Radio] Flowgraph is not accepting data on tcp://127.0.0.1:5555`: a send found the flowgraph's port not
    ready; once at a start or a switch is harmless (ARQ repeats), repeated every few seconds = the flowgraph is not
    running.
  * station.log `RATE-SWITCH: flowgraph for X started (N s after the request ...)` with N above 3: slow restarts.
* **Do**: fix cables/power; one SDR per PC on its own cable; close other programs; if it repeats at one rate only,
  leave that rate out of `--rates`.

### 5.4 Adaptive rate (v33): never faster, faster and back, cancelled, stuck

* **Evidence and meaning** (hub protocol.log unless said):
  * `RATE-HOLD Staying at X, not going up to Y: <reasons>` - why it does not go up. Typical reasons: a node answered
    fewer than 90 % (BPSK) / 95 % (QPSK) of its polls, more than 5 % / 1 % frame loss, not enough frames yet (it needs
    traffic), `a node joined or left N s ago`, `Y is blocked for N s` after a failed trial, and (v36 `--pilot`)
    `predicted SNR Node B -> hub at Y: Z dB (needs >= 7 dB ...)`.
  * (v36e, build 48b903) the hub window has a `Rate:` chooser (hub with --adaptive-rate): `Automatic` (default) or one
    mode of the --rates list. A chosen mode is kept - no trials, no steps up or down - until another choice.
    protocol.log: `USER rate choice: <mode|automatic>`, `RATE-MANUAL the user chose <mode> (now <mode>)`, then the
    usual RATE-ANNOUNCE / RATE-GO / RATE-SWITCH; `RATE-MANUAL no node heard at <mode> for N s` = the nodes cannot work at
    the chosen mode: choose a lower one or Automatic (the nodes find the hub again by their scan). A network that does
    not change rate although the links are good: look for RATE-MANUAL first.
  * (v36d, build 796c25 and later) step-up rules relaxed for data rate: QPSK needs 90 % of polls answered and <= 3 % loss to be
    TRIED (was 95 %/1 %), its trial 80 %/8 %, a failed QPSK mode waits 3 min (doubling, max 30; was 15 min); 15 uplink
    frames are enough to judge a link (was 30), and none when the pilot SNR is >= 6 dB above what the next mode needs;
    a node's downlink report up to 10 % (BPSK) / 5 % (QPSK) does not hold a step up. `hub -> Node X lost more than 10%
    of polls` replaces the old misleading `lost 101.0%`. Known: netsim ah_acting_dies (auto hub, not used since
    2026-11-17) fails one timing check with these rules.
  * (v36c, build 636adc and later) `RATE-SPARE ...` - the network did NOT step down although a node's link was bad or the
    node went offline, because that node takes no part in the image/file/audio transfer running now (the other nodes'
    transfer keeps the faster mode). Correct behaviour, not a fault. About 10 s after the transfer ends the normal rules
    apply again: the network steps down (or goes to the lowest mode) for that node. Chat window: gray `[Rate] Node C's
    link is weak at X, but it takes no part in the transfer now ...`. A node that went offline during such a transfer
    comes back after it. If the network steps down DURING a transfer although the weak node is not part of it, look for
    `RATE-TRIAL ... FAILED` (a trial still needs every node) or the `nobody heard` rules - those are unchanged.
  * `RATE-ANNOUNCE X -> Y: <why>` then `RATE-GO` then `RATE-SWITCH X -> Y (...)`: a switch. Every station logs
    `RATE-SWITCH` and the launcher `RATE-SWITCH: flowgraph for Y started (0.5 s after the request ...)`.
  * `RATE-TRIAL Y started (...)` then `RATE-TRIAL Y passed after 15 s: <per node>` or `RATE-TRIAL Y FAILED after N s:
    <reason> (<per node>) - back to X` and `RATE: Y blocked for N s`. Reasons: `no node answered at Y` (that mode does
    not work at all on this hardware), `Node B missed 3 polls in a row` (B's link dead at that mode), `hub -> Node B
    lost more than 10% of the polls (allowed 10%)` or `Node B -> hub lost 43% of 117 frames (allowed 20%)` (marginal). Window: orange `[Rate] Y did not hold up: <reason>. Back to X now; Y is tried
    again in N min at the earliest.`
  * `RATE-CANCEL Y: no confirmation from B`: B did not hear the announcement (its downlink).
  * node `RATE-SCAN: hub not heard for N s at Y - waiting at X, looking at Z in between` then `RATE-SCAN: found the hub
    at X`: a node lost the hub after a switch and searched; the hub goes back to the lowest mode when it lost a node
    there (`NOBODY_BACK_S` 30 s).
  * stations stuck `SWITCHING`: a flowgraph copy for that mode is missing or crashes - station.log `ERROR: the app
    asked for ...` or a traceback in flowgraph.log after `RATE-SWITCH ... stopping the flowgraph`.
* **Do**: nothing when trials fail now and then (that is the design: the network stays at the best mode that works);
  if a mode never works, leave it out of `--rates` on every PC; QPSK needs nearly perfect BPSK links first.

### 5.10 (v37) A node does not get in, or gets in slowly; a mode chosen by hand

What v37 does (README "What v37 changes"): the hub sends a **beacon** (a poll to BROADCAST, grant 0, with the current
mode in bytes 40-43) whenever its downlink has been idle for 1 s; with `--nodes A,B` it probes A and B every 3 s while
they are away (other letters every 30 s); a node that hears no hub **scans** the modes (4 s each; first where the hub
was last time, from `station_state\last_mode_<letter>.json`, up to 2 h old); a node that lost an automatic hub waits
25 s at the lowest mode first; the hub, after losing a node, goes to the lowest mode and does not climb for 90 s.

* **Evidence (node protocol.log):**
  * `RATE-MEMORY the hub ran at <mode> N min ago[, set by hand]: looked at first if it is not heard here` - at start.
  * `RATE-SCAN: hub not heard for N s at <mode>[ (not heard since this node started)] - looking at <modes> (4 s each[,
    25 s at <mode> first])` - the search started; window orange `[Rate] Hub not heard for N s at ... - looking for it
    at the other modes (...)`.
  * `RATE-SCAN: no hub in 2 rounds (N s) - waiting 20 s at <lowest>, then the next round` - no hub at any mode: the hub
    is off, on other frequencies, or this node's own radio does not receive (check its `flowgraph.log`, `NO FRAMES`).
  * `RATE-SCAN held: no samples from our own SDR - waiting for it, not searching other rates` - this node's SDR/USB.
  * `RATE-SCAN: found the hub at <mode> after N s` - window blue `[Rate] Found the hub at <mode>.` - it is in.
  * HEALTH `... SCANNING` while it searches; `hub heard N s ago` counts any frame of the hub (beacons too).
* **Evidence (hub protocol.log):** START args `'nodes': 'A,B'` (or None); `MSG [Network] Node B is online.`; the RATE-HOLD
  reason `waiting for Node B to come back (lost N s ago; up to 90 s)` (no step up while a lost node may still come
  back at the lowest mode).
* **Causes, most likely first:** (1) different `--rates` lists on the PCs (START args `rates` differ) - the node never
  tries the hub's mode; (2) the node's own radio (flowgraph.log, `NO FRAMES`, `[Radio]` lines) - it hears nothing at
  any mode; (3) the hub's mode does not work for that node's link (it is heard at a lower mode only): with a mode
  chosen by hand the hub stays there and the node cannot get in - choose a lower mode or `Automatic`; (4) a hub
  started without `--nodes`: B is probed less often when other nodes are busy (it still gets in, slower).
* **A mode chosen by hand** (hub window `Mode:`). Hub lines: `USER rate choice: <mode|automatic>`, `RATE-MANUAL the
  user chose <mode> (now <mode>)`, then RATE-ANNOUNCE / RATE-GO / RATE-SWITCH as for any switch (no RATE-TRIAL);
  `RATE-MANUAL going to <mode> without confirmation from <nodes>` (it switches after 12 s even if a node did not
  confirm: that node finds the hub by its scan); `RATE-MANUAL <mode>: Node B not heard since the switch (25 s)` (window
  orange: B may not work at this mode); `RATE-MANUAL no node heard at <mode> for 25 s after the switch - back to
  <mode>` (no node followed: the hub went back, the chosen mode is blocked 1 min); `RATE-MANUAL automatic rate again`.
  Node lines: `RATE-GO heard: switching to <mode> in N s`, `RATE-SWITCH X -> Y (the hub switched the network (set by
  hand))` - no `RATE-TRIAL` on the node. HEALTH shows `set-by-hand` on the hub and on the nodes.
* **Do:** same `--rates` on every PC; start the hub with `--nodes` listing the nodes; for a node that never hears
  anything, restart that node's station (and its SDR); with a mode set by hand that a node cannot follow, choose a
  lower mode or `Automatic`.

### 5.5 A message, picture or file did not arrive (or arrived twice / at the wrong station)

* **Evidence**: report section 8 lists every message that was not delivered once at its receiver, with its
  fingerprint `msg xxxxxx`. Follow it (section 8 of this guide) through every station's protocol.log.
* **Classes** (as in the report):
  * `FAILED, the sender was told` - the sender's window showed a red line (`✗ Could not reach the hub - message to B
    not sent.`, `✗ B did not receive the message (offline?)`, `✗ Delivery to E (Hub) failed`). Usually a link outage
    or a rate switch at that moment (known limit since v27: a message in flight during a rate switch can fail). The
    user is expected to send it again. Not a bug unless it happens without an outage.
  * `LOST without a word` - **a bug or an unexplained outage**: find the last station that logged it (section 8) and
    report the lines. Since v36 the planned hub moves keep messages (AUTOHUB.md 6.1); a loss around a move is a bug.
  * `TWICE` - a duplicate was shown: after a hub change re-sent copies should be dropped (`FAILOVER duplicate from X
    dropped`, within 5 min). Report it.
  * `shown at A instead of E` - in v34 mode (without `--auto-hub`) a message to `E (Hub)` is shown at the station that
    runs the hub: by design (FAILOVER.md 5.2). With `--auto-hub` it should reach E (AUTOHUB.md 6.1).
  * `ok but late` (> 60 s) - typical around a hub move or take-back (the nodes re-authenticate first), and for big
    files at a low rate (100 KB at 48 kS/s takes ~2.5 min).
  * `not arrived yet when the logs end` - the test ended before it could arrive.
* **Do**: send again; if `LOST`, report with the fingerprint and the lines of every station.

### 5.11 (v38) A part of a big file missed by a node; a node that restarts its receiver

* **Missed broadcast part.** Sender (hub or node) protocol.log: `FILE-PART k/n of '<name>' (id …): broadcast reached
  A,C; to send again: part k to B` → later `FILE-PART k/n … R bytes -> S bytes to send` and a TX-NEW of the same part
  to B alone (`fil E (Hub)->B` or, from a node, `fil A->B` through the hub), and at the end `FILE-PARTS '<name>' (id
  …): all n parts handed over; sent again: part k to B OK|FAILED`. The receiver: `FILE-PART k/n … received (n of n
  here)` and `FILE-SAVED … from n parts, sha256 OK`, or `the file is already complete here - ignored` (it had the
  part; only its status was lost). `FAILED` = the node was unreachable for the whole repair (ABSENT_FAIL_S 60 s for a
  part ≤ 47 KB, 120 s for a bigger one; 600 s through the hub): send the file to that node alone. On the hub the part's
  `TX-END … ok=A,C failed=B` says why B missed it: look at B's replies in those minutes (5.2).
  A node as sender needs the hub's receipt to learn who got a part: `no delivery report for [k] after … s` = the
  receipt never came (the hub restarted, or both copies were lost); nothing is sent again for that part.
* **Receiver restart (relock).** Node protocol.log: `RATE-RELOCK: hub not heard for 6 s at <mode> (heard there until
  6 s ago) - restarting …`, `RATE-SWITCH <mode> -> <mode> (restarting the receiver after losing the hub's signal)`,
  then either `RATE-RELOCK: hub heard again at <mode>, N s after the restart` (the hub was there: the node's receiver
  had lost the signal) or, about 8-10 s later, `RATE-SCAN: hub not heard …` (the hub was gone or had moved: the v37
  search). Several relocks of the same node in one run point to that node's signal (level at the hub / at the node,
  5.2) or its SDR (5.3), not to the hub. A relock never happens during a trial, while the node's own SDR delivers no
  samples, with `--failover`, or more often than every 20 s.

### 5.6 Failover (v34): takeover, hand-over, take-back

* **Normal sequence (crash)**: nodes stop hearing polls -> after 30 s node A (successor #1): `FAILOVER TAKEOVER: ... -
  this node becomes the hub (term N, rank 1)`, `ROLE-SWITCH NodeEngine -> ActingHubEngine as hub ...`, launcher
  `ROLE-SWITCH node -> hub at ... TX 3.400 GHz / RX 1.800 GHz` and `ROLE-SWITCH: flowgraph started as hub`; node B
  `FAILOVER hub change: the network is run by A, term N` and `[Security] Node A is a successor endorsed by hub E -
  authenticating.` E restarted later listens first (`Listening for about N s`), finds A, asks for the role back, gets
  it (`role move to E announced` / `done`).
* **Planned hand-over / take-back**: `FAILOVER role move to A announced (asked for by the user)`, `the hub role comes
  to this station in 5.0 s - confirming`, `role move to A done: this station steps back`.
* **Problems**:
  * nobody takes over: not every PC had `--failover` (4.2); the nodes never got the list (`HINF from E accepted ...
    my rank 1` missing); a node only takes over at the lowest mode and when its own SDR delivers samples.
  * B does not follow A: B does not hear A's polls (A transmits on 3.4 GHz now - A's TX antenna), or
    `[Security] Not connecting to the hub run by A: its key is not the key of hub E that this node knows` =
    `failover_state\` was deleted on one PC only -> close everything, delete `failover_state\` on **every** PC.
  * A took over although E was running: A did not hear E for 30 s (A's RX). The others go back to E.
  * messages: around planned moves nothing is lost in v36 (gray lines `... will be delivered when E is in the network
    again ...`, `... had not been confirmed when the hub role moved ...`); after a **crash** messages for E are dropped
    with the orange `could not be delivered (hub E is gone)` - correct there.
* **Do**: FAILOVER.md section 7 lists every FAILOVER line.

### 5.7 Automatic hub choice (v35)

* **Evidence**: hub `AUTOHUB round N: listening turns for A, B ...`, each station `SNIFF retuning: RX ... -> ... GHz`,
  `SNIFF turn over after N s: hears B -66 dB ...`, hub `AUTOHUB links (path gain in dB ...): E-A -60 (...), ...`,
  `AUTOHUB scores: ...`, `AUTOHUB decision: the hub stays with E - <reason>` or `... moves from E to A (...)`.
* **Problems**: `cannot change rx_freq/tx_freq` (flowgraph copy without frequency control - 4.3); `[Auto hub] No
  automatic hub choice: this hub's automatic receive gain is not on` (hub without `--auto-gain` or its gain self-test
  failed: `[Gain]` lines); IIO errors right after `SNIFF retuning` (the flowgraph restarts; the turn is cut short);
  `the network already runs at its fastest mode` (no reason to move); the role moving back and forth (people moving
  between rounds).
* **Do**: AUTOHUB.md sections 8 (lines) and 9 (symptoms).

### 5.8 Pilot SNR (v36 `--pilot`)

* **Evidence**: flowgraph.log `[run_station] pilot estimator: per-frame SNR on tcp://127.0.0.1:5558 (BPSK, self-test
  passed: ...)` at every flowgraph start, then every 60 s `[run_station] pilot estimator (60 s): N frames (M passed the
  CRC, ...)`; protocol.log `PILOT Node A at 96 kS/s: uplink SNR 20.3 dB (...) | downlink (its report) SINR ... dB`;
  hub HEALTH `| pilot A 20.3/22.0 dB n=38 fer 0%`.
* **Problems**: `PILOT no records from the flowgraph's pilot estimator ... although frames arrive` / window
  `[Pilot] No SNR readings` (no estimator in the copy: 4.3; port 5558 busy); `[run_station] WARNING: pilot estimator
  not available` (its self-test failed - the reason is in the line; everything else works); `0 passed the CRC` while
  chat works (CRC convention; SNR still valid); the network holds a mode with `predicted SNR` although trials would
  pass (thresholds 7 dB BPSK / 11 dB QPSK; compare with `--pilot-no-gate`).
* **Normal values**: SINR 15-25 dB on a good link (the receiver's own inter-symbol interference caps it near 18-20 dB);
  below 7 dB (BPSK) frames are lost more often than not. PILOT.md sections 7 and 8.

### 5.9 Software errors

* **Evidence**: protocol.log lines at level `ERROR` (with a traceback below), window `[Internal] ...` (red),
  `WATCHDOG: the protocol engine has not run for N s`, a non-empty `protocol_crash.txt`, tracebacks in
  `app_console.log` / `flowgraph.log`.
* **Do**: quote the traceback (file, line, function) and the 20 log lines before it; LOG_LINES.md names the function
  for each line. The students should restart the stations (closing the window writes the zip) and continue with the
  next test; report the bug with the zips.

## 6. What normal looks like (numbers from the simulator and the 2026-10 hardware days)

| Thing | Normal | Notes |
|---|---|---|
| app start -> nodes authenticated | 5-20 s | hub `[Security] Node A Authenticated.`, node `Hub Connection Authenticated` |
| hub E with `--failover` and a `failover_state\` folder | listens 12 s (+13 s per extra mode of `--rates`) before it polls | `Listening for about N s ...` |
| polls answered (hub, per node) | >= 95 % on a good link | trials need >= 80 % (BPSK) / 85 % (QPSK) |
| frame loss | < 2 % at a comfortable mode | step up needs <= 5 % (BPSK) / 1 % (QPSK) |
| RX level at the hub with `--auto-gain` | about -10 dBFS per node | target -10 dBFS; RX gain 0..70 dB |
| receive level median (HEALTH `level med`) | noise, e.g. -40..-60 dBFS | bursts (max) well above it |
| a rate switch | announce -> all stations at the new mode within ~5 s; launcher restart 0.3-1 s (`started (0.5 s after the request`) | flowgraph restarts on the lab PCs took 3.8-4.0 s in October before the fixes |
| a trial | 15 s BPSK, 20 s QPSK | a failed mode is blocked 90 s ... 15 min |
| a planned hand-over | 10-25 s from the button until the acting hub polls | E as member authenticated ~30 s after the switch |
| a takeover after a crash | successor #1 after 30 s, #2 after 45 s | |
| take-back | 25-40 s | |
| listening turn | ~10 s per station, rounds every 10 min while quiet | |
| a text, 48 kS/s | 1-3 s | through the hub to another node a bit more |
| 100 KB file | 48 kS/s ~2.5 min, 192k ~40 s, 384k ~20 s, 768k ~10 s | |
| CPU | flowgraph 10-40 % of one core at 48-192 kS/s, more at 768 kS/s; app < 20 % | |
| PC clock differences | anything; triage.py measures them | |

## 7. The most important lines (protocol.log unless said; `…` = a value)

| Line | Meaning |
|---|---|
| `START build … \| hub.py … \| BPSK, … baud … \| … \| args {…}` | the app started; build and every option |
| `HEALTH <mode> \| zmq rx … B tx … B … \| level med … p90 … max … dBFS \| A:ON polls=… replies=… missed=… late=… frames=… … gain=… level=…dBFS …` | hub, every 10 s: per node what happened in the last 10 s |
| `HEALTH … \| hub heard …s ago, auth=yes, polls-for-us=… replies=… late-polls=… …` | node, every 10 s |
| `POLL -> A seq … grant …` / `POLL for us seq … grant …` | (DEBUG) one poll sent by the hub / received by the node (triage.py aligns clocks with these) |
| `slot A seq … grant … timed out after … s (heard=False)` | no END from A in time |
| `TX-NEW <sid> <class> A->B via E (Hub): … chunks (text) '<label>'` | a session (one message on one hop) starts |
| `TX-END <sid> … ok=B failed=-, … chunks, … frames sent (…% extra), … rounds, … s` | it ended; `failed=B` = not delivered |
| `RX-DONE <sid> … from A …` / `DELIVER text from A: … bytes \| msg …` | complete / shown in this window |
| `USER send text to B: … bytes \| msg …`, `USER command handover` | (v36, after build 9e2200) what this window's user did |
| `MSG <window line> {red\|orange\|green\|blue\|gray}` | a line shown in the window, with its colour (v36, after build 9e2200) |
| `RATE-…` | adaptive rate (5.4) |
| `FAILOVER …`, `ROLE-REQUEST …` | failover (5.6, FAILOVER.md 7) |
| `AUTOHUB …`, `SNIFF …`, `ENGINE X -> Y (same flowgraph)` | automatic hub choice (5.7) |
| `PILOT …` | pilot SNR (5.8) |
| `gain: …` | the hub's automatic gain per node |
| station.log `RATE-SWITCH … stopping the flowgraph`, `ROLE-SWITCH … new frequencies TX … / RX …` | the launcher restarts the flowgraph |
| station.log `FLOWGRAPH EXITED with code …`, `restarting flowgraph (restart #…)` | the flowgraph died and was restarted |

`LOG_LINES.md` lists all ~470 lines.

## 8. Following one message through every station

In v36 (after builds f9671d and 9e2200) every user message carries a fingerprint: 6 hex digits computed from its kind and content,
the same at the sender, at every receiver, on a re-send and on a relay. Search for `msg xxxxxx` in every station's
protocol.log:

1. sender: `USER send text to B: 15 bytes | msg 3fa2c1` (the user pressed send), then `TX-NEW <sid> ... A->B via E
   (Hub)`, `TX-END <sid> ... ok=E (Hub)` (the hub has it), later the sender's window `✓✓ Delivered to B` (a `MSG`
   line).
2. hub: `RX-DONE ... from A` and `TX-NEW <sid2> ... A->B via B ... forwarding A's <sid>` (end-to-end encrypted:
   the hub cannot read it, so no `msg` id there), `TX-END <sid2> ... ok=B`.
3. receiver: `DELIVER text from A: 15 bytes | msg 3fa2c1`.
4. around a hub change: `FAILOVER re-sending a text to B (...) | msg 3fa2c1` (a new session for the same message),
   at the receiver possibly `FAILOVER duplicate from A dropped (...) | msg 3fa2c1` (correct: it already had it).
5. with hub E as a member (v35+): `AUTOHUB relaying a message from B to E (...) | msg ...`, `AUTOHUB a message from B
   for E is kept until E has joined (...) | msg ...`, `AUTOHUB passing on a kept message ... | msg ...`.

Where the trail ends is where the message was lost; quote the last line and what that station logged in the next
seconds (offline, rate switch, role switch, error).

Searching on the lab PCs (Windows, in the unpacked run folder or zip): `findstr /C:"msg 3fa2c1" protocol.log`,
`findstr /C:"FAILOVER" protocol.log`, `findstr /R /C:"^14:0[5-9]" protocol.log` (all lines from 14:05 to 14:09). A
whole run on screen: `python dashboard.py --replay <the zip>` (DASHBOARD.md).

## 9. What may be changed, what not

**Safe (command-line options, the same on every PC unless said)**: `--rates` (leave out a mode that never works),
`--samp-rate` (fixed rate), `--adaptive-rate`, `--modulation bpsk`, `--tx-atten N` (one node: weaker transmitter when
close to the hub), `--auto-gain` (hub only), `--failover`, `--auto-hub`, `--pilot` / `--pilot-no-gate` (on every PC or
none). Fall back to fewer options to isolate a problem: without `--pilot`, then without `--auto-hub`, then without
`--failover`; the older folders `v35_auto_hub`, `v34_hub_failover`, `v33_trial_qpsk_last` run the same commands
without the newer options (they lack the v36 fixes).

**Never**: regenerate `tranceiver.py` from the .grc (it was edited after the working version of 2026-10-08); edit one
PC's files only; delete `failover_state\` on one PC only (delete it on every PC or on none); run `hub.py` /
`file_whatsappRING3.py` by hand with `--failover` (use `run_station.py`); use `--rx-mf` (did not work on the SDRs).

**Code changes**: only with a clear cause in the logs, in `sdr_link.py` (protocol) or `run_station.py` (launcher /
flowgraph copy), the same folder on every PC afterwards, and the simulator tests run: `python netsim.py --suite
basic`, `--suite failover`, `--suite autohub`, `--suite pilot`, `--suite handover` (DEBUGGING.md 7). The build id
changes with every edit of `sdr_link.py`.

## 10. The answer template

> **What happened** (one sentence).
> **Evidence**: station, file, time (hub clock), the quoted line(s); for each station involved.
> **Most likely cause**, and why the other candidates are less likely (what line rules them out).
> **What to do now**: the exact command or physical change; what the students should see if it worked.
> **If it does not help**: the next test and what to send back.

## 11. Older versions and builds

| Logs from | Missing compared to this guide |
|---|---|
| v36 `48b903` (2026-11-17) | no beacons, no `--nodes`, no RATE-MEMORY / new RATE-SCAN texts, no `set-by-hand` in HEALTH; a mode chosen by hand was tried like an automatic step (nodes could leave it by themselves); a node started late often did not get in |
| v36 builds `f9671d` and `9e2200` (2026-11-02/03, before this guide) | no `USER` lines, no `| msg` fingerprints, no `{colour}` on `MSG` lines, no failover_state in the zip: triage section 8 cannot follow messages one by one |
| v35 (`b76260`) | the above, no `PILOT` lines; messages for E could be dropped at a planned move (`could not be delivered`) and E's own messages could vanish at a take-back - known v35 limits, fixed in v36 |
| v34 (`7cfddc`) | the above, no `AUTOHUB`/`SNIFF` |
| v33 (`ff588d`) | the above, no `FAILOVER` |

The dashboard (`python dashboard.py --replay <zip>`) works with the logs of every version from v33 on and shows the
same events graphically (DASHBOARD.md).

## 12. How v37 was tested (2026-11-19)

* `netsim.py --suite v37` (8 scenarios: a trial survives a long upload and a weak downlink; late join at 768k, at a
  mode set by hand and during a transfer; mode memory; no node follows a mode set by hand; a lost node waited for at the
  lowest mode; forwarding resumes for a receiver away 3 min) and every older suite (`v33`, `mode`, `rate`, `pilot`,
  `files`, `basic`, `media`, `churn`, `handover`, `failover`, `autohub`, `big`): all pass. Three older checks were
  changed because they measured at one fixed moment (a QPSK retry running exactly at the end; a new hub measuring
  SNR right after a climb restarted the measurement; a demonstration scenario whose B can miss 25 s in a failed
  768k trial - v36 had 80 s with the same seeds); the comments in `netsim.py` say why.
* The real-time tests `rt_test.py`, `rt_adaptive.py`, `rt_autogain.py`, `rt_pilot.py`, `rt_failover.py`,
  `rt_autohub.py` (real app threads, real ZMQ sockets in-process, emulated radio).
* `dashboard.py --selftest`, and `--replay` of the 2026-11-17 hub and node runs.
* Not tested: the SDRs themselves (the next SDR day, `TEST_DAY_PLAN.md`).


## Uploads much slower than downloads (added 2026-11-20)

Compare RX-DONE `... B/s` (uplink) with TX-END `... B/s` (downlink) at the same mode. If the uplink is far lower,
look for `settle time before polling X raised to ...` and HEALTH `settle=` > 0: each change of turn between nodes
(also probes of an offline node listed in `--nodes`) then costs that many seconds of quiet uplink. Since 2026-11-20
the hub turns this off when its RX gain is fixed (`SETTLE off` in protocol.log, needs `--rx-gain-mode manual` on
run_station.py). If `settle` still grows: the hub runs with automatic gain - use `--rx-gain-mode manual --rx-gain 50`.

## 13. What v38 changed and how it was tested (2026-11-25, frame format 2026-11-26)

Changes (README "What v38 changes"): a broadcast part a node missed is sent to it again (chat_ui.py; the engine
emits a `delivery` report per part, the hub's forward receipt names the nodes in 2 masks); a node that loses the
hub's signal at the mode it runs restarts its receiver there first (`RATE-RELOCK`); any hub frame counts as heard
after a switch; the hub keeps the uplink reserved for the node it waited `settle` for (a node with settle > 0 was
never polled again while other idle nodes were due - only with a hub without fixed RX gain); no build numbers in the
windows, titles `Ether — …`; a broadcast missed by some nodes is reported in orange naming them; a node shows no red
`stopped arriving` line for a broadcast it heard only in part. On 26 Nov (build 56c504, protocol 7) the frame header
became 12 bytes: destination and source share one byte (4 + 4 bits, hub = 15), the payload is 48 bytes (was 47), the
magic numbers are BBAA / EEAA (were AABB / AAEE); FrameParser counts old-format frames (`old`), and at 5 the engine
logs `VERSION … old frame format …` and shows the red `[Version]` line once. Logs of b2cca8 and older have 47-byte
chunks (the dashboard picks the size by build).

Tests: `netsim.py --suite v38` (`v38_frame`: every address pair through pack/unpack, ids over 14 refused, the parser
passes new frames and counts old ones without false counts after junk; `v38_relock`: at 384k QPSK set by hand C's receiver goes deaf three times - back after
11-13 s by a restart at the same mode, no search, the hub stays; `v38_relock_auto`: the same at 768k automatic, the
hub goes down for the lost node, the node finds it; `v38_broadcast_text`: hub and node broadcasts name the node that
missed them) and every older suite (`v37`, `all`, `big`, `rate`, `mode`, `v33`, `failover`, `autohub`, `pilot`,
`handover`); real-time `rt_test.py`, `rt_parts.py`, `rt_repair.py` (new: hub and node broadcasts of a 4-part file with B,
then C switched off during part 2; the missed parts go to them again, the receivers join the file once; a part
arriving again after the file is complete is ignored), `rt_adaptive.py`, `rt_autogain.py`, `rt_failover.py`,
`rt_pilot.py`, `rt_autohub.py`, `rt_frame.py` (new: the new frame between the real programs; old-format frames on the
air give the red line once while A and the hub keep talking). Tried and dropped: a second copy of a short status answer at the end of each node
burst (more resends in the big-file suite over 5 seeds). Not tested: the SDRs themselves.
