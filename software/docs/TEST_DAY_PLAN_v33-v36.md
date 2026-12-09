# Test day plan – SDR star network, v33 → v36

Written 2026-11-02 for the first hardware day since 2026-10-15; updated 2026-11-03 (v36 hand-over fixes, triage
and the AI debugging guide; build 48b903). **Nothing from v33 on has run on the SDRs yet**, so
this day tests four versions at once. Everything you need is in this one file: what each version added (section 1),
how to set up (sections 2-4), every test with the exact commands and what each window should say (section 5), how to
collect the logs (section 6), what to do when something goes wrong (section 7), how to get help from another AI
(section 8), reference tables (section 9) and a results sheet to fill in (section 10).

Use **one folder for the whole day: `v36_pilot_snr`**. It contains v33, v34 and v35 as well: the command-line
options decide which features are on. Without `--pilot` it behaves like v35, without `--auto-hub` like v34, and
without `--failover` exactly like v33 (the simulator prints identical results for every v33/v34/v35 test with the v36
build). One difference on purpose: v36 no longer loses messages for E that are on their way while the hub role
moves by plan (the button, or the automatic hub choice) - section 1.5. This file is also in that folder, and in the
`October7` folder.

Test numbers T1-T6 are the same as in `docs/DEBUGGING.md` section 10 (the short version of this plan). T0b, T0c, T0d
and T7 are new here, and so is **D**, the demonstration with the **dashboard** (`dashboard.py`, section 1.7): a live
window with the star, every link's quality, the rate over time, failover and hub choice, the SNR of every frame. It
only reads, so it can run during every test.

---

## 0. The day at a glance

| Test | What it proves | Feature (version) | SDR time | Priority |
|---|---|---|---|---|
| **T0a** Preflight on every PC | PCs, files, packages, ports, SDR reachable | all | 15 min, **before** the SDR slot if possible | must |
| **T0b** Baseline at 48 kS/s | the radios and the basic network work in this room today | base (v24-v33) | 10 min | must |
| **T0c** Link test per node | which rates each link carries (radio only, no protocol) | link test (v26) | 15 min | optional |
| **T0d** First look at the SNR | the pilot estimator works on the real radios; every link's SNR | v36 | 5 min | recommended |
| **T1** Adaptive BPSK climb | step-up trials, step down and recovery; first run of 384k/768k | v33 | 15 min | must |
| **T2** QPSK on top | a QPSK trial is kept, or undone without anyone dropping out | v33 | 10 min | optional |
| **T3** Planned hand-over | failover without a crash: hand the hub role to A and take it back | v34 (+ v36 fix) | 10 min | must |
| **T4** Hub crash | a node takes over automatically; the hub comes back and gets the role back | v34 | 12 min | must |
| **T5** Automatic hub choice | listening turns, link measurements, decision, move, hub E as a member; no message lost at the move | v35 (+ v36 fix) | 25 min | must |
| **T6** Pilot SNR | SNR follows the attenuation; the rate gate; frame loss against SNR (the waterfall data) | v36 | 20 min | must |
| **T7** Everything on + long run | all features together for 20-30 min (also the demonstration) | v33-v36 | 20-30 min | if time |
| **D** Demonstration | the network and every feature on the dashboard, for the examiners (bonus marks) | dashboard | 8-10 min | must, on the demo day |

About 3 h of SDR time plus setup. **Short on time?** T0a (before) → T0b → T0d → T1 → T3 → T5 → T6 (steps 1-3),
about 1 h 45 min.

### Golden rules (read these once, they prevent most lost time)

1. **The same folder on every PC.** Copy `v36_pilot_snr` whole (never single files). Preflight prints a `FOLDER
   FINGERPRINT` and every window's status line ends with `build 48b903`: both must be the same on every PC. (A PC
   showing `build f9671d` or `build 9e2200` has an earlier v36 folder of 2026-11-02/03: delete that folder and
   copy it again.)
2. **The same options on every PC** (except `--auto-gain`, which only the hub uses, and `--node X`). In particular
   the `--rates` list must be identical, and `--failover` / `--auto-hub` / `--pilot` go on all PCs or on none.
3. **Start the hub first**, then the nodes (within about a minute).
4. **Stop a station by closing its chat window**, not the black console. The console then stops the flowgraph and
   prints `Diagnostics saved to: ...\logs\diag_<station>_<time>.zip`. Wait for that line before the next test.
5. **Write down the clock time of every action** ("14:05 pressed Hand over on E"). The logs of three PCs are
   compared by time; your notes are what connects them to what you did.
6. **Never regenerate `tranceiver.py` in GRC** and never edit a file on one PC only.
7. **Do not debug for more than ~10 minutes on the day.** Note what you saw, keep the zips, move on to the next test.
   The logs are made so that the problem can be found afterwards. The exception is T0b: if the baseline does not
   work, nothing after it will (section 5, T0b, "if it fails").
8. **Keep the dashboard open on the hub PC** (a second radioconda prompt in the same folder: `python dashboard.py`).
   It follows every new run by itself and only reads - it cannot disturb a test. Take a screenshot (Win+Shift+S)
   whenever it shows something worth reporting.
9. **After a test that did not go as described, triage it at once** (2 minutes, while the next test is set up): copy
   the three new `diag_*.zip` to one PC and run `python triage.py <the three zips>` (section 6). Its FINDINGS say
   what went wrong and point into `docs/AI_DEBUG_GUIDE.md`; that guide says what to do. You will not have the
   author of the software on the day - these two are made to replace him.

---

## 1. What changed since the last hardware day

### 1.1 Where we were on 2026-10-15 (the last SDR day)

