# MAC v2 (polled FDD star): root causes of the hub freeze and the new design — 2026-10-07 (updated 2026-10-13, first v24 hardware runs)

Code: `October7/v24/` (sdr_link.py shared by hub.py and file_whatsappRING3.py, run_station.py launcher, linktest.py, radio_emulator.py, netsim.py) and, since 2026-10-12, `October7/v25_add_files_and_priority/` (adds chat_ui.py), `v26_add_sample_rate/`, `v27_add_adaptive_rate/`, `v28_add_qpsk/`, `v29_add_adaptive_modulation/` (each also as a zip next to it). Every folder contains a copy of the `tranceiver.py` that worked on 2026-10-08 (see "flowgraph identity" below).

## Root causes found in v22 (hub.py / file_whatsappRING3.py / tranceiver22.grc)
- **Airtime off by about 30×.** Each 60-byte frame is 72 bytes on air (access code, 2×16-bit length, payload, CRC32) = 576 symbols = **48 ms** at 48 kS/s, sps 4, BPSK. The code assumed 1.5–2 ms. Minutes of backlog built up in the ZMQ PUSH/PULL high-water marks and the GR buffers; then `send()` blocked, which is the hub "freeze".
- **The 0.35 s poll wait is shorter than the ~0.5–0.6 s round trip.** The hub polled the next node while the previous one was still transmitting, which gave uplink collisions only when ≥2 peripherals were present. Up to 500 frames (24 s) could go out per poll, and the duplicate poll copies each triggered a response.
- **The idle event was global.** Late or any replies ended the wait, so polling ran faster than the air rate.
- **Thread race.** The GUI thread deleted `tx_sessions` while the TX thread was building frames; the resulting KeyError killed the TX thread silently.
- **The RX loop busy-spun** on leftover bytes.
- **ARQ:** the missing set only grew, NACKs reset retries, receivers NACKed dead sessions forever, and relays were end-to-end per frame.
- Emulated reproduction: 1 node gives a 60 s TX backlog; 2 nodes give ~2000 frame collisions in 200 s and no peer messages delivered.

## v2 design (sdr_link.py, PROTOCOL_VERSION 2)
- **TxPacer:** Python models antenna time and stays ≤0.3 s ahead. It adds lead fillers when the stream starts from silence and trailing fillers to flush the Pluto TX buffer.
- **Uplink MAC:**
  - Each POLL carries a sequence number, a grant in frames, and up to 8 status-request sids (v24: was 9). Fixed offsets: byte 44 = lead-in the node must use, bytes 45–46 = sender build id; 40–43 reserved.
  - The node answers once per sequence number and ends its burst with END: sequence, pending, urgent, up to 8 waiting sids, epoch; bytes 45–46 = build id.
  - The hub waits for that END or for the worst-case window before polling the next node.
  - Scheduling: urgent first, then bulk rotation (~7 s target), idle keepalive polls (≥4 s, ≤25% of the uplink), and absent-node probes (8 s when quiet, 30 s when busy; every 2 s for a minute after a node drops out).
- **ARQ:** hop-by-hop selective repeat. Status is pulled via POLL/END, with NACK bitmaps of 344 chunks per frame, and a session ends only on an explicit ACK.
- **Relay:** cut-through store-and-forward at the hub, with DELIVERED/FAILED receipts to the original sender.
- **Threading:** one engine thread owns all protocol state; the GUI talks to it via commands and Qt signals.
- **Crypto:**
  - Same scheme: RSA-OAEP with the hub, Fernet E2EE between peers.
  - Leaner encoding: raw Fernet tokens and DER public keys.
  - Restarts are detected via an epoch and trigger re-authentication.
  - A peer that can't decrypt sends PING-with-hashes, and the sender re-keys and resends those messages.
  - Known weakness: public keys are not authenticated, so the hub or a peer can be impersonated (MITM). Control frames and PING are unauthenticated, and replays are not rejected.

