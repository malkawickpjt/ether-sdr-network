# Evaluation runbook – v39 (`v39_ether`)

Updated 2026-11-28 from the logs of 2026-11-27 (hub runs 10:17 … 14:10, nodes A and B) and 2026-11-20. One page:
what to set up, what to run, what to show, and what to do when something goes wrong. There is no more radio time
before the evaluation, so everything here is the configuration that ran on the radios on 27 Nov. The meaning of every
message is in `docs/`. The previous version (`v38_ether`) is the fallback (section 6).

## 1. What decides reliability (from the logs)

| Seen | Cause | What prevents it now |
|---|---|---|
| 27 Nov: the hub's SDR left the network 5 times (11:29, 12:04, 12:07, 12:56, 13:25), node A's twice: `READ LINE: -10053/-10054`, no ping for 5-105 s | SDR / power / Ethernet hardware, at every speed | **failover on** (B took over each time); section 2 step 2; the station recovers by itself when the SDR answers again (section 5) |
| 27 Nov: trials of 192k and 384k QPSK failed at once (`no node answered`) although both nodes answered | after a mode change the hub misses its first reply, and it was probing C and D (which did not exist) every few seconds | **fixed 28 Nov**: absent nodes that were never heard are probed every 30 s only; a trial fails at once only after two missed polls of every node |
| 27 Nov: 768k QPSK: 2 of 5 trials failed at once (one left the hub deaf for 2 min), a run set by hand lost 10-90 s of uplink at a time | not found (flowgraph / SDR side) | **Automatic stops at 384k QPSK** (ladder without 768000q). Do not choose 768k by hand during the evaluation |
| 27 Nov 13:59: the network stayed at 48-96k, B went offline every 30 s | A and B far from the hub (hub gain at 70 dB, B's uplink SNR down to 6 dB) | placement (section 2, step 4) |
| 20 Nov 15:57: node A never got part 2 of the video | A's status answers were lost for 50 s | **v38**: a missed part is sent to that node again after the last part |
| 20 Nov 15:58: node C lost the hub after a switch, back after 90 s | C's receiver lost the signal | **v38**: C restarts its own receiver at the same mode first (back in about 10 s) |
| 20 Nov: C took 60 s to join | hub started with `--nodes A,B` | tick **every node that takes part** on the hub |

## 2. Set-up (every PC, 15 minutes before)

1. The **same** `v39_ether` folder on every PC (copy the whole folder; never single files). Keep the older folders.
   `python preflight.py hub` / `python preflight.py node --node A` (B, C): must end with **READY**, and
   `FOLDER FINGERPRINT` must be the same on every PC. (A PC with a different version also shows a red `[Version] …`
   line in the windows.)
2. **Power and network** (the SDRs dropped off the network 7 times on 27 Nov):
   * every SDR on **its own power adapter** (not a laptop USB port), every laptop **plugged in**, Windows power mode
     **Best performance**, other programs closed; do not touch the SDRs, cables or adapters during the demo;
   * **Ethernet power saving off** on every PC: Device Manager → Network adapters → the SDR's Ethernet adapter (on the
     hub PC: *Realtek USB GbE Family Controller*, a USB adapter) → *Power Management*: untick *Allow the computer to
     turn off this device to save power*; *Advanced*: set *Energy Efficient Ethernet* / *Green Ethernet* / *Power
     Saving Mode* to *Disabled* (whichever are listed). Plug the USB adapter straight into the laptop, not a hub;
   * check: `ping -t 192.168.1.10` answers steadily for 30 s (Ctrl+C to stop).
3. **2.4 GHz neighbours**: turn **Wi-Fi and Bluetooth off** on all four laptops (the stations use only the Ethernet
   cable and the PC itself); phones and other laptops at least 2 m away from the SDR antennas.
4. **Placement – the most important step.** All stations in one room, 1-5 m apart, antennas upright and in sight of
   each other, the hub in the middle. Start everything (section 3), send one picture from each node and read the
   dashboard's `Level at hub` column:
   * about **-25 … -8 dBFS**: good.
   * **above -8 dBFS or `CLIPS`**: too strong. With automatic gain the hub turns its gain down by itself; if the gray
     line `[Gain] Node X arrives … dB louder than Node Y …` appears, move X further away or start it with
     `--tx-atten 10` (launcher: TX attenuation).
   * below -30 dBFS or the node keeps going offline: too weak – move it closer, check its antenna.
5. Stop a station only by **closing its chat window**; wait for `Diagnostics saved to: …diag_*.zip`.

## 3. Commands