* Worked on the SDRs: 48 kS/s and 192 kS/s BPSK, fixed and adaptive (v30); hub automatic gain.
* Partly worked: fixed 192 kS/s QPSK carried pictures but lost lock during a 1 MB file.
* Failed: adaptive steps into QPSK - nodes went offline. The logs of that day showed three causes (below, v33).
* Never run on the SDRs: 384 kS/s and 768 kS/s BPSK in the network, and everything of v33, v34, v35, v36.
* Since 2026-10-17 all antennas are identical (node A's RX antenna used to be ~15 dB weaker).

What stayed the same since then (for orientation): the **polled star** (the hub E polls each node; a node only
transmits when polled, so nodes never collide), **ARQ** (lost frames are re-sent; a double tick ✓✓ means the
receiver has it), **encryption** (RSA → AES with the hub, end-to-end keys between nodes), the hub's **automatic RX
gain** (`--auto-gain`), **adaptive rate** (`--adaptive-rate --rates ...`, the launcher restarts the flowgraph for
each rate in about 4 s), the **fixed packet sync** (the receiver no longer freezes), the QPSK receiver with a second
Costas loop (v32), and the launcher `run_station.py` with its logs and diagnostics zips.

### 1.2 v33 – every step up is a trial, QPSK last (build ff588d)

**Problem (2026-10-15 logs):** a failed step up took 27 s and knocked both nodes offline; the lead-in before every
burst was half as long with QPSK, so receivers had half the time to lock; after every rate switch the hub's automatic
gain misread a node's level by 12 dB and clipped it; a node that lost the hub searched the wrong rates for 35 s.

**What v33 does:**
* **Every step up is a trial** (15 s for BPSK, 20 s for QPSK, longer while the evidence is unclear). If the new rate
  does not work, the network goes back by itself within 15-25 s, without anyone going offline, and that rate is
  blocked for a while (BPSK 1.5-3 min, doubling up to 15 min; QPSK 15 min, doubling up to 1 h).
* **QPSK comes last:** all BPSK rates first; QPSK only above the fastest BPSK rate in `--rates`, and only when the
  links are nearly perfect (95 % of polls answered, ≤ 1 % frame loss).
* **BPSK is judged by what it delivers:** the ARQ repairs loss, so a faster rate with some loss is kept if it still
  carries more (768k with 15 % loss ≈ 106 kbit/s, 384k without loss 63 kbit/s).
* The lead-in lasts as long with QPSK as with BPSK (3 BPSK frames by default); the hub's gain control reconnects
  at once after a switch; a node that loses the hub waits at the lowest rate (where the hub goes); received files
  go to `C:\Users\<you>\SDR_received_files` when the program folder's path is too long for Windows.

**Switch on:** `--adaptive-rate --rates <list>` on every PC (as before).
**You see:** `[Rate] Switching the network to ...`, `[Rate] Trying ...`, `[Rate] ... confirmed after ...` or
`[Rate] ... did not hold up: <reason>. Back to ...`; node status line `Hub online (384 kS/s, on trial)`.

### 1.3 v34 – the network survives the hub going down (build 7cfddc)

**Problem:** if hub E's PC or SDR fails, the whole network is dead.

**What v34 does:**
* Hub E names **successors** (best links first: normally A then B) in a list signed with its RSA key.
* When no polls are heard for **30 s**, successor #1 restarts its flowgraph with the hub's frequencies (TX 3.4 GHz /
  RX 1.8 GHz) and runs the network as **acting hub** (#2 after 45 s if #1 is gone too). The other nodes check E's
  signature, authenticate with it and carry on. Messages the old hub had not confirmed are re-sent automatically.
* When E comes back it first **listens** (title `- listening`), finds the acting hub, asks for the role back and gets
  it within about 30-50 s.
* Buttons on E: **Hand over hub role** (to successor #1) and **Take the hub role back** - for a demonstration
  without pulling cables.
* Every PC keeps its RSA key and the failover state in the folder `failover_state\` (next to the program).

**Switch on:** `--failover` on every PC (it only works through `run_station.py`).
**Remember:** once `failover_state\` exists (after the first `--failover` run), hub E **listens about 12 s at every
start** (+ about 13 s for each extra mode in `--rates`) before it polls. Its window says so - just wait. If you ever
delete `failover_state\`, delete it on **every** PC (otherwise the nodes refuse E's new key).

### 1.4 v35 – the network chooses its best-placed hub by itself (build b76260)

**Problem:** the whole network runs at one rate, set by the weakest hub ↔ station link. A hub at one end of the
room holds everybody back, while a station in the middle would make every link short.

**What v35 does:**
* Every 10 minutes, while the network is quiet, each node takes a **listening turn** of about 10 s: its flowgraph is
  retuned through its XML-RPC control (no restart) to receive the uplink frequency (1.8 GHz), where the other nodes
  answer the hub, and it measures how strongly it hears each of them. The hub knows its own links from its
  automatic gain.
* The station whose **weakest link is the strongest** becomes the hub, if that is at least **6 dB** better (8 dB to
  move away from E, 4 dB to move back to E) and the network is not already at its fastest mode.
* The move goes through the lowest rate (so nobody is left behind), then the new hub's network climbs. **Hub E
  stays in the network as a member**: its user chats with everybody through the acting hub. **Take the hub role
  back** on E makes E the hub again.
* Button **Choose best hub now** on the station that runs the hub: measure now and decide.
* This is not pilot-based channel estimation: it measures the received strength of normal replies (v36 adds pilots).
* Limit of v34/v35, found in the v36 simulator runs: a message for E that was still waiting at a node in the moment
  the role moved to that node was dropped with an orange `[Failover] 1 message(s) for hub E could not be delivered
  (hub E is gone).` (about 1 move in 25 with chat every 8 s). **Fixed in v36** (section 1.5); the `v34_hub_failover`
  and `v35_auto_hub` folders still have it.

**Switch on:** `--failover --auto-hub` on every PC; the hub also needs `--auto-gain`. (`run_station.py` refuses
otherwise and says what is missing.)

### 1.5 v36 – the SNR of every link, measured with pilots (build 48b903)

**Problem:** the network only knew whether frames arrived, not how good a link is. So every faster mode was tried
blindly (a failed try costs 15-25 s and can lose a message in flight), and when something failed nobody could tell
whether the radio link was weak or something else was wrong.

**What v36 does:**
* Every frame starts with the same 64 bits (the access code and the length header): the receiver knows them in
  advance, so they are **pilots**; once a frame passes its CRC, all its symbols are known too. A new block in every
  flowgraph copy (after the Costas loop that feeds the decoder) uses them to measure, **for every received frame**,
  the SNR at the decision point, the EVM, and a 5-tap estimate of the channel (which separates noise from
  inter-symbol interference). It only listens: nothing in the receiver and nothing on the air changes.
* The app keeps the SNR per link; every node reports its downlink SNR to the hub in its END frames (3 spare
  bytes). Every status line shows it; the logs put it next to the frame loss of every mode.
* With `--adaptive-rate` the hub **predicts** the SNR of the next mode (3 dB more noise per doubling of the rate,
  the same interference) and does not try a mode below 7 dB (BPSK) / 11 dB (QPSK) - there, frames are lost more
  often than not. Marginal modes still get their v33 trial.
* `pilot_report.py` turns a run's logs into **frame-loss-vs-SNR curves of the real radios** (CSV, table, plot).

**Switch on:** `--pilot` on every PC. `--pilot-no-gate` instead: the same measurements and displays, but the rate
decisions stay exactly as in v35 (to collect data for every mode, or to show the SNR while testing v33-v35).
**You see:** `[Pilot] Measuring the SNR of every received frame ...`; hub status `SNR up/down: A 19/18, B 12/11 dB`;
node status `SNR from the hub 17 dB`; `[Rate] Staying at 96 kS/s, not going up to 192 kS/s: predicted SNR ...`.

**Also fixed in v36 (2026-11-03): no message is lost when the hub role moves by plan.** No extra option - it is part
of `--failover`. Until v35 messages still on their way when the role moved by plan (**Hand over hub role**, **Take
the hub role back**, or the automatic hub choice) could be lost: those for E were dropped as if E had crashed, and
E's own were lost without a word. Now:
* The node that takes over keeps its messages for E and passes them on as soon as E is in its network again (as a
  member with `--auto-hub`; as the hub after **Take the hub role back** without it). Its window says
  `[Failover] 1 message(s) for hub E will be delivered when E is in the network again (as a member, or as the hub).`
* With `--auto-hub` the acting hub also keeps the other nodes' messages for E while E is joining as a member (up to
  2 min), and its own user's: `[Auto hub] Hub E is joining this network as a member - your message waits until it
  is there.`
* E's own messages that had not been confirmed yet are sent again: `[Failover] 1 of your message(s) had not been
  confirmed when the hub role moved: they are sent again through the new hub as soon as this station has joined its
  network.` (without `--auto-hub`: `... they are sent again when this station runs the hub again.`) A receiver
  that got one already drops the second copy (if it comes within 5 min).
* When a member E **takes the role back**, its messages still on their way through the acting hub are sent again by
  E as the hub once the nodes have authenticated: `[Failover] 1 of your message(s) had not been confirmed when the
  hub role came back: they are sent again as soon as the nodes have authenticated.` (v35 lost them without a word:
  in the simulator up to 30 of 144 messages sent around the take-back.)
* At **Take the hub role back** under heavy chat, a node could start a second key exchange while the first was still
  under way, and some of the hub's messages then failed with a red `✗ ... not sent` (simulator: 9 of 144 in one run
  of 30). Fixed too.
* After a **crash** (T4) messages for E are still dropped with the orange `... could not be delivered (hub E is
  gone).` - correct there. Kept messages for E are given up after 10 min without E: orange `[Failover] N message(s)
  for hub E were not delivered: E has not been in this network for 10 min.`

### 1.6 All options used today

| Option | On which PC | Since | What it does |
|---|---|---|---|
| `--auto-gain` | hub only | v24 | the hub sets its RX gain per node before each poll (aim −10 dBFS); falls back to the SDR's AGC if anything is wrong |
| `--adaptive-rate --rates L` | every PC, same list | v27 / v33 | the hub moves the whole network between the rates in `L` (e.g. `192000,384000,768000`; `768000q` = QPSK) |
| `--samp-rate R` | every PC | v26 | fixed rate R (default 48000); with `--adaptive-rate`: the starting rate |
| `--failover` | every PC | v34 | hub failover (section 1.3) |
| `--auto-hub` | every PC | v35 | automatic hub choice (section 1.4); needs `--failover`, the hub also `--auto-gain` |
| `--pilot` | every PC | v36 | pilot SNR + the rate gate (section 1.5) |
| `--pilot-no-gate` | every PC | v36 | pilot SNR without the rate gate (rate decisions as v35) |
| `--test --frame-stats` | the two PCs of a link test | v24 / v26 | link test without the protocol (T0c); after `--` on the hub: `--count 20` |
| `--tx-atten dB` | any | v24 | TX attenuation (0-89 dB), e.g. for a node very close to the hub |
| `--sdr-ip` | any | v24 | the SDR's address (default 192.168.1.10) |

### 1.7 The dashboard (`dashboard.py`, in every folder from v33 on)

A separate window with everything the network does, live: the star with every link coloured by its quality and
the polls and replies moving along it; the rate and modulation over time with every trial (confirmed or failed);
polls answered, frame loss, RX gain and level per node; throughput; every transfer with its progress and ARQ
re-sends; who runs the hub over time (v34), the measured links between all stations and the hub decisions (v35);
the SNR of every link and of every received frame, EVM and channel taps (v36 `--pilot`); the receive level with each
node's burst in its poll slot; CPU, flowgraph restarts, O/U; every event. Six tabs: Overview, Links, Traffic,
Failover / hub choice, Radio, Events.

It reads the station's own log files (`logs\<station>_<time>\`) and listens to two broadcasts of the flowgraph
(level output 5557, pilot estimator 5558); it never sends anything, so it cannot change a test - close it any time.
It was added to v33, v34 and v35 too, without changing any of their files (same builds). Details:
`docs/DASHBOARD.md`.

```
python dashboard.py                    live: follows the newest run in logs\ (start it next to run_station.py)
python dashboard.py --light            light colours for a projector (or the light/dark button)
python dashboard.py --replay logs\hub_20261105_141002            a finished run again (also a diag zip)
python dashboard.py --replay logs\hub_20261105_141002 --speed 0 --screenshot hub.png   one picture per tab
python dashboard.py --selftest         checks itself: DASHBOARD SELF-TEST PASSED
```

---

## 2. The day before

- [ ] Copy to a USB stick: the folder `v36_pilot_snr` **and** `v36_pilot_snr.zip`; for fallback and comparison also
      `v35_auto_hub`, `v34_hub_failover`, `v33_trial_qpsk_last` and `v30_adaptive_rate_fixed` (v30 is what worked
      on 2026-10-15).
- [ ] Print this file, or have it open on a laptop; print section 10 (results sheet) once per person taking notes.
- [ ] Decide who operates which PC (E, A, B) and who takes notes and photos.
- [ ] Bring: **long Ethernet cables (5-10 m) for the SDRs** - what matters is where the radio and its antennas are,
      so with long cables you move the SDRs (T1, T5) and leave the PCs where they are; tape measure, sticky notes
      (to label PCs and SDRs), a metal box or aluminium foil (to weaken a link in T1), a phone (photos of the
      setup, a stopwatch).
- [ ] Optional: run `python preflight.py hub` on your own PC to see what the report looks like (without an SDR the
      SDR check fails - that is expected).

---

## 3. Setting up in the lab (30-40 min, ideally before the SDR slot)

### 3.1 Roles

| PC | Station | Transmits on | Receives on |
|---|---|---|---|
| PC-E | hub **E** | 3.4 GHz | 1.8 GHz |
| PC-A | node **A** | 1.8 GHz | 3.4 GHz |
| PC-B | node **B** | 1.8 GHz | 3.4 GHz |

Label every PC and SDR with a sticky note. Keep the same SDR on the same PC all day. (With failover any station may
temporarily run the hub; the launcher swaps that station's frequencies by itself.)

### 3.2 SDR and Ethernet (each PC has its own SDR, all at 192.168.1.10 - that is fine, each is on its own cable)

1. Connect the ANTSDR E200 to the PC's Ethernet port with its cable; power it; wait about a minute for it to boot.
2. Give the PC's Ethernet adapter a fixed address: Windows Settings → Network & Internet → Ethernet → IP assignment
   → Edit → Manual → IPv4 on → IP address `192.168.1.100`, subnet mask `255.255.255.0`, no gateway → Save.
3. In a command prompt: `ping 192.168.1.10` must answer (times below 1 ms).
4. If possible switch off the adapter's power saving (Device Manager → Network adapters → the Ethernet adapter →
   Properties → Power Management → untick "Allow the computer to turn off this device"); put the PC on mains power
   and "Best performance", and stop it from sleeping.

### 3.3 Antennas and placement

* TX antenna on the TX port and RX antenna on the RX port, as used since 2026-10-17 (identical antennas everywhere).
* Antennas upright, at least 0.5 m from walls and metal.
* For T0b-T4 and T7: the three stations 1-2 m apart (a triangle) with a clear view of each other.
* For T5 a line with an obstacle - see T5. Take a photo of every arrangement and note the distances.
* Use the long Ethernet cables: move the SDR with its antennas, not the PC.

### 3.4 Software

1. Copy the folder `v36_pilot_snr` to a **short path** on every PC, e.g. `C:\SDR\v36_pilot_snr` (long paths broke
   file saving before). Copy the whole folder from the USB stick, not from another lab PC (so no logs or
   `failover_state` travel along).
2. Open the **radioconda prompt** (the one you use for GNU Radio) and go to the folder: `cd C:\SDR\v36_pilot_snr`.
   Every command in this file is typed there.
3. Synchronise the PC clocks (Settings → Time & language → Date & time → Sync now) - the logs compare better.
   On the hub PC open a **second** radioconda prompt in the same folder for the dashboard (`python dashboard.py`);
   put its window on the projector or a second screen if there is one.
4. Close heavy programs (video, browsers with many tabs, cloud sync, Windows Update downloads).
5. If Windows asks whether Python may use networks, allow it (only local ports are used).

---

## 4. How every test is run

### 4.1 Starting

1. PC-E: type the hub command of the test and press Enter. The black console prints lines starting with
   `[station]`, `[flowgraph]` and `[app]`; after about 5 s the hub window opens (later than that with
   `--failover`, see 1.3).
2. PC-A and PC-B: type their commands (within a minute of the hub).
3. Write the start time on the results sheet.
4. The dashboard on the hub PC (started once, in its own prompt) switches to the new run by itself within 3 s:
   its header shows `Hub E - runs the hub` and a green `LIVE`.

### 4.2 What a healthy start looks like (every PC)

Console (also in `logs\<station>_<time>\station.log`):
```
[station] ... sdr_link.py build 48b903 - must be the same on every PC
[station] ... flowgraph ...tranceiver_v23_worked.py: BPSK, samp_rate 48000, sps 4, ..., md5 de54466203c0dc2d224023457a325bb6 (= the tranceiver.py that worked on 2026-10-08)
[station] ... flowgraph copy: packet sync: fixed 64-byte frames instead of correlate_access_code_bb_ts (...)
[station] ... flowgraph copy tranceiver_station_hub.py contains: level output, gain control, frequency control, fixed packet sync
[station] ... starting flowgraph: python -u ...tranceiver_station_hub.py --tx-freq 3400000000 --rx-freq 1800000000
[flowgraph] [run_station] packet sync: fixed 64-byte frames (self-test passed)
[flowgraph] [run_station] level output on tcp://127.0.0.1:5557 (mean power per 5 ms)
[flowgraph] [run_station] RX gain + frequency control on http://127.0.0.1:18080      (hub, and every PC with --failover)
[flowgraph] [run_station] pilot estimator: per-frame SNR on tcp://127.0.0.1:5558 (BPSK, self-test passed: ...)   (--pilot)
[station] ... starting app: python -u ...hub.py --auto-gain --watch-levels ...
```
A node without `--failover` lists only `level output, fixed packet sync` in its copy; with `--failover` also `gain
control, frequency control`; with `--pilot` every copy also lists `pilot estimator`. Any line starting with `ERROR`,
or `WARNING: the SDR ... does not answer ping`, means: stop and fix it (section 7).

Windows: the hub's title is `Node E - Master Hub (High-Speed Switch)`, a node's `Node A (High-Speed Client)`. The
first line says `[System] Hub started. PHY: ... Build 48b903.` / `[System] Node A started. PHY: ... Build 48b903.`
The status line at the bottom of every window shows the state all the time (section 9.3).

### 4.3 Sending things (any window)

* **Send To** list at the top: a node, `E (Hub)`, or `Broadcast`. Type in the text field and press Enter.
* **Urgent**: the next message goes ahead of everything else.
* **📎 Attach**: a picture (shown in the chat), a sound (played), or any other file. **📁 File**: any file exactly as
  it is. **✖ Cancel my transfers** appears while something is being sent.
* Ticks on a node: `✓ Delivered to Hub` / `✓ Hub has ... - forwarding…` (the hub has it), then `✓✓ Delivered to B`
  (B has it). On the hub: `✓ Delivered to Node A`; broadcasts: `✓ Broadcast delivered to 2 of 2 node(s)`.
* Rough transfer times for a 100 KB file: 48 kS/s ≈ 2.5 min, 192k ≈ 40 s, 384k ≈ 20 s, 768k ≈ 10 s.

### 4.4 Stopping

Close the chat windows (the X). Each console stops its flowgraph and prints `Diagnostics saved to:
...\logs\diag_<station>_<time>.zip`. Wait for that line, then the PC is free for the next test. (Ctrl+C in the
console does the same.) Do not close the black console first. If a new start complains that a port is in use, an old
Python is still running: wait a minute or end `python.exe` in Task Manager.

---

## 5. The tests

### T0a – Preflight on every PC (15 min; before the SDR slot if possible)

**Why:** it finds in 1 minute what would otherwise cost SDR time: a missing package, different files on one PC, a
port held by an old program, an SDR that does not answer, a folder that cannot be written.

**Commands** (no station may be running on that PC):
```
PC-E:   python preflight.py hub
PC-A:   python preflight.py node --node A
PC-B:   python preflight.py node --node B
```
And on every PC the dashboard's own check (a few seconds, no window):
```
python dashboard.py --selftest
```
It must end with `DASHBOARD SELF-TEST PASSED`.

Once, on any one PC while it does not run a station (about 13 min, opens windows by itself - leave them alone):
```
python preflight.py hub --app-test
```

**What you should see:** sections "Python and packages" (`[OK  ]` for numpy, pyzmq, PyQt5, cryptography, GNU Radio
3.10.12.0, gr-iio, gr-zeromq, ...), "Program files" with a build per file and the flowgraph md5 `(= the one that
worked on 2026-10-08)`, `FOLDER FINGERPRINT xxxxxxxx`, "Local ports" all free, "Folders" writable, "Failover state"
(`none yet` on the first day), "SDR at 192.168.1.10" (ping answers, `this PC reaches it from 192.168.1.100`, the
`iio_info` result), "Frequency control for --auto-hub (v35)" two `[OK  ]` lines, "Pilot estimator for --pilot
(v36)" three `[OK  ]` lines (its self-test for BPSK and QPSK on this PC's numpy, and the copies of this PC's
flowgraph with it), "Self-test" (five simulated runs: basic link, takeover, hand-back, listening turns and a move,
pilot SNR), and at the end:
```
READY.  FOLDER FINGERPRINT xxxxxxxx - check it is the same on every PC.
```
`--app-test` adds the real windows with `--failover`, with `--failover --auto-hub` and with `--adaptive-rate --pilot`
against a simulated radio; all three must pass.

**Pass:** `READY` on every PC, **the same fingerprint on every PC**, `DASHBOARD SELF-TEST PASSED` on every PC.
Warnings (`[WARN]`) are allowed - read them.

**If it fails:** each `[FAIL]` line is followed by `->` and the fix. The usual ones:

| FAIL | Fix |
|---|---|
| GNU Radio / gr-... cannot be imported | you are not in the radioconda prompt |
| port 5555/5556/5557/5558/18080 busy | an old flowgraph or app still runs: close it (Task Manager → python.exe), or wait a minute (`closing`) |
| SDR does not answer ping | cable, SDR power (wait a minute after power-on), the adapter's address (3.2) |
| a program file is missing / fingerprints differ | copy the whole folder again from the USB stick |
| flowgraph md5 is NOT the one that worked | copy the folder again; never regenerate it in GRC |
| folder not writable | copy the folder to `C:\SDR\` |

**Note:** the fingerprint of every PC, the warnings. The report is saved as `logs\preflight_<station>_<time>.txt`.

---

### T0b – Baseline: the basic network at 48 kS/s (10 min)

**Why:** this is the configuration that worked before (fixed 48 kS/s BPSK, automatic gain). If it works, the room,
the radios, the cables and the PCs are fine, and every later problem is about the new features.

**Placement:** the three stations 1-2 m apart.

**Commands:**
```
PC-E:   python run_station.py hub --auto-gain
PC-A:   python run_station.py node --node A
PC-B:   python run_station.py node --node B
```

**Steps and what you should see:**
1. Console of every PC: the healthy start of 4.2, the same `build 48b903` everywhere.
2. Hub window within about 10-20 s:
   `[Gain] Automatic receive gain is ON: the hub sets its RX gain for each node before it answers (target -10 dBFS,
   range ... dB). Self-test passed: the noise floor moved N dB when the gain went from ... to ... dB.`
3. Hub: `[Network] Node A is online.`, `[Security] Node A Authenticated.` (B likewise), and per node
   `[Gain] Node A: replies arrive at -NN dBFS with RX gain NN dB; the hub now uses NN dB for Node A.`
   Status line: `48 kS/s | Online: A* 40 dB, B* 38 dB | ... | auto gain ON ... | build 48b903` (`*` =
   authenticated).
4. Each node: `[Network] Authenticating with Hub...`, then `[Security] Hub Connection Authenticated (AES Secured).`
   Status line: `Hub online (48 kS/s), authenticated`.
5. Chat: A → B (`[Security] Negotiating key with B...`, `[Security] E2EE Channel Locked with Node B.`, then
   `✓✓ Delivered to B`), B → A, A → `E (Hub)`, E → A, E → Broadcast (`✓ Broadcast delivered to 2 of 2 node(s)`),
   A → Broadcast.
6. A picture (📎 Attach, a JPEG of 20-50 KB) from A to B: it appears in B's chat (takes 30-60 s at 48k). Chat
   during the transfer still gets through.
7. A small file (📁 File, ~10 KB) from E to B: B shows a link to the saved file.
8. Close all three windows (4.4).

**Pass:**
- [ ] both nodes authenticated within 60 s, nobody shows a red line
- [ ] every chat arrived with ✓✓, the picture and the file arrived
- [ ] `auto gain ON` on the hub (if it says OFF, note the reason - the network works without it, but T5 needs it)

**If it fails** (the only test worth debugging on the spot - nothing later can work without it):
1. A node says `Hub not heard ...`: is the hub running? Same options? Frequencies: the node's console must show
   `--tx-freq 1800000000 --rx-freq 3400000000`, the hub's `--tx-freq 3400000000 --rx-freq 1800000000`. Antennas on
   the right ports? Stations closer (0.5 m)?
2. A node says `[Network] This node hears the hub, but the hub does not hear this node ...`: the node's TX side or
   the hub's RX side (antenna, port, distance).
3. Still nothing: run the same test from the `v30_adaptive_rate_fixed` folder (what worked on 2026-10-15) with the
   same commands. If v30 works and v36 does not, the zips of both runs will show why - continue with T0c/T1 only if
   v36's baseline works at least sometimes.
4. Run the link test T0c at `--samp-rate 48000` to see whether frames get through at all.

**Dashboard (hub PC):** Overview - both nodes green in the star, blue dots (polls) going out and green dots
(replies) coming back, `Nodes online 2 / 2`; Traffic tab - the picture's transfer with its progress and `Re-sent`;
Links tab - the RX gain the hub chose for each node. A screenshot of the Overview for the report.

**Note:** the auth times, the `[Gain] Node X: ...` numbers for A and B, the picture's transfer time.

---

### T0c – Link test per node (optional, about 15 min)

**Why:** measures each link at each rate without the network protocol, so a later failure can be blamed on the
radio link or on the protocol. It also gives numbers for the report.

**Commands** (one node at a time; close the other node's window; start the node first, then the hub):
```
PC-A:   python run_station.py node --node A --test --samp-rate 384000 --frame-stats
PC-E:   python run_station.py hub --test --node A --samp-rate 384000 --frame-stats -- --count 20
```
Repeat with `192000` and `768000`, then for node B (`--node B` on both PCs).

**What you should see:** the hub prints one line per burst and after about 45 s a summary ending in
```
RESULT rate 384 kS/s | answered 20/20 | downlink loss 0.5 % | uplink loss 1.0 % | 20 probes / 20 replies per burst
```
(If the node never answers: `The node never answered ...`.) Close both windows after the RESULT line.

**Good link at that rate:** all bursts answered, downlink and uplink loss below about 2 %, few CRC failures in the
frame statistics of both `summary.txt`. The network's highest usable rate is the highest rate every node passes.

**Dashboard:** link tests have no protocol log - the dashboard stays on the previous run (`LOG QUIET`). Normal.

**Note:** the RESULT line of every node and rate.

---

### T0d – v36: first look at the SNR (5 min, recommended)

**Why:** the pilot estimator runs for the first time on the real radios. If it works, every later test can show the
SNR of every link (with `--pilot-no-gate`, which leaves every rate decision as in v35), and every later failure
becomes easier to explain: a weak radio link shows as a low SNR, anything else does not.

**Placement:** as T0b.

**Commands:**
```
PC-E:   python run_station.py hub --auto-gain --pilot
PC-A:   python run_station.py node --node A --pilot
PC-B:   python run_station.py node --node B --pilot
```

**Steps and what you should see:**
1. Every console: `flowgraph copy ... contains: level output, ..., fixed packet sync, pilot estimator` and
   `[flowgraph] [run_station] pilot estimator: per-frame SNR on tcp://127.0.0.1:5558 (BPSK, self-test passed: 8
   frames, SINR 16.4 dB (set 16.4 dB))`.
2. Within about 30 s every window: `[Pilot] Measuring the SNR of every received frame (...)`.
3. Hub status line: `SNR up/down: A 18/18, B 17/16 dB` (numbers vary; `-` during the first seconds). Nodes:
   `SNR from the hub 18 dB`. Chat a little.
4. The two numbers of each link (measured at the hub / reported by the node) should be within a few dB of each other.
   At 1-2 m the values are probably around 15-20 dB: the receiver has no matched filter, so its own inter-symbol
   interference (expected 18-20 dB below the signal) limits what the status line shows even when the noise is far
   lower - the 60-s lines (step 5) show the noise-only SNR separately.
5. After a minute each console prints `[run_station] pilot estimator (60 s): N frames (M passed the CRC, ...): pilot
   SNR median ... dB, whole-frame SINR ... dB, noise-only SNR ... dB, ISI ... dB below the signal; channel ...; X % of
   one CPU core`. **M must be close to N**, X small. Note the noise-only SNR and the ISI of the hub's line.
6. Close all windows.

**Pass:**
- [ ] SNR on every status line, both directions of a link within a few dB
- [ ] in the 60-s lines, nearly every frame passed the CRC; CPU below 10 %

**Decide:** if T0d passed, add **`--pilot-no-gate`** to every command of T1-T5 (on every PC). The SNR then shows
during those tests without changing any decision, and the logs record it next to every mode's frame loss (the data
for T6's curves come for free). If anything looked wrong (no SNR, M much smaller than N, SNR values that make no
sense, CPU above 20 %), run T1-T5 without it and note what you saw.

**If it fails:**
* No `pilot estimator` in a `contains:` line: that PC does not run the v36 folder.
* `[run_station] WARNING: pilot estimator not available (...)`: the reason is in the line (port 5558 taken? see
  preflight's "Pilot estimator" section). The flowgraph runs normally without it.
* `0 passed the CRC` while chat works: the CRC convention differs from the one assumed. The pilot SNR is still right;
  note it (docs/PILOT.md section 8) and carry on.

**Dashboard:** Links tab, SNR chart - one solid (uplink) and one dashed (downlink) line per node; Radio tab - one dot
per received frame (SNR and EVM) and the channel taps, straight from the estimator. The `Weakest link SNR` tile.

**Note:** each link's SNR (both directions); the hub's 60-s line (noise-only SNR, ISI, the channel taps).

---

### T1 – v33: adaptive BPSK climb with trials (15 min)

**Why:** first run of 384k and 768k BPSK in the network, and of v33's trials: each step up must either be
confirmed or be undone by itself, without anyone going offline.

**Placement:** as T0b (1-2 m).

**Commands:**
```
PC-E:   python run_station.py hub --auto-gain --adaptive-rate --rates 192000,384000,768000
PC-A:   python run_station.py node --node A --adaptive-rate --rates 192000,384000,768000
PC-B:   python run_station.py node --node B --adaptive-rate --rates 192000,384000,768000
```
The network starts at 192 kS/s (the lowest rate in the list). If T0d passed, add `--pilot-no-gate` to all three
commands (it changes no decision; the trial reports then end with `SNR up ... / down ... dB`).

**Steps and what you should see:**
1. Start as usual; both nodes authenticated at 192 kS/s (status `Hub online (192 kS/s), authenticated`).
2. Chat a little in all directions (the hub needs about 30 frames per node to judge a link). After about 20-40 s
   of clean links the hub says:
   `[Rate] Switching the network to 384 kS/s (every link clean: A 100% of polls answered, 0.0% of frames lost;
   B ...) - waiting for every node to confirm...`
3. Every console: `RATE-SWITCH 192 kS/s -> 384 kS/s (asked for by the app): stopping the flowgraph`, then
   `RATE-SWITCH: flowgraph for 384 kS/s started (0.5 s after the request; switch #1)`; the new flowgraph needs about
   4 s more to open the SDR, so expect 5-10 s without traffic.
4. Every window: `[Rate] Now running at 384 kS/s (...)`. Hub: `[Rate] Trying 384 kS/s (62.7 kbit/s): every node must
   answer reliably for 15 s, otherwise the network goes back to 192 kS/s by itself.` Node status lines:
   `Hub online (384 kS/s, on trial), authenticated`.
5. After 15-60 s, either `[Rate] 384 kS/s confirmed after 15 s (A 13/13 polls answered, 0.0% of 28 frames lost;
   B ...) - the network stays at 384 kS/s, 62.7 kbit/s.` and about 10-20 s later the same for 768 kS/s
   (125.3 kbit/s); or `[Rate] 768 kS/s did not hold up: <reason>. Back to 384 kS/s now; 768 kS/s is tried again in
   1.5 min at the earliest.` (3 min if it clearly did not work) - also a correct result (v33 working as designed);
   it tries again later.
6. While it climbs: send a picture A → B and a file of 200-500 KB E → B; chat during the transfer.
7. **Make B's link bad:** cover B's antennas with the metal box / foil, or carry B 10 m away or behind a wall. Within
   about 15-20 s the hub says `[Rate] Switching the network to 384 kS/s (Node B lost NN% of its frames) - waiting
   ...`. (If B drops out completely: `[Network] Node B is offline.`, the network goes to the lowest rate and B
   comes back there.)
8. **Restore B's link.** After 20 s or more of clean links the network climbs again (new trials), back at the top
   within about 1-3 minutes.
9. Close all windows.

**Pass:**
- [ ] at least 384 kS/s confirmed (write down the highest confirmed rate - T2 needs it)
- [ ] every failed trial went back by itself within about 25 s, and nobody stayed offline longer than ~30 s
- [ ] the picture and the file arrived; chat was delivered during switches
- [ ] step down when B's link was bad, climb back after it was restored

**If it fails:**
* Never climbs, gray lines `[Rate] Staying at 192 kS/s, not going up to 384 kS/s: <reasons>.` - the reasons say
  which link is not clean enough (polls answered, frames lost, no downlink report yet). Move the stations closer;
  chat a bit more (it needs frames to judge).
* `[Rate] Switch to ... cancelled: B did not confirm (...)`: B does not hear the hub well, or B was started without
  `--adaptive-rate` / with another `--rates` list.
* Every trial fails at once (`no node answered`): that rate does not work on these radios at all - T0c at that rate
  shows whether the link itself fails. Continue with T2 using a lower top rate.
* A console shows a traceback after `RATE-SWITCH`, or a station stays at `SWITCHING`: note the time, close
  everything, repeat once; if it repeats, continue with fixed rates (`--samp-rate 192000`) for the other tests.

**Dashboard:** Overview, Mode chart - every step up is a blue mark (trial) followed by a green (confirmed) or red
(failed) one; while B's antenna is covered, its link turns yellow/red in the star, its frame loss rises (Links tab)
and the mode steps down (yellow mark).

**Note:** times of every Switching / Trying / confirmed / did not hold up line with its reason; the highest confirmed
rate; the file's transfer time; how long the step down and the climb back took.

---

### T2 – v33: QPSK on top (optional, 10 min)

**Why:** shows that a QPSK step is either kept or undone cleanly (on 2026-10-15 it knocked both nodes offline).

**Commands:** as T1, with QPSK added above the highest BPSK rate T1 confirmed - on **every** PC:
```
if T1 confirmed 768k:    --rates 192000,384000,768000,768000q
if T1 stopped at 384k:   --rates 192000,384000,384000q
```
(For example `python run_station.py hub --auto-gain --adaptive-rate --rates 192000,384000,768000,768000q` and
`python run_station.py node --node A --adaptive-rate --rates 192000,384000,768000,768000q`.)

**What you should see:**
1. The BPSK climb of T1. Every console's line `adaptive rate: flowgraph copies prepared for 192 kS/s, 384 kS/s,
   768 kS/s, 768 kS/s QPSK; starting at 192 kS/s` includes the QPSK mode, and no line `ERROR: the flowgraph copy
   ... has no QPSK carrier pre-correction` appears.
2. At the top BPSK rate, if the links are nearly perfect: `[Rate] Switching the network to 768 kS/s QPSK ...`, then
   `[Rate] Trying 768 kS/s QPSK (250.7 kbit/s): every node must answer reliably for 20 s, ...`.
3. Either `... QPSK confirmed after N s ...` or `[Rate] 768 kS/s QPSK did not hold up: <reason>. Back to 768 kS/s
   now; 768 kS/s QPSK is tried again in 15 min at the earliest.`
4. If the links are not good enough for QPSK, it is not even tried: gray `[Rate] Staying at 768 kS/s, not going up
   to 768 kS/s QPSK: ...` (every 5 min) - also a valid result.
5. Chat during the QPSK trial.

**Pass:**
- [ ] QPSK confirmed, **or** the failed QPSK trial was undone within about 25 s with nobody offline and every chat
      delivered

**Dashboard:** the Mode chart shows the QPSK step (`768k Q`) with its trial mark.

**Note:** whether QPSK was tried, the result and the reason.

---

### T3 – v34: planned hand-over and take-back (10 min)

**Why:** the failover machinery (successors, role switch with a flowgraph restart on new frequencies, the nodes
following the acting hub, the hand-back) without a crash.

**Placement:** as T0b. One fixed rate (48 kS/s) keeps it simple. (If T0d passed, `--pilot-no-gate` may be added to
every command of T3 and T4 too.)

**Commands:**
```
PC-E:   python run_station.py hub --auto-gain --failover
PC-A:   python run_station.py node --node A --failover
PC-B:   python run_station.py node --node B --failover
```

**Steps and what you should see:**
1. On the first `--failover` start E's console says `failover: hub E starts as the hub at once (no successor was ever
   named, so no node can have taken over)`. (From the second start on it listens first - 1.3.)
2. Hub window: `[Failover] Hub E runs the network (term 1) - ...`, after both nodes authenticated:
   `[Failover] If this hub fails, Node A, Node B take over (in this order).` Status line starts `Hub E (term 1) |`.
   The button **Hand over hub role** is visible.
3. Node A: `[Failover] Hub E named this node successor #1: if the hub fails, this node takes over after 30 s without
   it.` Node B: `... successor #2 ... after 45 s ...`.
4. Chat once in every direction.
5. **Press Hand over hub role on E** (note the time). E: `[Failover] The hub role moves to Node A in 5 s (...)`, then
   `[Failover] Node A now runs the network.`; E's console `ROLE-SWITCH hub -> node ...`; E's title ends with
   `- listening`, the button becomes **Take the hub role back**.
   (v36) Send one text A → E and one E → A within those 5 s. Normally both arrive at once. If one was still on its
   way when the role moved, its sender says so in gray (A: `[Failover] 1 message(s) for hub E will be delivered when
   E is in the network again (as a member, or as the hub).`; E: `[Failover] 1 of your message(s) had not been
   confirmed when the hub role moved: they are sent again when this station runs the hub again.`) and it arrives
   after step 9.
6. Node A: `[Failover] The hub role was handed to this node - this node now runs the network (term 2). Chat goes on
   as before; the other nodes join in a few seconds.`; A's console `ROLE-SWITCH node -> hub at 48 kS/s ...
   TX 3.400 GHz / RX 1.800 GHz` and `ROLE-SWITCH: flowgraph started as hub (...)`; A's title ends with
   `- ACTING HUB`. Expected within about 10-25 s after the button.
7. Node B: `[Failover] The network is now run by Node A (term 2).` and `[Security] Node A is a successor endorsed by
   hub E - authenticating.`; B's status `Hub = Node A (term 2), Hub online (48 kS/s), authenticated`.
8. Chat A → B and B → A. (E cannot send while it only listens: `[Failover] Not sent: ..., and hub E is only
   listening. Use 'Take the hub role back' first.` - correct. A text B sends to `E (Hub)` now is shown in A's window:
   A runs the hub, and a listening E is not in the network. With `--auto-hub` (T5) it is passed on to E.)
9. **Press Take the hub role back on E** (note the time). E: `[Failover] Asking for the hub role back...`; A:
   `[Failover] Hub E is back - handing the network back to it in a few seconds.`; within about 25-40 s E: `[Failover]
   Hub E runs the network (term 3). (...)`, titles back to normal, B follows E.
10. Chat once in every direction, then close all windows.

**Pass:**
- [ ] A ran the network within ~25 s of the button; B followed and authenticated; chat A ↔ B worked
- [ ] E got the role back within ~40 s; chat in every direction afterwards
- [ ] (v36) no orange `... could not be delivered (hub E is gone)` at the hand-over; the texts of step 5 arrived

**If it fails:**
* No successor messages: one PC without `--failover` (check the `starting app:` line in each console).
* A never becomes hub: A's console must show the ROLE-SWITCH; a traceback there → flowgraph.log.
* B does not join A: B's log `hub change: the network is run by A`? If not, B does not hear A's polls (A's TX on
  3.4 GHz now: antennas!). `[Security] Not connecting to the hub run by A: ...` → section 7.

**Dashboard:** Failover / hub choice tab - `Who runs the hub` steps from E to A and back. On E's PC the header
says `listening` while A runs the network; a dashboard on A's PC says `ACTING HUB` and puts A in the star's middle.

**Note:** times of the button presses and of each window's messages.

---

### T4 – v34: hub crash (12 min)

**Why:** the real failover: the hub disappears without warning.

**Commands:** the same as T3 (all with `--failover`). Because `failover_state\` exists now, E listens about 12 s
before it starts polling: `[Failover] Listening for about 12 s whether a node runs the network already...`, then
`[Failover] Hub E runs the network (term N). (...)`. Wait until both nodes are authenticated and show their
successor lines.

**Steps and what you should see:**
1. Chat once in every direction.
2. **Crash the hub** (note the time): close E's chat window. (Variant, if time: unplug E's SDR Ethernet cable
   instead - see step 7.)
3. Nodes: polls stop; status `Hub not heard for N s ...`. After about 30 s, node A: `[Failover] No hub heard for a
   while - this node now runs the network (term N). Chat goes on as before; ...`, A's console `ROLE-SWITCH node ->
   hub ...`, A's title `- ACTING HUB`.
4. Node B within about 45 s of the crash: `[Failover] The network is now run by Node A (term N).`, `[Security] Node A
   is a successor endorsed by hub E - authenticating.` Messages that were not confirmed before the crash are re-sent
   (`[Failover] Re-sending your text to ...`); messages for E: `[Failover] N message(s) for hub E could not be
   delivered (hub E is gone).` (correct after a crash; at a planned move v36 keeps them - T3, T5).
5. Chat A → B, B → A.
6. **Start E again** after at least a minute, with the same command (note the time). E's console: `failover: hub E
   starts on the node frequencies and listens for an acting hub first (...)`; E's window: `[Failover] Listening for
   about 12 s ...`, then `[Failover] Node A runs the network (term N). Hub E waits for it to hand the network back.`
   A: `[Failover] Hub E is back - handing the network back to it in a few seconds.` Within about 50 s E: `[Failover]
   Hub E runs the network (term N+1). (...)`; A is a node again, B follows.
7. Variant (cable): unplug E's SDR cable for about 60 s. A takes over as in step 3; E's console shows SDR errors and
   restarts. Plug the cable back in: the nodes tell E that A runs the network, E listens and gets the role back
   as in step 6.
8. Chat in every direction, close all windows.

**Pass:**
- [ ] A took over within ~45 s of the crash, B joined, chat A ↔ B worked
- [ ] E got the role back within ~60 s of its restart; chat afterwards
- [ ] no message silently lost (each one either delivered or reported as not delivered)

**If it fails:** nobody takes over → were all started with `--failover`, did A get its successor line, is A's own SDR
delivering samples? (A takeover happens only at the lowest rate of `--rates` and only if A had heard a hub since it
started.) Two hubs for a long time → note it, it should resolve within about a minute (`redirect` lines in the
logs).

**Dashboard:** start one on A's PC as well: after the crash its header turns to `ACTING HUB`, the star shows A in
the middle and E offline. E's dashboard shows `LOG QUIET` after the crash and follows E's new run by itself when E
is started again.

**Note:** the crash time, the takeover time, when B joined, E's restart time and when it was hub again.

---

### T5 – v35: automatic hub choice (25 min)

**Why:** the network measures all its links and moves the hub role to the best-placed station.

**Placement (this decides the result):** put the stations in a line **E – A – B**, about 4-6 m apart, ideally so that
E and B have **no line of sight** (around a corner, through a doorway, behind a metal cabinet), while A sees both.
With a plain line in free space the advantage is only about 6 dB, which may not reach the 8 dB needed to move
away from E. Photograph the arrangement and note the distances.

**Commands** (768000 at the top so that "already at the fastest rate" does not stop the move):
```
PC-E:   python run_station.py hub --auto-gain --failover --auto-hub --adaptive-rate --rates 48000,96000,192000,384000,768000
PC-A:   python run_station.py node --node A --failover --auto-hub --adaptive-rate --rates 48000,96000,192000,384000,768000
PC-B:   python run_station.py node --node B --failover --auto-hub --adaptive-rate --rates 48000,96000,192000,384000,768000
```
E listens first (failover state exists): about 12 s + 13 s per extra mode ≈ 1 min. Just wait. (If T0d passed,
`--pilot-no-gate` may be added to every command: the decision still uses v35's measurements.)

**Steps and what you should see:**
1. Every console: `flowgraph copy ... contains: level output, gain control, frequency control, fixed packet sync`
   (the **frequency control** is what the listening turns use).
2. Hub: `[Gain] Automatic receive gain is ON ...`, both nodes authenticated; the status line ends with
   `| auto hub: next check in N min`. The button **Choose best hub now** is visible on E.
3. Let the rate settle (1-3 min, `[Rate]` lines). With B far from E it should stay below the top rate. Note the rate.
4. **Press Choose best hub now on E** (note the time). E: `[Auto hub] Measuring the links now (2 listening turns of
   about 10 s each, while the network is idle) - the decision follows.`
5. Node A, then node B (about 20 s apart): `[Auto hub] Measuring how well this station hears the others (about 10 s;
   messages wait meanwhile).` and about 10 s later `[Auto hub] Listening turn done: hears B -66 dB.` (numbers
   vary). During its turn a node's status line says `Measuring links (listening turn, 4 s) - messages wait until it
   ends`; nobody goes offline.
6. E (after both turns): either
   `[Auto hub] Links measured (weakest link with hub E: E-B -75 dB; with hub A: A-B -66 dB). The hub role moves to
   Node A: its weakest link is 9 dB stronger.`
   or `[Auto hub] Links measured (...). The hub stays: <reason>.` - note the reason and the numbers. Possible
   reasons: `E is already the best hub`; `hub A would make the weakest link only 4.5 dB stronger (8 dB needed ...)`
   (then make E-B worse - more distance or an obstacle - and press the button again); `the network already runs at
   its fastest mode (...)`; `hub A's weakest link (to B) is only estimated (...)`.
7. If it moves: the network first steps down to 48 kS/s (`[Rate] Switching the network to 48 kS/s ...`), about 8 s
   later `[Failover] The hub role moves to Node A in 5 s (...)`; A becomes `- ACTING HUB` (its console
   `ROLE-SWITCH node -> hub`), E's title ends with `- member (a node runs the hub)` and its status line reads
   `Hub E (member) - Node A runs the network (term N) at 48 kS/s, authenticated`. Then A's network climbs (new
   `[Rate] Trying ...` lines in A's window) - note the rate it reaches and compare with step 3.
   **Chat on during the move (v36):** as soon as E's title ends with `- member (a node runs the hub)` - E is still
   joining, its status line says `looking for the network...` or `authenticating...` - send A → E, B → E and E → B,
   one text each. A's window: `[Auto hub] Hub E is joining this network as a member - your message waits until it is
   there.` (v35 refused this one: `[Failover] This node runs the network now - pick another destination.`) All three
   must arrive within about 15 s after E's status line says `authenticated` (simulator: 1-5 s; E needs about 25-30 s
   from the switch to that point). Other gray lines of section 1.5 may appear too - correct. An orange `[Failover] 1
   message(s) for hub E could not be delivered (hub E is gone).` at this planned move would be a v36 bug: note the
   time and the window, send the message again, continue. (A red `✗ ...` line for a text sent just as the rate
   changes is the old rate-switch limit: the sender is told; send it again.)
8. Chat E → B, B → E (B sends to `E (Hub)`), E → A, A → E, a broadcast from E; a picture E → B. All must arrive
   (they are relayed through A).
9. **Press Take the hub role back on E**: the network goes to the lowest rate, E becomes the hub again, A and B
   follow it. (v36) Keep chatting while it happens: E → A, E → B, A → E and B → E, one text each right after the
   button and again when E's window says `Hub E runs the network`. All must arrive (after A and B have authenticated
   with E). E may say `[Failover] 1 of your message(s) had not been confirmed when the hub role came back: they are
   sent again as soon as the nodes have authenticated.` - correct. In v35, E's texts of these seconds were often lost
   without a word.
10. Rearrange the radios so that E is in the middle (carry A's or B's SDR to the other side of E: B – E – A) and press
    **Choose best hub now** again: expected `[Auto hub] Links measured (...). The hub stays: E is already the best
    hub.`
11. If time allows, leave it running 15 minutes with some chat: a round starts by itself every 10 minutes while the
    network is quiet; nobody should go offline and nothing should be lost.
12. Close all windows. `summary.txt` of E has an "auto hub" section.

**Pass:**
- [ ] both listening turns completed (`Listening turn done`), no IIO errors in the nodes' consoles at the retune,
      nobody offline during the turns
- [ ] a decision line with numbers; with the line/obstacle arrangement: the role moved to A
- [ ] after the move: E chats with A and B (relayed), the network climbed higher than with E as hub
- [ ] (v36) the texts sent during the move (step 7) and during the take-back (step 9) all arrived; no orange
      `could not be delivered` at either
- [ ] Take the hub role back works; with E in the middle the hub stays

**If it fails:**
* No `[Auto hub]` lines at all: `--auto-hub` (or `--failover`) missing on a PC - see each console's `starting app:`.
* `[Auto hub] No automatic hub choice: this hub's automatic receive gain is not on (...)`: E needs `--auto-gain` and
  a passed gain self-test (`[Gain]` lines).
* A turn ends at once with `cannot change rx_freq/tx_freq`: that PC's flowgraph copy has no frequency control (an
  old folder?) - the console's `contains:` line must list `frequency control`.
* A node's console shows SDR (IIO) errors at the retune: its flowgraph restarts by itself and the node is back
  within seconds. Note the time; continue.
* The role moves back and forth: measurements differ a lot between rounds (people walking, doors) - note it.

**Dashboard:** Failover / hub choice tab - the listening turns appear as marks, `Measured links` fills with the path
gain of every pair (green = strongest), then the decision; after the move E's header says `member (Node A runs the
hub)` and the star has A in the middle. A screenshot of that tab for the report.

**Note:** the rate before the move, the `[Auto hub] Links measured (...)` line (numbers!), the move time, the rate
after the move, the chat results, the take-back time.

---

### T6 – v36: pilot SNR (20 min)

**Why:** shows that the SNR is a real measurement (it follows the attenuation), that the hub skips a mode the SNR
says cannot work instead of trying it, and collects the data for frame-loss-vs-SNR curves of the real radios.

**Step 1 – the SNR follows the attenuation (fixed rate, about 8 min).** Placement as T0b.
```
PC-E:   python run_station.py hub --auto-gain --pilot --samp-rate 192000
PC-A:   python run_station.py node --node A --pilot --samp-rate 192000
PC-B:   python run_station.py node --node B --pilot --samp-rate 192000 --tx-atten 0
```
Chat now and then. After 1-2 minutes note the hub's `SNR up/down` for B. Then close **only B's window**, wait for its
console's `Diagnostics saved`, and start B again with `--tx-atten 10`; then `20`; then `30` (1.5-2 min each; write
down the clock time of every change and the numbers).
* Expect: B's uplink SNR (the first number on the hub) goes down step by step; B's downlink number (the second, B's
  own report) and A's numbers stay where they were. The exact values are in the hub's protocol.log, `PILOT Node B ...`
  lines every 30 s: the **noise-only SNR** there should drop about 10 dB per step; the status-line number drops less
  at first (it is capped by the receiver's own inter-symbol interference, ~18-20 dB), then 1:1. At the last step B may
  drop out - that is the bottom of the waterfall.
* The hub's automatic gain raises its RX gain for B as B gets weaker (`[Gain] Node B: ...` lines): the level stays
  about the same, the SNR is what drops.

**Step 2 – the rate gate (about 6 min).** Make B's link weak enough to carry a middle rate but not the top: B far from
E or behind an obstacle - or simply keep `--tx-atten 20` on B.
```
PC-E:   python run_station.py hub --auto-gain --pilot --adaptive-rate --rates 48000,96000,192000,384000,768000
PC-A:   python run_station.py node --node A --pilot --adaptive-rate --rates 48000,96000,192000,384000,768000
PC-B:   python run_station.py node --node B --pilot --adaptive-rate --rates 48000,96000,192000,384000,768000 --tx-atten 20
```
* Expect: the network climbs (v33 trials, now with `SNR up ... / down ... dB` in each report), then stops: the hub's
  window says `[Rate] Staying at <X>, not going up to <Y>: predicted SNR Node B -> hub at <Y>: <Z> dB (needs >= 7 dB;
  <W> dB now at <X>)`, and there is **no** `[Rate] Trying <Y>` line. Nobody goes offline, chat works.
* If it climbs to 768 kS/s anyway, B is too strong: raise its `--tx-atten` (restart B only) and wait. If B cannot
  even stay online at 48 kS/s, it is too weak: lower its `--tx-atten` (e.g. 10).

**Step 3 – the same without the gate (about 6 min).** Close all windows; start all three again with
`--pilot-no-gate` instead of `--pilot` (everything else the same). Now the hub **tries** `<Y>`: `[Rate] Trying <Y>
...`, then `[Rate] <Y> did not hold up: ...` - the try v36 avoids. protocol.log: `RATE-TRIAL <Y> FAILED after ... (...,
SNR up ... / down ... dB)`. (If the try passes instead, the gate is too strict for these radios - note the numbers.)

**Step 4 – the waterfall data (after the session):** on the hub PC
```
python pilot_report.py logs\<the hub's log folder of a T6 run>        (also works on a diag_*.zip)
```
It writes `pilot_<folder>.csv` next to the log and prints the frame loss per 1-dB SNR bin, for BPSK and QPSK (with
matplotlib installed also a plot, `pilot_<folder>.png`). Run it on the hub's folders of T0d, T1 (if it ran with
`--pilot-no-gate`), and T6 steps 1-3. Where the loss reaches about 50 % is where the gate's thresholds belong (now
7 dB for BPSK, 11 dB for QPSK - `PILOT_MIN_DB` in `sdr_link.py`).

**Pass:**
- [ ] step 1: B's uplink SNR fell with every attenuation step (noise-only ~10 dB per step), A's numbers did not
- [ ] step 2: the network stopped below the top with a `predicted SNR` reason and no failed trial
- [ ] step 3: without the gate that mode was tried, and failed

**If it fails:**
* The SNR does not change with the attenuation: note the hub's RX gain for B (`[Gain]` lines) and the 60-s lines;
  docs/PILOT.md section 8.
* Step 2 stops lower than step 3 can go (a trial passes in step 3 that step 2 never tried): the thresholds are too
  strict for these radios - keep the logs, `pilot_report.py` shows the right values.
* No SNR at all: T0d "if it fails".

**Dashboard:** step 1 - Links tab, SNR chart: B's uplink line steps down with every attenuation step, the others
stay; Radio tab: B's per-frame dots drop. Step 2 - Events tab: `Staying at ... predicted SNR ...`, and the Mode chart
has no red mark. Step 3 - a red mark (the failed trial) at the mode that step 2 skipped.

**Note:** B's SNR at each attenuation (both numbers); the rate step 2 stopped at and its reason; step 3's trial
reports; the CSV file names.

---

### T7 – Everything on: long run and demonstration (20-30 min, if time)

**Why:** all features together, for a longer time; also the run to show to others.

**Placement:** as convenient (1-3 m).

**Commands:**
```
PC-E:   python run_station.py hub --auto-gain --failover --auto-hub --pilot --adaptive-rate --rates 48000,96000,192000,384000,768000
PC-A:   python run_station.py node --node A --failover --auto-hub --pilot --adaptive-rate --rates 48000,96000,192000,384000,768000
PC-B:   python run_station.py node --node B --failover --auto-hub --pilot --adaptive-rate --rates 48000,96000,192000,384000,768000
```
(If T6 showed problems with the estimator, leave `--pilot` out.)

**Suggested sequence (about 20 min):**
1. Start; wait for the climb. Chat all directions; a picture A → B; a 500 KB file E → B.
2. Weaken B's link (box/distance) → step down; restore → climb back (v33).
3. Hand over hub role on E → A runs the network; chat; Take the hub role back (v34).
4. Close E's window → A takes over after ~30 s; chat A ↔ B; start E again → E gets the role back (v34).
5. Choose best hub now on E (v35) - with the T5 arrangement for a move. Watch the SNR on the status lines (v36).
6. Leave it running with a chat every minute or two for 15 minutes.
7. Close all windows; compare the `summary.txt` counters (section 9.6): offline events, failed transfers, internal
   errors should be 0 or explained by what you did.

**Pass:** every action did what it did in its own test; nothing stuck for more than a minute; no `[Internal]` line.

---

### D – The demonstration with the dashboard (8-10 min; bonus marks)

**Why:** the examiners expect a dashboard. Everything the network does is on it, live, with numbers - and it
cannot disturb the network (it only reads).

**Set-up:** the T7 commands (or, if something misbehaves, the simplest set that works: drop `--pilot`, then
`--auto-hub`, then `--failover`, section 7). Placement for the hub move (step 6): the T5 line E – A – B. The hub PC:
the chat window on one side, the dashboard (`python dashboard.py`, `--light` for a projector) on the other or on the
projector. A second person sends the messages from the node PCs while you talk.

**Script (say what is on the screen, point at it):**
1. **Overview** - "Hub E polls every node in turn: blue dots go out, green dots come back. The colour of each link
   is its quality, measured all the time: polls answered, frames lost, the RX gain the hub sets per node, the SNR."
   Point at the tiles: mode, nodes online, polls answered, traffic.
2. **A picture A → B** (and a chat message) - Traffic tab: the transfer appears, its progress grows, `Re-sent` is the
   ARQ at work; the throughput chart rises. "Every frame the receiver misses is asked for again - that is ARQ."
3. **Adaptive rate (v33)** - Overview, Mode chart: "each step up is a trial (blue); it is kept only if every node
   still answers (green)." Cover B's antenna: its link turns yellow/red, its loss rises (Links tab), the network steps
   down (yellow mark); uncover it: it climbs again.
4. **Pilot SNR (v36)** - Links tab, SNR chart; Radio tab: one dot per received frame. "The receiver knows the first
   64 bits of every frame in advance - access code and length - so each frame measures its own SNR; once its CRC
   passes, all 577 symbols are known. The hub predicts the SNR of the next rate and does not try a rate that cannot
   work." (If the rate is held: Events tab, `predicted SNR`.)
5. **Radio tab, receive level** - "each burst is a node answering in its poll slot - the polled MAC, visible: no two
   nodes ever transmit at the same time, so there are no collisions."
6. **Automatic hub choice (v35)** - press *Choose best hub now* on E: Failover / hub choice tab - the listening turns,
   the measured links between all pairs, the decision; the role moves to A, the star now has A in the middle, E is a
   member; the network climbs higher than with E as hub. Have the second person send a text to E while E joins:
   "it waits and arrives once E is in the network - nothing is lost when the role moves by plan." *Take the hub
   role back*.
7. **Failover (v34)** - close E's chat window: after ~30 s A takes over (start a dashboard on A's PC beforehand to show
   it there: `ACTING HUB`); start E again: it gets the role back (`Who runs the hub` chart).
8. **Events tab** - "every decision the network took, with its reason", and the counters of the run.

**Afterwards:** `python dashboard.py --replay logs\hub_<date>_<time> --speed 0 --screenshot demo.png` gives one picture per
tab for the report (demo_0.png ... demo_5.png).

**Pass:** every step showed what it should; screenshots taken.

---

## 6. Collecting the logs

* Every start of `run_station.py` writes `logs\<station>_<yyyymmdd_hhmmss>\` in the program folder and a
  `logs\diag_<station>_<time>.zip` (refreshed every minute, written again when the station stops). Preflight
  reports are `logs\preflight_<station>_<time>.txt`.
* **At the end of the day** copy the whole `logs` folder of every PC to the USB stick:
  `TestDay_<date>\PC-E\logs\`, `TestDay_<date>\PC-A\logs\`, `TestDay_<date>\PC-B\logs\`. The zips carry the
  station name and start time, and your results sheet says which test ran when. (Do not copy `failover_state\`: it
  holds the private keys, and it is not needed for debugging.)
* Also keep: a photo/scan of the results sheet, the setup photos, screenshots of anything odd.
* In a zip, read `summary.txt` first; `protocol.log` is the app's full log, `station.log` the launcher's,
  `flowgraph.log` everything the flowgraph printed (section 9.5).
* **Triage a run** (any PC with radioconda, in the v36 folder): `python triage.py <zip of E> <zip of A> <zip of B>`
  (or `python triage.py logs` on one PC: the newest run of every station in that folder). It writes
  `triage_report.txt` next to the zips: FINDINGS first (each with the section of `docs/AI_DEBUG_GUIDE.md` to read),
  then the network, rate, failover, auto hub, pilot SNR, every chat message followed from sender to receiver, the red
  and orange window lines, and one timeline of all three PCs on the hub's clock (it measures how far the PCs' clocks
  differ). It only reads. Keep the report with the zips.
* Every user action is in the logs too (v36): `USER send ... | msg xxxxxx` when someone sends, `USER command
  handover` when a button is pressed, and the receiver's `DELIVER ... | msg xxxxxx` carries the same fingerprint -
  your notes of the times are still useful, but the logs no longer depend on them.
* Pictures for the report from any run, afterwards, on any PC with radioconda: `python dashboard.py --replay
  <run folder or diag zip> --speed 0 --screenshot <name>.png` (one PNG per dashboard tab), or `--replay` without
  `--speed 0` to watch the run again (buttons 1x ... 128x).

---

## 7. When something goes wrong

| What you see | Most likely cause | Do this |
|---|---|---|
| `WARNING: the SDR at 192.168.1.10 does not answer ping` | cable, SDR not booted, adapter address | 3.2; `ping 192.168.1.10` |
| `could not open its network port` / `Address in use` / preflight "port busy" | an old flowgraph or app still runs | close windows; Task Manager → end `python.exe`; or wait a minute |
| `Unable to refill buffer` / `Unable to push buffer` / errors 10053, 10054, 10060 | the SDR's Ethernet link dropped | the launcher restarts the flowgraph by itself; if it repeats: cable, adapter power saving, SDR power |
| many `O` / `U` letters in the console | PC overloaded or the Ethernet link congested | close other programs; use a lower rate |
| a node: `Hub not heard ... (this node runs 48 kS/s: every PC needs the same --samp-rate and --modulation)` | hub not running, different options, swapped frequencies, antennas | compare the commands; check `--tx-freq`/`--rx-freq` in the consoles (4.2) |
| a node: `[Network] This node hears the hub, but the hub does not hear this node ...` | uplink: node TX / hub RX | antennas and ports, distance |
| `[Version] Node A runs ... sdr_link.py than the hub ...` | different files on that PC | copy the folder again (fingerprint) |
| `[Gain] Automatic receive gain is OFF: <reason>` | gain control or level output not working | the network still runs with the SDR's own AGC; note the reason; T5 needs it ON |
| nodes keep going offline and online | weak or very unequal links | stations closer; read orange `[Link] ...` advice lines |
| gray `[Rate] Staying at ..., not going up to ...: <reasons>` | a link is not clean enough for the next rate | normal; the reasons say which; move closer, chat a bit |
| `[Rate] ... did not hold up: <reason>` | the faster rate does not work well enough | normal v33 behaviour; note the reason |
| one red `[Radio] Flowgraph is not accepting data on tcp://127.0.0.1:5555 - is it running?` right at the start or at a switch | the app sent before its connection to the (new) flowgraph was complete (seen in the simulator when the PC was busy) | harmless once; if it repeats every few seconds, the flowgraph is not running |
| `[Radio] The flowgraph stopped delivering samples ...` | flowgraph frozen | restarted automatically |
| `[Radio] Nothing decoded for N s, although the SDR delivers samples ...` | other side silent, out of range, other frequency or rate | as "Hub not heard" |
| nobody takes over after the hub died | `--failover` missing, no successor list yet, not at the lowest rate, A's own SDR not delivering | T4 "if it fails"; wait 45 s |
| `[Security] Not connecting to the hub run by A: its key is not the key of hub E that this node knows` | `failover_state\` deleted on one PC only | close everything, delete `failover_state\` on **every** PC, start again |
| E: `[Failover] Listening for about N s ...` at every start | normal once `failover_state\` exists | wait |
| `[Auto hub] No automatic hub choice: this hub's automatic receive gain is not on` | hub without `--auto-gain`, or its self-test failed | add `--auto-gain` on E; read the `[Gain]` lines |
| a listening turn ends at once: `cannot change rx_freq/tx_freq` | flowgraph copy without frequency control | same folder on every PC; `contains: ... frequency control` |
| `[Auto hub] ... The hub stays: <reason>` | no clearly better station, or already at the fastest rate | the reason says which; T5 placement |
| orange `[Failover] 1 message(s) for hub E could not be delivered (hub E is gone).` | after a crash (T4): correct, E is gone. At a **planned** move (button or auto hub) v36 keeps these messages, so there it is a bug | after a crash: send it again when E is back. At a planned move: note the time and the window, keep that PC's zip, send the message again |
| gray `[Failover] N message(s) for hub E will be delivered when E is in the network again ...`, `[Auto hub] Hub E is joining this network as a member - your message waits until it is there.`, `... had not been confirmed when the hub role moved (came back): they are sent again ...` | v36: messages on their way at a planned move are kept | normal; they arrive once E is a member (or the hub again) |
| orange `[Failover] N message(s) for hub E were not delivered: E has not been in this network for 10 min.` | E did not come back as a member or as the hub within 10 min of the move | send them again when E is back |
| no SNR in the status lines, or orange `[Pilot] No SNR readings from the flowgraph ...` | that PC's copy has no estimator (an old folder), or port 5558 is taken | `contains: ... pilot estimator` in the console; preflight |
| `[run_station] WARNING: pilot estimator not available (...)` | its self-test or its port failed | the reason is in the line; everything else runs normally - continue without `--pilot` |
| `[Rate] Staying at ..., not going up to ...: predicted SNR ...` | v36's gate: that link is too weak for the next mode | correct behaviour; to compare, run with `--pilot-no-gate` (T6 step 3) |
| red `[Internal] ...` line, or `[Internal] The protocol engine stopped ...` | a software bug | note the time, close the windows (zips!), start again; report it |
| the window freezes for a while | the window is busy (large picture) | the radio keeps running; wait; after a minute close it |
| dashboard: `WAITING FOR A RUN` | no station run in this folder's `logs\` yet, or the dashboard runs in another folder | start the station first; same folder; or `--logs <folder>\logs` |
| dashboard: `LOG QUIET` | the station stopped or its app froze | look at the station; the dashboard itself is fine |
| dashboard: the receive level says `nothing heard on tcp://127.0.0.1:5557` | the flowgraph on this PC does not run (yet) | everything else on the dashboard still works |
| dashboard shows an old run | the newest run folder belongs to another station on this PC | `--station hub` / `--station A`, or `--folder logs\<run>` |

