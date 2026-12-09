# Dashboard - `dashboard.py` (v37: one plain page; reads the logs of v33 … v37)

A window that shows, on one page, what the network is doing: the mode, which nodes are online and how good their
links are, the mode and the polls answered over time, the transfers with their speed, and what happened.

**It only reads.** It reads the log files the station writes anyway (and listens to the flowgraph's level and pilot
broadcasts). It sends nothing to the app, the flowgraph or the radio; closing it or a crash of it changes nothing for
the network. Needs PyQt5 (in radioconda).

v37 replaced the v33-v36 window (six tabs, eight tiles, a dozen charts, the star animation, the level scope and
the pilot taps) with this page. Everything that was there is still in the logs; `triage.py` reads them.

## 1. Starting it

On the hub PC, after starting the station, in a **second radioconda prompt** in the same folder:

```
python dashboard.py
```

It follows the newest run in `logs\` and switches to a new run by itself within 3 s when the station is restarted.
It can be started before or after the station.

| Option | What it does |
|---|---|
| `--station hub` / `--station A` | follow only this station's runs |
| `--folder logs\hub_20261120_101002` | follow exactly this run |
| `--replay <run folder, diag zip or protocol.log>` | play a finished run back (speed chooser at the top right) |
| `--replay ... --screenshot run.png` | draw the whole run at once, save a picture, exit |
| `--dark` | dark colours (light is the default) |
| `--selftest` | check itself; prints `DASHBOARD SELF-TEST PASSED` |

On a node PC the same command shows that node's view (one row: the hub).

## 2. What it shows

```
 Hub E · 384 kS/s BPSK, 63 kbit/s · automatic · 2 of 2 nodes online          live  14:03:22
 Not stepping up: 768 kS/s BPSK waits - Node B answered 85% of its polls (needs 90%).

 Links
 Node     Status   Polls answered   Frames lost   SNR up / down   Level at hub   Last heard
 Node A   online   100 %            0.0 %         24 / 17 dB      -18 dBFS       just now
 Node B   online    85 %            4.1 %         15 / 14 dB      -14 dBFS       2 s ago

 History                                                              [last 15 min]
 [ mode over time ]                         [ polls answered, % per node ]

 Transfers                                  Events
 Started  What   From - to  Size  Done ...  14:02:10  Now running at 384 kS/s (62.7 kbit/s, ...)
                                            14:01:55  Node B is online.
 RX level -38 dBFS · 1 flowgraph start · CPU flowgraph 45 %, app 8 % · v37 build … · 12345 log lines · reads only
```

| Part | Meaning | From |
|---|---|---|
| Top line | this station; the mode with its payload rate; `automatic`, `set by hand` (v37) or `fixed mode`; nodes online (green when all, orange when some, red when none). On a node: `hub heard` / `hub not heard` | START, RATE-SWITCH, RATE-MANUAL, HEALTH, `[Network] ... online/offline` |
| Second line | what the network is doing now: switching, trying a mode (and for how long), the mode chosen by hand, why it does not step up (the last RATE-HOLD, for 60 s), nodes offline, a node looking for the hub (RATE-SCAN), the hub's receiver clipping (2 or more HEALTH windows in 2 min with a 5-ms level at or above -1 dBFS while nodes sent; names the node that arrives near full scale) | RATE-*, HEALTH |
| Links | per node: online / offline / not heard yet; polls answered in the last 10-s HEALTH interval (green ≥ 90 %, orange ≥ 70 %, red below); uplink frames lost (RATE-STATS, adaptive only); SNR measured by the hub / reported by the node (`--pilot`); its level at the hub (with `--auto-gain` measured per reply, plus the gain; without it estimated from a 10-s HEALTH window in which that node sent most frames for at least 1.5 s; fine about -25 ... -8 dBFS; red `CLIPS` when the hub's receiver clips and this node arrives near full scale); last heard. Only the nodes listed with `--nodes` and nodes that were online at some time are shown | HEALTH, RATE-STATS, PILOT, `[Gain]` |
| History | the mode as a step line (a failed trial shows as a short step up and down); polls answered per node. The chooser sets the span: 5 min, 15 min, 1 h, the whole run | RATE-SWITCH, HEALTH |
| Transfers | pictures, files and audio clips (texts only when one failed): start time, kind, from → to, size, % done, status (`sending`, `receiving`, `sent`, `received`; failed / cancelled / timed out in red), speed = bytes done / time so far. Hover the status for frames sent and re-sends | TX-NEW/PROG/END, RX-NEW/PROG/DONE |
| Events | newest first: nodes online/offline and authenticated, mode changes (`Now running at …`), trials that did not hold up, modes chosen by hand, transfers done or failed, radio and flowgraph problems, errors. The same event again within 15 min is counted (`(7 times since 14:20)`) instead of listed again. Step-up holds and routine lines are left out | `MSG` lines (the chat window's grey/blue/orange/red lines), RATE-*, TX/RX, flowgraph.log |
| Bottom line | RX level (HEALTH), flowgraph starts, overruns/underruns, CPU, the version and build, which run is read, lines read | HEALTH, station.log, flowgraph.log, cpu.log |

## 3. When something looks wrong

* `Waiting for a station log ...` / `no log yet`: no run in `logs\` yet - start the station first (the dashboard
  must be in the same folder as `run_station.py`, or use `--logs`).
* `log quiet for 2 min` (orange, live): the station stopped writing - it was closed or hangs; look at its window.
* Footer `N unreadable (last: ...)` or `display errors N (...)`: a log line the dashboard could not read or a drawing
  error. The network is not affected. Send the text after it together with the diag zip.

## 4. How it works (for whoever debugs it, including another AI)

* `Model` (top half of the file) turns log lines into state: `feed_line(tag, line)` with tag `p` protocol.log,
  `s` station.log, `f` flowgraph.log, `c` cpu.log. One handler per first word (`HANDLERS`); RATE-* lines go to
  `_rate`. A line it cannot read is counted, never fatal. The model works without Qt (tests).
* `LiveSource` follows the newest run folder (`Tail` reads appended lines); `ReplaySource` reads a folder / zip /
  protocol.log and releases lines by their time stamps; `Feeds` listens to the level (ZMQ 5557) and pilot (5558)
  broadcasts.
* `Dashboard` (Qt) builds the page once and refreshes it every second from the model; `Chart` draws the two time
  charts with QPainter.
* `--selftest` feeds a synthetic log with every kind of line of v33-v37 into the model, checks about 35 facts, then
  builds the window in both colour schemes.

## 5. How it was tested (2026-11-19)

`--selftest` (passed), and `--replay` of the 2026-11-17 hub run (20,156 lines, 0 unreadable, 0 display errors) and
node B run, with screenshots checked by eye; PyQt5 5.15 on Python 3.13 (the lab PCs: radioconda Python 3.12, PyQt5
5.15).