**Easiest: the Ether icon on the desktop.** Make it once per PC (Radioconda Prompt, in this folder):
`python make_desktop_icon.py`. Double-click it: choose the station (Hub E / Node A-D), type a name if you like, and
**keep the defaults** – they are the commands below. On the hub, tick **every node that takes part** (A, B, C). Press
**Start**. Check on every PC that the window shows the same band, ladder (`…,384000q`) and *Hub failover* ticked.

Typed commands (every feature except the automatic hub choice; licence-exempt 2.4 GHz, as on the radios on 27 Nov):

    python run_station.py hub --tx-freq 2424.5e6 --rx-freq 2449.5e6 --auto-gain --pilot-no-gate --adaptive-rate --rates 48000b,96000b,192000b,192000q,384000q --samp-rate 48000 --nodes A,B,C --failover --new-session

    python run_station.py node --node A --tx-freq 2449.5e6 --rx-freq 2424.5e6 --pilot --adaptive-rate --rates 48000b,96000b,192000b,192000q,384000q --samp-rate 48000 --failover
    python run_station.py node --node B --tx-freq 2449.5e6 --rx-freq 2424.5e6 --pilot --adaptive-rate --rates 48000b,96000b,192000b,192000q,384000q --samp-rate 48000 --failover
    python run_station.py node --node C --tx-freq 2449.5e6 --rx-freq 2424.5e6 --pilot --adaptive-rate --rates 48000b,96000b,192000b,192000q,384000q --samp-rate 48000 --failover

* Frequencies: the hub sends 2424.5 MHz and listens 2449.5 MHz, the nodes the other way round. Both lie in
  2400-2483.5 MHz (licence-exempt, 100 mW EIRP; ours is a few mW) and between the usual Wi-Fi channels 1, 6 and 11.
  (`--band ism`, hub listening at 2477.5 MHz, was never tried on the radios.)
* `--auto-gain`: the hub starts at a fixed 50 dB, then sets its gain itself (status `auto gain ON`); nodes within
  20 dB of each other share one gain (protocol.log `GAIN-COMMON`). If it misbehaves: restart only the hub with
  `--rx-gain-mode manual --rx-gain 50` in place of `--auto-gain` (launcher: untick *Automatic receiver gain*).
* `--failover` on **every** PC: if the hub stops (its SDR dropping off is the usual reason), the first node it named
  takes over after about 40-80 s and the others follow it. `--new-session` (hub only): the hub starts at once instead of
  first listening ~80 s for a node that took over - leave it out (launcher: untick *New session*) only when you start the
  hub again while a node is the acting hub.
* `--pilot` / `--pilot-no-gate`: SNR of every link in the windows and the dashboard.

Dashboard (hub PC, second prompt): `python dashboard.py`

`--rates`, the frequencies, `--failover` and packing must be identical on every PC. Ladder: 48k BPSK -> 96k BPSK ->
192k BPSK -> 192k QPSK -> 384k QPSK (8, 16, 32, 85, 171 kbit/s; the QPSK modes carry four 48-byte chunks per radio
packet). 768k QPSK (341 kbit/s) stays in the software but is left out of the evaluation ladder (section 1).

`Automatic`: the hub tries the next mode whenever every node answers at least 85 % of its polls; the trial at the new
mode (BPSK 15 s, QPSK 20 s) keeps it if every node answers at least 80 % and its loss rose by no more than 10 points,
otherwise the network goes back by itself and tries again after 1.5-3 min. **A mode that fails twice in a row is not
tried again** (orange line, `Mode:` shows `… failed twice: not tried again`): choose `Automatic` once in the `Mode:`
menu to let the hub try it again. On 27 Nov it climbed from 48k to 384k QPSK in about 3 minutes with two nodes.

## 4. Order of the demonstration

1. Hub first, then the nodes. Within about 20-40 s: `Node A is online`, `Node B is online`, `Node C is online`.
2. Chat in every direction, one urgent message, one broadcast. (v39) Network notices - `[Security]` AES, `[Rate]` mode changes, `[Failover]` - are in the grey panel under the chat; untick "System messages in their own panel" to show them in the chat, e.g. to point at a mode change.
3. Leave the mode on **Automatic**: it climbs one mode at a time (about 30-40 s per mode) to 384k QPSK (about 3
   minutes). Start the bigger transfers once it is there.
4. A picture node -> node (✓ = the hub has it, ✓✓ = delivered), then a sound clip.
5. A big file with **File** (parts: `part 2 of 4 received`, then the file with its size and an `open` link). As a
   broadcast, each part is confirmed; a part a node missed is named in orange and sent to that node again after the
   last part.
6. Late joiner: close node B, wait 1 minute, start it again: it is back within about 30 s.
7. Hub failover (optional, at the end): close the hub's chat window. Within about 40-80 s the first successor (gray
   line `[Failover] … successor`) runs the network and the other node follows it; chat through it. Then start the hub
   again with *New session* **unticked**: it listens, and the acting hub hands the role back.