**If v36 itself seems to misbehave:** repeat the same test with fewer options (without `--pilot`, then without
`--auto-hub`, then without `--failover`). If the problem only appears with v36's folder, the same commands work with
`v35_auto_hub` (no `--pilot`), `v34_hub_failover` (no `--auto-hub`) and `v33_trial_qpsk_last` (no `--failover`) for
comparison - use the same folder on every PC. (v34 and v35 do not have the v36 hand-over fix: there, messages on
their way when the hub role moves can be lost - expected, not a new problem.)

---

## 8. Asking another AI for help on the day

First run `python triage.py <the zips of every PC of that run>` (section 6). Then give the AI, in this order:
`docs/AI_DEBUG_GUIDE.md` (written for exactly this: an assistant with only the logs), `triage_report.txt`, this file,
`docs/LOG_LINES.md` (every log line and the function that writes it), `docs/DEBUGGING.md`, `docs/FAILOVER.md` (for
T3/T4/T7), `docs/AUTOHUB.md` (for T5/T7) and `docs/PILOT.md` (for T0d/T6/T7 or any run with `--pilot`); then the
`summary.txt`, `protocol.log` and `station.log` of every PC from the same run (all inside each PC's `diag_*.zip`, or
the zips themselves if it can open them); `sdr_link.py` and `run_station.py` if it can read code. Then write:

