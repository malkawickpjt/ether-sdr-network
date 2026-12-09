# Pilot SNR (v36) – what it does, how it works, how to read it

`run_station.py ... --pilot` on **every** PC. Without `--pilot`, v36 is exactly v35 (every v33/v34/v35 test in the
simulator prints the same results with both builds). It works with or without `--adaptive-rate`, `--failover`,
`--auto-hub`; only the rate gate (section 5.3) needs `--adaptive-rate`. `--pilot-no-gate` (instead of `--pilot`)
measures, shows and logs the same, but leaves the rate decisions exactly as in v35 - for collecting calibration data
and for running the v33-v35 tests with the SNR on display.

Companion documents: `DEBUGGING.md` (the whole system), `AUTOHUB.md` (v35), `FAILOVER.md` (v34), `../README.md`,
`../TEST_DAY_PLAN.md` section T6 (the hardware test).

## 1. The idea in one paragraph

Every frame on the air starts with the same 64 bits: the 32-bit access code and the 32-bit length header (the frame
length, sent twice). The receiver knows these bits before the frame arrives, so they are **pilots**, and once a
frame passes its CRC, every one of its 576 bits is known as well. A new block in each flowgraph copy taps the
symbols that the Costas loop hands to the decoder, finds every frame exactly as the packet sync does, and compares
what arrived with what was sent: that gives, per frame, the **SNR** at the decision point, the **EVM**, and a
**5-tap estimate of the channel** (which separates noise from inter-symbol interference). The app collects these
numbers per link; every node tells the hub what it measures on its downlink; every window shows the SNR of its
links; the logs put the SNR next to the frame loss of every mode (the data for real frame-loss-vs-SNR curves); and
with `--adaptive-rate` the hub **does not try a faster mode that the SNR says cannot work** (each failed try costs
15-25 s and, as a known limit since v27, can lose a chat message that was in flight). Nothing changes on the air
except three spare bytes in the nodes' END frames.

## 2. Names used here

| Name | Meaning |
|---|---|
| decision point | the complex symbols after the Costas loop (after the symbol sync), as the constellation decoder gets them |
| pilot SNR | complex gain and noise estimated from the 65 known symbols at the start of a frame (the 64 pilot bits + the symbol before them, which serves as the phase reference); available for frames that fail their CRC too |
| SINR | signal / (noise + inter-symbol interference), from all 577 symbols of a frame whose CRC passed (all decisions are then known to be right) |
| noise-only SNR, SIR | from a 5-tap least-squares channel estimate on CRC-checked frames: |h0|² / noise, and |h0|² / (sum of the other taps²) |
| best | what the app uses for a link: the median whole-frame SINR when at least 3 frames passed the CRC in the window, else the median pilot SNR |
| record | the 60-byte message the estimator publishes per frame (section 4.4) |
| BPSK / QPSK numbers | for QPSK one symbol carries 2 bits: 288 symbols per frame, 32 pilot symbols |

## 3. What is new on the air (protocol still v6)

Only this, and only with `--pilot`: a node's END frame payload bytes **38-40**, which are unused whenever the node
lists at most 7 sessions (bytes 9..36 hold up to 7 session ids; with 8 listed sessions the report is left out of
that END):

| Byte | Content |
|---|---|
| 38 | `0xA5` (`PILOT_REPORT_MARK`): a report follows |
| 39 | the node's downlink SNR ("best", median over 20 s), in 0.25 dB steps + 1 (`pilot_q`; 0 = not measured) |
| 40 | the node's downlink noise-only SNR, same coding (0 = unknown) |

A v35 hub ignores these bytes; a v35 node leaves them 0 (no report). The build check warns about mixed folders.

## 4. The estimator in the flowgraph (`run_station.py`: `PILOT_CODE`, `add_pilot`)

### 4.1 Where it sits