8. Dashboard screenshot (Links, Transfers with speeds, Events).

Expected speeds (payload, one hop; real transfers reach about 85-95 % of this on the downlink, a little less up):

| Mode | kbit/s | MB per minute | a 3.1 MB part | a 10 MB file |
|---|---|---|---|---|
| 384k QPSK | 171 | about 1.2 | about 3 min | about 9 min |
| 192k QPSK | 85 | about 0.6 | about 5.5 min | about 17 min |
| 192k BPSK | 32 | about 0.23 | about 14 min | about 45 min |
| 96k / 48k BPSK | 16 / 8 | 0.12 / 0.06 | — | — |

A node -> node file crosses the air twice (node -> hub -> node); the hub forwards part k while the node sends part
k+1. Use pictures of a few hundred KB and files of 1-3 MB for the demonstration.

## 5. When something goes wrong (do not debug for more than 5 minutes)

| You see | Do |
|---|---|
| `SDR … NOT RESPONDING`, `READ LINE: -10053/-10054`, `Unable to find host`, `NO DATA` in a station's console | **nothing for 2 minutes**: the station restarts its flowgraph every 10 s and carries on when the SDR answers again (station.log `SDR … reachable again`). On the hub, a node takes over meanwhile (failover). Still no ping after 2 minutes: unplug the SDR's power **and** Ethernet, wait 10 s, plug in Ethernet, then power, wait 40 s - **leave the station's windows open** |
| The hub's SDR came back but the hub hears nobody | nothing: after 60 s it restarts its receiver by itself (red `[Radio] The receiver has decoded nothing …`) |
| A node took over (`[Failover] Node B runs the network`) and the hub's window is still open | nothing: when the hub's SDR is back, the nodes tell it and B hands the role back. If you start the hub again instead, untick *New session* |
| Orange `[Rate] … did not hold up … Back to …` | normal; it tries again later. Twice in a row: `… failed twice: not tried again`; choose `Automatic` once in the `Mode:` menu |
| Orange `Part k of n of <file> did not reach Node X - it will be sent again after the last part` | nothing: it is sent to X again. If the end says `Node X is still missing part k`, send the file to X alone |
| Orange `[Rate] Lost the hub's signal at … - restarting the receiver` | nothing: blue `[Rate] Hub heard again.` follows within about 10 s |
| A node never comes online | is it ticked on the hub? Its status line says which mode it is looking at; same `--rates`? Close it and start it again |
| A node goes online / offline again and again | dashboard `Level at hub`: too strong -> further away / `--tx-atten 10`; too weak -> closer. Meanwhile choose a lower mode by hand |
| Chosen mode: orange `Node X has not been heard at … for 25 s` | choose `Automatic` (or a lower mode); X finds the hub again by itself |
| A big file: red `sending stopped … Send the same file to X again to continue from part k` | send the same file to the same destination again: it continues from part k |
| Nothing heard at all after a restart, on every node | different frequencies on one PC: the second line of each `station.log` names them; make them the same everywhere |
| Red `[Version] Another station runs an older version …` | a PC has another copy: copy the same `v39_ether` folder to every PC |
| A PC freezes or its CPU is at 100 % | close other programs; the station recovers by itself when the PC does |
| Everything is slow | the dashboard's top line shows the mode: a low mode means a weak link (the second line says why) |

After a problem: close all windows, collect the `logs\diag_*.zip` of every PC, `python triage.py <zips>`.

## 6. Fallback

If v39 misbehaves: close every window and start the same commands from the `v38_ether` folder **on every PC**
(its launcher still offers 768k QPSK in the ladder and the other band first - check the settings). Last resort:
`v37_reliable` on every PC (it cannot talk to v38/v39 at all; the windows say `[Version] …`; no launcher).

## 7. Settings decided from the 27 Nov tests

| Setting | Decision | Evidence (27 Nov) |
|---|---|---|
| Band | hub 2424.5 / 2449.5 MHz | runs 13:30-14:10 on it: trials passed at every mode up to 384k QPSK, uplink SNR 21-26 dB with the nodes in the room |
| Ladder | up to 384k QPSK | 384k QPSK: 5 of 6 trials passed (the 6th was the probing fault, now fixed); 768k: see section 1 |
| Packing (4 chunks per QPSK packet) | on | 12:41-12:47 at 768k QPSK: 2.2 MB A->B at 21.6 kB/s and 1.6 MB B->A at 27.2 kB/s; no QPSK problem traced to packing |
| Automatic gain | on | common gain 26-41 dB with the nodes in the room; per-node gain when A was far away (13:59) |
| Failover | on | 13:25: the hub's SDR dropped; B took over, A joined it 35 s after the last hub frame; the hub got the role back at 13:30 |
