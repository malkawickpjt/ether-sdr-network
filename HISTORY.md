# Development history

Each version was tested in simulation before it went on the radios; every test day's logs fed the next version.

| Date (2026) | Version | What changed |
|---|---|---|
| 8 Oct | v23 | our GNU Radio transceiver flowgraph and chat applications work on the radios; every later flowgraph is a copy of this one |
| 10 Oct | v24 | new link layer: polled medium access, ARQ, relaying through the hub |
| 12 Oct | v25–v29 | files of any type, priority classes and compact status reports (v25); selectable sample rates (v26); automatic rate (v27); QPSK (v28–v29) |
| 13 Oct | | radio test: one damaged header froze the receiver; replaced GNU Radio's packet detector with a fixed-length packet sync |
| 14–15 Oct | v31–v32 | radio tests of QPSK; a Costas loop before the symbol-timing loop made QPSK work |
| late Oct – 3 Nov | v33–v36 | a trial for every step up in rate, hub failover, automatic hub choice, SNR measured on every link, the live dashboard and log triage |
| 17 Nov | v36 | radio test day |
| 20 Nov | v37 | radio test day: an 11.6 MB video to three nodes at 768k QPSK; fixes made the same evening |
| 26–27 Nov | v38 | four chunks per QPSK packet; radio test day on 2.4 GHz with hub failover on the radios |
| 28 Nov | v39 | fixes from the 27 Nov logs; the version in this repository |
| 1 Dec | v39 | radio test day: automatic climb to 384k QPSK with three nodes |
| December | | final evaluation: presentation and live demonstration |

Details of every version are in [software/README.md](software/README.md).