`add_pilot` finds the block that feeds `digital.constellation_decoder_cb` (the Costas loop after the symbol sync -
also in QPSK copies) and connects a new sink block `_RsPilotEst` to that block's output. It only reads: the decoder
and the rest of the receiver are untouched. The block is added at the end of the flowgraph's `__init__`, like the
level output. It uses the access code and threshold the packet sync uses (the flowgraph's `thresh` = 1) and the
frame length (64 bytes = 60 + CRC). station.log: `flowgraph copy: pilot estimator (v36) on tcp://127.0.0.1:5558:
frames of 64 bytes, BPSK, reads digital_costas_loop_cc_0's output` and `contains: ..., pilot estimator`.

### 4.2 How it finds frames (`_PilotCore`)

Exactly the receiver's own decisions: BPSK index = real part > 0; DQPSK quadrant 0 (+,+), 1 (-,+), 2 (-,-), 3 (+,-)
(GNU Radio's `constellation_dqpsk` decision maker); then the differential decoder (index difference mod 2 / mod 4),
the symbol map (`[0, 1]` / `[0, 1, 3, 2]`) and for QPSK the 2-bit unpacker, MSB first. On these bits it applies the
fixed packet sync's rule (access code with at most `thresh` bit errors, header with at most 3, QPSK frames start on
a symbol), so it sees the same frames - checked bit for bit against `_RsSyncCore` in the tests. Then:

1. the 64 known bits are turned into the symbols that must have been sent (the differential steps, from the
   decided symbol just before the frame - a wrong reference only rotates everything, which the complex gain
   absorbs, so the receiver's 2-fold / 4-fold phase ambiguity does not matter);
2. one-tap least squares: h = mean(r · conj(x)), noise = sum |r - h·x|² / (N - 1), pilot SNR = |h|² / noise;
3. the CRC is checked (zlib's CRC-32 = GNU Radio's `crc32_bb`, either byte order accepted); if it passes, every
   decision is right: the same over the whole frame gives the SINR and the EVM;
4. at most every 20 ms (`TAPS_EVERY_S`, CPU) a 5-tap least-squares fit r[k] = Σ h[j] x[k-j], j = -2..2, gives the
   noise-only SNR, the SIR and the tap magnitudes |h[j]| / |h0|.

Measured on synthetic frames (GNU Radio's mapping, noise, a carrier ambiguity, ISI 19 dB below the signal, cut into
random pieces): SINR within 0.3 dB of the truth from 6 to 30 dB, noise-only SNR within 0.3 dB, SIR within 0.5 dB;
the pilot SNR is up to ~1.7 dB optimistic when there is ISI (the pilot pattern has long runs of equal symbols, where
ISI looks like gain) - that is why the app prefers the whole-frame SINR. Frames are still found, and the pilot SNR
is right, below the decoding threshold: BPSK at 4 dB (60 % of frames found, none decodable), QPSK at 8 dB. No false
frames in 2 million noise symbols. CPU: 3 % of one core for BPSK at 192 ksymbols/s (768 kS/s), 7 % for QPSK.

### 4.3 Robustness

* At start the block runs a self-test (8 frames with known noise, rotation and ISI): flowgraph.log
  `[run_station] pilot estimator: per-frame SNR on tcp://127.0.0.1:5558 (BPSK, self-test passed: 8 frames, SINR
  16.4 dB (set 16.4 dB))`. If the test or the port fails: `[run_station] WARNING: pilot estimator not available
  (...) - the flowgraph runs without it` - the flowgraph runs normally without it.
* It works in batches (2048 symbols or every 50 ms) and always consumes its input at once, so it can never hold up
  the decoder. Errors inside are counted, the first three printed (`pilot estimator error`), and it carries on.
* Every 60 s: `[run_station] pilot estimator (60 s): 3021 frames (2988 passed the CRC, 1012 fillers): pilot SNR
  median 18.3 dB (min 9.1), whole-frame SINR 17.9 dB, noise-only SNR 24.1 dB, ISI 19.0 dB below the signal; channel
  |h[-2..2]| / |h0| = 0.04 0.09 1.00 0.08 0.03; 3.1 % of one CPU core`. **If "passed the CRC" is 0 while the app
  receives frames, the CRC convention differs from what was assumed** - the pilot SNR is still right; report it.

### 4.4 The record (60 bytes, little-endian, `struct "<2sBBId6f16s4B"`, one ZMQ message per batch)

`b"PE"`, version 1, flags (1 CRC passed, 2 QPSK, 4 taps estimated, 8 filler), frame counter, time.time(), pilot SNR
(dB), SINR (NaN without CRC), noise-only SNR (NaN), SIR (NaN), EVM (%), amplitude |h|, the frame's first 16 bytes
(magic, sid, idx, total, plen, dest, src - the sender is byte 12), |h[-2]|, |h[-1]|, |h[1]|, |h[2]| relative to
|h0| × 200. Port **5558** (`PILOT_ADDR`), ZMQ PUB, bound by the flowgraph; the app connects a SUB.

## 5. How the app uses it (`sdr_link.py`)

### 5.1 Per link (`PilotStats`, `LinkEngine.on_pilot`)

A record counts for the station that sent the frame: on the hub (and an acting hub, and a station in a listening
turn) the uplink frame's src byte; on a node always the hub (it hears nobody else; the hub's fillers count too;
uplink fillers are left out - whose lead-in they were is not known). Records with another magic (damaged or the
other direction) are dropped. Each link keeps the last minute; its numbers are medians over 20 s (`PILOT_WIN_S`)
of at least 8 frames (`PILOT_MIN_FRAMES`). At every rate or role change the measurements are cleared and records of
the first 3 s are ignored (`PILOT_SETTLE_S`) - they belong to the old flowgraph.

### 5.2 Reports and display

* Nodes put their downlink SNR into every END (section 3); the hub keeps the last report per node for 15 s.
* Status lines: hub `... | SNR up/down: A 19/18, B 12/11 dB` (measured at the hub / reported by the node; `-` =
  not enough frames yet); node `... | SNR from the hub 17 dB`; hub E as a member likewise.
* Window: once `[Pilot] Measuring the SNR of every received frame (...)`; orange `[Pilot] No SNR readings from the
  flowgraph although frames arrive ...` if `--pilot` is on but no record arrives for 30 s while frames do.
* protocol.log: `PILOT ...` lines every 30 s, `| pilot ...` at the end of every HEALTH line, ` snr up ... dn ...`
  in every `RATE-STATS` line (section 7).

### 5.3 The rate gate (`HubEngine.pilot_gate`, called by `RateControl.check` before a step up)

For every present node and both directions with measurements, the SNR expected at the next mode is

    ratio = new rate / current rate              (the symbol rate; sps is fixed)
    ISI   = 10^(-SINR/10) - 10^(-SNR_noise/10)   (what the 5-tap estimate says is interference, not noise)
    SNR_new = -10 log10( ISI + 10^(-SNR_noise/10) * ratio )

(`pilot_predict`): the noise follows the bandwidth, which follows the symbol rate (the receive filters and the TX
low-pass scale with `samp_rate`, so twice the rate = 3 dB more noise), while the interference does not change (the
pulse shape is the same in symbol units). Without a noise-only estimate the whole SINR is treated as noise (the
cautious guess: SINR - 10 log10(ratio)). QPSK at the same rate: ratio 1, but a higher requirement.

The step up is not made when any link's expected SNR is below `PILOT_MIN_DB`: **7 dB for BPSK, 11 dB for QPSK**. At
the decision point, frames of 576 bits are lost about half the time at 7 dB (BPSK) and at 10 dB (QPSK) - measured
on synthetic frames with GNU Radio's mapping, and the theory for differentially decoded BPSK / QPSK. The BPSK trial
tolerates 20 % loss (~8 dB), the QPSK trial 5 % (~12 dB), so the gate only stops trials that cannot pass; marginal
ones still get their v33 trial. The reason appears exactly like v33's other reasons: `RATE-HOLD Staying at 96 kS/s,
not going up to 192 kS/s: predicted SNR Node B -> hub at 192 kS/s: 5.9 dB (needs >= 7 dB; 8.8 dB now at 96 kS/s);
...` (every 30 s in protocol.log; in gray in the hub's window at once the first time, then at most every 5 min).
Links without enough measurements, and nodes without `--pilot`, do not stop anything. Step downs are unchanged
(frame loss decides). With `--pilot-no-gate` the gate is off: every mode is tried as in v35.

Every trial report (the `[Rate] ... confirmed after ...` line and the `RATE-TRIAL ... passed / FAILED` log lines)
now ends each node's part with `SNR up 8.8 / down 8.8 dB`: the loss of the trial's mode next to its SNR.

Simulated (netsim, B's link good for 96k, not for 192k, 15 min): with `--pilot` the network went to 96k and never
tried 192k, 113/113 chat messages delivered; without it (v35) it tried 192k three times, every try failed, and one
chat message in flight during a failed try was lost.

### 5.4 Listening turns and failover

A station in a v35 listening turn hears the uplink, so its records count per sender (logged in its PILOT lines);
the auto-hub decision itself still uses the path gains of v35. An acting hub (v34) measures its nodes and gets
their reports like E. Nothing in v34/v35 depends on the pilot numbers.

## 6. Constants (`sdr_link.py`; change them only on every PC at once)

| Constant | Value | Meaning |
|---|---|---|
| `PILOT_ADDR` | tcp://127.0.0.1:5558 | the estimator's PUB socket (`--pilot-addr`) |
| `PILOT_WIN_S` / `PILOT_MIN_FRAMES` | 20 s / 8 | a link's SNR: median over this window, at least this many frames |
| `PILOT_SETTLE_S` | 3 s | records ignored after a rate / role change |
| `PILOT_LOG_S` | 30 s | PILOT lines this often |
| `PILOT_REPORT_MAX_AGE_S` | 15 s | a node's downlink report is used this long |
| `PILOT_MIN_DB` | BPSK 7 dB, QPSK 11 dB | the rate gate's thresholds (calibrate them with T6, section 9) |
| `phy.pilot_gate` | on (`--pilot-no-gate`: off) | the gate itself |
| `PILOT_NO_RECORDS_S` | 30 s | `--pilot` but no records while frames arrive: say so once |
| `_PilotCore.TAPS`, `TAPS_EVERY_S` (run_station.py) | 2, 0.02 s | 5 taps, at most 50 channel estimates per second |

## 7. What to look for in the logs

| Where | Line | Meaning |
|---|---|---|
| station.log | `flowgraph copy: pilot estimator (v36) on tcp://127.0.0.1:5558: ...` / `contains: ..., pilot estimator` | the copy has it |
| station.log | `ERROR: the flowgraph copy ... has no pilot estimator although it should` / `WARNING: ... - the flowgraph runs without the pilot estimator` | it could not be added (the reason is in the line) |
| flowgraph.log | `[run_station] pilot estimator: per-frame SNR on ... (self-test passed: ...)` | the block runs |
| flowgraph.log | `[run_station] pilot estimator (60 s): ...` | frames, CRC, SNR, ISI, taps, CPU per minute (section 4.3) |
| protocol.log | `PILOT reading the flowgraph's pilot estimator on ...` | the app listens |
| protocol.log (node) | `PILOT frames from the hub: SNR 16.9 dB (pilots 17.3, noise only 21.0, ISI 19.5 dB below), EVM 14 %, 56 frames, 1 failed the CRC (last 20 s, at 192 kS/s)` | the downlink |
| protocol.log (hub) | `PILOT Node A at 192 kS/s: uplink SNR 18.2 dB (...) | downlink (its report) SINR 16.0 dB, noise only 19.5 dB` | both directions of a node's link |
| protocol.log | `HEALTH ... | pilot A 17.2/17.9 dB n=56 fer 2%` | last 10 s: best / pilot SNR, frames, share that failed the CRC |
| protocol.log (hub) | `RATE-STATS ... A ul 0.0% (34 fr) dl <=0.0% reply 100% snr up 19.0 (n 34, crc fail 0%) dn 19.0` | the SNR next to the loss of the same 20 s: the calibration data |
| protocol.log (hub) | `RATE-HOLD ... predicted SNR ...` | the gate held the step up |
| protocol.log (hub) | `RATE-TRIAL 192 kS/s FAILED after 7 s: ... (A 2/2 polls answered, ..., SNR up - / down 19.0 dB; B 1/5 polls answered, 50.0% of 6 frames lost, ..., SNR up 5.9 / down 6.0 dB)` | a trial's loss next to its SNR (also `passed`, and in the window's `confirmed` line) |
| protocol.log | `PILOT no records from the flowgraph's pilot estimator ...` | `--pilot` on, frames arrive, no records |