> We run a polled-star SDR network (hub E, nodes A and B) with the v36 software described in AI_DEBUG_GUIDE.md. In
> test `<Tx>` of TEST_DAY_PLAN.md we ran `<the exact run_station.py command of every PC>` at `<time>`. We expected
> `<...>`, but saw `<...>` at about `<time>` on `<PC>`. The attached triage report and logs are from all PCs of that
> run. Follow sections 0 and 3 of AI_DEBUG_GUIDE.md: explain every PROBLEM of the report's FINDINGS, compare the
> hub's and the nodes' logs over the same minutes, and answer with the template of its section 10 (cause, the log
> lines that show it, what to change or test next). Do not assume anything that is not in the logs or the documents.

If it suggests changing code: change it in one copy, then copy the **whole folder** to every PC again and run
preflight (the fingerprint must match everywhere). Keep the unchanged folder for comparison.

---

## 9. Reference

### 9.1 All commands of the day

```
T0a  PC-E: python preflight.py hub          PC-A: python preflight.py node --node A          PC-B: ... --node B
     once: python preflight.py hub --app-test
T0b  PC-E: python run_station.py hub --auto-gain
     PC-A: python run_station.py node --node A                       PC-B: python run_station.py node --node B
T0c  PC-A: python run_station.py node --node A --test --samp-rate 384000 --frame-stats
     PC-E: python run_station.py hub --test --node A --samp-rate 384000 --frame-stats -- --count 20
T0d  PC-E: python run_station.py hub --auto-gain --pilot
     PC-A: python run_station.py node --node A --pilot                                                (B likewise)
T1   PC-E: python run_station.py hub --auto-gain --adaptive-rate --rates 192000,384000,768000
     PC-A: python run_station.py node --node A --adaptive-rate --rates 192000,384000,768000          (B likewise)
     (T1-T5: add --pilot-no-gate on every PC if T0d passed)
T2   as T1 with --rates 192000,384000,768000,768000q   (or 192000,384000,384000q)
T3   PC-E: python run_station.py hub --auto-gain --failover
     PC-A: python run_station.py node --node A --failover                                             (B likewise)
T4   as T3
T5   PC-E: python run_station.py hub --auto-gain --failover --auto-hub --adaptive-rate --rates 48000,96000,192000,384000,768000
     PC-A: python run_station.py node --node A --failover --auto-hub --adaptive-rate --rates 48000,96000,192000,384000,768000   (B likewise)
T6   step 1: PC-E: python run_station.py hub --auto-gain --pilot --samp-rate 192000
             PC-A: python run_station.py node --node A --pilot --samp-rate 192000
             PC-B: python run_station.py node --node B --pilot --samp-rate 192000 --tx-atten 0   (then 10, 20, 30)
     step 2: every PC --pilot --adaptive-rate --rates 48000,96000,192000,384000,768000 (hub + --auto-gain;
             B + --tx-atten 20)
     step 3: as step 2 with --pilot-no-gate instead of --pilot
     step 4: python pilot_report.py logs\<hub log folder>
T7   as T5 with --pilot
D    hub PC, second prompt: python dashboard.py   (--light for a projector; --selftest in T0a on every PC)
     afterwards: python dashboard.py --replay logs\<run> --speed 0 --screenshot <name>.png
any  after a test that went wrong: python triage.py <zip of E> <zip of A> <zip of B>   (writes triage_report.txt)
```

