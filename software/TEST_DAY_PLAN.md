# Test day plan – v37 (`v37_reliable`, build `dbe37d`)

Written 2026-11-19 for the next SDR day. It is short on purpose: one page of commands, six tests, what you should
see, and what to do when you do not see it. (The long v33-v36 plan with T0-T7 is `docs/TEST_DAY_PLAN_v33-v36.md`;
older documents refer to its sections.)

## 1. What is different from 2026-11-17

| On 2026-11-17 (v36) | Now (v37) |
|---|---|
| A node started long after the hub often did not get in, sometimes not at all. | The hub sends a short "beacon" every second when it has nothing else to send, so a node always hears it. The hub looks for the nodes you list (`--nodes A,B`) every 3 s. A node that does not hear the hub looks at every mode, 4 s each, starting where the hub was last time (it remembers that for 2 h). Simulated: a node started 3 min after the hub, at another mode, is in within about 30 s. |
| A mode chosen in the hub window was treated as a trial; nodes went back by themselves; the chooser did not show what was happening. | A mode chosen by hand is not a trial: every station goes there and stays, nothing changes by itself until you choose another mode or `Automatic`. The window says `now: 192 kS/s BPSK, 31 kbit/s - set by hand`. A node that cannot follow is named after 25 s (orange). If no node at all follows within 25 s, the hub goes back to the mode before (orange line says so). |
| During a trial a node gave up after 5 s of silence and left a trial that was working. | The node counts any frame of the hub (and the beacons), not only polls to it, and waits 7 s. |
| The dashboard had six tabs and a dozen charts. | One plain page: mode, links, two small charts, transfers, events. |
| 15:09: node B or an antenna had been moved. It arrived at 0 dBFS, about 15 dB stronger than at 13:13 and 14:13 (about -15 dBFS), and the hub's receiver clipped. Many of B's short replies were lost, and a 23 KB picture took 67 s. | The dashboard shows each node's `Level at hub` and an orange line naming a node that makes the hub clip. Place the nodes as at 13:13-14:13 (section 2, step 3). |
| Smaller things | The hub's automatic gain no longer misreads short replies; a picture the hub forwards to a node that is away waits up to 10 min for it (was 25 s); a node that left is waited for at the lowest mode for 90 s before the network climbs again. |

Not changed: frequencies, the flowgraph (`tranceiver.py`, never regenerate it), the protocol for data, encryption,
failover and the automatic hub choice (both off unless you add the options; not part of this plan).

**QPSK:** on 2026-11-17 QPSK lost single frames at every rate (the BPSK modes did not). Use the BPSK ladder below for
everything that has to work. QPSK is an optional last test (T6).

## 2. Before you start (every PC)

1. Copy the whole folder `v37_reliable` to every PC (never single files). Keep the older folders as they are.
2. In a radioconda prompt, in that folder: `python preflight.py hub` on the hub PC, `python preflight.py node --node A`
   (and `--node B`) on the nodes. It must end with **READY**, and the line `FOLDER FINGERPRINT` must be the same on
   every PC. Every window's status line ends with `build dbe37d`.
3. Placement: put the nodes where they were at 13:13-14:13 on 2026-11-17, not closer. At 15:09 node B arrived
   so strongly (0 dBFS) that it overloaded the hub's receiver. During T1, send a picture from each node and look at the dashboard's
   `Level at hub` column: about -25 ... -8 dBFS is fine. `CLIPS`, or the orange line `The hub's receiver clips ...`,
   means that node is too close: move it further away or turn its antenna (or restart the hub with `--rx-gain 40`).
   Node A's PC needed 110-165 % CPU for the flowgraph at 192k (the hub 21 %, B 51 %). Plug it in, set Windows to
   best performance and close other programs. If A cannot keep up at the top mode, the network stays one mode lower
   by itself.
4. Rules: the same options on every PC (only `hub` / `node --node X`, and `--nodes`, `--auto-gain`, `--rx-gain` on the hub
   differ). Stop a station by **closing its chat window** and wait for `Diagnostics saved to: ...diag_*.zip`.
   Write down the clock time of everything you do.

## 3. The commands (copy them)

Hub PC:

    python run_station.py hub --rx-gain-mode manual --rx-gain 50 --adaptive-rate --rates 48000b,96000b,192000b,384000b,768000b --samp-rate 48000 --nodes A,B

Node A PC (and node B with `--node B`):

    python run_station.py node --node A --adaptive-rate --rates 48000b,96000b,192000b,384000b,768000b --samp-rate 48000

Dashboard (hub PC, a second radioconda prompt in the same folder; it only reads the logs):

    python dashboard.py

`--rx-gain-mode manual --rx-gain 50` gives the hub a fixed RX gain of 50 dB, as on 2026-11-17 (without it the Pluto's fast
automatic gain runs at up to 70 dB - that is what happened on 2026-11-20 13:17: the hub decoded nothing). Optional extras, only after T1-T5 worked:
`--auto-gain` on the hub (the hub sets its RX gain per node), `--pilot` on every PC (SNR of every link).

## 4. The tests

### T1 – Start, chat, a picture (10 min) – must