`summary.txt` counts the estimator's 60-s lines, the PILOT lines and the step ups held by the SNR, and has a
"pilot SNR" section (first/last PILOT lines and the estimator's lines). `pilot_report.py logs\<station>_<time>`
(or a diag zip) turns the RATE-STATS / PILOT lines into a CSV and a table of frame loss per SNR (section 9).

## 8. Symptoms -> causes -> what to check

| Symptom | Likely cause | Check |
|---|---|---|
| no SNR in the status line, `[Pilot] No SNR readings ...` | the copy has no estimator (started without `--pilot` by an older run_station.py), or its port 5558 was taken | station.log `contains:`; flowgraph.log `pilot estimator`; preflight "port 5558" |
| `pilot estimator not available (...)` in flowgraph.log | its self-test failed on that PC's numpy, or no pyzmq in the flowgraph's Python | `python preflight.py ...` (section "Pilot estimator") |
| SNR shown, but `0 passed the CRC` in the 60-s lines while chat works | a CRC convention other than assumed: whole-frame SINR missing, pilot SNR still right | report it; the gate then uses the pilot SNR (a little optimistic) |
| SNR much lower than the level suggests | interference, a bad antenna or cable, the hub's RX gain too low for a weak node (noise figure), or ISI (look at SIR and the taps) | the 60-s line: noise-only SNR vs SINR; taps far from 0 = timing / multipath |
| the network never climbs and RATE-HOLD says `predicted SNR` | the links really are too weak for the next mode - or the thresholds are too strict for this hardware | T6 calibration (section 9); temporarily without `--pilot` to compare |
| SNR jumps around by > 5 dB between PILOT lines | people moving, doors, AGC at the hub, few frames | HEALTH `n=` per 10 s |
| QPSK SNR fine but QPSK still fails | phase noise / carrier recovery (not visible as additive noise), or the QPSK chain itself | EVM, the trial's reason; README v32 notes |

## 9. Test on the hardware (T6 in `../TEST_DAY_PLAN.md`)

1. Start every PC with `--pilot` (and `--adaptive-rate --rates 48000,96000,192000,384000,768000`). Check
   station.log `contains: ..., pilot estimator` and flowgraph.log `pilot estimator: per-frame SNR on ...`.
2. Status lines show SNR on every station; numbers in both directions of a link should agree within a few dB.
3. **SNR vs attenuation (linearity):** at a fixed rate (`--samp-rate 192000`, no `--adaptive-rate`), restart node
   B with `--tx-atten 0`, `10`, `20`, `30` (2 minutes each, chat now and then): the hub's uplink SNR for B must drop
   about 10 dB per step until the frames are lost; the downlink (B's report) must not change.
4. **SNR vs rate:** with `--adaptive-rate` from 48k: each step up should cost about 3 dB of noise-only SNR
   (RATE-STATS lines).
5. **Gate:** make B's link weak (distance, an obstacle, or `--tx-atten` on B) so that the network stops below the
   top: RATE-HOLD names `predicted SNR`, no failed trials. Then without `--pilot` for comparison: trials that fail.
6. **Waterfall data:** with `--pilot-no-gate` (every mode is tried as in v35) and a link that gets weaker (move a
   node away step by step, or raise its `--tx-atten`), the trials and RATE-STATS lines record the loss of every mode
   at its SNR, including the modes that fail.
7. Keep every zip: `python pilot_report.py <the hub's logs folder or diag zip>` writes `pilot_<station>.csv` and
   prints the frame loss per 1-dB SNR bin for BPSK and QPSK (from RATE-STATS, the trial reports and the PILOT lines;
   a plot if matplotlib is installed) - **the real waterfall curves**. Where the loss reaches ~50 % is the right
   value for `PILOT_MIN_DB` (now 7 / 11 dB from theory).

## 10. Limits

* The pilot SNR includes inter-symbol interference only partly (up to ~1.7 dB optimistic); the whole-frame SINR
  needs frames that pass the CRC.
* A frame that fails its CRC may have a damaged header: it counts for the sender named in it only if its magic is
  right and the sender is a valid station - rare misattributions are possible near the decoding threshold.
* The SNR is measured at the decision point of this receiver (which has no matched filter): it is the SNR that
  decides, not the channel's Es/N0.
* The prediction assumes white noise across the receive bandwidth and an ISI that does not change with the rate.
  Interference that is not white (another transmitter next to our band) breaks the 3-dB rule.
* Phase noise and carrier-loop jitter appear partly as noise; a QPSK failure caused by carrier recovery can happen
  with an SNR that looks sufficient.
* The thresholds (`PILOT_MIN_DB`) are from theory and synthetic frames: calibrate them on the hardware (section 9).

## 11. How it was tested

* `_PilotCore` alone (synthetic frames with GNU Radio's mapping): accuracy from 4 to 30 dB with and without ISI,
  all carrier ambiguities, any chunking (identical records whether fed 1, 7, 576 or random symbols at a time), the
  same frames as `_RsSyncCore` bit for bit, no false frames in noise, CPU at 192 ksymbols/s.
* The flowgraph copies `run_station.py` writes (48k BPSK, 192k QPSK, 768k BPSK) built under a GNU Radio stand-in:
  the block exists, reads the Costas loop that feeds the decoder, publishes 30 records over real ZMQ with the right
  SNR and headers. Without `--pilot` the copy is byte for byte v35's.
* `python netsim.py --suite pilot` - 8 scenarios: `report` (both directions measured, reported, shown, logged),
  `gate` and `gate_off` (B good for 96k only: never tries 192k / v35 tries and fails), `nogate` (`--pilot-no-gate`:
  tried as in v35, the trial reports carry the SNR), `qpsk` (192k BPSK clean, QPSK not tried), `climb` (strong
  links: 48k -> 768k unhindered), `failover` (acting hub measures, E again after hand-back), `autohub` (turns and
  move as in v35). Seeds 1-4 pass. Shown as INFO, not checked, because it is v35 behaviour: in `gate_off` the
  failed 192k trials made the hub report B offline twice (seed 3) and lost one chat message (seeds 3 and 4); in
  `autohub` seed 2, before the hand-over fix of 2026-11-03, one message for E that was queued at A when the role
  moved was dropped with the orange "could not be delivered" line (fixed: AUTOHUB.md 6.1; a message lost without a
  word fails the check).
* `python rt_pilot.py` - the real windows and RadioLink threads against the emulator, whose flowgraphs publish
  records: climb to 96k, 192k never tried, SNR in every status line, B's report at the hub, all chat delivered;
  with the stand-ins and with `RT_REAL=1` (real PyQt5 / pyzmq).
* Without `--pilot`, every v33 / v34 / v35 simulator suite prints the same as v35 apart from the build id.
* Nothing of v33-v36 has run on the SDRs yet.

## 12. Ideas for later

* Use the 5-tap estimate as a one-shot equalizer (or tune the symbol sync) - the taps say how much ISI the
  receiver without a matched filter has.
* Pilot-aided carrier and timing recovery at the start of each burst (shorter lead-in, more reliable QPSK).
* SNR instead of path gain in the automatic hub choice (it includes each receiver's own noise and interference).
* Transmit power control per node from the reported SNR (less self-interference, longer battery life).