### 9.2 Fixed facts

| | |
|---|---|
| Stations | hub E (id 254), nodes A, B (ids 1, 2); C, D exist in the software |
| Frequencies | hub TX 3.4 GHz / RX 1.8 GHz; nodes TX 1.8 GHz / RX 3.4 GHz; a listening turn: RX 1.8 GHz, TX parked at 2.45 GHz |
| Rates (payload) | 48k BPSK 7.8 kbit/s, 96k 15.7, 192k 31.3, 384k 62.7, 768k 125.3; QPSK doubles (768k QPSK 250.7) |
| Local ports on every PC | 5555 (to the flowgraph), 5556 (from the flowgraph), 5557 (level output), 5558 (pilot estimator, v36), 18080 (XML-RPC control) |
| SDR | ANTSDR E200, Pluto firmware v0.34, 192.168.1.10; Pluto rate 768 kS/s; a flowgraph restart takes ~4 s |
| Flowgraph | `tranceiver_v23_worked.py`, md5 de54466203c0dc2d224023457a325bb6 - never regenerate |
| Builds | v33 ff588d, v34 7cfddc, v35 b76260, v36 48b903 (the status line and the console show it). A PC that shows `f9671d` or `9e2200` has an earlier v36 folder (2026-11-02/03): copy the folder again (the dashboard says `v36 OLD`) |

