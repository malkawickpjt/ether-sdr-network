# The flowgraphs as they run (v38) – to open in GNU Radio Companion

`run_station.py` does not run `tranceiver23.grc`. It starts from `tranceiver_v23_worked.py` (the flowgraph generated on
8 Oct that worked on the radios) and writes a working copy for every mode with its own changes. These four files are
those working copies as GRC flowgraphs, block for block:

| File | Station | Mode |
|---|---|---|
| `ether_hub_48k_bpsk.grc` | hub E | 48 kS/s BPSK (where the network starts) |
| `ether_hub_768k_qpsk.grc` | hub E | 768 kS/s QPSK (the fastest mode) |
| `ether_node_48k_bpsk.grc` | node A, B, C | 48 kS/s BPSK |
| `ether_node_768k_qpsk.grc` | node A, B, C | 768 kS/s QPSK |

What differs from `tranceiver23.grc`:
* **As in `tranceiver_v23_worked.py`:** the TX resampler is a rational resampler (×16 at 48 kS/s) instead of the MMSE
  resampler, the TX bandwidth is 200 kHz, and the blocks that were switched off (file sinks, throttles, channel model,
  the second symbol sync, two old embedded blocks) are left out.
* **What run_station.py changes in every copy:**
  * `fixed_packet_sync` (embedded Python block) instead of `Correlate Access Code - Tag Stream`: it accepts a header only
    within 3 bit errors of the known length and always passes exactly one frame on (64 or 208 bytes).
  * `pilot_estimator` (embedded Python block, `--pilot`): the SNR of every frame, to the app on port 5558.
  * the level output `level_mag2 → level_avg → level_keep → level_pub`: the mean received power every 5 ms on port 5557.
  * `crash_dumps` (Python snippet) and `window_behind` (a restarted flowgraph opens behind the chat window).
  * hub only: `gain_freq_control` (Python snippet), the RX gain and frequency control on port 18080 that `--auto-gain`
    uses. The hub's receiver starts at a fixed 50 dB in manual mode.
* **QPSK modes:** DQPSK constellation (the variable keeps the name `bpsk`, as in the copy), a Costas loop
  (`qpsk_costas_pre`) **before** the symbol sync, 4-state Costas loop and differential decoder, map `[0, 1, 3, 2]`, the
  2-bit unpacker, and 204-byte packets (four 48-byte chunks under one header).
* **Frequencies:** `--band ism` as defaults (hub TX 2424.5 MHz / RX 2477.5 MHz, nodes the other way round); the
  launcher passes them with `--tx-freq` / `--rx-freq`.

The code in the two embedded blocks is the launcher's own code. The only differences are the ones GRC requires: the class
is called `blk`, its arguments have default values, and the pilot estimator opens its port when the flowgraph starts
rather than when GRC reads the block.

**How they were checked (27 Nov):** generated with GRC 3.10.12's own code generator, which reproduced the team's
`v23/tranceiver.py` from `tranceiver23.grc` byte for byte. Every block, argument, setting and connection of the generated
code was then compared with the launcher's working copies (`tranceiver_station_hub_768000q.py` etc.). They are identical
apart from the default frequencies, which the launcher passes on the command line anyway.

**To show them:** open them in GNU Radio Companion. Do not press Run while the network is running: the flowgraph would
compete for the SDR and for ports 5555-5558. Generate writes `ether_*.py` next to the .grc and never touches
`tranceiver.py`. The network itself is always started with `run_station.py`.