Start the hub, then A and B. **Expect** within about 20 s in the hub window `[Network] Node A is online.` and
`[Security] Node A Authenticated.` (B the same); the node windows say `Hub online (48 kS/s, ...)`. Send a text each
way, then a picture A → B (✓ = the hub has it, ✓✓ = B has it). Leave it running: the network climbs one mode at a
time (`[Rate] Trying 96 kS/s ...`, `... confirmed after 15 s`), about 30-60 s per step, and stops at the fastest
mode both links carry. A failed trial (`... did not hold up ... Back to ...`) is normal, nobody goes offline.
Dashboard: `Hub E · 384 kS/s BPSK, 63 kbit/s · automatic · 2 of 2 nodes online`.

### T2 – A node started late (10 min) – must (this was the problem)

1. Close node B. Wait 3 minutes (hub and A keep running and may climb).
2. Start B again with the same command. **Expect:** within about 30 s `[Rate] Found the hub at <mode>.` in B's window
   (or B simply comes up at the hub's mode) and `Node B is online.` in the hub window. Write down the seconds.
3. Repeat once with the hub at its highest mode (wait until the dashboard shows it).

If B is not in after 60 s: note B's status line (it says which mode it is looking at), keep everything running for
2 more minutes, then close all windows and run triage (section 5).

### T3 – Hub restarted while the nodes run (5 min) – must

Close the hub window, wait 30 s, start the hub again. **Expect:** the nodes say `Hub not heard ... looking for it
...` while it is away, and are back online within about 30 s after the hub's window opens (the hub starts at 48 kS/s,
where the nodes wait for it).

### T4 – Choosing the mode by hand (10 min) – must

In the hub window, next to `Mode:`:
1. Choose `192 kS/s BPSK, 31 kbit/s`. **Expect** within about 10 s: every window `[Rate] Now running at 192 kS/s`;
   hub `now: 192 kS/s BPSK, 31 kbit/s - set by hand`; nodes `Hub online (192 kS/s, set by hand on the hub)`. No
   `Trying`, and nothing changes by itself for as long as you leave it. Send a text and a picture.
2. Choose `768 kS/s BPSK, 125 kbit/s`. Everyone follows if the links carry it. If a node cannot: after 25 s an orange
   `[Rate] Node B has not been heard at 768 kS/s for 25 s ...` - choose a lower mode or `Automatic`; B finds the hub
   again by itself. If no node at all follows, the hub goes back by itself after 25 s (orange line).
3. Choose `Automatic`. **Expect:** `[Rate] Automatic: the hub chooses the rate again`, then it climbs as in T1.

### T5 – Throughput for the demonstration (10 min) – must

At the mode the network settled on: send a large picture or a file A → B and B → A at the same time. The dashboard's
Transfers table shows the speed of each one; the chat windows show the progress. Take a screenshot of the dashboard.

### T6 – Optional, only if T1-T5 worked

* `--auto-gain` on the hub (repeat T1 quickly); `--pilot` on every PC (SNR of each link in the windows).
* QPSK: `--rates 48000b,96000b,192000b,384000b,768000b,768000q` on every PC. The network tries 768k QPSK only when
  768k BPSK is nearly perfect, and goes back by itself if it does not hold.

## 5. When something goes wrong

* **Do not debug for more than 10 minutes.** Note the time and what each window said, close all windows (each PC
  writes `logs\diag_<station>_<time>.zip`), and go on with the next test.
* Copy the zips of that test to one PC and run `python triage.py <zip1> <zip2> <zip3>`. Its FINDINGS say what went
  wrong and point into `docs/AI_DEBUG_GUIDE.md` (give both, with the zips, to an AI assistant if needed).
* The dashboard can replay any run: `python dashboard.py --replay logs\diag_hub_<time>.zip`.

| You see | Most likely | Do |
|---|---|---|
| A node says `Hub not heard` for minutes, at every mode | its SDR/flowgraph (check `flowgraph.log`), or a different `--rates` list | compare the command lines; restart that node |
| `Node B is online` / `offline` again and again | weak link at this mode | choose a lower mode by hand, or move the antennas |
| The network never climbs | `RATE-HOLD` in protocol.log says why (too little traffic: send something) | chat a little, or choose the mode by hand |
| `[Radio] ... not accepting data` / `NO FRAMES` | the SDR or the USB link | close that station, unplug/replug the SDR, start again |
| One node's `Polls answered` stays at 70-85 % although its pictures arrive fine | the hub loses that node's short replies (2026-11-17: about 20 % of node A's in the morning, about 20 % of node B's in the afternoon; the other node about 1 %). Long transfers are not affected. | nothing is lost; the network just stays one mode lower. Try another position or antenna direction for that node |
| Dashboard `CLIPS` / orange `The hub's receiver clips` | a node too close to the hub (15:09: B at 0 dBFS) | move it further away or turn its antenna, or restart the hub with `--rx-gain 40` |
| A node says `Nothing decoded` while the others are fine, then `SDR ... NOT RESPONDING to ping` | that node's SDR link dropped (B, 15:10: deaf 40 s, then the SDR was unreachable for 9 s) | it restarts by itself; if not within 1 min, close it, re-plug its SDR, start again |

## 6. Results (fill in)

| Test | Time | Result (ok / not ok) | Notes (seconds to join, mode reached, what went wrong) |
|---|---|---|---|
| T1 | | | |
| T2 (B late, hub low) | | | |
| T2 (B late, hub high) | | | |
| T3 | | | |
| T4 | | | |
| T5 | | | |
| T6 | | | |