### 9.3 Status lines (bottom of each window)

* Hub: `Hub E (term N) | 384 kS/s | Online: A* 40 dB, B* 35 dB | uplink: A | downlink queue: N frames | auto gain ON
  | rate 384 kS/s adaptive | auto hub: next check in 8 min (* = authenticated) | build 48b903`
  (`Hub E (term N)` only with `--failover`; `rate ... on trial` / `rate ... -> ...? (N confirmed)` / `SWITCHING to
  ...` during switches; `auto hub: asking A` / `listening turn of A` / `measuring (next: B)` during a round.)
* Node: `Hub online (384 kS/s), authenticated | E2EE with: B`, or `... on trial`, `Hub not heard for N s ...`,
  `Hub not heard - waiting for it at 48 kS/s`; with failover `Hub = Node A (term 2), Hub online ...`.
* v36 with `--pilot`: the hub's line also has `| SNR up/down: A 19/18, B 12/11 dB` (measured at the hub / reported
  by the node), every node's `| SNR from the hub 17 dB`.
* Acting hub (a node): title `- ACTING HUB`, status like the hub's. Hub E while it listens: title `- listening`;
  E as a member (v35): title `- member (a node runs the hub)`, status `Hub E (member) - Node A runs the network ...`.

### 9.4 Window messages by feature

