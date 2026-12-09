# Ether: a multimedia network on software-defined radios

**EN2130 Communication Design Project, University of Moratuwa, 2026 · Team Ether: Thisura, Chenul, Malka, Vinuth**

Ether is a working wireless network built on ANTSDR E200 software-defined radios. A hub and up to 14 nodes
exchange text, pictures, sound clips and files of up to 200 MB, reliably and encrypted, at up to 171 kbit/s chosen
automatically per network. We designed the physical layer, the link and medium-access protocols, the
application and the test tools, and tested the system with five radios between October and December 2026.

![The hub's dashboard on 1 December 2026: 384k QPSK, three nodes online, a 2.25 MB file arriving at 119 kbit/s](media/dashboard.png)

*The hub's live dashboard during the 1 December test: three nodes online at 384k QPSK, link quality per node, and
transfers with their speeds.*

## At a glance

| | |
|---|---|
| Radios | ANTSDR E200 (AD9363 transceiver), one per station, Pluto-compatible firmware, IIO over Ethernet |
| Software | GNU Radio 3.10 flowgraph for the signal chain; Python for the protocol, chat window and dashboard; ZeroMQ between them |
| Network | star: one hub and up to 14 nodes (4-bit addresses); five stations built |
| Modulation | differential BPSK and QPSK, five modes from 8 to 171 kbit/s, chosen automatically |
| Reliability | CRC-32 per packet, selective-repeat ARQ with delivery receipts, SHA-256 per file |
| Security | RSA-OAEP-2048 key exchange, Fernet (AES-128 + HMAC-SHA256) end to end between nodes |
| Extras | six priority classes, hub failover, automatic gain, live dashboard, network simulator |

## How it works

**A star on two frequencies.** The hub transmits on one frequency and receives on another, so every hub–node link
works in both directions at once. Nodes reach each other through the hub.

![Topology: star with frequency-division duplex](media/topology.png)

**Polling instead of carrier sensing.** Between the antenna and Python there are 30–50 ms of buffering, longer
than ten packets at the fastest mode, so sensing the channel from the PC would act on old information. The hub
polls one node at a time instead, which makes the uplink collision-free.

![One poll cycle](media/poll_cycle.png)

**Reliable, encrypted delivery.** A message is encrypted for its destination, cut into 48-byte chunks and sent in
the sender's poll turn. Every hop is acknowledged; the destination confirms with a receipt (✓✓).

![Delivery of a message from node A to node B](media/delivery_sequence.png)

**A receiver built from GNU Radio blocks**, each removing one impairment, with our own fixed-length packet sync
and level and SNR taps added to every flowgraph copy.

![Receiver flowgraph](media/receiver_chain.png)

**One rate for the whole network.** The hub climbs one rung at a time from statistics of the poll replies; every
step up must pass a trial, and it steps down when a node struggles.

![Rate ladder](media/rate_ladder.png)

## Results on the radios

| Test day | Result |
|---|---|
| 20 Nov 2026 (v37) | an 11.6 MB video to three nodes at 768k QPSK, checksums correct at all three; 28 transfers, none failed |
| 27 Nov 2026 (v38) | files node to node in both directions at 768k QPSK (2.2 MB and 1.6 MB, 21 kB/s each); hub failover on the radios |
| 1 Dec 2026 (v39) | automatic climb to 384k QPSK with three nodes; a 2.25 MB upload at 70 % of the mode's rate; 43 messages sent or relayed by the hub, all delivered |

## Problems we found and solved

| Problem on the radios | Fix |
|---|---|
| a damaged length header froze GNU Radio's packet detector | our own fixed-length packet sync |
| QPSK decoded nothing | a Costas loop before the symbol-timing loop |
| a near node clipped the hub's receiver | automatic receive gain per node |
| a broadcast resent chunks the nodes already held | only received status reports count |
| the hub's radio dropped out | hub failover: a signed successor takes over |

The development timeline is in [HISTORY.md](HISTORY.md).

## Team

| Member | Initial area |
|---|---|
| Thisura ([@thisuraja-max](https://github.com/thisuraja-max)) | physical layer: transmitter and receiver (GNU Radio) |
| Chenul ([@chenul2004](https://github.com/chenul2004)) | physical layer: transmitter and receiver (GNU Radio) |
| Malka ([@malkawickpjt](https://github.com/malkawickpjt)) | protocols: framing, medium access, ARQ, rate control |
| Vinuth ([@vinuthkumara-creator](https://github.com/vinuthkumara-creator)) | application and security: chat window, encryption |

After the first working version, all four of us tested, debugged and improved every part.

## Repository guide

| Path | Contents |
|---|---|
| [`presentation/ether_final_presentation.pdf`](presentation/ether_final_presentation.pdf) | the final evaluation talk (28 slides) |
| [`presentation/ether_technical_deck.pdf`](presentation/ether_technical_deck.pdf) | the full technical deck with backup slides |
| [`software/`](software/) | the final system (v39) as run on 1 Dec 2026; [`software/README.md`](software/README.md) documents every version and option |
| [`software/docs/`](software/docs/) | failover, automatic hub, pilot SNR, dashboard, debugging and log references |
| [`software/grc_as_run/`](software/grc_as_run/) | the flowgraphs as they run, for GNU Radio Companion |
| `presentation/src/` | LaTeX sources of both decks |
| `media/` | the images in this page |

Main programs in `software/`: `run_station.py` (starts and supervises a station), `sdr_link.py` (the protocol),
`tranceiver.py` (the GNU Radio flowgraph), `chat_ui.py` and `launcher.py` (the application), `dashboard.py`,
`netsim.py` (network simulator running the real protocol code) and `triage.py` (log analysis).

## Running it

Windows with radioconda (GNU Radio 3.10, Python 3.12, PyQt5, pyzmq, cryptography) and an ANTSDR E200 with
ADALM-Pluto-compatible firmware at 192.168.1.10:

```
cd software
python preflight.py hub            # or: python preflight.py node --node A
python make_desktop_icon.py        # once per PC, then start from the Ether icon (or: python launcher.py)
```

Without radios, on one PC:

```
python radio_emulator.py --loss 0.02
python hub.py
python file_whatsappRING3.py --node A --tx tcp://127.0.0.1:6555 --rx tcp://127.0.0.1:6556
python file_whatsappRING3.py --node B --tx tcp://127.0.0.1:7555 --rx tcp://127.0.0.1:7556
```

`python netsim.py` runs the protocol test suites in simulation.