## Hardware findings
- **2026-10-08, timing recovery:** the replacement symbol sync (`IR_PFB_MF` + ML TED, untuned loop parameters) made the hub flip node A online/offline. The original Mueller & Muller `symbol_sync` works and stays active.
- **2026-10-08, near-far:** with node B ~0.1 m and node A ~1.5 m from the hub, the hub heard A in only 8 of 60 polls but B in 250 of 255. The hub's Pluto RX in `fast_attack` AGC sets its gain on the strong node B and recovers too slowly for A's reply. All three SDRs within 0.5 m: everything worked.
- **2026-10-08, IIO 10054 reset:** the node flowgraph printed `Unable to refill buffer ... (10054)` and then stopped streaming while its window stayed open (frozen plots); later it crashed with 0xC0000409.
- **2026-10-13, first v24 hardware runs (build 7d51c0; hub, A, B; 13:22–13:42):**
  - **RX packet-extractor lockup in the flowgraph (all versions so far).** `correlate_access_code_bb_ts` takes the 16-bit length from any header whose two copies match and tags `packet_len` = 8×length; the tagged `repack_bits_bb(1,8)` then needs the whole packet in its input buffer (max 65,535 items). A damaged header with length > 8191 bytes freezes the RX chain for good (`block_executor :error: sched: <block repack_bits_bb (33)> is requesting more input data than we can provide. ninput_items_required = 262656` = 8×0x8040; node A: 131584 = 8×0x4040, right after an `O` overflow). Happened on the hub (13:41:02, ~43 s outage until the launcher's stall restart) and on node A (13:30:09, ~40 s). Shorter wrong lengths make the correlator deaf for 8×length bits without any message. Our frames are always 64 bytes after CRC, so the fix is a fixed-length extractor in the launcher's copy (not yet done); quick mitigation: treat that scheduler error as a flowgraph fault and restart at once.
  - **Node A's link unstable in both directions, B fine.** With auto gain the hub measured A's reply level (at 0 dB gain) jumping between about −55 and −77 dBFS from one reply to the next while B stayed at −44.5 ±1 dB; lost A replies were the weak ones. A missed 10–30 % of polls (B ~0 %). Run without auto gain: A's uplink near perfect 13:24–13:33, then 5 of 5 replies lost at 13:34. A's SDR also dropped off Ethernet at 13:40:39 (IIO 10054, ping lost 4.5 s, flowgraph aborted and restarted) — the same error as 2026-10-08. Suspects: A's SDR power, antenna/SMA, placement/movement, or A's oscillator offset; swap test proposed.
  - Auto gain itself worked: self-test 66 dB, per-node gains learned (A ~53–61 dB, B 33–35 dB), fallback and recovery after the hub flowgraph restart.
  - Set-up slips caught by the launcher: hub started once from plain Python (no gnuradio); hub SDR not reachable for the first 44 s (booting); node A once had ports 5555–5557 still in use by another process.
  - Hub `Nothing decoded for 6 s` alarms fire while the hub polls absent nodes C/D; mostly not real faults.
- **2026-10-10, the real `v23/tranceiver.py`** (checked from the user's PC) differs from what the .grc in the package suggests:
  - it has only `InFile`, `rx_freq`, `tx_freq` parameters, and its defaults are the *node's* frequencies (RX 3.4 GHz, TX 1.8 GHz);
  - RX gain 70, TX attenuation 5, AGC rate 1e-4 / max gain 2.0 are fixed numbers in the code, so `--rx-gain` etc. on the command line would make it exit;
  - it has two rational resamplers (TX interpolation first, then RX decimation);
  - its `tranceiver23.grc` is newer than the generated file.

## v24 additions (2026-10-10, not yet run on the SDRs)
- **Robustness, automatic:** per-node adaptive lead-in (up to 10 fillers), then up to 3 s of uplink quiet time before a weak node; automatic per-node reply-window slack after late replies; plain-language link advice every 30 s (near-far vs weak link); build-id exchange with red `[Version]` warnings; an orange warning when the hub restarts before confirming a relayed message.
- **Automatic RX gain at the hub (opt-in `run_station.py hub --auto-gain`):**
  - The hub knows who replies next, so before each poll it sets its RX gain to that node's learned value, aiming at −10 dBFS mean. The level is learned from a per-slot level measurement, also for replies that could not be decoded.
  - Gain control goes over XML-RPC (127.0.0.1:18080, get/set_rx_gain and get/set_rx_gain_mode); levels arrive on ZMQ 5557 as one mean power per 5 ms.
  - The flowgraph starts in its own AGC mode. The app switches it to manual, then runs a self-test: the noise floor at 70 dB vs 0 dB with the uplink quiet ~1.5 s, repeated if a burst interferes. If anything fails (self-test, control, level data, internal error), it puts the RX back into the Pluto's AGC, so the outcome is never worse than without auto gain.
  - It learns a saturation ceiling (protects against an unexpected sample scale; gr-iio fc32 is 1/2048, verified in the 3.10 source) and adds lead-in when gain writes are slow.
  - TX attenuation control at the nodes was designed but dropped at the user's request (hub-side gain first).
- **Launcher (`run_station.py`):** no .grc change is needed. It writes a working copy of the generated flowgraph and:
  - adds a level tap after the resampler that the Pluto *source* feeds, on every station (heartbeat; `[run_station]` messages);
  - adds the XML-RPC gain control for `--auto-gain`;
  - writes settings the flowgraph has no parameter for into the copy;
  - switches on Python faulthandler;
  - restarts flowgraphs that exit, report an IIO stream error, or stall (the app reports `FLOWGRAPH-STALLED` when level samples stop);
  - switches QuickEdit off so a click in the console cannot freeze the pipes;
  - checks Python, files, ping and a stale .grc before starting.
- **Diagnostics per station** (`logs/diag_<station>_<time>.zip`, refreshed every minute or less often for big logs):
  - `summary.txt`, `station.log`, `protocol.log` with a HEALTH line every 10 s (per-node counters, received level, gains, app CPU, engine work time), `flowgraph.log`, `app_console.log`, `ping.log`;
  - `sysinfo.txt` (versions, file builds, settings), `network.txt`, `sdr_info_start/end.txt` (iio_info), `flowgraph_used.py`;
  - `protocol_crash.txt`: faulthandler output, plus all thread stacks written by an engine watchdog if the protocol engine stalls for 15 s.

## Results
- Simulated at 48 kS/s, all passing on 2026-10-10 (build 7d51c0):
  - netsim suite, three 10%-loss load runs with 20 KB images, and 8 nodes;
  - near-far with the AGC model: A −20 dB 126/126 delivered, previously 85/126;
  - auto-gain scenarios, all messages delivered and no nodes offline: levels 12/22/35 dB apart; 4 nodes 33 dB apart at 10% loss; a moving node; churn; level jitter; wrong level scale; slow gain writes; no control; no level data; gain not taking effect (self-test → OFF → AGC);
  - real-time tests of the real apps against the emulator.
- The launcher's flowgraph preparation was run against the user's real `tranceiver.py` with stand-in GNU Radio modules: tap on the RX resampler, XML-RPC mode and gain switching, and settings written into the copy all work.
- Hardware: the checklist in README section 5 starts without auto gain (the known-good v23 behaviour), then adds `--auto-gain`.

## 2026-10-12: flowgraph identity (important for every test)
- `October7/v23/tranceiver23.grc` (mtime 2026-10-08 07:10:34) was saved **20 min after** `tranceiver.py` (06:50:30) was generated, and differs: the TX path uses an `mmse_resampler_xx` with ratio 1/((usrp_rate/samp_rate)·rs_ratio) instead of the x16 `rational_resampler_xxx_1`; both Pluto bandwidths are 20 MHz instead of the sink's 200 kHz. The `.grc` defaults also have TX 3.4 GHz / RX 1.8 GHz (the `.py` the opposite).
- The tranceiver.py that worked (`v23_worked`, identical in v23 and v24) has md5 `de54466203c0dc2d224023457a325bb6`. Rule: **do not regenerate**; v25's launcher logs samp_rate, TX resampler, TX bandwidth and md5 of the flowgraph that ran, and no longer suggests regenerating when the .grc is newer.
- Hard-wired 48 kS/s items in that tranceiver.py, to be patched for higher rates (v26): TX interpolation fixed at 16 (RX decimation is usrp/samp), TX low-pass `firdes.low_pass(1, samp_rate, 20000, 2000)` (cuts the signal from 192 kS/s up), Pluto sink bandwidth 200 kHz (too narrow at 768 kS/s, sps 4: 259 kHz occupied).

## v25_add_files_and_priority (2026-10-12, build e35397, PROTOCOL_VERSION 3, not yet run on SDRs)
- **Files:** `FIL:` messages = format byte, flags (bit0 LZMA), name, size, SHA-256, data. LZMA only if a sample compresses ≥15 %. Max 2.9 MB after compression (65,520 chunks). UI (`chat_ui.py`, shared by hub and nodes): 📁 File (as is), 📎 Attach (picture/sound as before, anything else as a file), confirmation above 3 min estimated, received files saved to `received_files/` with open/folder links, SHA check, Cancel button.
- **Priority classes** in sid bits 28–30: ctl > urgent > text > audio > image > file (urgent = `TXT!`-style header, end to end). Short sessions (≤12 queued) strictly by class; long sessions weighted round-robin (weights 16/8/8/4/2/1). END byte 41 = best queued class+1, 42 = best long-session class+1, 43 bit0 = urgent waiting. Hub polls nodes with urgent first; bulk nodes ordered by class bonus (2 s/class) and shorter turns for file-only nodes.
- **SNACK (ARQ cmd 7):** status frames are bitmap or missing-list, whichever covers more; never more frames than bitmaps; hub grants room for the full status. v24 at 48 kS/s resent everything beyond ~18k chunks per round (1 MB node→node: 31 min vs 24 min in v25, simulated).
- **CANCEL (ARQ cmd 8):** node→hub (repeated in 3 bursts), hub→receivers (3 copies); works even after the hub has the whole file and is still forwarding.
- Bulk receivers (≥1000 chunks) may be absent 120 s (was 25 s) before failing.
- Tried and rejected after measuring: sending short chat frames twice, and polling nodes with control traffic before idle-due polls. Both made the 20-simultaneous-first-messages test slower (43.6 s vs 36 s) and did not improve chat latency under load.
- Logging: TX-NEW / TX-PROG / TX-END (frames sent, % extra, rounds, B/s), RX-NEW / RX-PROG / RX-DONE, DELIVER, FILE-PACKED / FILE-SAVED (sha256, OK/MISMATCH), TX-CANCEL / RX-CANCEL, RX-IDLE-DROP, TX-TIMEOUT; HEALTH adds queued frames/sessions per class and the hub's per-node uplink pending/class; summary.txt counts transfers and lists them.
- Results (netsim, 3 % loss): files intact with SHA check; image started 20 s after a file to the same node arrived ~75 s earlier; three-way uplink contention finishes voice 43 s < image 55 s < file 71 s; max-size file at 768 kS/s in 334 s (197 s air per hop); all v24 tests unchanged or better (8 nodes chat p90 15 s vs 20 s). Real-time app tests against the emulator pass at 48 and 192 kS/s.

## Version plan (agreed 2026-10-12)
v25_add_files_and_priority → v26_add_sample_rate (manual rate up to 768 kS/s, flowgraph patches, linktest ladder) → v27_add_adaptive_rate (network-wide, announced switch, flowgraph-only restart, fallback + scan) → v28_add_qpsk → v29_add_adaptive_modulation. Per-node rates would need parallel demodulators (~4× CPU); considered only after v26 measures CPU headroom.

## v26_add_sample_rate (2026-10-12, build e43c73, not yet run on SDRs)
- `run_station.py --samp-rate {48000,96000,192000,384000,768000}` patches the flowgraph copy: samp_rate; TX rational resampler interpolation 16 → 768000/rate; TX low-pass (20 kHz/2 kHz) scaled with the rate; Pluto TX bandwidth raised to 1.6 × occupied when > 200 kHz (384k: 210 kHz, 768k: 420 kHz). RX chain is per-sample normalised (resampler decimation already usrp/samp; AGC/FLL/symbol sync/Costas per sample). Refuses to start if a patch point is not as expected. Verified on the real tranceiver.py with stand-in GR modules for every rate (all block arguments checked).
- GR 3.10.12 source facts used: rational_resampler with empty taps and fractional_bw 0 → 0.4, design `firdes::low_pass(interp, interp, mid, tw, KAISER, 7)`, works for 1:1; moving_average max_iter has no constraint vs length; fmcomms2 sink set_bandwidth writes out_voltage_rf_bandwidth.
- The launcher now always passes the flowgraph's real samp_rate, sps, usrp_rate, tx/rx buffer to the app (and linktest). `--tx-buffer/--rx-buffer` patch the Pluto buffer sizes. `--frame-stats` injects two Python sink blocks counting `packet_len` tags after the correlator and after the CRC check (detected vs passed, every 10 s to flowgraph.log). `cpu.log`: flowgraph and app CPU every 10 s (psutil, else GetProcessTimes / /proc).
- linktest: burst length ≈ 0.5 s of air (10 frames at 48k … 160 at 768k), `RESULT` line. Rate-ladder procedure in README 0a.
- Hub tops up its TX stream in ≥ 20 ms steps (no per-frame wake-ups at 768k).
- Simulated at 96/192/384/768k: full netsim suite + file suite (sizes scaled with rate) all pass; chat latency median 0.5–0.7 s at ≥ 96k; AutoGain scenarios at 192k/768k all delivered; real apps vs emulator at 384k/768k pass, app CPU < 10 %. Uplink efficiency at 768k: MAX_GRANT 1000 frames = 3 s slots; 960 KB node→node with other traffic 142 s (61 s air per hop).

## v27_add_adaptive_rate (2026-10-12, build 6e8455, PROTOCOL_VERSION 4, not yet run on SDRs)
- Opt-in on every station: `run_station.py ... --adaptive-rate --rates 48000,96000,...` (same list everywhere; the network starts at the lowest). The launcher prepares and checks one flowgraph copy per rate at start (`tranceiver_station_<name>_<rate>.py`), passes `--adaptive-rate --rates` to the app, and on the app's console line `[sdr_link] RATE-SWITCH <rate>` stops the flowgraph and starts the copy for that rate (not counted as a crash; watch_fg skips it).
- Hub `RateControl` (every 10 s): uplink loss from END byte 44 = frames the node sent before END (mod 256) vs frames received (second END copy added to the same entry); downlink loss reported by each node in END byte 43 bits 4–7 (bucketed share of POLL copies missed over 30 s, first/last seq excluded); reply rate. Up one step: all present nodes < 1 % both ways (worst DL report in the window), ≥ 95 % replies, ≥ 60 frames, 120 s window, ≥ 120 s since the last switch, rate not blocked. Down one step: > 5 % loss with ≥ 3 frames lost or < 80 % replies in two consecutive checks, or < 50 % replies at once; rollback when a node present before a step up is lost within ~60 s. Left rates blocked 10 min doubling to 1 h; unconfirmed step-ups blocked 2 min doubling.
- Switch protocol: POLL bytes 40–43 = current code+1, target code+1, phase (1 announce / 2 go), countdown (0.1 s). Nodes confirm in END byte 43 bits 1–3. All present nodes confirmed and ≥ 4 s → three 'go' polls (dest broadcast, grant 0), uplink held ~1 s, then every station restarts its flowgraph; hub gives nodes 15 s grace. Step-down goes ahead without full confirmation after 12 s; step-up is cancelled.
- Safety nets: node that heard the announce but missed the go follows after 6 s of silence; node silent 20 s scans rates (announced, previous, lowest, others; 9 s dwell); hub that hears nobody 25 s after a switch goes back to the previous, then the lowest rate. Switch completion is detected from the level output (gap, then back, +1 s).
- Windows ZeroMQ: libzmq binds with SO_EXCLUSIVEADDRUSE on Windows; a port whose connection was closed from the flowgraph's side may stay blocked during TIME_WAIT. Before each rate request the app disconnects its PUSH/SUB/level sockets (rx thread for SUBs, engine thread for PUSH), waits 0.2 s, prints the request, reconnects 1.5 s later. The launcher logs "could not open its network port" if a bind fails anyway.
- AutoGain fix (also without adaptive): after a slot ends on the first END copy the hub waits one frame before the next poll's gain change; simulations went from 67–343 lost END copies (`gainstep_real`) per scenario to 0, all scenarios still fully delivered.
- Logging: protocol.log RATE-STATS (per-node ul/dl/reply each 10 s), RATE-ANNOUNCE/GO/CANCEL/SWITCH/SCAN/REQUEST, `blocked for`; HEALTH lines start with the rate (+ adaptive/SWITCHING/SCANNING); station.log RATE-SWITCH stop/start with timing; summary.txt counts + events + last RATE-STATS; zip has flowgraph_used_<rate>.py for every rate.
- Results (netsim margin model: loss = 1/(1+exp(2(m−4))), m = margin at 48k − 10·log10(rate/48k); flowgraph restart 3–7 s): strong links climb 48→768 in ~10 min, only up, no offline, chat and a 150 KB file across switches delivered; one node 13.5 dB weaker settles at 192k (384k tried, back in ~1 min, blocked); missed go, hub restart (found in 49 s), node restart (58 s), non-adaptive node (no switch, cancels with backoff), AutoGain + adaptive (to 768k, AutoGain stays ON) all pass. Real apps vs emulator with the ZMQ close/reopen: 48→96→192, all delivered. Launcher: per-rate copies from the real tranceiver.py verified with stand-in GR modules; e2e switch handling with stub flowgraphs. All v24–v26 regressions unchanged.
- Version plan unchanged: next v28_add_qpsk, then v29_add_adaptive_modulation (QPSK steps added to the same ladder/switch machinery).

## v28_add_qpsk (2026-10-12, build 55e76e, PROTOCOL_VERSION 4, not yet run on SDRs)
- `run_station.py --modulation qpsk` (same on every PC; combines with --samp-rate, --adaptive-rate, --auto-gain). Patches the flowgraph copy the way GR's generic_mod/generic_demod do DQPSK (verified against GR 3.10.12 source): constellation variable `bpsk` (feeds generic_mod and constellation_decoder_cb) constellation_bpsk → constellation_dqpsk (points in phase order 45/135/225/315°, pre_diff_code [0,1,3,2] applied, so index+1 = +90° and diff decoding removes the Costas 4-fold ambiguity; GR's plain constellation_qpsk is NOT suitable: Gray order, no pre-diff, index+1 is not a rotation); symbol_sync_cc slicer → DQPSK (M&M kept; with a 4-point slicer its error Re(conj(d1)x0−conj(d0)x1) is invariant to 90° steps, gain ≥ cos45°); costas_loop_cc order 2→4; diff_decoder_bb 2→4; map_bb [0,1]→[0,1,3,2] (inverse of pre-diff code, self-inverse); new blocks.unpack_k_bits_bb(2) between map and correlate_access_code_bb_ts (all map outputs moved to it). Launcher refuses to start if any patch point is not exactly as expected; passes --bps 2 to the app.
- QPSK filler: 0x55 bytes become a single tone at Rs/4 with DQPSK (would pull the FLL band-edge during every preamble); QPSK uses 55 55 + 58 fixed pseudo-random bytes (seed 0x5EED, no 0xAA/0xBB/0xEE): strongest frequency 2.3 % of energy, closest access-code look-alike 9 bits away. BPSK filler unchanged.
- Verification: bit-exact numpy port of packed_to_unpacked/map/diff_encoder/chunks_to_symbols/decision maker/diff_decoder/unpack + GR Costas loop: DQPSK error-free at any rotation and with CFO; BER 1.5e-4 at 12 dB Es/N0 vs BPSK 1.1e-4 at 9 dB (≈3 dB). Stub construction of the real tranceiver.py: every digital block's arguments and the map→unpack→correlator wiring checked at all rates, with auto-gain/frame-stats/adaptive. netsim (margin model −3 dB for QPSK), rate suite, real apps vs emulator: all pass with --bps 2 and 1. Max file at 768k QPSK 250 s (BPSK 329 s).

## v29_add_adaptive_modulation (2026-10-12, build f31ebc, PROTOCOL_VERSION 5, not yet run on SDRs)
- The v27 rate control works on modes (rate, bits/symbol). `--rates` entries take a suffix: `96000b` BPSK, `96000q` QPSK, no suffix = `--modulation`. Ladder = modes ordered by raw speed (rate·bps); of two with the same speed only the BPSK one is kept (QPSK at R ≈ BPSK at 2R in speed and required SNR; BPSK is the proven chain). Typical: `48000,96000,192000,384000,768000,768000q`; narrow-band: `48000,48000q,96000q,192000q`.
- Wire: MODE_TABLE = BPSK 48..768 (codes 0–4) + QPSK 48..768 (5–9); POLL bytes 40/41 = current/target code+1; END byte 43 bits 1–4 = confirmed mode code+1, bits 5–7 = downlink-loss bucket (now 7 buckets: ≤0.25/0.5/1/2/5/10/>10 %, 7 = unknown). Not interoperable with v27/v28 (build/protocol warnings).
- Launcher: one copy per mode (`tranceiver_station_<name>_<rate>b.py` / `..q.py`, QPSK patch applied per copy); console protocol `[sdr_link] RATE-SWITCH <rate> <bps>`; app gets `--rates 48000b,...,768000q`. `_pump` now logs its first three internal errors (`INTERNAL:` in station.log) instead of passing silently — this exposed a v29-only bug before delivery (the parsed fields reused the name of the log file handle, so after the first switch every app line was dropped).
- Results: netsim mode suite (strong links 48→768→768q in ~11 min, nobody offline; node 20 dB weaker: QPSK 768 tried twice and blocked, stays at 768 BPSK; narrow ladder to 192q), real apps vs emulator BPSK 48→96→96q, launcher copies for a mixed ladder verified with stand-in GR modules and e2e switching between BPSK and QPSK copies; all v24–v28 regressions pass with BPSK and QPSK.
- Plan complete through v29. Possible later work: per-node rates (parallel demodulators; needs CPU measurements from v26), multi-part files (> 2.9 MB), streaming video.