| Prefix | Feature | Examples |
|---|---|---|
| `[Network]` | base | `Node A is online.` / `is offline.` / `Authenticating with Hub...` / `Hub restarted - re-authenticating.` |
| `[Security]` | base | `Node A Authenticated.` / `Hub Connection Authenticated (AES Secured).` / `E2EE Channel Locked with Node B.` |
| `[Gain]` | auto gain (v24) | `Automatic receive gain is ON ...` / `is OFF: <why>` / `Node A: replies arrive at -NN dBFS ...` |
| `[Link]` | base | advice when one node's replies arrive much less often than another's |
| `[Rate]` | adaptive rate (v27, v33) | `Switching the network to ...` / `Trying ...` / `... confirmed after ...` / `... did not hold up: ...` / `Now running at ...` / `Hub not heard for N s - waiting for it at ...` |
| `[Failover]` | v34 | `Hub E named this node successor #1 ...` / `If this hub fails, Node A, Node B take over ...` / `The hub role moves to Node A in 5 s` / `No hub heard for a while - this node now runs the network` / `The network is now run by Node A` / `Hub E is back - handing the network back ...` / `Listening for about N s ...` / (v36) `N message(s) for hub E will be delivered when E is in the network again ...` / `N of your message(s) had not been confirmed when the hub role moved ...` (`... came back ...`) |
| `[Auto hub]` | v35 | `Measuring the links now ...` / `Measuring how well this station hears the others ...` / `Listening turn done: hears B -66 dB.` / `Links measured (...). The hub role moves to Node A ...` / `The hub stays: ...` / (v36) `Hub E is joining this network as a member - your message waits until it is there.` |
| `[Pilot]` | v36 | `Measuring the SNR of every received frame ...` / `No SNR readings from the flowgraph although frames arrive ...` |
| `[Radio]` | base | flowgraph alarms (section 7) |
| `[Version]` | base | different `sdr_link.py` on two PCs |
| `[Internal]` | base | a software error - report it |

### 9.5 Files in each `logs\<station>_<time>\` (and in its zip)

| File | Contents |
|---|---|
| `summary.txt` | read first: counters, warnings, network/gain/rate/failover/auto-hub/pilot events, last HEALTH lines |
| `protocol.log` | the app: every protocol event; `MSG` = every window message (with its colour, e.g. `{red}`); `HEALTH` every 10 s; `USER` = every action of the window's user; `msg xxxxxx` = the fingerprint of a chat message / picture / file, the same at sender and receiver |
| `station.log` | the launcher: flowgraph copy contents, starts/restarts, `RATE-SWITCH` / `ROLE-SWITCH`, ping, CPU |
| `flowgraph.log` | everything the flowgraph printed (SDR errors, `O`/`U`, tracebacks, packet sync reports, pilot estimator lines) |
| `app_console.log`, `ping.log`, `cpu.log`, `sysinfo.txt` (also the PC's clock and time zone), `network.txt`, `sdr_info_*.txt`, `flowgraph_used*.py`, `failover_state/state_*.json` (zip only; never the keys) | details (docs/AI_DEBUG_GUIDE.md section 2 explains every file) |

### 9.6 `summary.txt` counters worth a look after each test

flowgraph restarts (normal: 1 per rate or role switch), SDR not answering ping (0), IIO stream errors (0),
tracebacks (0), nodes offline/online (a few at start), polls timed out (small), internal errors / watchdog (0),
transfers failed (0), trials started/passed/failed (T1/T2), role switches / takeovers / hub changes (T3/T4), auto
hub rounds / turns / turns with a problem / decisions (T5), pilot estimator summaries / PILOT lines / step ups held
by the SNR (T0d, T6; plus a "pilot SNR" section).

---

## 10. Results sheet (print one per note-taker)

Date: ____________   Room: ____________   Who ran E / A / B: ____________________________

| Test | Start time | Result (pass / partly / fail) | Key numbers | Notes (times of actions, odd messages) |
|---|---|---|---|---|
| T0a preflight | | E __ A __ B __ | fingerprints: E ________ A ________ B ________ | |
| T0b baseline 48k | | | auth A ___ s, B ___ s; gain A ___ dB / ___ dBFS, B ___ dB / ___ dBFS; picture ___ s | |
| T0c link test | | | A: 192k ____ 384k ____ 768k ____; B: 192k ____ 384k ____ 768k ____ (answered / DL % / UL %) | |
| T0d first SNR | | | SNR A up/down ___/___, B ___/___ dB; 60-s line: frames ___ CRC ok ___ CPU ___ %; use --pilot-no-gate in T1-T5? __ | |
| T1 BPSK climb | | | highest confirmed ______; failed trials (rate, reason) ______; step down after ___ s; back up after ___ s; 500 KB file ___ s | |
| T2 QPSK | | | tried? __; confirmed / did not hold up: ______ | |
| T3 hand-over | | | button → A hub ___ s; take back → E hub ___ s; texts of step 5 arrived? __ | |
| T4 crash | | | crash → A hub ___ s; B joined ___ s; E restart → E hub ___ s | |
| T5 auto hub | | | rate before ______; links: E-A ___ E-B ___ A-B ___ dB; decision ______; rate after ______; E↔B chat ok? __; texts during move (step 7) / take-back (step 9) all arrived? __ / __ | |
| T6 pilot SNR | | | B up at atten 0/10/20/30: ___/___/___/___ dB (noise only ___/___/___/___); gate stopped at ______ reason ______; no-gate trial ______ | |
| T7 long run | | | duration ___ min; offline events ___; failed transfers ___; internal errors ___ | |
| D demonstration | | | every step shown? __; screenshots ___ | |

Arrangement photos taken: T0b __  T5 __  T6 __  T7 __        Logs copied from E __  A __  B __      pilot_report.py run __
Dashboard self-test passed on E __  A __  B __        dashboard screenshots: T0b __  T1 __  T5 __  T6 __  D __
