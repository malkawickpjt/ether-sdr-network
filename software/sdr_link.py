"""
sdr_link.py - shared link layer for the ANTSDR star network (hub E + peripherals A..D)

Both hub.py and file_whatsappRING3.py import this module, so the hub and the nodes can
never disagree about framing, timing or ARQ rules.  Keep the same copy on every PC.

Layers, bottom up
-----------------
Framing   The same 60-byte frame the flowgraph expects (stream_to_tagged_stream len 60):
              >H magic  I sid  H idx  H total  B plen  B addr  48s data
          (v38, 26 Nov) addr = destination (high 4 bits) and source (low 4 bits): 0 broadcast, 1-14 nodes, 15 the hub.
          Before (v37 and the first v38 build b2cca8) the frame had a byte for each (47-byte payload) and magic
          numbers AABB / AAEE.
          On air every frame becomes 72 bytes (4 B access code + 4 B length header +
          60 B + 4 B CRC32), i.e. 576 BPSK symbols = 48 ms at 48 kS/s, sps=4.

TxPacer   Python models the radio's air time and never pushes more than ~0.3 s ahead
          of the antenna.  (The old code assumed 1.5 ms per frame - 30x too fast - so
          minutes of traffic piled up inside ZeroMQ/GNU Radio, polls went out minutes
          late and eventually the PUSH socket blocked: the "freeze".)

MAC       FDD star: downlink (hub -> nodes) is a single stream the hub owns; uplink
          (nodes -> hub) is shared and strictly hub-scheduled.  A node transmits ONLY in
          answer to a POLL addressed to it, never more than the GRANT (in frames) the
          poll carries, and always closes its burst with an END frame that echoes the
          poll's sequence number.  The hub does not poll the next node until it either
          hears that END or the worst-case response window for the grant has elapsed.
          So two nodes can never be on the uplink at the same time.

ARQ       Hop-by-hop selective repeat.  The sender transmits a "round" (all chunks
          that are still missing), then asks for status; the receiver answers with ACK,
          UNKNOWN, or status frames covering the whole session.  Every status frame
          states the full truth for one range of chunks, either as a bitmap (344 chunks)
          or as a list of the missing chunks (SNACK, v25 - one frame can cover a whole
          3 MB file that misses only a few chunks).  A lost status frame therefore never
          makes the sender believe something wrong.
          Status is *pulled* through the MAC (hub: status requests inside POLLs; node:
          session ids listed in its END frame), so there are no wall-clock ARQ guesses.
          A session finishes only on an explicit ACK, which makes every lost control
          frame self-healing.

Priority  (v25) Every session id carries a class in bits 28..30: control (key exchange,
          receipts) > urgent > text > audio > image > file.  The hub can therefore
          schedule end-to-end encrypted traffic it cannot read.  Short sessions go first,
          strictly by class; long ones share the rest by weighted round-robin (a file
          always keeps moving, but an image gets twice and a voice message four times its
          share).  Nodes report their best queued class in END, so the hub polls by class.

Files     (v25) FIL: messages carry any file (zip, video, documents, original-quality
          images) with its name, size and SHA-256; text-like files are LZMA-compressed.
          Up to ~3.1 MB per message (65520 chunks of 48 bytes); the chat window sends bigger files in parts.

Relay     The hub receives a node's session (and ACKs it itself), and forwards each
          chunk to the destination as soon as it arrives (cut-through), as its own
          downlink session with its own ARQ.  When the destination ACKs, the hub sends
          a DELIVERED receipt back to the original sender (double tick).

Crypto    Unchanged scheme: RSA-OAEP handshake with the hub (REQ/PUB/AES), end-to-end
          Fernet keys between peers (KREQ/KREP).  Fernet tokens are sent as raw bytes
          (not base64) which saves 25 % airtime on encrypted media.

RadioLink Thread + ZeroMQ runner: an rx thread parses frames into an inbox; ONE engine
          thread owns all protocol state.  The GUI only posts commands and receives
          events, so there are no cross-thread dictionary races any more.
"""

import base64
import collections
import hashlib
import json
import logging
import math
import os
import queue
import random
import re
import struct
import sys
import threading
import time
import traceback
import xmlrpc.client
from array import array

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding as rsa_padding
from cryptography.hazmat.primitives.asymmetric import rsa

log = logging.getLogger("sdr_link")


def _build_id():
    """Short fingerprint of this file, written to the log (START, engine started): it must be identical on every PC.
    (v38: no longer shown in the windows - a different version on another PC shows as a red [Version] line)"""
    try:
        with open(__file__, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()[:6]
    except Exception:
        return "?"


BUILD_ID = _build_id()
try:
    BUILD16 = int(BUILD_ID[:4], 16)
except ValueError:
    BUILD16 = 0

PROTOCOL_VERSION = 8          # v38 (26 Nov): radio packets of 4 chunks under one header at the QPSK modes (protocol 8)
# (v38 protocol 7, 26 Nov: 12-byte header (addresses 4 + 4 bits), 48-byte payload, magic BBAA / EEAA)
# (v34 - v38 build b2cca8: protocol 6 = hub failover (NETINFO in POLL sid/src, NODEINFO in END sid, AES: + node key, HINF))
# (history: v25 SNACK, CANCEL, priority classes; v27 rate fields; v29 modes (rate + BPSK/QPSK) - all protocol 5;
# v35 automatic hub choice adds poll phase 5, two NODEINFO flags and the HMEA / RLY: messages - still protocol 6,
# because none of them is sent unless every station runs --auto-hub)

# --------------------------------------------------------------------------- framing
PKT_SIZE = 60
PAYLOAD_SIZE = 48             # (v38, 26 Nov; 47 before) destination and source share one byte
FRAME = struct.Struct(">HIHHBB48s")
assert FRAME.size == PKT_SIZE

MAGIC_NODE = 0xBBAA          # uplink   (node -> hub)   (AABB before 26 Nov)
MAGIC_HUB = 0xEEAA           # downlink (hub -> nodes)  (AAEE before 26 Nov)
OLD_MAGIC_NODE = 0xAABB      # (v38) frames in the old format (v37, first v38 build): counted, shown as a version warning
OLD_MAGIC_HUB = 0xAAEE
ADDR_HUB = 15                # (v38) the hub's 4-bit address in a frame (HUB_ID inside the program)
FILLER = bytes([0x55]) * PKT_SIZE   # preamble / flush frame (passes CRC, ignored by parser)
_DATA_MAGICS = (struct.pack(">H", MAGIC_NODE), struct.pack(">H", MAGIC_HUB))


def _qpsk_filler():
    """(v28) Filler for QPSK.  0x55 bytes are a constant phase step with differential QPSK - a single tone at a
    quarter of the symbol rate, which would pull the receiver's FLL (band-edge) off frequency during every
    preamble.  So: 55 55 (the parser's filler mark) and then fixed pseudo-random bytes (flat spectrum, plenty of
    symbol transitions for the timing recovery), checked to contain nothing close to the access code."""
    r = random.Random(0x5EED)
    return b"\x55\x55" + bytes(r.choice([b for b in range(256) if b not in (0xAA, 0xBB, 0xEE)])
                                 for _ in range(PKT_SIZE - 2))


QPSK_FILLER = _qpsk_filler()

# (v38 protocol 8, 26 Nov) Radio packets.  A packet is what the flowgraph sends under one access code, one length
# header and one CRC.  At the BPSK modes it is one 60-byte frame, as always.  At the QPSK modes it is PACK_LEN bytes:
# items one after another, padded at the end.  An item is the usual 12-byte header followed by c chunks of 48 bytes
# (c = 1..4) of ONE session with consecutive indices; the length byte says how many: bits 7-6 = c - 1, bits 5-0 = the
# length of the last chunk.  A one-chunk item is exactly the 60-byte frame (every control frame is one).  Why: the
# 24 bytes paid per packet (8 radio header, 4 CRC, 12 ours) are a third of a 72-byte packet; the QPSK modes only run
# at frame losses of 8 % or less, where the goodput is highest at about 170-280 data bytes per packet - four chunks
# (192 bytes, 216 on the air) carry 89 % instead of 67 %.  The BPSK modes may run at up to 20 % loss, where one chunk
# per packet is best (and a slow poll turn stays short).  The 48-byte chunk stays the unit of ARQ everywhere.
CHUNKS_PER_ITEM = 4
PACK_LEN = 12 + PAYLOAD_SIZE * CHUNKS_PER_ITEM     # 204: the radio packet of the QPSK modes (+ 4 CRC + 8 header = 216)
PACKING = True               # run_station.py --packing off (every PC): QPSK modes send 60-byte packets like BPSK
PAD_MARK = b"\x55\x5a"       # padding at the end of a packet: 55 5A <length of the padding> <filler bytes>
_PAD_FILL = (QPSK_FILLER[2:] * 4)[:PACK_LEN]

TOTAL_MAC = 0xFFFE
TOTAL_ARQ = 0xFFFF
OLD_FORMAT_WARN = 5          # (v38) this many frames in the old format: another PC runs an older version
MAX_CHUNKS = 0xFFF0

MAC_POLL, MAC_END = 2, 3
ARQ_ACK, ARQ_NACK, ARQ_DELIVERED, ARQ_FAILED, ARQ_UNKNOWN = 0, 1, 4, 5, 6
ARQ_SNACK = 7                # status: ref, base, span, list of the missing chunks in [base, base+span)
ARQ_CANCEL = 8               # the sender cancelled this session (sender -> hub, hub -> receivers)
REF_NONE = 0xFFFF            # "unsolicited" reference in ACK frames
NACK_BITS = 43 * 8           # chunks covered by one NACK bitmap frame
SNACK_MAX = 20               # missing-chunk indices in one SNACK frame (6 + 40 bytes)
MAX_BLOB = MAX_CHUNKS * PAYLOAD_SIZE           # largest session (bytes on the wire, after encryption)
MAX_SEND_PAYLOAD = MAX_BLOB - 4 - 4 - 80       # largest message body: 'ENC:' + Fernet overhead (<= 73) + header

# --------------------------------------------------------------------------- priority classes (v25)
# Carried in bits 28..30 of the session id, so every hop (also the hub, which cannot read end-to-end
# encrypted traffic) schedules by it.  Lower number = more important.
P_CONTROL, P_URGENT, P_TEXT, P_AUDIO, P_IMAGE, P_FILE = range(6)
PRIO_NAMES = ['ctl', 'urg', 'txt', 'aud', 'img', 'fil']
PRIO_WEIGHT = [16, 8, 8, 4, 2, 1]   # weighted round-robin share of long sessions
PRIO_SHIFT = 28
BULK_CHUNKS = 1000           # sessions this long (~48 KB) get the patient timeouts of bulk transfers
ABSENT_FAIL_BULK_S = 120.0   # ... a receiver of a bulk transfer may be away this long before it fails
ABSENT_FAIL_FWD_S = 600.0    # (v37) ... and the receiver of a message the hub FORWARDS (it has all of it): the hub keeps
                             # it and goes on when the node is back.  2026-11-17 13:24: the hub gave up a 8469-chunk
                             # file to A at 95 %, ten seconds before A's SDR came back
PROG_LOG_S = 30.0            # progress of long sessions is logged this often


def prio_of(sid):
    return min(P_FILE, (sid >> PRIO_SHIFT) & 7)


# --------------------------------------------------------------------------- adaptive rate (v27)
# One rate for the whole network at a time; the hub decides from measured frame loss, announces a switch in its
# polls (every node hears every poll), switches only when every present node has confirmed, then all stations
# restart their flowgraph at the new rate together (run_station.py does the restart).  A station that hears
# nothing for a while scans the rates until it finds the hub again.
RATE_LADDER = (48000, 96000, 192000, 384000, 768000)
# (v36c 2026-11-17) a weak node that takes no part in the bulk transfers running now (image, file, audio) does
# not move the network down: it stays online at the current mode, and is judged again once the transfers end
BUSY_KINDS = ('aud', 'img', 'fil')
BUSY_HOLD_S = 10.0           # a pause this short between two transfers still counts as busy
BUSY_STALE_S = 30.0          # a transfer that has not moved for this long no longer counts
RATE_EVAL_S = 5.0            # hub evaluates the link statistics this often (v33b: was 10 s - reacts faster)
RATE_DOWN_WIN_S = 20.0       # ... over this window for stepping down
RATE_UP_WIN_S = 20.0         # ... and this one for stepping up (v32c: was 120 s, v33: 30 s)
RATE_UP_LOSS = 0.03          # step up only if every node's uplink and downlink frame loss is below this ...
RATE_UP_REPLY = 0.90         # ... and it answered at least this share of its polls ...
RATE_UP_MIN_FRAMES = 15      # (v36d: was 30) ... with at least this many uplink frames observed (4 idle nodes at 48k: ~120)
RATE_DOWN_LOSS = 0.05        # step down if any node's frame loss is above this ...
RATE_DOWN_REPLY = 0.80       # ... or it answers fewer of its polls
RATE_DOWN_MIN_FRAMES = 40
RATE_UP_MAX_WIN_S = 120.0    # (v32c) with too little traffic in RATE_UP_WIN_S the window grows up to this
RATE_UP_STAY_S = 60.0        # (v33b) ... and the links must also have been clean over this much of the stay (max)
RATE_HOLD_S = 20.0           # (v32c: was 90 s, v33: 30 s) no step up within this time after start or a switch
RATE_BACKOFF_S = 600.0       # a rate the network had to leave is not tried again for this long (doubles, max 1 h)
ANNOUNCE_S = 4.0             # a switch is announced at least this long (confirmations are collected meanwhile)
ANNOUNCE_MAX_S = 12.0        # ... and cancelled if not every present node confirmed by then
GO_COPIES = 3                # 'go' polls (to nobody, heard by all)
BEACON_S = 1.0               # (v37) the hub never stays silent on the downlink longer than this: a poll to nobody (a
                             # beacon) tells every node "the hub is here, at this mode" - nodes judge the hub by it
                             # (trials, searching for the hub) instead of by polls, which can be 5-8 s apart while
                             # another node has a long upload slot
GO_GAP_S = 0.15
GO_DELAY_S = 1.0             # every station switches this long after the first 'go' it hears
SWITCH_SETTLE_S = 1.0        # after the flowgraph is back
SWITCH_MAX_WAIT_S = 25.0     # a flowgraph restart taking longer than this: carry on anyway
# (v33) every step up is a TRIAL: the new mode must prove itself before the network stays in it
TRIAL_S = 20.0               # a trial lasts this long (QPSK; BPSK: see MODE_LIMITS) ...
TRIAL_MAX_S = 60.0           # ... or longer (up to this) while the evidence is not clear either way
TRIAL_MIN_POLLS = 8
TRIAL_SETTLE_S = 3.0         # unanswered polls this soon after the switch are not counted (stations restarting)
TRIAL_NOBODY_S = 6.0         # no node heard at all this long after the switch: the trial fails at once
TRIAL_NO_PROBES_S = 8.0      # (v38) no probes of absent nodes this long after a trial starts: the trial's nodes are
                             # polled first.  27 Nov 11:32 and 13:34: probes of absent nodes took the first 1-3 s, the
                             # hub missed the first reply after the switch (as it usually does), and the trial failed
                             # on ONE missed poll per node - both nodes answered every later poll
TRIAL_FIRST_S = 12.0         # one node not heard at all this long (it may have missed the 'go' and follow late)
TRIAL_MISS_RUN = 3           # this many unanswered polls of one node in a row: the trial fails at once
TRIAL_EARLY_POLLS = 6        # ... and so does a reply share below TRIAL_EARLY_REPLY after this many polls
TRIAL_EARLY_REPLY = 0.6
# (pass limits, trial lengths and blocks per modulation: MODE_LIMITS below)
NODE_TRIAL_LOST_S = 7.0      # node: hub not heard this long during a trial -> back to the previous mode by itself
                             # (v37: was 5 s, counted from the last POLL only.  2026-11-17 11:29 and 14:48: a 4-s upload
                             # slot of node B left node A without a poll for 5 s, and B itself was transmitting - both
                             # left a trial that was running at 0 % loss.  Now every frame of the hub counts, and the
                             # node's own granted burst too, and the hub sends a beacon at least every BEACON_S)
EXPECT_BACK_S = 25.0         # after a failed trial: a node lost in it has this long to come back at the old mode
QPSK_BACKOFF_S = 900.0       # (v33) a QPSK mode that failed is not tried again for this long (doubles, max 1 h)
GOODPUT_GAIN = 1.25          # (v33b) a faster BPSK mode must deliver at least this much more than the one below
CONF_Z = 1.28                # (v33b) ~90 % one-sided confidence for the trial's verdicts (Wilson score bounds)
# (v33b) what each modulation must deliver.  QPSK is strict (the less reliable chain on the SDRs).  BPSK is judged by
# what it carries: the ARQ repeats lost frames, so a faster BPSK rate with some loss still delivers more (768k with
# 15 % frame loss ~106 kbit/s, 384k without loss 63) - only the POLLS must stay reliable (a lost poll costs a slot
# timeout, adds chat latency and pushes the node towards "offline").  Blocks after a failure are short for BPSK so
# the network keeps adapting; they double on every repeat and reset when the mode passes a trial.
MODE_LIMITS_CAREFUL = {
    1: dict(name="BPSK", up_reply=0.90, up_loss=0.05, up_dl=0.10, trial_s=15.0, trial_reply=0.80, trial_loss=0.20,
            trial_dl=0.10, down_reply=0.75, down_loss=0.20, down_dl=0.10, block=90.0, block_max=900.0,
            down_block=60.0, lost_block=120.0),
    # (v36d 2026-11-17) QPSK no longer only the last resort: 192k QPSK ran at 23 dB SNR with ~2 % CRC failures on
    # the SDRs, and the ARQ repairs that.  Was: up 95 %/1 %, trial 85 %/5 %, down 80 %/5 %, blocked 15 min.
    2: dict(name="QPSK", up_reply=0.90, up_loss=0.03, up_dl=0.05, trial_s=20.0, trial_reply=0.80, trial_loss=0.08,
            trial_dl=0.10, down_reply=0.75, down_loss=0.10, down_dl=0.10, block=180.0, block_max=1800.0,
            down_block=120.0, lost_block=300.0),
}
# (v38, 26 Nov) Throughput first.  The careful limits above judge the link at the CURRENT mode and climb only when it
# is nearly loss-free.  That predicts the next mode badly both ways: losses that do not depend on the rate (a node
# clipping the hub's receiver, interference, a late lock) kept the network at 192k BPSK on 20 Nov although 768k QPSK,
# chosen by hand, held 20 minutes and carried eight times as much; and a link close to its SNR limit is clean at the
# current mode and collapses one rung up whatever its loss was.  So the gate before a step up only asks whether every
# node is reachable (polls answered) and not already struggling; the trial at the new mode decides, by goodput, with
# the same rules for BPSK and QPSK: it must carry GOODPUT_GAIN times the old mode and its loss may rise by at most
# TRIAL_RISE above the loss the node had before (a jump much bigger than that is the SNR cliff: the next small fade
# would take the node off the network).  The network steps down when a node stops answering its polls or loses more
# than a quarter of its frames, and tries a mode it had to leave again after 1.5 minutes (doubling to 15).
MODE_LIMITS_FAST = {
    1: dict(name="BPSK", up_reply=0.85, up_loss=0.35, up_dl=0.10, trial_s=15.0, trial_reply=0.80, trial_loss=0.35,
            trial_dl=0.10, down_reply=0.75, down_loss=0.25, down_dl=0.10, block=90.0, block_max=900.0,
            down_block=60.0, lost_block=120.0),
    2: dict(name="QPSK", up_reply=0.85, up_loss=0.35, up_dl=0.10, trial_s=20.0, trial_reply=0.80, trial_loss=0.35,
            trial_dl=0.10, down_reply=0.75, down_loss=0.25, down_dl=0.10, block=90.0, block_max=900.0,
            down_block=60.0, lost_block=120.0),
}
# (fast) A loss above down_loss moves the network down only if the node lost clearly less at the mode below (by
# TRIAL_RISE; unknown counts as less) - a loss that does not depend on the rate is not cured by a slower mode - or
# above DOWN_LOSS_ANYWAY.
DOWN_LOSS_ANYWAY = 0.45
RATE_POLICY = 'fast'         # (v38) run_station.py --rate-policy careful (hub): the limits of v33-v37
MODE_LIMITS = MODE_LIMITS_FAST
TRIAL_RISE = 0.10            # (v38, fast) in a trial a node's loss may rise this much above its loss before the step ...
TRIAL_RISE_FLOOR = 0.12      # ... and is always allowed this much (a node that had no loss before)
STOP_AFTER_FAILS = 2         # (v38 fast, 26 Nov) a mode whose trial failed this many times in a row is not tried
                             # again until 'Automatic' is chosen in the hub's Mode menu (no repeated jumps in a demo)
UP_SNR_MARGIN_DB = 6.0       # (v36d) pilot SNR this far above what the next mode needs: no traffic needed to try it


def dl_text(v):
    """(v36d) a node's downlink report as text: the top bucket means 'more than 10 %' (was shown as 101 %)"""
    return "more than 10%" if v > 1.0 else "up to %.1f%%" % (100 * v)


def mode_limits(mode):
    return (MODE_LIMITS_CAREFUL if RATE_POLICY == 'careful' else MODE_LIMITS_FAST)[as_mode(mode)[1]]


def wilson(k, n, z=CONF_Z):
    """(v33b) confidence interval (low, high) for a share k/n"""
    if n <= 0:
        return 0.0, 1.0
    p = k / float(n)
    d = 1.0 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4.0 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)
NOBODY_BACK_S = 30.0         # (v32b) no node heard this long: go back to the lowest mode (nodes scan to it)
SWITCH_NOLEVEL_WAIT_S = 8.0  # (v30) without any level output: assume the restart is done after this
SWITCH_GRACE_S = 15.0        # unanswered polls just after a switch do not make a node absent
ROLLBACK_S = 45.0            # after a step up: go back at once if a node is lost or loss is high within this time
HUB_LOST_S = 25.0            # hub hears no node for this long after a switch: back to the previous rate, then the lowest
LOST_WAIT_S = 90.0           # (v37) automatic: a node lost this recently is waited for at the lowest mode (no step up
                             # until it is back or this time is over) - it searches every mode, the lowest included
MANUAL_FALLBACK_S = 25.0     # (v37) a mode set by hand at which no node at all is heard for this long: back to the
                             # mode before it (still by hand) - the network is never stranded
SCAN_AFTER_S = 10.0          # node hears no hub this long: try the other rates (v37: was 20 s - the hub's beacons
                             # come every BEACON_S now, so 10 s of silence means it is gone or at another mode)
MISSED_GO_S = 6.0            # node heard a switch announced, then nothing for this long: it missed the 'go' - follow
CANCEL_BACKOFF_S = 120.0     # a switch some node did not confirm is not announced again for this long (doubles)
SCAN_AFTER_HIGH_S = 8.0      # (v33b) ... sooner when it runs above the lowest mode (v37: was 12 s)
SCAN_START_S = 6.0           # (v37) ... a node that has not heard the hub at all since it started (it may have
                             # started long after the hub, which has climbed or been set to another mode meanwhile)
SCAN_DWELL_S = 4.0           # listen this long at each mode (after its flowgraph is up; v37: was 9 s - beacons)
SCAN_FAST_ROUNDS = 2         # (v37) full rounds through every mode before the search slows down ...
SCAN_REST_S = 20.0           # ... then it waits this long at the lowest mode (where a hub starts) between rounds
MANUAL_WAIT_S = 20.0         # (v37) the hub was set to a mode by hand: it stays there - a node that loses it waits at
                             # that mode this long before it searches the others
SCAN_HOME_WAIT_S = 25.0      # (v37) lost an automatic hub (not set by hand): it comes down to the lowest mode for the
                             # lost node (absence ~5 s, decision, announcement) - wait there this long first
SCAN_BACK_S = 30.0           # (v37) the hub was not heard at all after a switch: the node goes back to the mode before
                             # it and waits there this long first - the hub goes back there too (a failed trial, no
                             # node heard after the switch, or a mode set by hand that no node could follow)
RELOCK_AFTER_S = 6.0         # (v38) node heard the hub at its current mode, then nothing for this long: restart its own
                             # receiver at the SAME mode once before searching the other modes (2026-11-20 15:58: node
                             # C lost the signal 1 s after a switch while the hub stayed there - 90 s lost searching)
RELOCK_EVERY_S = 20.0        # (v38) ... at most this often (each needs the hub heard again since the last one)
MODE_MEMORY_S = 7200.0       # (v37) a node starts its search at the mode it last heard the hub at (up to 2 h ago)
DL_BUCKETS = (0.0025, 0.005, 0.01, 0.02, 0.05, 0.10, 1.01)   # (v29: 3 bits in END) 7 = unknown
DL_UNKNOWN = 7

# (v29) a "mode" is (samp_rate, bits per symbol): the adaptive ladder can mix BPSK and QPSK.  Wire codes (POLL
# bytes 40/41, END byte 43 bits 1-4) index this fixed table; which modes a network uses is the --rates list.
MODE_TABLE = tuple([(r, 1) for r in RATE_LADDER] + [(r, 2) for r in RATE_LADDER])


def as_mode(m):
    """(rate, bps) from a mode tuple or a plain rate (BPSK)"""
    if isinstance(m, (tuple, list)):
        return int(m[0]), int(m[1])
    return int(m), 1


def mode_code(m):
    try:
        return MODE_TABLE.index(as_mode(m))
    except (ValueError, TypeError):
        return None


def rate_code(rate):
    return mode_code(rate)


def mode_text(m):
    r, b = as_mode(m)
    return "%g kS/s%s" % (r / 1000.0, " QPSK" if b == 2 else "")


def mode_kbps(m):
    """(v37) payload bit rate of a mode in kbit/s (one hop, no retransmissions)"""
    r, b = as_mode(m)
    return PAYLOAD_SIZE * 8 / PhyParams(samp_rate=r, bits_per_symbol=b).t_chunk / 1e3


def mode_label(m):
    """(v37) '192 kS/s BPSK, 31 kbit/s' - the modulation always named (for the mode chooser)"""
    r, b = as_mode(m)
    return "%g kS/s %s, %.0f kbit/s" % (r / 1000.0, "QPSK" if b == 2 else "BPSK", mode_kbps(m))


def mode_speed(m):
    """raw bit rate: what the ladder is ordered by"""
    r, b = as_mode(m)
    return r * b


def mode_arg(m):
    """the form used on the command line and in the launcher's console protocol: 96000b / 96000q"""
    r, b = as_mode(m)
    return "%d%s" % (r, "q" if b == 2 else "b")


def parse_mode(text, default_bps=1):
    """'96000' / '96000b' / '96000q' -> (96000, bps); raises ValueError"""
    t = str(text).strip().lower()
    bps = default_bps
    if t.endswith('q'):
        bps, t = 2, t[:-1]
    elif t.endswith('b'):
        bps, t = 1, t[:-1]
    m = (int(float(t)), bps)
    if m not in MODE_TABLE:
        raise ValueError("%s is not one of the rates %s" % (text, ",".join(str(r) for r in RATE_LADDER)))
    return m


def mode_ladder(modes):
    """(v33) BPSK first, QPSK last: every BPSK mode by speed, then only the QPSK modes that are faster than the
    fastest BPSK mode.  QPSK is the less reliable chain on the SDRs (2026-10-15), so it is never used where BPSK
    reaches the same speed - it is only the last step, beyond what BPSK can do.  The result is ordered by speed."""
    ms = {as_mode(x) for x in modes}
    bpsk = sorted((m for m in ms if m[1] == 1), key=mode_speed)
    top = mode_speed(bpsk[-1]) if bpsk else 0
    qpsk = sorted((m for m in ms if m[1] == 2 and mode_speed(m) > top), key=mode_speed)
    return bpsk + qpsk


def ladder_left_out(modes):
    """(v33) QPSK modes of the list that the ladder does not use (BPSK reaches that speed)"""
    lad = set(mode_ladder(modes))
    return sorted({as_mode(x) for x in modes} - lad, key=mode_speed)


def dl_bucket(loss):
    if loss is None:
        return DL_UNKNOWN
    for i, b in enumerate(DL_BUCKETS):
        if loss <= b:
            return i
    return len(DL_BUCKETS) - 1


def dl_from_bucket(code):
    return None if code >= len(DL_BUCKETS) else DL_BUCKETS[code]

HUB_ID = 254
BROADCAST = 0
# Add more letters for more nodes (skip 'E', that name belongs to the hub).
PERIPHERAL_NAMES = ['A', 'B', 'C', 'D']
PERIPHERALS = list(range(1, len(PERIPHERAL_NAMES) + 1))
assert len(PERIPHERALS) <= 14            # (v38) a frame has 4 bits per address: 0 broadcast, 1-14 nodes, 15 the hub
NODE_MAP = {'Broadcast': BROADCAST}
NODE_MAP.update({name: i + 1 for i, name in enumerate(PERIPHERAL_NAMES)})
NODE_MAP['E (Hub)'] = HUB_ID
REV_NODE_MAP = {v: k for k, v in NODE_MAP.items()}

USER_HEADERS = (b'TXT:', b'IMG:', b'AUD:', b'FIL:')
# an urgent user message has '!' instead of ':' in its header (TXT! IMG! AUD! FIL!) - end to end, so the
# receiver can show it as urgent; its session runs in the 'urgent' class
HEADER_PRIO = {b'TXT:': P_TEXT, b'AUD:': P_AUDIO, b'IMG:': P_IMAGE, b'FIL:': P_FILE}
KIND_NAMES = {b'TXT:': 'text', b'AUD:': 'audio', b'IMG:': 'image', b'FIL:': 'file'}


def split_header(header):
    """b'TXT!' -> (b'TXT:', True); b'IMG:' -> (b'IMG:', False)"""
    header = bytes(header[:4])
    if len(header) == 4 and header[3:4] == b'!' and header[:3] + b':' in USER_HEADERS:
        return header[:3] + b':', True
    return header, False


def urgent_header(header):
    base, _u = split_header(header)
    return base[:3] + b'!' if base in USER_HEADERS else base


def msg_id(header, body):
    """(v36, 2026-11-03) a short fingerprint of a user message: kind + content, the same at the sender and at every
    receiver (urgent or not, re-sent or relayed).  The 'USER send', 'DELIVER', re-send, relay and duplicate lines carry
    it as '| msg xxxxxx', so one message can be followed through the logs of every station (docs/AI_DEBUG_GUIDE.md)."""
    try:
        base, _u = split_header(header)
        return hashlib.sha1(bytes(base) + bytes(body).rstrip(b'\x00')).hexdigest()[:6]
    except Exception:
        return "------"


def log_user_command(cmd):
    """(v36) one protocol.log line for every action of this window's user (sending, buttons) - the time of each
    action is then in the logs, not only in the notes of the test day"""
    try:
        if cmd and cmd[0] == 'send':
            dest, header, payload = cmd[1], cmd[2], cmd[3]
            base, urgent = split_header(header)
            meta = cmd[4] if len(cmd) > 4 and isinstance(cmd[4], dict) else {}
            log.info("USER send %s%s to %s: %d bytes%s | msg %s", KIND_NAMES.get(base, repr(base)),
                     " URGENT" if urgent else "", "everyone" if dest == BROADCAST else node_name(dest), len(payload),
                     (" '%s'" % meta['label']) if meta.get('label') else "", msg_id(header, payload))
        elif cmd:
            log.info("USER command %s", " ".join(str(x) for x in cmd[:3]))
    except Exception:
        log.exception("logging a user action")


def header_prio(header):
    base, urgent = split_header(header)
    if base not in USER_HEADERS:
        return P_CONTROL
    return P_URGENT if urgent else HEADER_PRIO[base]
OAEP = rsa_padding.OAEP(mgf=rsa_padding.MGF1(algorithm=hashes.SHA256()),
                        algorithm=hashes.SHA256(), label=None)


def node_name(nid):
    return REV_NODE_MAP.get(nid, str(nid))


def valid_node(nid):
    return nid == HUB_ID or nid in PERIPHERALS


def node_mask(ids):
    """(v38) a set of node ids (1..16) as a 16-bit mask - the forward receipt names the nodes a message reached"""
    m = 0
    for i in ids:
        if 1 <= i <= 16:
            m |= 1 << (i - 1)
    return m


def mask_nodes(m):
    return [i + 1 for i in range(16) if (m >> i) & 1]


NAME_MAX = 16          # (v38, 27 Nov) a user name: letters, digits, space . _ - (the windows show "Falcon (A)")
_NAME_RESERVED = {'a', 'b', 'c', 'd', 'e', 'hub', 'e (hub)', 'broadcast', 'you', 'node', 'everyone'}


def clean_name(s):
    """(v38) a user name as the network uses it: ASCII letters, digits, space, '.', '_', '-'; at most NAME_MAX
    characters; '' if nothing usable (or a station letter / 'Broadcast')"""
    s = re.sub(r"[^A-Za-z0-9 ._-]", "", str(s or ""))
    s = re.sub(r"\s+", " ", s).strip()[:NAME_MAX].strip()
    return "" if s.casefold() in _NAME_RESERVED else s


def who_text(sid):
    return "the hub" if sid == HUB_ID else "Node %s" % node_name(sid)


def esc_html(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def names_text(ids):
    """(v38) 'Node A' / 'Nodes A and C' / 'Nodes A, B and C'"""
    n = [node_name(i) for i in sorted(ids)]
    if len(n) == 1:
        return "Node " + n[0]
    return "Nodes " + ", ".join(n[:-1]) + " and " + n[-1]

# --------------------------------------------------------------------------- (v34) hub failover - basics
# docs/FAILOVER.md explains the design.  Nothing here changes the behaviour unless every station runs with
# --failover (engine.fo is None otherwise).
LISTEN_FIRST_S = 12.0        # E: listen this long at the lowest mode before it becomes the hub ...
LISTEN_PEEK_S = 9.0          # ... and this long at each other mode (an acting hub may run faster)
E_SKIP_LISTEN_S = 20.0       # E down for less than this: no node can have taken over yet - it is the hub at once
E_QUICK_S = 60.0             # E down for less than this (state_E.json 'alive'): it listens at the lowest mode only
ALIVE_EVERY_S = 10.0         # E, while it is the hub, notes the time in state_E.json this often
E_RECLAIM_S = 25.0           # E listening, its acting hub silent this long: E takes the role (before successor #1)
TAKEOVER_BASE_S = 30.0       # successor #1 takes over after no hub poll for this long ...
TAKEOVER_STEP_S = 15.0       # ... #2 after 15 s more, and so on
FO_HOME_LISTEN_S = 6.0       # (v38) with the automatic rate a successor takes over only after listening this long at the
FO_HOME_STEP_S = 25.0        # lowest mode, #2 this much longer, and so on (27 Nov: A and B searched every other mode for
                             # 60 s, both waits ran out meanwhile, and both took over the moment they got back to 48 kS/s)
DESERTED_S = 60.0            # an acting hub that hears no node this long gives the role up (successor #1; #2 waits
DESERTED_STEP_S = 20.0       # this much longer, #3 twice that: of two acting hubs alone, the lower-ranked one yields)
TAKEOVER_COOLDOWN_S = 300.0  # ... and does not take over again for this long
ROLE_ANNOUNCE_S = 5.0        # a role move is announced this long in the polls ...
ROLE_CONFIRM_WAIT_S = 5.0    # ... and cancelled if the new holder has not confirmed this much later
HANDBACK_DELAY_S = 5.0       # an acting hub hands back this long after E (listening) asked for the role
REDIRECT_EVERY_S = 5.0       # a node tells a lower hub about the higher one at most this often
FOLLOW_TIMEOUT_S = 20.0      # a node forgets the hub it followed when it has not heard it this long
HUB_PROVE_S = 30.0           # a node follows a new (higher) hub; not let in within this time while the old hub is
DEAF_IGNORE_S = 180.0        # still heard: it goes back to the old one and ignores the new one this long
DEAF_MIN_PROBES = 3          # ... judged only after this many of the new hub's discovery probes were answered
OTHER_HUB_KEEP_S = 10.0      # "I hear another hub" is reported this long after the last such poll
DEDUP_S = 300.0              # after a hub change, a message identical to one received this recently is dropped
HINF_MIN_GAP_S = 60.0        # E sends a changed succession list at most this often
HINF_FIRST_WAIT_S = 20.0     # E's first list waits this long at most for the nodes still authenticating
HINF_REORDER = 0.2           # a successor moves ahead of the one before it if it answers this much more of the polls
HINF_REORDER_MIN = 30        # ... judged only when both have this many recent polls (of the last 40)
HINF_RANK_WIN_S = 120.0      # ... ranking the candidates by their share of answered polls over this long
HINF_MAX_SUCC = 4
HINF_DROP_S = 90.0           # a listed successor stays on the list while it is away for less than this (after a hub
                             # restart or a hand-back the nodes re-authenticate one by one - no new list for that)
NETINFO_FAILOVER = 0x01      # POLL sid flags
NETINFO_E_MEMBER = 0x02      # (v35) ... hub E is a member of this (acting) hub's network: if this hub falls silent, E
E_MEMBER_EXTRA_S = 20.0      # reclaims the role (E_RECLAIM_S); the successors wait this much longer than usual
# (v36, 2026-11-03) messages around a planned hand-over (the button, or the automatic hub choice): hub E is not gone
E_WAIT_S = 600.0             # messages for hub E wait this long for E to be in the network again (member / hub again)
E_JOIN_S = 120.0             # after a planned move (--auto-hub) E joins as a member within this time: until then the
                             # acting hub keeps messages for E instead of showing them in its own window
E_OUT_WAIT_S = 120.0         # a message from member E for a node waits this long for that node to authenticate
NI_OTHER_HUB, NI_WANTS_BACK, NI_MOVE_ACK = 0x01, 0x02, 0x04   # END sid (NODEINFO) flags
ROLE_PHASE = 4               # POLL byte 42: role move
STATION_LETTERS = ['E'] + PERIPHERAL_NAMES

# --------------------------------------------------------------------------- (v35) automatic hub choice
# docs/AUTOHUB.md explains the design.  Nothing here runs unless every station is started with --auto-hub (which
# needs --failover): engine.fo.auto_hub is False otherwise, and the protocol is exactly v34's.
AH_START_S = 120.0           # the first round of link measurements this long after a station became the hub ...
AH_ROUND_EVERY_S = 600.0     # ... and a new round this often
AH_TURN_GAP_S = 20.0         # between two stations' listening turns
AH_IDLE_S = 5.0              # a listening turn starts only after the network has been quiet this long (no long transfer)
AH_DWELL_S = 600.0           # a hub that got the role by a move does not move it again within this time
AH_GAIN_DB = 6.0             # the hub role moves only if the weakest link gets at least this much stronger ...
AH_HOME_DB = 2.0             # ... where hub E counts this much stronger than it measures (the original hub first)
AH_MAX_AGE_S = 1500.0        # measurements older than this are not used
AH_ROUND_MAX_S = 300.0       # a round not finished in this time is decided with what it has
AH_CAP_KEEP_S = 60.0         # "I can take a listening turn" (END flag) counts this long after the last END saying so
AH_REPORT_WAIT_S = 40.0      # after a listening turn the hub waits this long for the station's report
SNIFF_PHASE = 5              # POLL byte 42: "take a listening turn" (byte 41 = station, byte 43 = start gain in dB)
SNIFF_ASK_S = 8.0            # the hub asks a station this long for a listening turn (until it confirms)
SNIFF_TUNE_MAX_S = 3.0       # the flowgraph must apply the new frequencies / gain within this, else the turn ends
SNIFF_SETTLE_S = 0.4         # level samples this soon after a change are not used
SNIFF_PHASE_S = 4.0          # a listening turn measures this long at each of two gains
SNIFF_MAX_S = 13.0           # a listening turn never takes longer than this (it is cut short and the station returns)
SNIFF_RESTORE_S = 4.0        # the flowgraph's own settings must be back within this, else run_station.py restarts it
SNIFF_AWAY_S = 14.5          # the hub does not poll a station for this long after it confirmed a listening turn
SNIFF_POLL_GAP_S = 0.4       # meanwhile the hub leaves at least this much quiet between two replies (attribution) ...
SNIFF_LEAD_EXTRA = 2         # ... and asks for this many more lead-in frames (the listener has to lock on)
SNIFF_PARK_HZ = 2450000000   # the listener's TX frequency during the turn (2.45 GHz ISM: nobody here listens there)
SNIFF_COOLDOWN_S = 30.0      # a station does not take another listening turn within this time after one
SNIFF_GAIN_STEP = 18         # second half of the turn: this much less gain (something clipped) or more (too weak)
SNIFF_SNR_OK = 10.0          # a reply this far above the noise floor gives a good level reading
SNIFF_CLIP_DBFS = -3.0       # a reply this strong may be clipped: its level is only a lower bound
NI_SNIFF_ACK, NI_AUTOHUB = 0x08, 0x10    # END sid (NODEINFO) flags: "listening turn starts now", "runs --auto-hub"
AUTOHUB_NEEDS_FAILOVER = "--auto-hub needs --failover (the hub role moves with the failover machinery) - auto-hub is OFF"
PSS = rsa_padding.PSS(mgf=rsa_padding.MGF1(hashes.SHA256()), salt_length=rsa_padding.PSS.MAX_LENGTH)

# --------------------------------------------------------------------------- (v36) pilot SNR (docs/PILOT.md)
# run_station.py --pilot puts an estimator into every flowgraph copy (PILOT_CODE there): for every received frame it
# uses the 64 bits every frame starts with (access code + length header) as pilots - and the whole frame once its CRC
# passed - and publishes one record per frame.  Nothing is sent on the air for it except 3 bytes in the nodes' END.
PILOT_ADDR = "tcp://127.0.0.1:5558"      # the flowgraph's PUB socket for the records
PILOT_REC = struct.Struct("<2sBBId6f16s4B")   # b'PE', version, flags, count, time, pilot SNR, SINR, noise-only SNR,
                                          # SIR, EVM %, amplitude, the frame's first 16 bytes, |h[-2,-1,1,2]|/|h0|*200
PILOT_F_CRC, PILOT_F_QPSK, PILOT_F_TAPS, PILOT_F_FILL = 1, 2, 4, 8
PILOT_WIN_S = 20.0           # a link's SNR = median over this window ...
PILOT_MIN_FRAMES = 8         # ... of at least this many frames
PILOT_SETTLE_S = 3.0         # records arriving this soon after a rate / role change are left out (old flowgraph)
PILOT_LOG_S = 30.0           # PILOT lines in protocol.log this often
PILOT_REPORT_MARK = 0xA5     # node END payload byte 38 (only when it lists <= 7 sessions): bytes 39, 40 follow =
                             # the node's downlink SINR and noise-only SNR, in 0.25 dB steps + 1 (0 = not measured)
PILOT_REPORT_MAX_AGE_S = 15.0  # the hub uses a node's report this long
# (v36) a faster mode is not tried when the SNR expected there is below this (the decoder's waterfall: frames of 576
# bits are lost about half the time at 7 dB with BPSK, 10 dB with QPSK; the BPSK trial tolerates 20 % loss, QPSK 5 %)
PILOT_MIN_DB = {1: 7.0, 2: 11.0}
PILOT_NO_RECORDS_S = 30.0    # --pilot, frames decoded, but no records for this long: say so once


def key_fpr(pub_der):
    """sha256 hex of a DER public key: how stations name keys"""
    return hashlib.sha256(bytes(pub_der)).hexdigest()


def pub_der_of(private_key):
    return private_key.public_key().public_bytes(encoding=serialization.Encoding.DER,
                                                 format=serialization.PublicFormat.SubjectPublicKeyInfo)


def netinfo(term, rank):
    """POLL frame sid: term (16 bits) | rank (8 bits) | flags (8 bits)"""
    return ((term & 0xFFFF) << 16) | ((rank & 0xFF) << 8) | NETINFO_FAILOVER


def parse_netinfo(sid):
    """-> (term, rank, failover on) from a POLL's sid (0 = a hub without failover)"""
    return (sid >> 16) & 0xFFFF, (sid >> 8) & 0xFF, bool(sid & NETINFO_FAILOVER)


def nodeinfo(flags=0, term=0, holder=0):
    """END frame sid: flags (8 bits) | term of the other hub (16 bits) | its holder (8 bits)"""
    return ((flags & 0xFF) << 24) | ((term & 0xFFFF) << 8) | (holder & 0xFF)


def parse_nodeinfo(sid):
    return (sid >> 24) & 0xFF, (sid >> 8) & 0xFFFF, sid & 0xFF


def hub_key(term, rank):
    """precedence of a hub: higher term first; at the same term the original hub (rank 0), then successor #1 ..."""
    return (term, -rank)


def station_name(sid):
    """'E' for the original hub, else the node letter"""
    return 'E' if sid == HUB_ID else node_name(sid)


def pilot_q(db):
    """(v36) an SNR in dB -> one byte for the END report (0.25 dB steps, 0 = none)"""
    if db is None or db != db:
        return 0
    return max(1, min(255, int(round(db * 4.0)) + 1))


def pilot_unq(v):
    return None if not v else (v - 1) / 4.0


def pilot_db_sum(*dbs):
    """(v36) noise and interference powers add: -10 log10(sum 10^(-x/10)) of SNRs in dB"""
    return -10.0 * math.log10(sum(10 ** (-x / 10.0) for x in dbs))


def pilot_predict(sinr, snr_n, ratio):
    """(v36) the decision-point SNR expected when the symbol rate changes by `ratio`: the noise is spread over a
    bandwidth that follows the symbol rate (ratio 2 = 3 dB more noise); the inter-symbol interference does not
    change (the pulse shape scales with the rate).  sinr = signal / (noise + ISI) now; snr_n = signal / noise only
    (None if unknown: then all of it is counted as noise, the cautious guess)."""
    if snr_n is not None and snr_n > sinr + 0.05:
        isi_lin = 10 ** (-sinr / 10.0) - 10 ** (-snr_n / 10.0)
        return -10.0 * math.log10(isi_lin + 10 ** (-snr_n / 10.0) * ratio)
    return sinr - 10.0 * math.log10(ratio)


class PilotStats:
    """(v36) The SNR of the frames this station receives, per sender, from the flowgraph's pilot estimator
    (docs/PILOT.md).  Each record: (t, pilot SNR, SINR or None, noise-only SNR or None, SIR or None, EVM %, CRC ok)."""

    MAXLEN = 3000

    def __init__(self):
        self.recs = {}
        self.total = 0
        self.first_t = None
        self.last_t = None
        self.ignore_until = -1e9
        self.logged = -1e9

    def clear(self, t):
        """a new flowgraph (rate or role change): forget the old mode's measurements"""
        self.recs = {}
        self.ignore_until = t + PILOT_SETTLE_S

    def add(self, key, t, f):
        nan = lambda x: None if x != x else float(x)
        dq = self.recs.get(key)
        if dq is None:
            dq = self.recs[key] = collections.deque(maxlen=self.MAXLEN)
        dq.append((t, float(f[5]), nan(f[6]), nan(f[7]), nan(f[8]), float(f[9]), bool(f[2] & PILOT_F_CRC)))
        while dq and dq[0][0] < t - 3 * PILOT_WIN_S:
            dq.popleft()

    def summary(self, key, t, win=PILOT_WIN_S):
        """median values over the last `win` seconds, or None.  'best' is what the decoder sees: the whole-frame
        SINR when at least 3 frames passed the CRC, else the pilot SNR (a little optimistic with ISI)."""
        dq = self.recs.get(key)
        if not dq:
            return None
        rs = [r for r in dq if r[0] >= t - win]
        if not rs:
            return None

        def med(vals):
            vals = sorted(v for v in vals if v is not None)
            return vals[len(vals) // 2] if vals else None
        ok = [r for r in rs if r[6]]
        s = {'n': len(rs), 'crc': len(ok), 'snr_p': med(r[1] for r in rs), 'sinr': med(r[2] for r in ok),
             'snr_n': med(r[3] for r in ok), 'sir': med(r[4] for r in ok), 'evm': med(r[5] for r in (ok or rs))}
        s['best'] = s['sinr'] if s['sinr'] is not None and len(ok) >= 3 else s['snr_p']
        s['fer'] = 1.0 - len(ok) / float(len(rs))
        return s

    @staticmethod
    def text(s, short=False):
        if s is None:
            return "-"
        if short:
            return "%.1f dB" % s['best']
        return ("%.1f dB (pilots %.1f%s%s), EVM %.0f %%, %d frames, %d failed the CRC"
                % (s['best'], s['snr_p'],
                   (", noise only %.1f" % s['snr_n']) if s['snr_n'] is not None else "",
                   (", ISI %.1f dB below" % s['sir']) if s['sir'] is not None else "",
                   s['evm'] if s['evm'] is not None else -1, s['n'], s['n'] - s['crc']))


class FailoverStore:
    """(v34) What a station keeps across restarts: its RSA key (key_<station>.pem), the pinned key of the original
    hub, the latest succession list and the highest term seen (state_<station>.json), in `folder`.  folder None:
    in memory only (simulator)."""

    def __init__(self, folder, station):
        self.station = station
        self.data = {}
        self._key = None
        self.clock = time.time               # wall clock (the simulator sets its own)
        self.folder = folder
        if folder and len(os.path.abspath(folder)) > 180:
            # Windows refuses paths over 260 characters (2026-10-15: node A's program folder): use a short one
            self.folder = os.path.join(os.path.expanduser("~"), "SDR_failover_state")
        if self.folder:
            try:
                os.makedirs(self.folder, exist_ok=True)
            except OSError:
                log.exception("FAILOVER cannot create %s - keeping the state in memory only", self.folder)
                self.folder = None
        if self.folder:
            p = self._path("state_%s.json" % station)
            if os.path.exists(p):
                try:
                    with open(p, encoding="utf-8") as f:
                        self.data = json.load(f)
                    log.info("FAILOVER state of %s loaded from %s: %s", station, p,
                             ", ".join("%s=%s" % (k, (str(v)[:12] + "...") if len(str(v)) > 15 else v)
                                       for k, v in sorted(self.data.items())))
                except Exception as e:
                    # (a damaged file: E then behaves as at its first start; its key is in key_<station>.pem)
                    log.warning("FAILOVER cannot read %s (%s: %s) - starting afresh", p, type(e).__name__, e)
                    self.data = {}

    def _path(self, name):
        return os.path.join(self.folder, name)

    def private_key(self):
        """this station's RSA key, the same after every restart (so the others still recognise it)"""
        if self._key is not None:
            return self._key
        p = self._path("key_%s.pem" % self.station) if self.folder else None
        if p and os.path.exists(p):
            try:
                with open(p, "rb") as f:
                    self._key = serialization.load_pem_private_key(f.read(), password=None)
                log.info("FAILOVER key of %s loaded (%s, fingerprint %s)", self.station, p,
                         key_fpr(pub_der_of(self._key))[:16])
                return self._key
            except Exception as e:
                log.warning("FAILOVER cannot read the key %s (%s: %s) - making a new one (the other stations will "
                            "only accept it after hub E has named this station again)", p, type(e).__name__, e)
        self._key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        if p:
            try:
                with open(p, "wb") as f:
                    f.write(self._key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                    serialization.NoEncryption()))
                log.info("FAILOVER new key of %s saved (%s, fingerprint %s)", self.station, p,
                         key_fpr(pub_der_of(self._key))[:16])
            except Exception:
                log.exception("FAILOVER cannot save the key %s", p)
        return self._key

    def get(self, k, default=None):
        return self.data.get(k, default)

    def set(self, **kw):
        self.data.update(kw)
        if not self.folder:
            return
        p = self._path("state_%s.json" % self.station)
        for attempt in range(3):
            try:
                with open(p + ".tmp", "w", encoding="utf-8") as f:
                    json.dump(self.data, f, indent=1, sort_keys=True)
                os.replace(p + ".tmp", p)
                return
            except OSError as e:
                # Windows: a virus scanner or backup tool may hold the file for a moment - try again, then keep the
                # state in memory (it is saved again with the next change, at least every 10 s on the hub)
                err = e
                time.sleep(0.02)
            except Exception as e:
                err = e
                break
        now = time.time()
        if now - getattr(self, '_warned', 0.0) > 60.0:
            self._warned = now
            log.warning("FAILOVER cannot save %s (%s) - kept in memory, saved again with the next change", p, err)


class FailoverCfg:
    """(v34) A station's failover settings.  Handed from engine to engine when the station changes role."""

    def __init__(self, store, letter, hub_auto_gain=False):
        self.store = store
        self.letter = letter                 # 'E' = the original hub, else the node letter
        self.hub_auto_gain = hub_auto_gain   # this station's flowgraph copies have the gain control (acting hub)
        self.cooldown_until = -1e9           # no takeover before this (after an acting role was given up)
        self.deserted = 0                    # times an acting role of this station ended with nobody answering
        self.auto_hub = False                # (v35) --auto-hub: the network moves the hub role to the best-placed station

    @property
    def is_original(self):
        return self.letter == 'E'


def e_start_plan(store):
    """(v34) How hub E starts with --failover: ('hub', why) = it is the hub at once; ('listen', why) = it first
    listens on the node frequencies for an acting hub.  run_station.py asks this before it starts E's flowgraph, so
    the flowgraph starts with the right frequencies, and passes the answer to hub.py (--start-role)."""
    if not store.get('hinf_issued'):
        return 'hub', "no successor was ever named, so no node can have taken over"
    alive = store.get('alive')
    try:
        down = store.clock() - float(alive) if alive else None
    except (TypeError, ValueError):
        down = None
    if down is not None and 0 <= down < E_SKIP_LISTEN_S:
        # back within seconds: no node takes over before TAKEOVER_BASE_S without polls (and E wins a tie)
        return 'hub', "down for %.0f s only, so no node can have taken over" % down
    if down is None:
        return 'listen', "it was not the hub when it stopped, or for how long it was down is not known"
    return 'listen', "down for %.0f s" % down


def load_stored_hinf(engine, store):
    """(v34) E's last signed succession list, from its state file, into a hub engine"""
    raw = store.get('hinf')
    if raw:
        try:
            engine.hinf = check_hinf(raw.encode('utf-8'))
            engine.hinf_raw = raw.encode('utf-8')
        except ValueError as e:
            log.warning("FAILOVER the stored succession list is not used: %s", e)


def original_hub_at_start(phy, emit, rng, send, key, fo, why):
    """(v34) hub E with --failover, started as the hub at once (e_start_plan said 'hub')"""
    st = fo.store
    term = int(st.get('term', 0) or 0) + 1
    e = HubEngine(phy=phy, emit=emit, rng=rng, send=send, private_key=key, term=term, rank=0, holder=HUB_ID)
    e.fo = fo
    load_stored_hinf(e, st)
    st.set(term=term)
    log.warning("FAILOVER E becomes the hub (term %d) at once: %s", term, why)
    e.sys("<span style='color:gray;'><i>[Failover] Hub E runs the network (term %d) - %s. If it fails, the node it "
          "names takes over.</i></span>" % (term, why))
    return e


def hinf_signed_part(d):
    return json.dumps({k: d[k] for k in ("v", "orig", "issued", "succ")}, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def make_hinf(private_key, succ, issued):
    """(v34) the original hub's signed succession list.  succ: [(letter, key fingerprint), ...] in order"""
    pub = pub_der_of(private_key)
    d = {"v": 1, "orig": key_fpr(pub), "issued": int(issued), "succ": [[a, b] for a, b in succ]}
    d["sig"] = base64.b64encode(private_key.sign(hinf_signed_part(d), PSS, hashes.SHA256())).decode("ascii")
    d["orig_pub"] = base64.b64encode(pub).decode("ascii")
    return json.dumps(d, separators=(",", ":")).encode("utf-8")


def check_hinf(raw, pinned=None):
    """(v34) -> the succession list as a dict, after checking its signature (and that it comes from the pinned
    original hub, if one is pinned).  Raises ValueError with the reason."""
    try:
        d = json.loads(bytes(raw).decode("utf-8"))
        pub_der = base64.b64decode(d["orig_pub"])
        if key_fpr(pub_der) != d["orig"]:
            raise ValueError("the key does not match its fingerprint")
        if pinned and d["orig"] != pinned:
            raise ValueError("signed by %s..., not by the original hub %s..." % (d["orig"][:12], pinned[:12]))
        pub = serialization.load_der_public_key(pub_der)
        pub.verify(base64.b64decode(d["sig"]), hinf_signed_part(d), PSS, hashes.SHA256())
        d["succ"] = [(str(a), str(b)) for a, b in d["succ"]]
        return d
    except ValueError:
        raise
    except Exception as e:
        raise ValueError("bad succession list (%s: %s)" % (type(e).__name__, e))



def _addr4(i):
    """(v38) a station id as the 4 bits it has in a frame: 0 broadcast, 1-14 nodes, 15 the hub"""
    if i == HUB_ID:
        return ADDR_HUB
    if 0 <= i < ADDR_HUB:
        return i
    raise ValueError("station id %r does not fit a frame's 4-bit address" % (i,))


def _id4(a):
    return HUB_ID if a == ADDR_HUB else a


def pack_frame(magic, sid, idx, total, plen, dest, src, data=b""):
    return FRAME.pack(magic, sid & 0xFFFFFFFF, idx, total, plen, (_addr4(dest) << 4) | _addr4(src),
                      bytes(data[:PAYLOAD_SIZE]).ljust(PAYLOAD_SIZE, b"\x00"))


def unpack_frame(raw):
    """-> magic, sid, idx, total, plen, dest, src, data (dest and src as station ids, the hub as HUB_ID)"""
    magic, sid, idx, total, plen, addr, data = FRAME.unpack(raw)
    return magic, sid, idx, total, plen, _id4(addr >> 4), _id4(addr & 0x0F), data


def _is_data_frame(f):
    """(v38 protocol 8) a chunk of a session (not MAC, ARQ, link-test or filler)"""
    return f[:2] in _DATA_MAGICS and ((f[8] << 8) | f[9]) <= MAX_CHUNKS and f[10] <= PAYLOAD_SIZE


def _mergeable(a, b):
    """(v38 protocol 8) b is the next chunk of a's session: one item can carry both"""
    return (a[10] == PAYLOAD_SIZE and a[:6] == b[:6] and a[8:10] == b[8:10] and a[11] == b[11]
            and ((a[6] << 8) | a[7]) + 1 == ((b[6] << 8) | b[7]))


def _item(group):
    """(v38 protocol 8) one header for 1-4 consecutive chunks of one session"""
    if len(group) == 1:
        return group[0]
    f0 = group[0]
    return (f0[:10] + bytes([((len(group) - 1) << 6) | group[-1][10]]) + f0[11:12]
            + b"".join(bytes(g[12:12 + PAYLOAD_SIZE]) for g in group))


def pad_bytes(n):
    """(v38 protocol 8) n bytes of padding the parser skips (n = 0 or 3 .. 255)"""
    if n <= 0:
        return b""
    if n < 3:
        raise ValueError("padding of %d bytes cannot be marked" % n)
    return PAD_MARK + bytes([n]) + _PAD_FILL[:n - 3]


def filler_packet(pkt_len, filler):
    """(v38 protocol 8) a packet of fillers (lead-in, flushing the Pluto TX buffer)"""
    k = pkt_len // PKT_SIZE
    return filler * k + pad_bytes(pkt_len - k * PKT_SIZE)


def pack_burst(frames, pkt_len):
    """(v38 protocol 8) 60-byte frames, in sending order -> (bytes of whole pkt_len-byte radio packets, packets).
    Consecutive chunks of a session share an item (up to CHUNKS_PER_ITEM).  Copies are never in the same packet, so
    a lost packet never takes both: chunks sent twice (short messages, the last resends) go as a first pass and then
    a second one, each starting a new packet; repeated control frames at the end (POLL or END, sent twice) each start
    a new packet, and stay last.  With pkt_len == PKT_SIZE the frames go out unchanged."""
    if pkt_len == PKT_SIZE:
        return b"".join(frames), len(frames)
    frames = [bytes(f) for f in frames]
    tail = []
    while frames and frames[-1][8:10] == b"\xff\xfe" and (not tail or frames[-1] == tail[0]):
        tail.insert(0, frames.pop())             # POLL / END copies: last, one packet each
    seen = collections.Counter()
    body = []
    for f in frames:
        key = f[:8] if _is_data_frame(f) else f
        body.append((seen[key], f))
        seen[key] += 1
    body.sort(key=lambda x: x[0])                # first copies, then second copies (order kept within each pass)
    packets, cur = [], bytearray()

    def close():
        if cur:
            packets.append(bytes(cur) + pad_bytes(pkt_len - len(cur)))
            cur.clear()

    i, layer = 0, 0
    while i < len(body):
        lay, f = body[i]
        if lay != layer:
            close()
            layer = lay
        if pkt_len - len(cur) < PKT_SIZE:
            close()
        if _is_data_frame(f):
            cmax = min(CHUNKS_PER_ITEM, (pkt_len - len(cur) - 12) // PAYLOAD_SIZE)
            group = [f]
            while (len(group) < cmax and i + len(group) < len(body) and body[i + len(group)][0] == lay
                   and _is_data_frame(body[i + len(group)][1]) and _mergeable(group[-1], body[i + len(group)][1])):
                group.append(body[i + len(group)][1])
            cur += _item(group)
            i += len(group)
        else:
            cur += f
            i += 1
    for k, f in enumerate(tail):
        if k > 0 or pkt_len - len(cur) < PKT_SIZE:
            close()
        cur += f
    close()
    return b"".join(packets), len(packets)


def seq_newer(a, b):
    """True if 16-bit sequence a is strictly newer than b."""
    return a != b and ((a - b) & 0xFFFF) < 0x8000


def seq_ge(a, b):
    return ((a - b) & 0xFFFF) < 0x8000


# --------------------------------------------------------------------------- files (v25)
FILE_FORMAT = 1
FILE_FLAG_LZMA = 1
FILE_NAME_MAX = 200                 # bytes of UTF-8
FILE_RAW_MAX = 32 * 1024 * 1024     # never read / decompress more than this


def safe_file_name(name):
    """A plain file name that is safe on Windows: no folders, no reserved characters or names."""
    name = str(name).replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .") or "file"
    stem, dot, ext = name.rpartition(".")
    base = (stem if dot else name).upper()
    if base in ("CON", "PRN", "AUX", "NUL") or re.fullmatch(r"(COM|LPT)[0-9]", base):
        name = "_" + name
    if len(name.encode("utf-8")) > FILE_NAME_MAX:
        tail = ("." + ext) if dot and len(ext.encode("utf-8")) <= 16 else ""
        head = name[:len(name) - len(tail)] if tail else name
        while len((head + tail).encode("utf-8")) > FILE_NAME_MAX:
            head = head[:-1]
        name = head + tail
    return name


def pack_file(name, data, compress='auto'):
    """Body of a FIL: message:  B format, B flags, B name length, name (UTF-8), I size, 32s SHA-256 of the
    original file, then the file (LZMA-compressed if flags bit 0).  compress: 'auto' = LZMA only if a sample
    shows it saves at least 15 % (zip, video, jpg are not compressible), True, False.
    Returns (body, info)."""
    import lzma
    name = safe_file_name(name)
    raw = bytes(data)
    digest = hashlib.sha256(raw).digest()
    flags, payload = 0, raw
    if compress and len(raw) >= 512:
        try_it = compress is True
        if compress == 'auto':
            if len(raw) <= 256 * 1024:
                sample = raw
            else:
                mid = len(raw) // 2
                sample = raw[:128 * 1024] + raw[mid:mid + 128 * 1024]
            try_it = len(lzma.compress(sample, preset=1)) < 0.85 * len(sample)
        if try_it:
            c = lzma.compress(raw, preset=6)
            if len(c) < 0.9 * len(raw):
                flags, payload = FILE_FLAG_LZMA, c
    nb = name.encode('utf-8')
    body = struct.pack(">BBB", FILE_FORMAT, flags, len(nb)) + nb + struct.pack(">I", len(raw)) + digest + payload
    return body, {'name': name, 'raw': len(raw), 'sent': len(body), 'lzma': bool(flags), 'sha': digest.hex()}


def unpack_file(body):
    """-> (name, data, info).  Raises ValueError for a malformed message; info['ok'] is False when the size or
    the SHA-256 does not match (the data is returned anyway, so it can be kept for diagnosis)."""
    import lzma
    body = bytes(body)
    if len(body) < 3 + 4 + 32:
        raise ValueError("file message too short (%d bytes)" % len(body))
    fmt, flags, n = struct.unpack(">BBB", body[:3])
    if fmt != FILE_FORMAT:
        raise ValueError("unknown file format %d (the sender runs another version)" % fmt)
    if len(body) < 3 + n + 36:
        raise ValueError("file message too short for its header (%d bytes)" % len(body))
    name = safe_file_name(body[3:3 + n].decode('utf-8', 'replace'))
    size = struct.unpack(">I", body[3 + n:7 + n])[0]
    digest = body[7 + n:39 + n]
    payload = body[39 + n:]
    if size > FILE_RAW_MAX:
        raise ValueError("file too large (%d bytes)" % size)
    if flags & FILE_FLAG_LZMA:
        try:
            data = lzma.LZMADecompressor().decompress(payload, max_length=size + 1)
        except lzma.LZMAError as e:
            raise ValueError("decompression failed: %s" % e)
    else:
        data = payload
    ok = len(data) == size and hashlib.sha256(data).digest() == digest
    return name, data, {'name': name, 'size': size, 'got': len(data), 'lzma': bool(flags & FILE_FLAG_LZMA),
                        'ok': ok, 'sha': digest.hex()}


def fmt_bytes(n):
    if n >= 1024 * 1024:
        return "%.1f MB" % (n / 1048576.0)
    if n >= 1024:
        return "%.0f KB" % (n / 1024.0)
    return "%d bytes" % n


def fmt_dur(sec):
    if sec >= 5400:
        return "%.1f h" % (sec / 3600.0)
    if sec >= 90:
        return "%.0f min" % (sec / 60.0)
    return "%.0f s" % max(1, sec)


def status_ranges(total, have):
    """Status of a session with `total` chunks of which the indices in `have` arrived, as a list of
    (cmd, body-after-ref, plen).  Each item covers one range completely (a lost one only means less is
    known), the ranges cover [0, total), and there are at most ceil(total / NACK_BITS) of them."""
    missing = [i for i in range(total) if i not in have]
    out = []
    p = 0
    m = 0                                      # missing[m] is the first missing index >= p
    while p < total:
        n_bm = min(NACK_BITS, total - p)
        j = m + SNACK_MAX
        end_sp = missing[j] if j < len(missing) else total   # a list frame covers up to the 21st missing
        if end_sp - p >= n_bm:
            lst = missing[m:min(j, len(missing))]
            out.append((ARQ_SNACK, struct.pack(">HH", p, end_sp - p) + struct.pack(">%dH" % len(lst), *lst),
                        2 * len(lst)))
            p, m = end_sp, m + len(lst)
        else:
            bm = bytearray((n_bm + 7) // 8)
            while m < len(missing) and missing[m] < p + n_bm:
                k = missing[m] - p
                bm[k >> 3] |= 1 << (k & 7)
                m += 1
            out.append((ARQ_NACK, struct.pack(">H", p) + bytes(bm), len(bm)))
            p += n_bm
    return out


# --------------------------------------------------------------------------- PHY timing
POLL_COPIES = 2
END_COPIES = 2


class PhyParams:
    """Air-time model of tranceiver.grc.  Change the arguments if you change the flowgraph
    (samp_rate / sps / constellation / Pluto buffer sizes) - everything else follows."""

    def __init__(self, samp_rate=48000, sps=4, bits_per_symbol=1, usrp_rate=768000,
                 tx_buffer=32768, rx_buffer=32768):
        self.samp_rate = float(samp_rate)
        self.sps = sps
        self.bits_per_symbol = bits_per_symbol
        if bits_per_symbol not in (1, 2):
            raise ValueError("bits per symbol must be 1 (BPSK) or 2 (QPSK), not %r" % bits_per_symbol)
        self.filler = FILLER if bits_per_symbol == 1 else QPSK_FILLER     # (v28)
        self.usrp_rate = float(usrp_rate)
        self.tx_buffer = tx_buffer
        self.rx_buffer = rx_buffer
        self.symbol_rate = self.samp_rate / sps
        self.bits_on_air = (PKT_SIZE + 4 + 8) * 8           # + CRC32 + access code + 2x16-bit length
        self.t_frame = self.bits_on_air / (self.symbol_rate * bits_per_symbol)
        # (v38 protocol 8) the radio packet: one 60-byte frame (BPSK), or PACK_LEN bytes of up to four-chunk items
        # (QPSK).  t_frame stays the air time of one 60-byte frame; t_unit is the air time of one packet, t_chunk
        # what one chunk costs when chunks travel four to a packet (the payload rate follows it).
        self.pkt_len = PACK_LEN if (bits_per_symbol == 2 and PACKING) else PKT_SIZE
        self.packed = self.pkt_len != PKT_SIZE
        self.t_unit = (self.pkt_len + 4 + 8) * 8 / (self.symbol_rate * bits_per_symbol)
        self.t_chunk = self.t_unit / CHUNKS_PER_ITEM if self.packed else self.t_frame
        # a packed burst can take longer than its frames: padding before a repeated END and at the end, the lead-in
        # rounded up to whole packets
        self.pack_slack = 4 * self.t_unit if self.packed else 0.0
        # the longest burst a node may be granted: MAX_GRANT frames' worth of air time (more chunks when they share
        # packets)
        self.max_grant = int(MAX_GRANT * self.t_frame / self.t_chunk)
        self.tx_buf_s = tx_buffer / self.usrp_rate
        self.rx_buf_s = rx_buffer / self.usrp_rate
        # latency model (seconds)
        self.tx_start_nom = 0.03                        # push -> first sample on air, typical
        self.tx_start_max = 0.10 + self.tx_buf_s        # worst case (old partial Pluto buffer in front)
        self.rx_lat_max = 0.06 + self.rx_buf_s          # last sample on air -> frame in Python
        self.react_max = 0.15                           # node drops a poll it could not answer this fast
        self.guard = 0.10
        # burst shaping
        # fillers before a burst that starts from silence, in BPSK-length frames (QPSK sends twice as many).
        # (v33: 3, was 2) 2026-10-15 node B missed 3% of the hub's polls at 192k BPSK and 26% at QPSK, where the
        # lead-in lasted half as long: the receivers need the time to lock onto each burst
        self.lead = 3
        samples_per_unit = self.t_unit * self.usrp_rate
        # trailing fillers must push the last real frame out of the Pluto TX buffer (v38: in packets)
        self.trail = max(2, int(math.ceil((tx_buffer + 4096) / samples_per_unit)) + 1)
        self.filler_packet = filler_packet(self.pkt_len, self.filler)
        self.tx_lead_target = max(0.30, 5 * self.t_frame)  # how far ahead of the antenna Python may push
        # automatic receive gain (needs the flowgraph additions of run_station.py --auto-gain)
        self.auto_gain = False                          # hub: set the RX gain per node before each reply
        self.gain_target = GAIN_TARGET
        self.gain_min = 0
        self.gain_max = 70
        self.ctl_url = CTL_URL
        self.level_addr = LEVEL_ADDR
        self.watch_levels = False                       # watch the level output only to notice a stalled flowgraph
        self.pilot_addr = None                          # (v36) --pilot: the flowgraph's pilot estimator records
        self.pilot_gate = True                          # (v36) ... and the hub skips modes the SNR says cannot work

    def frames_for(self, seconds):
        """frames (chunks) that fit into `seconds` of air time - grants (v38: at the cost of a chunk in a packet)"""
        return max(1, int(seconds / self.t_chunk))

    def describe(self):
        if self.packed:
            return ("%s, %.0f baud, %.1f ms/packet of %d chunks, %.2f kbit/s payload" %
                    (self.modulation(), self.symbol_rate, self.t_unit * 1e3, CHUNKS_PER_ITEM,
                     PAYLOAD_SIZE * 8 / self.t_chunk / 1e3))
        return ("%s, %.0f baud, %.1f ms/frame, %.2f kbit/s payload" %
                (self.modulation(), self.symbol_rate, self.t_frame * 1e3, PAYLOAD_SIZE * 8 / self.t_frame / 1e3))

    def payload_rate(self):
        """Payload bytes per second of air time (one hop, no retransmissions)."""
        return PAYLOAD_SIZE / self.t_chunk

    def describe_short(self):
        return "%.1f kbit/s" % (PAYLOAD_SIZE * 8 / self.t_chunk / 1e3)

    def rate_text(self):
        return "%g kS/s" % (self.samp_rate / 1000.0) + (" QPSK" if self.bits_per_symbol == 2 else "")

    def modulation(self):
        return "QPSK" if self.bits_per_symbol == 2 else "BPSK"


class TxPacer:
    """Keeps a model of when everything pushed so far will have left the antenna."""

    def __init__(self, phy, send_fn):
        self.phy = phy
        self.send_fn = send_fn
        self.busy_until = -1e9        # nominal
        self.busy_until_late = -1e9   # pessimistic (used for deadlines)
        self.tail_flushed = True
        self.frames_sent = 0

    def active(self, now):
        # Only append to the running stream if it is safely still on air; near its (estimated) end
        # start a fresh burst with lead-in fillers, in case the radio actually went quiet earlier.
        return self.busy_until > now + max(0.06, self.phy.t_unit + 0.03)

    def lead_time(self, now):
        return max(0.0, self.busy_until - now)

    def room(self, now):
        ph = self.phy
        if ph.packed:
            # (v38 protocol 8) whole packets' worth of chunks: a push of 1-3 chunks would pay for a whole packet
            return int((ph.tx_lead_target - self.lead_time(now)) / ph.t_unit) * CHUNKS_PER_ITEM
        return int((ph.tx_lead_target - self.lead_time(now)) / ph.t_frame)

    def push(self, frames, now, trail=False, lead=None):
        """Push frames (list of 60-byte bytes).  Returns (nominal, late) on-air end time of
        the last real frame.  lead overrides the number of lead-in fillers for this burst."""
        if self.phy.packed:
            return self._push_packed(frames, now, trail, lead)
        out = []
        if self.active(now):
            start, start_late = self.busy_until, max(self.busy_until_late, now)
        else:
            if frames:
                # (v33) the lead-in is counted in BPSK-length frames: QPSK sends twice as many (same lock-in time)
                out.extend([self.phy.filler] * ((self.phy.lead if lead is None else lead) * self.phy.bits_per_symbol))
            start = max(now + self.phy.tx_start_nom, self.busy_until)
            start_late = max(now + self.phy.tx_start_max, self.busy_until_late)
        out.extend(frames)
        n_real = len(out)
        if trail:
            out.extend([self.phy.filler] * self.phy.trail)
        if not out:
            return self.busy_until, self.busy_until_late
        tf = self.phy.t_frame
        end_real, end_real_late = start + n_real * tf, start_late + n_real * tf
        self.busy_until = start + len(out) * tf
        self.busy_until_late = start_late + len(out) * tf
        self.tail_flushed = trail or not frames and self.tail_flushed
        self.frames_sent += len(out)
        self.send_fn(b"".join(out))
        return end_real, end_real_late

    def _push_packed(self, frames, now, trail, lead):
        """(v38 protocol 8) the same in radio packets of phy.pkt_len bytes (pack_burst): the lead-in lasts as long as
        the same number of 60-byte fillers would, the trailing fillers are whole packets."""
        ph = self.phy
        n_lead = 0
        if self.active(now):
            start, start_late = self.busy_until, max(self.busy_until_late, now)
        else:
            if frames:
                n_fill = (ph.lead if lead is None else lead) * ph.bits_per_symbol
                n_lead = int(math.ceil(n_fill * ph.t_frame / ph.t_unit - 1e-9))
            start = max(now + ph.tx_start_nom, self.busy_until)
            start_late = max(now + ph.tx_start_max, self.busy_until_late)
        body, n_body = pack_burst(frames, ph.pkt_len)
        n_trail = ph.trail if trail else 0
        n_real = n_lead + n_body
        total = n_real + n_trail
        if not total:
            return self.busy_until, self.busy_until_late
        tu = ph.t_unit
        end_real, end_real_late = start + n_real * tu, start_late + n_real * tu
        self.busy_until = start + total * tu
        self.busy_until_late = start_late + total * tu
        self.tail_flushed = trail or not frames and self.tail_flushed
        self.frames_sent += total
        self.send_fn(ph.filler_packet * n_lead + body + ph.filler_packet * n_trail)
        return end_real, end_real_late

    def flush_tail(self, now):
        if not self.tail_flushed:
            self.push([], now, trail=True)
            self.tail_flushed = True


# --------------------------------------------------------------------------- tunables
SLOT_SHARED_S = 2.5         # max uplink airtime per grant when several nodes have bulk traffic
SLOT_MIN_S = 1.0            # ... never less than this
ROUND_TARGET_S = 7.0        # bulk grants shrink so every busy node gets a turn about this often
SLOT_SOLO_S = 4.0           # grant when only one node has bulk traffic
IDLE_MAX_GAP_S = 4.0        # while others are busy, idle nodes are still polled this often ...
IDLE_OVERHEAD = 0.25        # ... but those polls may use at most this fraction of the uplink
IDLE_GRANT_S = 0.5          # grant for routine polls (lets a short message out at once)
IDLE_POLL_INTERVAL = 1.0    # poll every present node at least this often
PROBE_INTERVAL = 8.0        # probe absent nodes this often while the uplink is otherwise idle ...
PROBE_FORCE_S = 30.0        # ... and at least this often even when other nodes have traffic
PROBE_EXPECTED_S = 3.0      # (v37, hub --nodes A,B) an expected node that is not online is probed this often ...
PROBE_EXPECTED_FORCE_S = 10.0  # ... and at least this often while other nodes have traffic (was 30 s: a node that
                             # started late waited up to 30 s for its first poll during a transfer)
PROBE_OTHER_S = 30.0         # (v37, --nodes) a node NOT in the list: probed only this often (no airtime for C and D
PROBE_OTHER_FORCE_S = 120.0  # ... when they do not exist), and at least this often while others have traffic
ABSENT_AFTER_MISSES = 3
MAX_GRANT = 1000
DATA_PER_TURN = 8           # downlink round-robin quantum (frames per session per turn)
SMALL_QUEUE = 12            # sessions with at most this many queued chunks are sent first
SMALL_POLL_BUDGET_S = 3.0   # at most this much uplink time on small polls between two bulk slots
MAX_STATUS_TRIES = 16         # (v37: was 8) status requests in a row without an answer before a receiver fails (a node
                              # with a bad moment - e.g. following a mode change - is not given up after ~9 s)
MAX_ROUNDS = 40
DUP_TAIL = 48               # (2026-11-20) resend rounds with at most this many chunks left send each one twice
DUP_SHORT = 4               # (2026-11-20) messages of at most this many chunks are sent twice (chat, control)
STALL_ROUNDS = 6
ABSENT_FAIL_S = 60.0         # (v37: was 25 s) a receiver may be away this long before a short message to it fails -
                             # a node that searches every mode for the hub needs up to ~40 s to be back
RX_IDLE_TIMEOUT = 150.0
DONE_RETENTION = 1200.0
KEY_RETRY_S = 30.0
KEY_MAX_TRIES = 3
PENDING_TIMEOUT = 150.0
HELD_PING_AFTER = 15.0
HELD_TIMEOUT = 60.0
PROGRESS_MIN_CHUNKS = 8
PLAIN_KEEP_S = 300.0
# robustness (near-far, latency)
LEAD_MAX = 10               # longest lead-in (filler frames) the hub will ask a node for
LEAD_STEP = 2               # added after every unanswered poll of a node that was recently heard
LEAD_DECAY_OK = 15          # consecutive answered polls before the lead-in is shortened by one frame
PROBE_LEAD = 6              # lead-in for probes of a node that dropped out recently
RECENT_S = 120.0            # "recently heard"
FAST_PROBE_S = 2.0          # re-probe a node that just dropped out this often ...
FAST_PROBE_FOR_S = 60.0     # ... for this long
FAST_PROBE_FORCE_S = 4.0    # ... even while other nodes are busy
AUTO_SLACK_MAX = 3.0        # the hub widens a node's reply window automatically up to this much
LINK_CHECK_S = 30.0         # how often the hub evaluates per-node reply statistics
SETTLE_STEP = 0.5           # if even LEAD_MAX fails: quiet time before polling that node after another node
SETTLE_MAX = 3.0
LIST_MAX = 8                # session ids per POLL (status requests) / END (status wanted)

# automatic receive gain (hub) - see AutoGain
LEVEL_ADDR = "tcp://127.0.0.1:5557"    # flowgraph PUB: received power, one float per LEVEL_DT
CTL_URL = "http://127.0.0.1:18080"     # flowgraph XML-RPC server: set_rx_gain(), get_rx_gain()
LEVEL_DT = 0.005            # level samples: moving average of 240 samples at 48 kS/s, keep 1 in 240
LEVEL_KEEP_S = 20.0
LEVEL_AFTER_SET_S = 0.15    # level samples this soon after a gain change may still be at the old gain
LEVEL_EVAL_DELAY = 0.2      # evaluate a slot's level this long after the slot (all samples arrived)
GAIN_TARGET = -10.0         # dBFS mean power the hub aims for (BPSK peaks stay ~5 dB below full scale)
GAIN_HYST = 2               # dB - smaller differences do not change a node's gain
COMMON_SPREAD_DB = 20.0     # (v38, 27 Nov) nodes whose levels lie within this: ONE gain for all of them (the strongest
                            # at the target, the weakest >= 20 dB below it) - no gain change between turns
CLIP_DBFS = -3.0            # mean power above full scale + this: the ADC clips, the level is only a lower bound
ENERGY_DB = 10.0            # a burst stands out at least this much above the quiet part of a slot
GAIN_FORGET_MISSES = 4      # unanswered polls without any signal: forget the node's level, search again
SELFTEST_MIN_DB = 2.0       # self-test: the noise floor must move at least this much between max and min gain
SELFTEST_HOLD_S = 8.0       # self-test: never keep the uplink quiet longer than this (per attempt)
SLOW_SET_S = 0.2            # gain changes slower than this get extra lead-in frames for the reply
STALL_S = 12.0              # level data stopped this long while it was flowing: the flowgraph is stalled
DEAF_RESTART_S = 60.0       # (v38) hub: nothing decoded this long after a flowgraph restart -> restart it once more
NO_LEVELS_S = 20.0          # report automatic gain OFF if the flowgraph is not reachable this long after start


# --------------------------------------------------------------------------- sessions
class RecvState:
    """What a sender knows about one receiver of a session."""
    __slots__ = ('missing', 'acked', 'failed', 'need_status', 'status_tries',
                 'best_missing', 'stall', 'absent_since')

    def __init__(self, total):
        self.missing = set(range(total))
        self.acked = False
        self.failed = False
        self.need_status = False
        self.status_tries = 0
        self.best_missing = total
        self.stall = 0
        self.absent_since = None

    @property
    def open(self):
        return not (self.acked or self.failed)


class TxSession:
    def __init__(self, sid, chunks, total, dest, src, receivers, now, upstream_done=True, meta=None):
        self.sid = sid
        self.chunks = chunks          # idx -> bytes (shared with the RxSession for cut-through)
        self.total = total
        self.dest = dest              # final destination (0 = broadcast)
        self.src = src                # original source
        self.rx = {r: RecvState(total) for r in receivers}
        self.queue = collections.deque()
        self.queued = set()
        self.sent_round = set()
        self.sent_once = set()
        self.state = 'SEND'           # SEND -> WAIT -> (SEND ...) -> DONE
        self.round = 1
        self.round_end_ref = None
        self.upstream_done = upstream_done
        self.created = now
        self.last_activity = now
        self.meta = meta if meta is not None else {}
        self.prio = prio_of(sid)
        self.n_sent = 0               # data frames sent (all rounds) - for the log
        for i in sorted(chunks):
            self._enqueue(i)

    def _enqueue(self, i):
        if i not in self.queued:
            self.queue.append(i)
            self.queued.add(i)

    def open_receivers(self):
        return [r for r, s in self.rx.items() if s.open]

    def needed(self, i):
        for s in self.rx.values():
            # (2026-11-20) a receiver whose status for the last round has not arrived yet is not counted: its
            # 'missing' set is out of date (before its first status: the whole session), and resending for it
            # resent whole files (14:45 run: 80 % and 99 % extra frames). Its chunks are queued when its status comes.
            if s.open and not s.need_status and i in s.missing:
                return True
        return False

    def add_chunk(self, i, data):
        if i not in self.chunks:
            self.chunks[i] = data
        if self.state == 'SEND' and i not in self.sent_round:
            self._enqueue(i)

    def take(self, n):
        out = []
        # (2026-11-20) the last few resends and very short messages go twice: a lost resend costs a whole status
        # round (14:45 run: node C's image needed 10 rounds and 23 s for its last 35 frames)
        dup = (self.round > 1 and len(self.queue) <= DUP_TAIL) or self.total <= DUP_SHORT
        while self.queue and len(out) < n:
            i = self.queue.popleft()
            self.queued.discard(i)
            if i in self.chunks and self.needed(i):
                out.append(i)
                if dup and len(out) < n:
                    out.append(i)
                self.sent_round.add(i)
                self.sent_once.add(i)
        self.n_sent += len(out)
        return out

    def round_complete(self):
        return (self.state == 'SEND' and not self.queue and self.upstream_done
                and len(self.chunks) >= self.total)

    def has_queued(self):
        return self.state == 'SEND' and bool(self.queue)

    def progress(self):
        if self.round == 1 and self.state == 'SEND':
            return len(self.sent_once) / float(self.total)
        rs = [s for s in self.rx.values() if s.open]
        if not rs:
            return 1.0
        return 1.0 - max(len(s.missing) for s in rs) / float(self.total)


class RxSession:
    __slots__ = ('sid', 'hop', 'total', 'src', 'dest', 'chunks', 'created', 'last', 'fwd')

    def __init__(self, sid, hop, total, src, dest, now):
        self.sid = sid
        self.hop = hop
        self.total = total
        self.src = src
        self.dest = dest
        self.chunks = {}
        self.created = now
        self.last = now
        self.fwd = None

    def complete(self):
        return len(self.chunks) >= self.total

    def blob(self):
        return b"".join(self.chunks[i] for i in range(self.total))


# --------------------------------------------------------------------------- engine base
class LinkEngine:
    """Protocol state machine.  NOT thread safe: call on_rx/on_cmd/service from one thread.
    Every method takes the current time explicitly so the engine can run in the simulator."""

    is_hub = False

    def __init__(self, my_id, phy=None, emit=None, send=None, rng=None, private_key=None):
        self.my_id = my_id
        self.phy = phy or PhyParams()
        self.emit = emit or (lambda *a: None)
        self.rng = rng or random.Random()
        self.pacer = TxPacer(self.phy, send or (lambda b: None))
        self.magic_out = MAGIC_HUB if self.is_hub else MAGIC_NODE
        self.epoch = self.rng.randrange(1, 0xFFFF)
        self.tx = {}
        self.rx = {}
        self.done_rx = collections.OrderedDict()   # (hop, sid) -> time completed
        self.rr = collections.deque()
        self.stats = collections.Counter()
        self.sent_meta = collections.OrderedDict()
        self.pending = collections.defaultdict(list)   # dest -> [(header, payload, meta, t)]
        self.held = collections.defaultdict(list)      # src -> [[raw_token, t, pinged]]
        self.cancelled = collections.OrderedDict()     # (hop, sid) of incoming sessions the sender cancelled
        self.last_ping = {}
        self._last_house = -1e9
        self._last_progress = -1e9
        self._last_prog_log = 0.0
        self._last_outgoing = 0
        # (v27) adaptive rate
        self.rates = None            # modes (rate, bps) this station can switch to (None = fixed, no switching)
        self.rate_request = None     # callback(mode): restart the flowgraph in that mode (RadioLink / simulator)
        self.last_level_t = None     # time of the latest level sample from the flowgraph (RadioLink keeps it current)
        self.switching = None        # dict while the flowgraph restarts at a new rate
        self._progress_visible = False
        # (v34) hub failover: settings (None = off), the platform's "restart in another role" callback, and
        # retired = this engine has handed the station over to another one (it must not act any more)
        self.fo = None
        self.role_request = None
        self.engine_request = None     # (v35) the platform's "use this engine now, same flowgraph" callback
        self.retired = False
        self.last_hub_change = -1e9    # last time this station saw the network get a new hub (for de-duplication)
        self._dedup = collections.OrderedDict()
        # (v36) --pilot: the SNR of every received frame, from the flowgraph's pilot estimator (docs/PILOT.md)
        self.pilot = PilotStats() if getattr(self.phy, 'pilot_addr', None) else None
        log.info("engine %s started (epoch %d, protocol v%d, build %s)", node_name(my_id), self.epoch,
                 PROTOCOL_VERSION, BUILD_ID)
        self.build16 = BUILD16
        self.private_key = private_key or rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.pub_der = self.private_key.public_key().public_bytes(
            encoding=serialization.Encoding.DER,
            format=serialization.PublicFormat.SubjectPublicKeyInfo)

    @property
    def listen_magic(self):
        """(v35) the frames this engine receives: the hub hears the nodes' uplink, a node the hub's downlink"""
        return MAGIC_NODE if self.is_hub else MAGIC_HUB

    ah_moved = False

    # ------------------------------------------------------------------ rate switching (v27)
    def adaptive(self):
        return bool(self.rates) and self.rate_request is not None

    def cur_mode(self):
        return int(self.phy.samp_rate), int(self.phy.bits_per_symbol)

    def _apply_rate(self, mode, t, why):
        """Use another mode (rate, bps) from now on: new air-time model, and ask for the flowgraph to be restarted
        in it."""
        mode = as_mode(mode)
        old = self.phy
        new = PhyParams(samp_rate=mode[0], sps=old.sps, bits_per_symbol=mode[1], usrp_rate=old.usrp_rate,
                        tx_buffer=old.tx_buffer, rx_buffer=old.rx_buffer)
        for k in ('guard', 'react_max', 'lead', 'auto_gain', 'gain_target', 'gain_min', 'gain_max', 'ctl_url',
                  'level_addr', 'watch_levels', 'pilot_addr', 'pilot_gate'):
            setattr(new, k, getattr(old, k))
        self.phy = new
        if self.pilot is not None:
            self.pilot.clear(t)                          # (v36) measurements of the old mode say little about the new
        self.pacer.phy = new
        self.pacer.busy_until = self.pacer.busy_until_late = -1e9      # the old flowgraph's queue is gone
        self.pacer.tail_flushed = True
        self.switching = {'rate': mode, 't': t, 'old': (int(old.samp_rate), old.bits_per_symbol), 'why': why,
                          'gap': False, 'up_t': None}
        self.mode_t = t                                  # (v38) a hub heard after this was heard by this flowgraph
        self.stats['rate_switches'] += 1
        log.warning("RATE-SWITCH %s -> %s (%s): restarting the flowgraph", old.rate_text(), new.rate_text(), why)
        try:
            if self.rate_request is not None:
                self.rate_request(mode)
        except Exception:
            log.exception("rate request")

    # ------------------------------------------------------------------ (v34) role changes
    def _spawn(self, cls, mode=None, **kw):
        """A new engine of class `cls` for this station (another role), in `mode` (default: the current one), with
        the same platform hooks, settings and RSA key."""
        mode = as_mode(mode or self.cur_mode())
        old = self.phy
        phy = PhyParams(samp_rate=mode[0], sps=old.sps, bits_per_symbol=mode[1], usrp_rate=old.usrp_rate,
                        tx_buffer=old.tx_buffer, rx_buffer=old.rx_buffer)
        for k in ('guard', 'react_max', 'lead', 'auto_gain', 'gain_target', 'gain_min', 'gain_max', 'ctl_url',
                  'level_addr', 'watch_levels', 'pilot_addr', 'pilot_gate'):
            setattr(phy, k, getattr(old, k))
        if cls is not None and getattr(cls, 'is_hub', False):
            phy.auto_gain = bool(self.fo is not None and self.fo.hub_auto_gain) or (
                self.fo is not None and self.fo.is_original and old.auto_gain)
        e = cls(phy=phy, emit=self.emit, send=self.pacer.send_fn, rng=self.rng, private_key=self.private_key, **kw)
        e.fo = self.fo
        e.rates = self.rates
        e.rate_request = self.rate_request
        e.role_request = self.role_request
        e.engine_request = self.engine_request
        e.ah_moved = bool(getattr(self, '_fo_moved', False))   # (v35) the new hub got the role by a planned move
        e.last_level_t = self.last_level_t
        e.last_hub_change = self.last_hub_change
        e._dedup = self._dedup
        return e

    def change_role(self, new, role, t, why):
        """Hand this station over to `new` (an engine for another role).  The platform (RadioLink: run_station.py;
        netsim: Host) installs it and restarts the flowgraph with the frequencies of `role` ('hub' / 'node')."""
        mode = new.cur_mode()
        new.switching = {'rate': mode, 't': t, 'old': self.cur_mode(), 'why': why, 'gap': False, 'up_t': None,
                         'role': role}
        self.retired = True
        log.warning("FAILOVER ROLE-SWITCH %s -> %s as %s at %s (%s)", type(self).__name__, type(new).__name__, role,
                    mode_text(mode), why)
        if self.role_request is not None:
            self.role_request(new, role, mode)
        else:
            log.error("FAILOVER no platform to switch roles - %s stays as it is", type(self).__name__)

    def _is_dup(self, src, blob, t):
        """(v34) a message re-sent after a hub change may have arrived through the old hub already: True = drop it.
        Only within DEDUP_S, and only if a hub change happened since the first copy arrived."""
        if self.fo is None:
            return False
        h = hashlib.sha1(bytes([src & 0xFF]) + bytes(blob)).hexdigest()
        first = self._dedup.get(h)
        while self._dedup and t - next(iter(self._dedup.values())) > DEDUP_S:
            self._dedup.popitem(last=False)
        if first is not None and t - first < DEDUP_S and self.last_hub_change > first:
            log.info("FAILOVER duplicate from %s dropped (%d bytes, first copy %.0f s ago, before the hub change) | msg %s",
                     node_name(src), len(blob), t - first, msg_id(blob[:4], blob[4:]))
            return True
        self._dedup[h] = t
        return False

    def _switch_progress(self, t):
        """While the flowgraph restarts: True = still switching.  The restart is seen in the level output: it
        stops (old flowgraph ended) and comes back (new one running)."""
        sw = self.switching
        if sw is None:
            return False
        lt = self.last_level_t
        if sw['up_t'] is None:
            # (v30) the time limit comes first: on 2026-10-13 no level data arrived at all (lt stayed None), the
            # first branch below was taken every time, and every station waited for ever after the switch
            if t - sw['t'] > SWITCH_MAX_WAIT_S:
                sw['up_t'] = t
                log.warning("RATE-SWITCH: no sign of the flowgraph restart after %.0f s - carrying on", t - sw['t'])
            elif lt is None or t - lt > 0.8:
                sw['gap'] = True
                if lt is None and t - sw['t'] > SWITCH_NOLEVEL_WAIT_S:
                    # this flowgraph has no level output (never any level data): nothing shows when the restart
                    # is done, so carry on after the usual restart time instead of the long limit
                    sw['up_t'] = t
                    log.warning("RATE-SWITCH: no level output to watch - assuming the flowgraph at %s runs after "
                                "%.0f s", self.phy.rate_text(), t - sw['t'])
            elif sw['gap'] and t - lt < 0.3:
                sw['up_t'] = t
                log.info("RATE-SWITCH: flowgraph at %s is up after %.1f s", self.phy.rate_text(), t - sw['t'])
            return True
        if t - sw['up_t'] < SWITCH_SETTLE_S:
            return True
        self.switching = None
        self.switch_done_t = t
        self._switched(sw, t)
        return False

    def _switched(self, sw, t):
        if sw.get('relock'):
            log.info("RATE-RELOCK: receiver running again at %s", self.phy.rate_text())
            return
        self.sys("<span style='color:blue;'><i>[Rate] Now running at %s (%s, %s).</i></span>"
                 % (self.phy.rate_text(), self.phy.describe_short(), sw['why']))

    # ------------------------------------------------------------------ helpers
    def sys(self, html):
        # (v36) the line's colour in the window goes into the log too: {red} = failed, {orange} = a warning,
        # {green} = done, {blue} = a change of state, {gray} = for information
        col = re.search(r"color:\s*([a-z]+)", html)
        log.info("MSG %s%s", re.sub(r"<[^>]+>", "", html), (" {%s}" % col.group(1)) if col else "")
        self.emit('sys', html)

    def _new_sid(self, prio=P_TEXT):
        while True:
            sid = (min(P_FILE, max(0, prio)) << PRIO_SHIFT) | self.rng.randrange(1, 1 << PRIO_SHIFT)
            if sid not in self.tx:
                return sid

    def _arq(self, cmd, sid, dest, data=b"", plen=None):
        return pack_frame(self.magic_out, sid, cmd, TOTAL_ARQ,
                          len(data) if plen is None else plen, dest, self.my_id, data)

    def _data_frame(self, s, i):
        c = s.chunks[i]
        return pack_frame(self.magic_out, s.sid, i, s.total, len(c), s.dest, s.src, c)

    def _create_tx(self, blob, dest, src, receivers, t, meta=None):
        total = max(1, (len(blob) + PAYLOAD_SIZE - 1) // PAYLOAD_SIZE)
        if total > MAX_CHUNKS:
            raise ValueError("payload too large (%d chunks)" % total)
        chunks = {i: blob[i * PAYLOAD_SIZE:(i + 1) * PAYLOAD_SIZE] for i in range(total)}
        meta = meta if meta is not None else {}
        prio = meta.get('prio', P_CONTROL if meta.get('internal') else P_TEXT)
        s = TxSession(self._new_sid(prio), chunks, total, dest, src, receivers, t, True, meta)
        s.meta['bytes'] = len(blob)
        self._register_tx(s)
        return s

    def _register_tx(self, s):
        self.tx[s.sid] = s
        self.rr.append(s.sid)
        s.meta.setdefault('t', s.created)
        s.meta['sid'] = s.sid
        self.sent_meta[s.sid] = s.meta
        while len(self.sent_meta) > 300:
            self.sent_meta.popitem(last=False)
        m = s.meta
        log.info("TX-NEW %08x %s %s->%s via %s: %d chunks%s%s%s", s.sid, PRIO_NAMES[s.prio], node_name(s.src),
                 node_name(s.dest), ",".join(node_name(r) for r in s.rx), s.total,
                 (" (%s)" % m['kind']) if m.get('kind') else "", (" '%s'" % m['label']) if m.get('label') else "",
                 (" forwarding %s's %08x" % (node_name(m['orig_src']), m['orig_sid'])) if m.get('fwd') else "")

    def _take_data(self, budget, ref, t, quantum, eligible=None):
        """Data frames for at most `budget` frames, by priority:
        1. short sessions (at most SMALL_QUEUE chunks queued) and control traffic, strictly by class, then age -
           a chat message never waits behind an image or a file;
        2. all others by weighted round-robin: per turn a session of class c sends quantum * PRIO_WEIGHT[c]
           frames, so a file keeps moving while an image gets twice and a voice message four times its share."""
        out = []
        short = [s for s in self.tx.values()
                 if s.has_queued() and (len(s.queue) <= SMALL_QUEUE or s.prio == P_CONTROL)]
        for s in sorted(short, key=lambda x: (x.prio, x.created)):
            if budget <= 0:
                break
            if eligible is not None and not eligible(s):
                continue
            idxs = s.take(budget)
            out.extend(self._data_frame(s, i) for i in idxs)
            budget -= len(idxs)
            self._maybe_end_round(s, ref, t)
        passes = 0
        while budget > 0 and self.rr and passes < len(self.rr):
            sid = self.rr[0]
            s = self.tx.get(sid)
            if s is None:
                self.rr.popleft()
                continue
            self.rr.rotate(-1)
            if s.state != 'SEND' or (eligible is not None and not eligible(s)):
                passes += 1
                continue
            idxs = s.take(min(budget, quantum * PRIO_WEIGHT[s.prio]))
            out.extend(self._data_frame(s, i) for i in idxs)
            budget -= len(idxs)
            self._maybe_end_round(s, ref, t)
            passes = 0 if idxs else passes + 1
        return out

    def _queues_text(self):
        """Queued frames per class, for the HEALTH lines."""
        q = [0] * len(PRIO_NAMES)
        n = [0] * len(PRIO_NAMES)
        for s in self.tx.values():
            n[s.prio] += 1
            if s.state == 'SEND':
                q[s.prio] += len(s.queue)
        return "queued " + " ".join("%s=%d/%d" % (PRIO_NAMES[c], q[c], n[c]) for c in range(len(q)) if n[c]) \
            if any(n) else "queued -"

    def _status_frames(self, key, sid, ref, dest):
        """ACK / UNKNOWN / status frames covering the whole incoming session.  Each frame describes one range
        completely - as a NACK bitmap (344 chunks) or as a SNACK list of the missing chunks, whichever covers
        more - so there are never more frames than bitmaps alone would need, and usually far fewer."""
        rp = struct.pack(">H", ref & 0xFFFF)
        if key in self.done_rx:
            return [self._arq(ARQ_ACK, sid, dest, rp)]
        rs = self.rx.get(key)
        if rs is None:
            return [self._arq(ARQ_UNKNOWN, sid, dest, rp)]
        return [self._arq(cmd, sid, dest, rp + body, plen=plen)
                for cmd, body, plen in status_ranges(rs.total, rs.chunks)]

    def _mark_done_rx(self, key, t):
        self.done_rx[key] = t
        self.done_rx.move_to_end(key)
        while len(self.done_rx) > 5000:
            self.done_rx.popitem(last=False)

    # ------------------------------------------------------------------ ARQ (sender side)
    def _fresh(self, ref, s):
        raise NotImplementedError

    def _apply_status(self, sid, frm, cmd, plen, data, t):
        s = self.tx.get(sid)
        if s is None or frm not in s.rx:
            return
        rs = s.rx[frm]
        if not rs.open:
            return
        s.last_activity = t
        ref = struct.unpack(">H", data[:2])[0]
        if cmd == ARQ_ACK:
            rs.acked = True
            rs.missing.clear()
            rs.need_status = False
            self._check_done(s, t)
            return
        if s.round_end_ref is None or not self._fresh(ref, s):
            self.stats['stale_status'] += 1
            return
        rs.need_status = False
        rs.status_tries = 0
        newly = []
        if cmd == ARQ_UNKNOWN:
            rs.missing = set(range(s.total))
            newly = range(s.total)
        elif cmd == ARQ_NACK:
            base = struct.unpack(">H", data[2:4])[0]
            bm = data[4:4 + plen]
            for k in range(min(plen * 8, max(0, s.total - base))):
                i = base + k
                if (bm[k >> 3] >> (k & 7)) & 1:
                    rs.missing.add(i)
                    newly.append(i)
                else:
                    rs.missing.discard(i)
        elif cmd == ARQ_SNACK:
            if plen % 2 or plen > 2 * SNACK_MAX:
                return
            base, span = struct.unpack(">HH", data[2:6])
            end = min(s.total, base + span)
            lst = [i for i in struct.unpack(">%dH" % (plen // 2), data[6:6 + plen]) if base <= i < end]
            if base < end:
                rs.missing.difference_update(range(base, end))
                rs.missing.update(lst)
                newly = lst
        else:
            return
        if s.state == 'WAIT':
            self._start_round(s, t)
        elif s.state == 'SEND':
            for i in newly:
                if i not in s.sent_round:
                    s._enqueue(i)

    def _start_round(self, s, t):
        s.round += 1
        if s.round > MAX_ROUNDS:
            for rs in s.rx.values():
                if rs.open:
                    rs.failed = True
            self._check_done(s, t)
            return
        s.state = 'SEND'
        s.sent_round = set()
        s.queue.clear()
        s.queued.clear()
        union = set()
        for rs in s.rx.values():
            if rs.open and not rs.need_status:       # (2026-11-20) only receivers that have reported
                union |= rs.missing
        for i in sorted(union):
            s._enqueue(i)

    def _maybe_end_round(self, s, ref, t):
        if not s.round_complete():
            return
        s.state = 'WAIT'
        s.round_end_ref = ref
        for rs in s.rx.values():
            if not rs.open:
                continue
            if rs.need_status:
                continue                    # (2026-11-20) has not reported since the last round: nothing to judge
            rs.need_status = True
            rs.status_tries = 0
            m = len(rs.missing)
            if m < rs.best_missing:
                rs.best_missing = m
                rs.stall = 0
            else:
                rs.stall += 1
                if rs.stall >= STALL_ROUNDS:
                    rs.failed = True
        self._check_done(s, t)

    def _check_done(self, s, t):
        if s.sid not in self.tx:
            return
        if any(rs.open for rs in s.rx.values()):
            return
        del self.tx[s.sid]
        s.state = 'DONE'
        ok = [r for r, rs in s.rx.items() if rs.acked]
        bad = [r for r, rs in s.rx.items() if rs.failed]
        dur = max(1e-3, t - s.created)
        log.info("TX-END %08x %s %s->%s: ok=%s failed=%s, %d chunks, %d frames sent (%.0f%% extra), %d rounds, "
                 "%.1f s%s", s.sid, PRIO_NAMES[s.prio], node_name(s.src), node_name(s.dest),
                 ",".join(node_name(r) for r in ok) or "-", ",".join(node_name(r) for r in bad) or "-", s.total,
                 s.n_sent, 100.0 * (s.n_sent - s.total) / s.total, s.round, dur,
                 (", %.0f B/s" % (s.total * PAYLOAD_SIZE / dur)) if s.total >= 50 else "")
        try:
            self._on_tx_finished(s, ok, bad, t)
        except Exception:
            log.exception("tx finished handler")

    def _fail_session(self, s, t):
        for rs in s.rx.values():
            if rs.open:
                rs.failed = True
        self._check_done(s, t)

    def _on_tx_finished(self, s, ok, bad, t):
        pass

    # ------------------------------------------------------------------ receiving data
    def _rx_data(self, hop, sid, idx, total, plen, dest, src, data, t):
        """Store a chunk.  Returns (rx_session or None, just_completed, is_ghost)."""
        key = (hop, sid)
        if key in self.done_rx:
            return None, False, True
        rs = self.rx.get(key)
        if rs is None:
            rs = RxSession(sid, hop, total, src, dest, t)
            self.rx[key] = rs
            log.info("RX-NEW %08x %s from %s (hop %s) to %s: %d chunks", sid, PRIO_NAMES[prio_of(sid)],
                     node_name(src), node_name(hop), node_name(dest), total)
            self._on_rx_new(rs, t)
        elif rs.total != total:
            return None, False, False
        rs.last = t
        if idx not in rs.chunks:
            c = bytes(data[:plen])
            rs.chunks[idx] = c
            if rs.fwd is not None:
                rs.fwd.add_chunk(idx, c)
        if rs.complete():
            del self.rx[key]
            self._mark_done_rx(key, t)
            dur = max(1e-3, t - rs.created)
            log.info("RX-DONE %08x %s from %s (hop %s): %d chunks in %.1f s%s", sid, PRIO_NAMES[prio_of(sid)],
                     node_name(src), node_name(hop), total, dur,
                     (", %.0f B/s" % (total * PAYLOAD_SIZE / dur)) if total >= 50 else "")
            return rs, True, False
        return rs, False, False

    def _on_rx_new(self, rs, t):
        pass

    # ------------------------------------------------------------------ crypto helpers
    @staticmethod
    def _encrypt(key, inner):
        return base64.urlsafe_b64decode(Fernet(key).encrypt(inner))

    @staticmethod
    def _decrypt(key, raw):
        return Fernet(key).decrypt(base64.urlsafe_b64encode(raw))

    def _key_for(self, peer):
        raise NotImplementedError

    def _alt_keys(self, peer):
        """(v36) other keys a message from `peer` may still be encrypted with (none by default)"""
        return ()

    def _handle_enc(self, src, raw, t, from_held=False):
        key = self._key_for(src)
        keys = ([key] if key is not None else []) + [k for k in self._alt_keys(src) if k != key]
        for k in keys:
            try:
                inner = self._decrypt(k, raw)
            except Exception:
                inner = None
            if inner is not None:
                if k is not key:
                    log.info("ENC from %s read with an earlier session key of this station (key exchange overlap)",
                             node_name(src))
                self._deliver_plain(src, inner[:4], inner[4:], False, t)
                return True
        if not from_held:
            self.held[src].append([raw, t, False])
            if self._key_is_stale(src):
                self._ping_held(src, t)
        return False

    def _key_is_stale(self, src):
        """True when an undecryptable message can only mean the sender holds an old key."""
        return False

    @staticmethod
    def _tok(raw):
        return hashlib.sha256(raw).digest()[:8]

    def _ping_held(self, src, t):
        items = [it for it in self.held.get(src, []) if not it[2]]
        if not items or t - self.last_ping.get(src, -1e9) < 3.0:
            return
        for it in items[:5]:
            it[2] = True
        self.last_ping[src] = t
        self._send_internal(b'PING', b'REKEY' + b"".join(self._tok(it[0]) for it in items[:5]), src, t)
        self.stats['ping_resend'] += 1

    def _on_ping(self, src, body, t):
        """Peer could not decrypt: drop our key for it, renegotiate, resend the listed messages."""
        self._drop_key(src, t)
        toks = {body[i:i + 8] for i in range(5, len(body) - 7, 8)}
        for meta in list(self.sent_meta.values()):
            if meta.get('to') == src and meta.get('tok') in toks and not meta.get('resent') and 'plain' in meta:
                meta['resent'] = True
                h, p = meta['plain']
                self.send_user(src, h, p, t, {'notify': meta.get('notify', True), 'resend': True,
                                              'label': meta.get('label')})
                self.stats['resent'] += 1

    def _drop_key(self, peer, t):
        pass

    def _enc_meta(self, meta, dest, raw, header, payload):
        meta['plain'] = (header, payload)
        meta['to'] = dest
        meta['tok'] = self._tok(raw)

    def _retry_held(self, src, t):
        items = self.held.pop(src, [])
        keep = []
        for it in items:
            if not self._handle_enc(src, it[0], t, from_held=True):
                keep.append(it)
        if keep:
            self.held[src] = keep

    def _held_timers(self, t):
        for src in list(self.held):
            keep = []
            for it in self.held[src]:
                age = t - it[1]
                if age > HELD_TIMEOUT:
                    if it[2]:
                        continue          # sender was asked to re-key and resend it
                    self.sys("<span style='color:red;'><i>[Security] An encrypted message from %s could not be "
                             "decrypted (keys were reset). Please ask %s to resend.</i></span>"
                             % (node_name(src), node_name(src)))
                    continue
                if age > HELD_PING_AFTER and not it[2]:
                    self._ping_held(src, t)
                keep.append(it)
            if keep:
                self.held[src] = keep
            else:
                del self.held[src]

    def _ping(self, peer, t):
        if t - self.last_ping.get(peer, -1e9) < 10.0:
            return
        self.last_ping[peer] = t
        self._send_internal(b'PING', b'REKEY', peer, t)

    def _deliver_plain(self, src, header, body, broadcast, t=None):
        base, urgent = split_header(header)
        if t is not None and base in USER_HEADERS and self._is_dup(src, bytes(header) + bytes(body), t):
            return                                   # (v34) re-sent after a hub change, already shown
        log.info("DELIVER %s%s from %s%s: %d bytes | msg %s", KIND_NAMES.get(base, repr(base)),
                 " URGENT" if urgent else "", node_name(src), " (broadcast)" if broadcast else "", len(body),
                 msg_id(header, body))
        if base == b'TXT:':
            self.emit('text', src, body.decode('utf-8', errors='replace').rstrip('\x00'), broadcast, urgent)
        elif base in (b'IMG:', b'AUD:'):
            self.emit('media', src, base[:3].decode(), body, broadcast, urgent)
        elif base == b'FIL:':
            self.emit('file', src, body, broadcast, urgent)       # the app checks, decompresses and saves it

    # ------------------------------------------------------------------ progress
    @staticmethod
    def _eta(frac, elapsed):
        if frac < 0.03 or elapsed < 5.0 or frac >= 1.0:
            return ""
        return ", ~%s left" % fmt_dur(elapsed * (1.0 - frac) / frac)

    def _progress(self, t):
        if t - self._last_progress < 0.3:
            return
        self._last_progress = t
        parts = []
        pct = 100
        for rs in self.rx.values():
            if rs.total >= PROGRESS_MIN_CHUNKS:
                f = len(rs.chunks) / float(rs.total)
                p = int(100 * f)
                parts.append((p, "Receiving %s from %s: %d%%%s" % (fmt_bytes(rs.total * PAYLOAD_SIZE),
                                                                  node_name(rs.src), p, self._eta(f, t - rs.created))))
        for s in self.tx.values():
            if s.total >= PROGRESS_MIN_CHUNKS and (s.meta.get('notify') or s.meta.get('fwd')):
                f = s.progress()
                p = int(100 * f)
                what = (" " + s.meta['label']) if s.meta.get('label') else ""
                verb = "Routing %s→%s" % (node_name(s.src), node_name(s.dest)) if s.meta.get('fwd') \
                    else "Sending%s to %s" % (what, node_name(s.dest))
                parts.append((p, "%s: %d%%%s" % (verb, p, self._eta(f, t - s.created))))
        n_out = self.outgoing_transfers(t)
        if n_out != self._last_outgoing:
            self._last_outgoing = n_out
            self.emit('outgoing', n_out)            # the app shows its Cancel button while this is > 0
        if parts:
            parts.sort()
            pct = min(99, parts[0][0])
            self.emit('progress', "  |  ".join(p[1] for p in parts[:3]), pct)
            self._progress_visible = True
        elif self._progress_visible:
            self.emit('progress', "", 100)
            self._progress_visible = False

    # ------------------------------------------------------------------ housekeeping
    def _housekeeping(self, t):
        for key, rs in list(self.rx.items()):
            if t - rs.last > RX_IDLE_TIMEOUT:
                del self.rx[key]
                log.warning("RX-IDLE-DROP %08x from %s (hop %s): nothing new for %.0f s, %d of %d chunks",
                            rs.sid, node_name(rs.src), node_name(rs.hop), t - rs.last, len(rs.chunks), rs.total)
                if rs.total >= PROGRESS_MIN_CHUNKS and (rs.dest != BROADCAST or self.is_hub):
                    # (v38) not for a broadcast a node heard only in part: the hub had stopped sending it to this
                    # node (or never sent it to it), and a part of a big file this node missed is sent to it again
                    self.sys("<span style='color:red;'><i>✗ A transfer from %s stopped arriving (%d%% received) "
                             "and was dropped.</i></span>" % (node_name(rs.src), 100 * len(rs.chunks) // rs.total))
                if rs.fwd is not None and rs.fwd.sid in self.tx:
                    self._fail_session(rs.fwd, t)
        while self.done_rx:
            k, v = next(iter(self.done_rx.items()))
            if t - v > DONE_RETENTION:
                self.done_rx.popitem(last=False)
            else:
                break
        for s in list(self.tx.values()):
            max_age = 120.0 + 10.0 * s.total * self.phy.t_frame
            if t - s.created > max_age:
                log.warning("TX-TIMEOUT %08x %s->%s: older than %.0f s - failing it", s.sid, node_name(s.src),
                            node_name(s.dest), max_age)
                self._fail_session(s, t)
        if t - self._last_prog_log >= PROG_LOG_S:
            self._last_prog_log = t
            for s in self.tx.values():
                if s.total >= 200:
                    log.info("TX-PROG %08x %s %s->%s: %d%%, round %d %s, queue %d, missing %s, sent %d frames",
                             s.sid, PRIO_NAMES[s.prio], node_name(s.src), node_name(s.dest), int(100 * s.progress()),
                             s.round, s.state, len(s.queue),
                             "/".join("%s:%d" % (node_name(r), len(x.missing)) for r, x in s.rx.items() if x.open),
                             s.n_sent)
            for rs in self.rx.values():
                if rs.total >= 200:
                    log.info("RX-PROG %08x from %s (hop %s): %d of %d chunks, last chunk %.1f s ago", rs.sid,
                             node_name(rs.src), node_name(rs.hop), len(rs.chunks), rs.total, t - rs.last)
        for dest in list(self.pending):
            keep = []
            for item in self.pending[dest]:
                if t - item[3] > PENDING_TIMEOUT:
                    if item[2].get('notify'):
                        self.sys("<span style='color:red;'><i>✗ Could not set up a secure channel with %s "
                                 "- message not sent.</i></span>" % node_name(dest))
                else:
                    keep.append(item)
            if keep:
                self.pending[dest] = keep
                if self.is_hub and dest in self.nodes and dest not in self.node_keys and self.nodes[dest].present \
                        and t - self.last_ping.get(dest, -1e9) >= 15.0:
                    # (v36) messages wait for a node that is online but has no key with this hub: ask it again to
                    # authenticate (only the node can start that; one request could be lost or come too early)
                    self._ping(dest, t)
            else:
                del self.pending[dest]
        self._held_timers(t)
        for meta in self.sent_meta.values():       # plaintext is only kept for re-key resends
            if 'plain' in meta and t - meta.get('t', t) > PLAIN_KEEP_S and meta.get('sid') not in self.tx:
                del meta['plain']

    # ------------------------------------------------------------------ public API
    def on_rx(self, raw, t):
        raise NotImplementedError

    # flowgraph control (added by run_station.py --auto-gain) - RadioLink / the simulator attach it
    ctl = None

    def wants_ctl(self):
        return False

    def wants_levels(self):
        return False

    def attach_ctl(self, ctl):
        self.ctl = ctl

    def on_level(self, vals, t):
        pass

    # ------------------------------------------------------------------ (v36) pilot SNR
    def on_old_format(self, n, t):
        """(v38) frames in the old format (v37, first v38 build) reach this station: another PC runs an older version and the
        two cannot understand each other at all"""
        log.warning("VERSION %d frames in the old frame format (v37, or v38 before 26 Nov) received: another station runs an older "
                    "sdr_link.py (this one: build %s, protocol v%d)", n, BUILD_ID, PROTOCOL_VERSION)
        self.sys("<span style='color:red;'><i>[Version] Another station runs an older version of the program, which "
                 "this one cannot understand. Copy the same program folder to every PC.</i></span>")

    def on_pilot(self, data, t):
        """Records from the flowgraph's pilot estimator (RadioLink: ZMQ; netsim: its model of it).  A frame counts
        for the station that sent it: on the uplink the src byte of the frame (decoded by the estimator itself), on
        the downlink always the hub (a node hears nobody else; the hub's fillers count too)."""
        pi = self.pilot
        if pi is None or t < pi.ignore_until:
            return
        lm = self.listen_magic
        n = len(data) // PILOT_REC.size
        for k in range(n):
            f = PILOT_REC.unpack_from(data, k * PILOT_REC.size)
            if f[0] != b"PE":
                continue
            head = f[11]
            if f[2] & PILOT_F_FILL:
                if lm != MAGIC_HUB:
                    continue                 # an uplink filler: whose lead-in it was is not known
                key = HUB_ID
            else:
                if ((head[0] << 8) | head[1]) != lm:
                    continue                 # (a damaged frame, or the other direction)
                if lm == MAGIC_HUB:
                    key = HUB_ID
                else:
                    key = _id4(head[11] & 0x0F)          # (v38) the source's 4 bits
                    if key not in PERIPHERALS and key != HUB_ID:
                        continue
            pi.add(key, t, f)
            pi.total += 1
            if pi.first_t is None:
                pi.first_t = t
            pi.last_t = t
        if pi.recs and t - pi.logged >= PILOT_LOG_S:
            pi.logged = t
            for line in self.pilot_lines(t):
                log.info(line)

    def pilot_lines(self, t):
        """PILOT lines for protocol.log (docs/PILOT.md 7)"""
        return ["PILOT frames from %s: SNR %s (last %.0f s, at %s)"
                % ("the hub" if k == HUB_ID and not self.is_hub else station_name(k),
                   PilotStats.text(self.pilot.summary(k, t)), PILOT_WIN_S, self.phy.rate_text())
                for k in sorted(self.pilot.recs) if self.pilot.summary(k, t) is not None]

    def pilot_text(self, t):
        """(v36) HEALTH: 'pilot A 17.2 dB n=56 fer 2% | B ...'"""
        if self.pilot is None:
            return ""
        parts = []
        for k in sorted(self.pilot.recs):
            s = self.pilot.summary(k, t, 10.0)
            if s is not None:
                parts.append("%s %.1f/%.1f dB n=%d fer %.0f%%" % (station_name(k), s['best'], s['snr_p'], s['n'],
                                                                 100 * s['fer']))
        return " | pilot " + (", ".join(parts) if parts else "no records in 10 s (%d so far)" % self.pilot.total)

    def on_cmd(self, cmd, t):
        if cmd[0] == 'send':
            _, dest, header, payload = cmd[:4]
            meta = dict(cmd[4]) if len(cmd) > 4 and cmd[4] else None
            if len(payload) > MAX_SEND_PAYLOAD:
                log.warning("refused to send %d bytes (limit %d)", len(payload), MAX_SEND_PAYLOAD)
                self.sys("<span style='color:red;'><i>✗ Too large to send: %s (limit %s).</i></span>"
                         % (fmt_bytes(len(payload)), fmt_bytes(MAX_SEND_PAYLOAD)))
                return
            self.send_user(dest, header, payload, t, meta)
        elif cmd[0] == 'cancel':
            self.cancel_transfers(t)
        elif cmd[0] == 'name':
            self.set_my_name(cmd[1] if len(cmd) > 1 else "", t)

    my_name = ""

    def set_my_name(self, name, t):
        """(v38) the name the user chose for this station (launcher.py / --name)"""
        self.my_name = clean_name(name)

    def _user_meta(self, header, meta):
        """Class and bookkeeping for a user message."""
        meta = dict(meta or {})
        base, _urgent = split_header(header)
        meta.setdefault('notify', base in USER_HEADERS)
        meta.setdefault('prio', header_prio(header))
        meta.setdefault('kind', KIND_NAMES.get(base))
        return meta

    def cancel_transfers(self, t):
        """The user cancelled: stop every long transfer this station started (not ones it only forwards)."""
        n = 0
        for s in list(self.tx.values()):
            m = s.meta
            if m.get('fwd') or m.get('internal') or not m.get('notify') or s.total < PROGRESS_MIN_CHUNKS:
                continue
            pct = int(100 * s.progress())
            del self.tx[s.sid]
            s.state = 'DONE'
            m['cancelled'] = True
            m['receipt_shown'] = True
            log.info("TX-CANCEL %08x %s %s->%s at %d%% (by the user)", s.sid, PRIO_NAMES[s.prio], node_name(s.src),
                     node_name(s.dest), pct)
            self._send_cancel(s, t)
            self.sys("<span style='color:gray;'><i>✖ Cancelled: %s to %s (%d%% sent).</i></span>"
                     % (m.get('label') or m.get('kind') or "message", node_name(s.dest), pct))
            n += 1
        for m in self._forwarding(t):                      # (node) the hub has it all and is still forwarding it
            m['cancelled'] = True
            m['receipt_shown'] = True
            log.info("TX-CANCEL %08x (the hub is forwarding it to %s)", m['sid'], node_name(m.get('hub_has')))
            self._send_cancel_sid(m['sid'], t)
            self.sys("<span style='color:gray;'><i>✖ Cancelled: %s to %s (the hub was forwarding it).</i></span>"
                     % (m.get('label') or m.get('kind') or "message", node_name(m.get('hub_has'))))
            n += 1
        for dest in list(self.pending):                   # long messages still waiting for a key
            keep = []
            for item in self.pending[dest]:
                if len(item[1]) >= PROGRESS_MIN_CHUNKS * PAYLOAD_SIZE:
                    n += 1
                    self.sys("<span style='color:gray;'><i>✖ Cancelled before it started: %s to %s.</i></span>"
                             % (item[2].get('label') or item[2].get('kind') or "message", node_name(dest)))
                else:
                    keep.append(item)
            if keep:
                self.pending[dest] = keep
            else:
                del self.pending[dest]
        if not n:
            self.sys("<i>Nothing to cancel (short messages cannot be cancelled).</i>")

    def _send_cancel(self, s, t):
        raise NotImplementedError

    def _send_cancel_sid(self, sid, t):
        raise NotImplementedError

    def _forwarding(self, t):
        """(node) metas of long messages the hub has completely and is still forwarding (no receipt yet)."""
        return []

    def outgoing_transfers(self, t=None):
        """Long transfers this station started that are still running (the app shows a Cancel button)."""
        return sum(1 for s in self.tx.values() if s.total >= PROGRESS_MIN_CHUNKS and s.meta.get('notify')
                   and not s.meta.get('fwd') and not s.meta.get('internal')) + len(self._forwarding(t))

    def service(self, t):
        raise NotImplementedError

    def _send_internal(self, header, payload, dest, t, meta=None):
        raise NotImplementedError

    def send_user(self, dest, header, payload, t, meta=None):
        raise NotImplementedError

    def _announce(self, s, dest, header):
        base, urgent = split_header(header)
        if s.meta.get('part'):
            return                    # (v38) a part of a big file: the window has just said "Sending part k of n"
        if base in USER_HEADERS and s.total >= PROGRESS_MIN_CHUNKS:
            self.sys("<i>[System] %s%s prepared: %s in %d chunks (~%s on air per hop at %s).</i>"
                     % ("Urgent " if urgent else "", (KIND_NAMES.get(base) or "message").capitalize(),
                        fmt_bytes(s.total * PAYLOAD_SIZE), s.total, fmt_dur(s.total * self.phy.t_frame),
                        self.phy.describe_short()))


# --------------------------------------------------------------------------- hub
class PeerState:
    def __init__(self, nid):
        self.id = nid
        self.present = False
        self.last_heard = -1e9
        self.last_poll = -1e9
        self.misses = 0
        self.pending = 0
        self.urgent = 0
        self.top = None                 # best class the node has queued (from its END), None = nothing / unknown
        self.has_urgent = False         # an urgent user message is waiting there
        self.grace_until = -1e9         # (v27) unanswered polls before this time do not count (just switched rate)
        self.bulk_cls = None            # best class among its long sessions
        self.epoch = None
        self.next_probe = 0.0
        self.absent_since = 0.0
        self.last_end_seq = None
        self.warned_version = False
        self.timeout_deadline = None   # deadline of the last slot that ended by timeout
        self.n = collections.Counter()  # polls, replies, misses, late, frames (for the health log)
        self.late_count = 0
        self.late_max = 0.0
        self.warned_late = False
        self.reply_max = 0.0
        self.lead = None                # lead-in the hub asks this node for (None = default)
        self.settle = 0.0               # uplink quiet time needed before polling this node after another
        self.ok_streak = 0
        self.extra_slack = 0.0          # automatic widening of this node's reply window
        self.fast_until = -1e9          # re-probe quickly until then (node just dropped out)
        self.recent = collections.deque(maxlen=40)   # answered (True) / missed (False) polls
        self.wants_back = -1e9          # (v34) E listening asked for the hub role back (time of its last END saying so)
        self.pilot_dl = None            # (v36) (time, SINR, noise-only SNR) the node reported for its downlink
        self.build = None
        self.warned_build = False
        self.warned_link = -1e9
        # automatic gain (AutoGain)
        self.level0 = None              # received level in dB at hub gain 0 dB
        self.rx_gain = None             # hub RX gain used for this node's replies
        self.last_dbfs = None           # last measured level of its replies (dBFS)
        self.probe_i = 0                # search position while its level is unknown
        self.quiet_misses = 0           # unanswered polls with no signal at all
        self.meas = collections.deque(maxlen=8)   # (time, gain, level) of recent measurements
        self.jump = None                # a measurement far from level0, waiting for confirmation
        self.gain_announced = False


class Slot:
    __slots__ = ('node', 'seq', 'grant', 'start', 'deadline', 'heard', 'bulk', 'rec', 'gain', 'first_rx',
                 'last_rx', 'end', 'foreign', 'frames', 'burst')

    def __init__(self, node, seq, grant, start, deadline):
        self.node = node
        self.seq = seq
        self.grant = grant
        self.start = start
        self.deadline = deadline
        self.heard = False
        self.bulk = False
        self.gain = None          # hub RX gain requested for this slot (automatic gain)
        self.first_rx = None      # arrival of the first / last frame of the reply
        self.last_rx = None
        self.end = None
        self.foreign = False      # frames from another node arrived during this slot (a late reply)
        self.frames = 0           # (v27) frames of the reply before its END
        self.burst = None         # (v27) frames the node says it sent before its END (mod 256)


class AutoGain:
    """Hub: sets its own receive gain for each node just before that node answers.

    Only the polled node transmits in its slot, so the hub knows whose signal comes next.  The
    flowgraph reports the received power (one value per LEVEL_DT); after every slot the hub works
    out that node's level and from it the gain that puts the node's replies at GAIN_TARGET dBFS.
    A node's level is kept as 'level0' = level at hub gain 0 dB, so it does not change when the
    gain changes.  Nothing changes at the nodes.

    The flowgraph starts in its own gain mode (normally the Pluto's fast_attack AGC).  Once the gain control
    answers and level data flows, the hub switches the RX to manual gain and runs a self-test (noise floor at
    maximum vs minimum gain, uplink quiet ~1.5 s).  Whenever automatic gain cannot work - self-test failed,
    control or level data lost - the hub puts the RX back into the flowgraph's own gain mode, so it is never
    worse off than without --auto-gain."""

    RUNNING = ('wait', 'high', 'low')

    def __init__(self, hub, ctl):
        self.hub = hub
        self.ctl = ctl
        phy = hub.phy
        self.target = float(phy.gain_target)
        self.target_cfg = self.target
        self.ceiling = 0.0                         # dBFS at which the receiver saturates (learned if lower)
        self.ceiling_seen = []
        self.seen = collections.deque(maxlen=2000)  # (time, measured reply level)
        self.gmin = int(phy.gain_min)
        self.gmax = int(phy.gain_max)
        self.samples = collections.deque()         # (arrival-based time, dBFS)
        self.last_level_t = None
        self.t_start = None
        self.requested = None
        self.todo = []                             # slots whose level is evaluated a little later
        self.state = None                          # None | 'on' | 'noctl' | 'nolevels' | 'disabled'
        self.off_since = None
        self.start_gain = None
        self.orig_mode = None                      # the flowgraph's own RX gain mode (restored when OFF)
        # self-test: does a gain change reach the SDR? (noise floor at max vs min gain, uplink quiet)
        self.test = None                           # None | 'wait' | 'high' | 'low' | 'pass' | 'skip'
        self.test_t0 = None
        self.test_set_t = None
        self.test_high = None
        self.test_dirty = False                    # an uplink frame arrived during a measurement
        self.test_retries = 0
        self.test_fails = 0
        self.test_settle = 0.4                     # wait this long after a gain change before measuring
        self.test_note = ""
        self.disabled = None                       # reason, if automatic gain was switched off for good
        self.extra_lead = 0
        self.common = None                         # (v38) the one gain used for every node, while their levels fit

    # ---- inputs
    def on_level(self, vals, t):
        n = len(vals)
        for i, v in enumerate(vals):
            if not (v == v and v < 1e6):                # NaN / inf from a broken stream
                continue
            self.samples.append((t - (n - 1 - i) * LEVEL_DT, 10.0 * math.log10(v) if v > 1e-15 else -150.0))
        while self.samples and self.samples[0][0] < t - LEVEL_KEEP_S:
            self.samples.popleft()
        self.last_level_t = t

    def on_frame(self, t):
        if self.test in ('high', 'low'):
            self.test_dirty = True

    # ---- state
    def ready(self, t):
        """Gain control reachable and level data flowing."""
        return self.disabled is None and self.ctl is not None and self.ctl.ok is True \
            and self.last_level_t is not None and t - self.last_level_t < 3.0

    def manual(self):
        """The RX is in manual gain mode (or the flowgraph cannot tell us its mode)."""
        if self.ctl is None or not self.ctl.has('rx_gain_mode'):
            return True
        return self.ctl.value('rx_gain_mode') == 'manual'

    def active(self, t):
        """The hub chooses the gain: self-test done, state ON, control reachable, RX in manual mode.
        (Level data may be missing for a few seconds: known gains are still applied.)"""
        return (self.test in ('pass', 'skip') and self.state == 'on' and self.disabled is None
                and self.ctl is not None and self.ctl.ok is True and self.manual())

    def holds_uplink(self, t):
        """True while the self-test needs the uplink quiet (no polls)."""
        return self.test in self.RUNNING

    def _restore(self, why):
        """Put the RX back the way the flowgraph had it: its own gain mode (normally the Pluto's AGC)."""
        self.requested = None
        if self.ctl is None or not self.ctl.ok:
            return
        try:
            if self.ctl.has('rx_gain_mode') and self.orig_mode and self.orig_mode != 'manual':
                self.ctl.set('rx_gain_mode', self.orig_mode)
                log.info("RX gain mode back to %s (%s)", self.orig_mode, why)
            elif self.start_gain is not None:
                self.ctl.set('rx_gain', self.start_gain)
                log.info("RX gain back to %s dB (%s)", self.start_gain, why)
        except Exception:
            log.exception("restore gain")

    def _fallback_text(self):
        if self.ctl is not None and self.ctl.has('rx_gain_mode') and self.orig_mode and self.orig_mode != 'manual':
            return "The hub uses the SDR's own automatic gain (%s), as without --auto-gain." % self.orig_mode
        return "The hub keeps the flowgraph's fixed gain."

    def disable(self, reason, t):
        if self.disabled is not None:
            return
        self.disabled = reason
        if self.test in self.RUNNING:
            self.test = None
        self.state = 'disabled'
        self._restore("automatic gain off")
        msg = "[Gain] Automatic receive gain is OFF: %s. %s" % (reason, self._fallback_text())
        log.warning(msg)
        self.hub.sys("<span style='color:orange;'><i>%s</i></span>" % msg)

    def check(self, t):
        """Every 0.5 s: follow the flowgraph's state, start the self-test, tell the user about changes."""
        if self.t_start is None:
            self.t_start = t
        if self.ctl is not None and self.ctl.initial:
            if self.start_gain is None and self.ctl.initial.get('rx_gain') is not None:
                self.start_gain = int(round(min(self.gmax, max(self.gmin, self.ctl.initial['rx_gain']))))
            if self.orig_mode is None and self.ctl.initial.get('rx_gain_mode'):
                self.orig_mode = self.ctl.initial['rx_gain_mode']
        if self.disabled is not None:
            return
        self._check_latency(t)
        if self.test in self.RUNNING:
            return
        if self.ready(t):
            st = 'on'
            self.off_since = None
        else:
            if self.off_since is None:
                self.off_since = t
            if t - self.t_start < NO_LEVELS_S or (self.state == 'on' and t - self.off_since < 10.0):
                return                                # starting up, or a short interruption (flowgraph hiccup)
            st = 'noctl' if self.ctl is None or self.ctl.ok is not True else 'nolevels'
        if self.manual():
            self._mode_tries = 0
        if st == 'on' and not self.manual():
            # take over the gain: manual mode at the starting gain (the self-test or ON follows once applied)
            if self.ctl.value('rx_gain_mode') != 'manual' and t - getattr(self, '_mode_asked', -1e9) > 3.0:
                self._mode_asked = t
                self._mode_tries = getattr(self, '_mode_tries', 0) + 1
                if self._mode_tries > 4:
                    self.disable("the SDR did not switch to manual gain (mode is still %s)"
                                 % self.ctl.value('rx_gain_mode'), t)
                    return
                self.ctl.set('rx_gain_mode', 'manual')
                if self.start_gain is not None:
                    self.ctl.set('rx_gain', self.start_gain)
                self.requested = None
                log.info("RX gain mode -> manual (automatic gain)")
            return
        if st == self.state:
            return
        was = self.state
        self.state = st
        self.requested = None                     # (re)start: send the next gain even if it looks unchanged
        if st == 'on':
            if self.test is None:
                # first time: check that a gain change really reaches the SDR before relying on it
                self.test = 'wait'
                self.test_t0 = t
                self.state = None                 # announced when the test is done
                log.info("gain self-test: waiting for a quiet uplink")
                return
            msg = ("[Gain] Automatic receive gain is %s: the hub sets its RX gain for each node before it "
                   "answers (target %.0f dBFS, range %d..%d dB).%s"
                   % ("ON again" if was in ('noctl', 'nolevels') else "ON", self.target, self.gmin, self.gmax,
                      "" if was in ('noctl', 'nolevels') else (" " + self.test_note if self.test_note else "")))
            log.info(msg)
            self.hub.sys("<i>%s</i>" % msg)
            return
        self._restore("automatic gain not available")
        acting = getattr(self.hub, 'local_id', None) is not None     # (v34) a node acting as hub
        how = ("run_station.py node ... --failover, which adds it to the node's flowgraph copies" if acting else
               "run_station.py hub --auto-gain, which adds the gain control to the flowgraph")
        if st == 'noctl':
            why = ("the flowgraph does not answer on %s (%s). Start the station with  %s"
                   % (self.hub.phy.ctl_url, (self.ctl.error if self.ctl else "no control"), how))
        else:
            why = ("no signal-level data from the flowgraph on %s. Start the hub with  run_station.py hub "
                   "--auto-gain, which adds the level output to the flowgraph" % self.hub.phy.level_addr)
        msg = "[Gain] Automatic receive gain is OFF: %s. %s" % (why, self._fallback_text())
        log.warning(msg)
        self.hub.sys("<span style='color:orange;'><i>%s</i></span>" % msg)

    # ---- self-test
    def _window(self, t0, t1):
        vals = sorted(d for (ts, d) in self.samples if t0 <= ts <= t1)
        if not vals:
            return None, 0, 0.0
        n = len(vals)
        return vals[n // 5], n, vals[(9 * n) // 10] - vals[n // 10]       # 20th percentile, count, spread

    def _test_again(self, t, why):
        """A measurement was disturbed (a burst on the uplink): measure again, a few times at most."""
        self.test_retries += 1
        log.info("gain self-test: %s - %s", why, "measuring again" if self.test_retries <= 3 else "giving up")
        if self.test_retries > 3:
            self._test_skip(t, "the uplink was never quiet long enough")
            return
        self.test, self.test_t0, self.test_dirty = 'wait', t, False

    def _test_skip(self, t, why):
        self.test = 'skip'
        self.test_note = "Self-test skipped (%s)." % why
        log.warning("gain self-test skipped: %s", why)
        self._after_test(t)

    def _after_test(self, t):
        """Test done: automatic gain is ON from the very next poll."""
        self.state = 'on'
        self.requested = None
        msg = ("[Gain] Automatic receive gain is ON: the hub sets its RX gain for each node before it answers "
               "(target %.0f dBFS, range %d..%d dB). %s" % (self.target, self.gmin, self.gmax, self.test_note))
        log.info(msg)
        self.hub.sys("<i>%s</i>" % msg)
        for q in self.hub.nodes.values():            # nodes not heard yet: probe them now, with real gains
            if not q.present:
                q.next_probe = min(q.next_probe, t)

    def _selftest(self, t):
        """Noise floor at maximum and minimum gain with nobody transmitting.  If changing the gain does not
        move it, the gain changes do not reach the SDR (RX gain mode not manual, or the control is broken):
        then automatic gain only gets in the way."""
        if t - self.test_t0 > SELFTEST_HOLD_S:
            self._test_skip(t, "gain control or level data too slow")
            return
        if self.test == 'wait':
            quiet_from = self.hub.last_slot_end + 1.0 + max([q.extra_slack for q in self.hub.nodes.values()] + [0.0])
            if self.hub.slot is not None or t < quiet_from or not self.manual():
                if self.hub.slot is not None:
                    self.test_t0 = t                     # the hold time counts from the end of the last slot
                return                                   # a reply may still be on its way
            self.ctl.set('rx_gain', self.gmax)
            self.test, self.test_set_t, self.test_dirty = 'high', t, False
            return
        want = self.gmax if self.test == 'high' else self.gmin
        ap = self.ctl.value_at('rx_gain', t)
        if ap is None or abs(ap[0] - want) > 0.5 or ap[1] < self.test_set_t - 0.01:
            return                                       # not applied yet
        t0 = ap[1] + self.test_settle                    # samples from before the change may still be in buffers
        if t < t0 + 0.3 + 0.15:                          # 0.3 s of level data, plus time for it to arrive
            return
        floor, n, spread = self._window(t0, t0 + 0.3)
        if n < 10:
            return
        if self.test_dirty or spread > 6.0:
            if not self.test_dirty:
                self.test_settle = min(1.2, 2 * self.test_settle)    # maybe the level data lags more than we think
            self._test_again(t, "the uplink was not quiet (%s)" % ("a frame arrived" if self.test_dirty else
                                                                    "level varied by %.0f dB" % spread))
            return
        if self.test == 'high':
            self.test_high = floor
            self.ctl.set('rx_gain', self.gmin)
            self.test, self.test_set_t = 'low', t
            return
        delta = self.test_high - floor
        log.info("gain self-test: noise floor %.1f dBFS at %d dB, %.1f dBFS at %d dB (difference %.1f dB)",
                 self.test_high, self.gmax, floor, self.gmin, delta)
        self.requested = None
        if delta < SELFTEST_MIN_DB:
            self.test_fails += 1
            if self.test_fails < 2:
                self._test_again(t, "the level did not follow the gain")
                return
            self.test = None
            self.disable("changing the hub's RX gain from %d to %d dB did not change the received level (%.0f "
                         "dBFS both times), so the gain changes do not reach the SDR" % (self.gmax, self.gmin, floor), t)
            return
        self.test = 'pass'
        self.test_note = ("Self-test passed: the noise floor moved %.0f dB when the gain went from %d to %d dB."
                          % (delta, self.gmax, self.gmin))
        if self.test_high > -15.0:
            log.warning("noise floor at maximum gain is high (%.1f dBFS): strong interference near %s?",
                        self.test_high, "the hub's RX frequency")
        self._after_test(t)

    def _check_latency(self, t):
        if self.ctl is None:
            return
        lat = self.ctl.recent_latency_s(t) if hasattr(self.ctl, 'recent_latency_s') else 0.0
        extra = 0 if lat <= SLOW_SET_S else min(LEAD_MAX, int(math.ceil((lat - SLOW_SET_S) / self.hub.phy.t_frame)) + 1)
        if abs(extra - self.extra_lead) >= 2 or (extra == 0) != (self.extra_lead == 0):
            log.info("gain changes take %.0f ms: %d extra lead-in frame(s) for replies", lat * 1000, extra)
            self.extra_lead = extra

    # ---- per slot
    def _probe_gains(self):
        mid = (self.gmin + self.gmax) // 2
        out = []
        for g in (self.start_gain if self.start_gain is not None else mid, self.gmax, mid, self.gmin + 15):
            g = min(self.gmax, max(self.gmin, g))
            if g not in out:
                out.append(g)
        return out

    def common_gain(self):
        """(v38, 27 Nov) one gain that suits every node taking part, or None.  Changing the gain before each turn
        goes XML-RPC -> flowgraph -> IIO over Ethernet; at the fast modes the turns come quicker than that, so a
        reply could start at the previous node's gain (a loud node clipped, a quiet one too weak).  When all the
        nodes' levels lie within COMMON_SPREAD_DB, the strongest is put at the target and nothing changes between
        turns; per-node gains are used only for a wider spread."""
        lv = [q.level0 for q in self.hub.nodes.values() if q.present]
        if not lv or any(v is None for v in lv):
            self._common_note(None, None)
            return None
        spread = max(lv) - min(lv)
        if spread > COMMON_SPREAD_DB:
            self._common_note(None, spread)
            t = getattr(self, 't_now', 0.0)
            qs = [q for q in self.hub.nodes.values() if q.present]
            if getattr(self, 'wide_since', None) is None:
                self.wide_since = t
            settled = t - self.wide_since >= 30.0 and all(getattr(q, 'gain_announced', False) for q in qs)
            if settled and t - getattr(self, 'wide_said', -1e9) >= 600.0:
                self.wide_said = t
                hi = max(qs, key=lambda q: q.level0)
                lo = min(qs, key=lambda q: q.level0)
                atten = int(min(30, 10 * math.ceil((spread - COMMON_SPREAD_DB + 2) / 10.0)))
                self.hub.sys("<span style='color:gray;'><i>[Gain] Node %s arrives %.0f dB louder than Node %s, so "
                             "the hub changes its RX gain before every turn. If the network stays below the fast "
                             "modes, move Node %s further away or start it with --tx-atten %d.</i></span>"
                             % (node_name(hi.id), spread, node_name(lo.id), node_name(hi.id), atten))
            return None
        g = int(round(min(self.gmax, max(self.gmin, self.target - max(lv)))))
        if self.common is not None and abs(g - self.common) < GAIN_HYST:
            g = self.common
        self._common_note(g, spread)
        self.common = g
        return g

    def _common_note(self, g, spread):
        was = getattr(self, 'common_on', None)
        on = g is not None
        if on != was and (on or was):
            log.info("GAIN-COMMON %s", ("one gain for every node: %d dB (levels within %.0f dB)" % (g, spread)) if on
                     else ("gain set per node again (levels %.0f dB apart)" % spread if spread is not None
                           else "gain set per node again (a node's level is not known)"))
        self.common_on = on
        if not on:
            self.common = None
        if spread is None or spread <= COMMON_SPREAD_DB:
            self.wide_since = None

    def gain_for(self, p):
        if p.present and p.level0 is not None:
            g = self.common_gain()
            if g is not None:
                p.rx_gain = g
                return g
        if p.level0 is None:
            seq = self._probe_gains()
            return seq[p.probe_i % len(seq)]
        need = self.target - p.level0
        g = int(round(min(self.gmax, max(self.gmin, need))))
        if p.rx_gain is None or abs(g - p.rx_gain) >= GAIN_HYST or g in (self.gmin, self.gmax):
            p.rx_gain = g
        return p.rx_gain

    def before_poll(self, p, t):
        """Called when the hub polls p: returns the gain requested for the reply (or None)."""
        self.t_now = t
        if not self.active(t):
            return None
        g = self.gain_for(p)
        if self.requested is not None and abs(g - self.requested) < GAIN_HYST:
            g = self.requested                       # close enough: save an IIO write
        if g != self.requested:
            self.ctl.set('rx_gain', g)
            self.requested = g
        return g

    def restarted(self, t):
        """(v33) the hub's flowgraph was restarted (rate switch)"""
        self.requested = None                        # send the next gain even if it looks unchanged
        self.todo = [sl for sl in self.todo if sl.start >= t]
        if self.ctl is not None:
            self.ctl.restarted()
            log.info("gain: flowgraph restarted - levels are not used until manual gain is confirmed again")

    def slot_done(self, sl, t):
        if sl.gain is not None:
            sl.end = t
            self.todo.append(sl)

    def service(self, t):
        if self.test in self.RUNNING and self.disabled is None:
            if self.ready(t):
                self._selftest(t)
            elif t - self.test_t0 > SELFTEST_HOLD_S:
                self.test = None                         # lost the flowgraph meanwhile: test again later
                self.state = None
                self._restore("self-test interrupted")
        while self.todo and t >= self.todo[0].end + LEVEL_EVAL_DELAY:
            sl = self.todo.pop(0)
            try:
                self._evaluate(sl, self.hub.nodes[sl.node], t)
            except Exception:
                log.exception("level evaluation")

    def _evaluate(self, sl, p, t):
        ap = self.ctl.value_at('rx_gain', sl.end) if self.ctl is not None else None
        if ap is None or ap[0] is None or abs(ap[0] - sl.gain) > 0.5:
            return                                   # gain not (yet) applied for this slot
        t_ok = max(sl.start, ap[1]) + LEVEL_AFTER_SET_S
        if self.ctl.has('rx_gain_mode'):
            # (v33) the RX must have been in OUR manual mode for the whole slot: after a flowgraph restart it runs
            # the SDR's AGC until the mode is applied again, and levels measured then say nothing about the node
            md = self.ctl.value_at('rx_gain_mode', sl.start)
            md_end = self.ctl.value_at('rx_gain_mode', sl.end)
            if md is None or md[0] != 'manual' or md_end is None or md_end[0] != 'manual' or md_end[1] > sl.start:
                log.debug("gain: %s slot seq %d not used for its level (RX gain mode not confirmed manual)",
                          node_name(p.id), sl.seq)
                return
            t_ok = max(t_ok, md[1] + LEVEL_AFTER_SET_S)
        level = None
        if sl.first_rx is not None:
            # around the reply's decoded frames (generous: level and frame streams may be offset by ~0.1 s);
            # the reply is the strongest part of that window
            w0 = max(t_ok, sl.first_rx - 3 * self.hub.phy.t_frame - 0.1)
            w1 = min(sl.end, sl.last_rx + 0.1)
            vals = sorted(d for (ts, d) in self.samples if w0 <= ts <= w1)
            if len(vals) >= 5:
                p90 = vals[(9 * len(vals)) // 10]
                burst = [d for d in vals if d >= p90 - 6.0]
                level = burst[len(burst) // 2]
        if level is None:
            if sl.foreign:
                return                               # the signal in this slot may be another node's
            vals = sorted(d for (ts, d) in self.samples if t_ok <= ts <= sl.end)
            if len(vals) < 10:
                return
            # (v37) a reply nobody decoded is short: its lead-in, the END copies and the trailing fillers.  At 192 kS/s
            # that is ~0.1 s of a ~0.9 s slot, so the 90th percentile of the slot is NOISE (2026-11-17: the hub read
            # -22 dBFS where the replies were ~-12, raised the gain to 63 dB, and wrongly concluded the receiver
            # saturates at -16 dBFS).  Measure the strongest stretch as long as the shortest possible reply instead.
            ph = self.hub.phy
            lead = p.lead if p.lead is not None else ph.lead
            short = lead * ph.bits_per_symbol * ph.t_frame + (END_COPIES + ph.trail) * ph.t_unit
            k = max(3, min(len(vals) // 2, int(0.7 * short / LEVEL_DT)))
            top = vals[-k:]
            p10, p90 = vals[len(vals) // 10], top[len(top) // 2]
            if p90 - p10 < ENERGY_DB:
                # no signal at all in this slot
                if not sl.heard:
                    p.quiet_misses += 1
                    if p.level0 is None or not p.present:
                        p.probe_i += 1
                    if p.level0 is not None and p.quiet_misses >= GAIN_FORGET_MISSES:
                        log.info("gain: no signal from %s in %d slots - searching its level again",
                                 node_name(p.id), p.quiet_misses)
                        p.level0 = None
                        p.rx_gain = None
                        p.probe_i = 0
                        p.meas.clear()
                        p.jump = None
                return
            burst = [d for d in vals if d >= p90 - 6.0]   # (v37) the whole reply, however long it was
            level = burst[len(burst) // 2]
        self._update(p, sl, level, t)

    def _update(self, p, sl, level, t):
        new0 = level - sl.gain
        self.seen.append((t, level))
        clipped = level > self.ceiling + CLIP_DBFS
        if not clipped and p.meas and sl.heard and getattr(p, 'meas_heard', False):
            # saturation that the ceiling does not know about yet: since the previous measurement of this
            # node the gain went up a lot, but the level hardly.  (v37) Only from two DECODED replies in a row:
            # the level of an undecoded reply is an estimate, and two such estimates "proved" a false ceiling
            tm, gm, lm = p.meas[-1]
            if t - tm < 30.0 and sl.gain >= gm + 6 and level - lm < (sl.gain - gm) - 5 and level > -40.0:
                clipped = True
                self._saw_ceiling(level, t)
        p.meas.append((t, sl.gain, level))
        p.meas_heard = bool(sl.heard)
        old = p.level0
        if clipped:
            # only a lower bound: the node is at least this strong, so assume more
            p.level0 = min(max(new0, old if old is not None else new0) + 6.0, new0 + 12.0)
            p.jump = None
        elif old is None or abs(new0 - old) <= 6.0:
            p.level0 = new0 if old is None else old + 0.3 * (new0 - old)
            p.jump = None
        elif (not sl.heard and not (p.present and new0 < old)) or (p.jump is not None and abs(new0 - p.jump) <= 4.0):
            p.level0 = new0                          # a real change (confirmed, or our gain was clearly wrong)
            p.jump = None
        else:
            # one odd measurement: wait for a second one.  (v38) Also when a node that is online seems much weaker
            # in a slot nothing was decoded in: usually it did not send (mode switch) and the level is someone
            # else's (27 Nov 13:41: A read 31 dB weaker -> gain 67 -> its next reply clipped)
            p.jump = new0
        p.quiet_misses = 0
        p.last_dbfs = level
        exp = getattr(self.hub, 'expected', None)
        if not sl.heard and not p.present and (p.last_heard > -1e8 or (exp is not None and p.id in exp)):
            # its signal is there but was not decoded (gain far off): probe again soon with the new gain.  (v38) Not
            # for a node never heard and not in --nodes: the energy is usually the previous reply's tail at the
            # search gain (27 Nov 13:36: C and D, which did not exist, were probed every 3-5 s)
            p.next_probe = min(p.next_probe, t + FAST_PROBE_S)
        log.debug("gain: %s reply at %.1f dBFS with gain %d%s -> level0 %.1f, next gain %d",
                  node_name(p.id), level, sl.gain, " CLIPPED" if clipped else "", p.level0, self.gain_for(p))
        if not p.gain_announced and sl.heard and not clipped:
            p.gain_announced = True
            self.hub.sys("<i>[Gain] Node %s: replies arrive at %.0f dBFS with RX gain %d dB; the hub now uses "
                         "%d dB for Node %s.</i>" % (node_name(p.id), level, sl.gain, self.gain_for(p),
                                                     node_name(p.id)))

    def _saw_ceiling(self, level, t):
        """Two signs of saturation at about the same level, and nothing ever measured above it: that level
        is the receiver's full scale as the flowgraph reports it (protects against a wrong scale)."""
        if any(lv > level + 2.0 for (ts, lv) in self.seen if t - ts < 600.0):
            return
        self.ceiling_seen = [(ts, lv) for (ts, lv) in self.ceiling_seen if t - ts < 120.0]
        close = [lv for (ts, lv) in self.ceiling_seen if abs(lv - level) <= 3.0]
        self.ceiling_seen.append((t, level))
        if not close or level > -6.0:
            return
        ceil = max(close + [level])
        if ceil < self.ceiling - 1.0:
            self.ceiling = ceil
            self.target = min(self.target_cfg, ceil - 12.0)
            msg = ("[Gain] The received level never rises above about %.0f dBFS: the receiver saturates there. "
                   "The hub now aims at %.0f dBFS." % (ceil, self.target))
            log.warning(msg)
            self.hub.sys("<span style='color:orange;'><i>%s</i></span>" % msg)

    def describe(self, p):
        if p.level0 is None:
            return "gain=search"
        return "gain=%s level=%s" % (p.rx_gain, "%.1fdBFS" % p.last_dbfs if p.last_dbfs is not None else "?")


class RateControl:
    """(v27) The hub's choice of the network rate, from the frame loss it measures (uplink) and the nodes report
    (downlink).  Steps down at once when a link gets bad, up only after a long clean period, and keeps away from a
    rate it had to leave (10 min, doubling up to 1 h)."""

    def __init__(self, hub, rates):
        self.hub = hub
        self.rates = mode_ladder(m for m in rates if mode_code(m) is not None)    # (v29) modes, by speed
        self.state = 'steady'            # 'announce' -> 'go' -> (switch) -> 'steady'
        self.target = None
        self.reason = ""
        self.ann_t = None
        self.extended = False
        self.acks = set()
        self.go_sent = 0
        self.go_t = None
        self.go_next = 0.0
        self.prev = None                 # rate before the last switch
        self.last_switch = None          # time the last switch completed (or the start)
        self.step_up = None              # (time, nodes present before) of the last switch up, for rollback
        self.blocked = {}                # rate -> time until which it is not tried
        self.backoff = {}                # rate -> current backoff (s)
        self.fails_in_row = {}           # (v38) mode -> trials of it failed in a row
        self.stopped = set()             # (v38) modes not tried again (STOP_AFTER_FAILS) until 'Automatic' is chosen
        self.samples = {n: collections.deque() for n in hub.nodes}   # [t, frames sent, frames got, replied, seq]
        self.dl = {n: collections.deque() for n in hub.nodes}        # (t, downlink loss the node reported)
        self.next_eval = 0.0
        self.lost_stage = 0
        self.strikes = {}                # node -> consecutive evaluations with bad links
        self.trial = None                # (v33) the step up being tried: dict, see _trial_start
        self.trial_next = None           # (prev mode, members) of an up-switch whose flowgraph is not up yet
        self.expect_back = {}            # (v33) node -> time by which it should be back after a failed trial
        self.members = None
        self.member_t = -1e9
        self.trials = collections.Counter()   # (mode, 'pass'/'fail') -> count, for the log
        self.manual = None               # (v36e) mode chosen by the user on the hub (None = automatic)
        self.manual_next = 0.0           # (v36e) next time the chosen mode is announced again (a switch not confirmed)
        self.spare_logged = {}           # (v36c) node -> time a 'not stepping down for it' line was last written
        self.left_deferred = set()       # (v36c) nodes that left during a transfer they took no part in

    # ---- helpers
    def cur_text(self):
        return mode_text(self.cur())

    def cur(self):
        return self.hub.cur_mode()

    def _rank(self, mode):
        m = as_mode(mode)
        return self.rates.index(m) if m in self.rates else -1

    def stop_text(self):
        """(v38) the lowest mode the hub no longer tries by itself, or None"""
        return mode_text(min(self.stopped, key=self._rank)) if self.stopped else None

    def _neighbour(self, step):
        c = self.cur()
        if c not in self.rates:
            return None
        i = self.rates.index(c) + step
        return self.rates[i] if 0 <= i < len(self.rates) else None

    def set_manual(self, mode, t):
        """(v36e) the user chose a mode on the hub (None = automatic again).  A chosen mode is kept: no trials, no
        steps up or down; the nodes follow as with any switch."""
        hub = self.hub
        if mode is None:
            self.manual = None
            self.next_eval = t + RATE_EVAL_S
            self.last_switch = t                        # judge the links afresh before stepping up
            again = sorted(self.stopped, key=self._rank)
            for m in again:                             # (v38) 'Automatic' lets the hub try stopped modes again
                self.blocked.pop(m, None)
                self.backoff.pop(m, None)
            self.stopped.clear()
            self.fails_in_row.clear()
            log.warning("RATE-MANUAL automatic rate again (now %s)%s", self.cur_text(),
                        " - %s may be tried again" % ", ".join(mode_text(m) for m in again) if again else "")
            hub.sys("<span style='color:blue;'><i>[Rate] Automatic: the hub chooses the rate again (now %s)%s.</i></span>"
                    % (self.cur_text(), "; it may try %s again" % ", ".join(mode_text(m) for m in again)
                       if again else ""))
            return
        mode = as_mode(mode)
        if mode not in self.rates:
            hub.sys("<i>[Rate] %s is not in this network's --rates list.</i>" % mode_text(mode))
            return
        self.manual_prev = self.cur() if self.cur() != mode else getattr(self, 'manual_prev', None)
        self.manual_members = {p.id for p in hub.nodes.values() if p.present}
        self.manual_missing_said = False
        self.manual = mode
        self.manual_next = 0.0
        if self.trial is not None:
            log.warning("RATE-TRIAL %s: ended - the user chose %s", mode_text(self.trial['mode']), mode_text(mode))
        self.trial = None
        self.trial_next = None
        self.step_up = None
        self.blocked.pop(mode, None)
        log.warning("RATE-MANUAL the user chose %s (now %s)", mode_text(mode), self.cur_text())
        hub.sys("<span style='color:blue;'><i>[Rate] %s chosen: the network %s and stays there (no automatic changes) "
                "until another rate or 'Automatic' is chosen.</i></span>"
                % (mode_text(mode), "is already there" if self.cur() == mode else "switches to it"))

    def _manual_watch(self, t):
        """(v37) a mode set by hand: report the nodes that do not follow it; if no node at all is heard there for
        MANUAL_FALLBACK_S after the switch (while nodes were present before it), go back to the mode before it"""
        hub = self.hub
        if self.cur() != self.manual or self.last_switch is None:
            return
        before = getattr(self, 'manual_members', None) or set()
        heard = [n for n in before if hub.nodes[n].last_heard >= self.last_switch]
        missing = [n for n in before if n not in heard and not hub.nodes[n].present]
        since = t - self.last_switch
        if before and not heard and since > MANUAL_FALLBACK_S and self.manual_prev is not None and \
                self.manual_prev != self.manual and self.manual_prev in self.rates:
            back, failed = self.manual_prev, self.manual
            log.warning("RATE-MANUAL no node heard at %s for %.0f s after the switch - back to %s",
                        mode_text(failed), since, mode_text(back))
            hub.sys("<span style='color:orange;'><i>[Rate] No node could follow to %s (none heard for %.0f s) - back to "
                    "%s. Choose another mode or 'Automatic'.</i></span>" % (mode_text(failed), since, mode_text(back)))
            self.manual = back
            self.manual_prev = None
            self.manual_next = 0.0
            self._block(failed, t, "no node followed it (set by hand)", first=60.0, cap=600.0)
            return
        if missing and since > MANUAL_FALLBACK_S and not getattr(self, 'manual_missing_said', False):
            self.manual_missing_said = True
            log.warning("RATE-MANUAL %s: %s not heard since the switch (%.0f s)", mode_text(self.manual),
                        ",".join(node_name(n) for n in missing), since)
            hub.sys("<span style='color:orange;'><i>[Rate] %s has not been heard at %s for %.0f s - it may not work at "
                    "this mode (it looks for the hub at every mode). Choose a lower mode or 'Automatic' if it does not "
                    "come back.</i></span>" % (", ".join("Node " + node_name(n) for n in missing), mode_text(self.manual),
                                               since))

    def note_left(self, left, t):
        """(v37) members that went offline: waited for at the lowest mode (automatic) for LOST_WAIT_S"""
        lost = getattr(self, 'lost_at', None)
        if lost is None:
            lost = self.lost_at = {}
        for n in left:
            lost[n] = t

    def waiting_for(self, t):
        """(v37) recently lost members not back yet: [(node, seconds ago)]"""
        lost = getattr(self, 'lost_at', None) or {}
        out = []
        for n, ts in list(lost.items()):
            if self.hub.nodes[n].present or t - ts > LOST_WAIT_S:
                del lost[n]
            else:
                out.append((n, t - ts))
        return out

    def busy_nodes(self, t):
        """(v36c) the nodes taking part in a bulk transfer now (source, destination or receiver of an image, file or
        audio clip the hub sends, forwards or receives); None when no bulk transfer runs"""
        hub = self.hub
        ids = set()
        try:
            for s in list(hub.tx.values()):
                if s.state == 'DONE' or PRIO_NAMES[prio_of(s.sid)] not in BUSY_KINDS or \
                        t - s.last_activity > BUSY_STALE_S:
                    continue
                ids.update((s.src, s.dest))
                ids.update(s.rx)
                if s.dest == 0:
                    ids.update(hub.nodes)
            for rs in list(hub.rx.values()):
                if PRIO_NAMES[prio_of(rs.sid)] not in BUSY_KINDS or rs.complete() or t - rs.last > BUSY_STALE_S:
                    continue
                ids.update((rs.src, rs.dest, rs.hop))
                if rs.dest == 0:
                    ids.update(hub.nodes)
        except Exception:
            log.exception("RATE busy_nodes")          # never let this stop the rate control: judge every node
            return None
        ids = {n for n in ids if n in hub.nodes}
        if ids:
            self.busy_t, self.busy_ids = t, ids
        elif t - getattr(self, 'busy_t', -1e9) < BUSY_HOLD_S:
            ids = set(getattr(self, 'busy_ids', ()))
        return ids or None

    def _block(self, rate, t, why, first=RATE_BACKOFF_S, cap=3600.0):
        b = min(cap, max(first, self.backoff.get(rate, first / 2) * 2))
        self.backoff[rate] = b
        self.blocked[rate] = t + b
        log.warning("RATE: %s blocked for %.0f s (%s)", mode_text(rate), b, why)

    def _units(self):
        """(v38 protocol 8) the current mode's radio packet in 72-byte frames (3 at the packed QPSK modes)"""
        ph = self.hub.phy
        return (ph.pkt_len + 12) / 72.0 if getattr(ph, 'packed', False) else 1.0

    def eq_loss(self, share):
        """(v38 protocol 8) the loss limits are per 72-byte frame.  At the packed modes chunks are lost a 216-byte
        packet at a time, which bit errors hit three times as often: a measured share becomes the loss of a 72-byte
        frame at the same bit error rate."""
        u = self._units()
        if share is None or u == 1.0:
            return share
        return 1.0 - (1.0 - min(1.0, max(0.0, share))) ** (1.0 / u)

    def loss_bounds(self, a):
        """Wilson interval of a node's uplink loss per 72-byte frame.  (v38 protocol 8) At the packed modes the
        chunks of one packet are lost together: the evidence is counted in packets."""
        if self._units() == 1.0:
            return wilson(a['lost'], a['sent'])
        lo, hi = wilson(a['lost'] / float(CHUNKS_PER_ITEM), a['sent'] / float(CHUNKS_PER_ITEM))
        return self.eq_loss(lo), self.eq_loss(hi)

    def stats(self, nid, t, win):
        sent = got = polls = replied = 0
        for (ts, s_, g, r, _q) in self.samples[nid]:
            if 0.5 < t - ts <= win:            # (a reply younger than 0.5 s may still miss its second END copy)
                sent += s_
                got += g
                if r is not None:
                    polls += 1
                    replied += 1 if r else 0
        # downlink: the node's latest report (it covers its last 30 s), and the worst report in the window; reports
        # from the first 30 s after a switch still count polls from before it, so they are left out
        reps = [(ts, v) for (ts, v) in self.dl.get(nid, ()) if t - ts <= win and
                (self.last_switch is None or ts > self.last_switch + 10.0)]   # (v33b: 30 s; nodes clear at a switch)
        return {'sent': sent, 'got': got, 'lost': max(0, sent - got),
                'ul': self.eq_loss((1.0 - min(got, sent) / float(sent)) if sent else None),
                'dl': reps[-1][1] if reps else None, 'dl_max': max(v for _ts, v in reps) if reps else None,
                'polls': polls, 'reply': (replied / float(polls)) if polls else None}

    # ---- inputs from the hub
    def slot_result(self, nid, t, replied, sent=0, got=0, seq=None):
        """one poll of node nid: did it reply, and how many of the frames it sent before its END (+ the END
        copies) arrived.  The second END copy usually arrives after this (end_copy adds it to the same entry,
        so a statistics window never splits one reply)."""
        dq = self.samples[nid]
        dq.append([t, sent, got, replied, seq])
        while dq and t - dq[0][0] > RATE_UP_MAX_WIN_S + 10:
            dq.popleft()
        tr = self.trial
        if tr is not None and nid in tr['members']:
            st = tr['st'][nid]
            if replied:
                st['polls'] += 1
                st['replies'] += 1
                st['run'] = 0
                st['heard'] = True
            elif t - tr['t0'] >= TRIAL_SETTLE_S:
                st['polls'] += 1
                st['run'] += 1
                st['run_max'] = max(st['run_max'], st['run'])

    def end_copy(self, nid, seq, t):
        for e in reversed(self.samples[nid]):
            if e[4] == seq:
                if e[1] and e[2] < e[1]:
                    e[2] += 1
                return
            if t - e[0] > 5.0:
                return

    def on_end_fields(self, nid, ack_code, dl_code, t):
        if dl_code != DL_UNKNOWN:
            dq = self.dl.setdefault(nid, collections.deque())
            dq.append((t, dl_from_bucket(dl_code)))
            while dq and t - dq[0][0] > RATE_UP_MAX_WIN_S + 10:
                dq.popleft()
        if self.state == 'announce' and ack_code and ack_code == mode_code(self.target) + 1:
            if nid not in self.acks:
                log.info("RATE: %s confirmed the switch to %s", node_name(nid), mode_text(self.target))
            self.acks.add(nid)

    def poll_fields(self, t):
        """POLL bytes 40..43: current rate code + 1, target code + 1, phase (1 announce, 2 go), countdown (0.1 s)."""
        cc = (mode_code(self.cur()) or 0) + 1
        if self.manual is not None:
            cc |= 0x80                       # (v37) the mode is set by hand: the nodes do not treat a switch as a trial
        if self.state == 'announce':
            return bytes([cc, mode_code(self.target) + 1, 1, 0])
        if self.state == 'go':
            cd = max(0, int(round((self.go_t + GO_DELAY_S - t) / 0.1)))
            return bytes([cc, mode_code(self.target) + 1, 2, min(255, cd)])
        if self.trial is not None:
            # (v33) phase 3: "this mode is on trial, the old one is <target>" (seconds left in the last byte)
            left = max(0, int(self.trial['t0'] + self.trial['dur'] - t))
            return bytes([cc, mode_code(self.trial['prev']) + 1, 3, min(255, left)])
        return bytes([cc, 0, 0, 0])

    def holds_uplink(self, t):
        return self.state == 'go'

    # ---- decisions
    def _announce(self, rate, t, why):
        self.state, self.target, self.reason = 'announce', rate, why
        self.ann_t, self.extended, self.acks = t, False, set()
        log.warning("RATE-ANNOUNCE %s -> %s: %s", mode_text(self.cur()), mode_text(rate), why)
        self.hub.sys("<span style='color:blue;'><i>[Rate] Switching the network to %s (%s) - waiting for every "
                     "node to confirm...</i></span>" % (mode_text(rate), why))

    def _go(self, t):
        self.state = 'go'
        self.go_t = t
        self.go_sent = 0
        self.go_next = t
        log.warning("RATE-GO %s: confirmed by %s", mode_text(self.target),
                    ",".join(node_name(n) for n in sorted(self.acks)) or
                    ("nobody (no node present)" if self.reason.find("trial") < 0 else "- (back after a failed trial)"))

    def check(self, t):
        hub = self.hub
        if self.last_switch is None:
            self.last_switch = t
        if hub.switching is not None or getattr(hub, 'role_move', None) is not None:
            return
        ah = getattr(hub, 'ah', None)
        if ah is not None and ah.holds(t):
            return                                   # (v35) a station takes a listening turn: no rate change now
        if self.state == 'announce':
            present = {p.id for p in hub.nodes.values() if p.present}
            if present <= self.acks and t - self.ann_t >= ANNOUNCE_S:
                self._go(t)
            elif t - self.ann_t > ANNOUNCE_MAX_S and self.manual is not None and self.target == self.manual:
                # (v37) a mode chosen by hand goes ahead: a node that did not confirm follows when it stops hearing
                # the hub (its 'go' missed, or its search finds the hub there)
                log.warning("RATE-MANUAL going to %s without confirmation from %s", mode_text(self.target),
                            ",".join(node_name(n) for n in sorted(present - self.acks)))
                self._go(t)
            elif t - self.ann_t > ANNOUNCE_MAX_S and mode_speed(self.target) < mode_speed(self.cur()):
                # stepping DOWN goes ahead anyway: a node that did not confirm (it may be the very node with the bad
                # link) follows when it stops hearing the hub ('go' missed, or its scan)
                log.warning("RATE: going down to %s without confirmation from %s", mode_text(self.target),
                            ",".join(node_name(n) for n in sorted(present - self.acks)))
                self._go(t)
            elif t - self.ann_t > ANNOUNCE_MAX_S:
                missing = sorted(present - self.acks)
                self.state = 'steady'
                log.warning("RATE-CANCEL %s: no confirmation from %s", mode_text(self.target),
                            ",".join(node_name(n) for n in missing))
                hub.sys("<span style='color:orange;'><i>[Rate] Switch to %s cancelled: %s did not confirm "
                        "(not started with --adaptive-rate, or does not hear the hub well).</i></span>"
                        % (mode_text(self.target), ", ".join("Node " + node_name(n) for n in missing)))
                self._block(self.target, t, "not confirmed by %s" % ",".join(node_name(n) for n in missing),
                            first=CANCEL_BACKOFF_S)
                self.next_eval = t + RATE_EVAL_S
            return
        if self.state == 'go':
            if self.go_sent < GO_COPIES:
                if t >= self.go_next:
                    hub._send_go(t)
                    self.go_sent += 1
                    self.go_next = t + GO_GAP_S
            elif t >= self.go_t + GO_DELAY_S:
                self.state = 'steady'
                self.prev = self.cur()
                up = mode_speed(self.target) > mode_speed(self.prev)
                members = {p.id for p in hub.nodes.values() if p.present}
                self.step_up = (t, members) if up else None
                self.trial = None
                self.trial_next = (self.prev, members) if up and self.manual is None else None   # (v33)
                hub._apply_rate(self.target, t, self.reason)
            return
        if self.manual is not None:
            # (v36e) the user's choice: switch to it (again, if a switch was not confirmed), nothing automatic
            self.trial = None
            self.trial_next = None
            if self.state == 'steady' and self.cur() != self.manual and t >= self.manual_next:
                self.manual_next = t + 20.0
                self._announce(self.manual, t, "chosen on the hub")
                return
            self._manual_watch(t)
            return
        if self.trial is not None:
            self._trial_check(t)
            return
        # steady: after a switch, nobody heard at all -> back to the previous rate, then the lowest
        heard = max([p.last_heard for p in hub.nodes.values()] + [-1e9])
        if heard >= self.last_switch:
            self.lost_stage = 0
        elif self.prev is not None and self.lost_stage < 2:
            if t - self.last_switch > HUB_LOST_S:
                back = self.prev if self.lost_stage == 0 else self.rates[0]
                if t < self.blocked.get(back, 0.0):
                    back = self.rates[0]             # (v33) never back into a mode that just failed (a trial)
                failed = self.cur()
                self.lost_stage += 1
                if back != failed:
                    self._block(failed, t, "no node heard after the switch")
                    self.prev = failed
                    self.step_up = None
                    hub._apply_rate(back, t, "no node was heard at %s" % mode_text(failed))
                return
        if t < self.next_eval:
            return
        self.next_eval = t + RATE_EVAL_S
        present = [p for p in hub.nodes.values() if p.present]
        # (v32b) a node joined or left: the statistics of the remaining nodes say nothing about it - no step up
        # for a while (2026-10-15: B dropped out and the hub stepped up 2 s later on A's links alone)
        left = self._track_members(t, present)
        self.note_left(left, t)                  # (v37) waited for at the lowest mode
        # (v33) nodes lost in a failed trial go back to the old mode by themselves: wait for them a little
        for nid, due in list(self.expect_back.items()):
            if hub.nodes[nid].present:
                del self.expect_back[nid]
            elif t > due:
                del self.expect_back[nid]
                if nid not in left:
                    left.append(nid)
        left = [n for n in left if n not in self.expect_back]
        # (v36c) a node that left while others were busy with a bulk transfer is handled once the transfer ends
        busy = self.busy_nodes(t)
        deferred = getattr(self, 'left_deferred', set())
        if deferred and busy is None:
            left += [n for n in sorted(deferred) if n not in left and not hub.nodes[n].present]
            self.left_deferred = set()
        if left and busy is not None and not (set(left) & busy):
            self.left_deferred = deferred | set(left)
            log.warning("RATE-SPARE Node %s went offline at %s, but it takes no part in the transfer running now "
                        "(%s): the network stays at %s until the transfer ends", ",".join(node_name(n) for n in left),
                        mode_text(self.cur()), ",".join(node_name(n) for n in sorted(busy)), mode_text(self.cur()))
            left = []
        # (v32c) a node went offline above the lowest mode: the whole network goes back to the lowest mode at
        # once (the lost node looks for the hub there first) and climbs again with the nodes still present;
        # the mode the node was lost at is blocked for a while so a marginal mode is not retried at once
        if left and self.cur() != self.rates[0]:
            failed = self.cur()
            names = ",".join(node_name(n) for n in left)
            self._block(failed, t, "Node %s lost at %s" % (names, mode_text(failed)),
                        first=mode_limits(failed)['lost_block'], cap=mode_limits(failed)['block_max'])
            self.step_up = None
            self.nobody_since = None
            self._announce(self.rates[0], t, "Node %s went offline at %s - back to %s so it can rejoin"
                           % (names, mode_text(failed), mode_text(self.rates[0])))
            return
        if not present:
            # (v32b) nobody left.  2026-10-15: A was lost 27 s after a step up; this check used to return here,
            # before the rollback below, and the hub stayed in the new mode talking to nobody
            if getattr(self, 'nobody_since', None) is None:
                self.nobody_since = t
            if self.step_up is not None and t - self.step_up[0] < ROLLBACK_S + SWITCH_GRACE_S and self.prev is not None:
                failed = self.cur()
                self._block(failed, t, "every node lost after switching up")
                self.step_up = None
                self._announce(self.prev, t, "every node was lost at %s" % mode_text(failed))
            elif t - self.nobody_since > NOBODY_BACK_S and self.cur() != self.rates[0]:
                self.step_up = None
                self._announce(self.rates[0], t, "no node heard for %.0f s" % (t - self.nobody_since))
                self.nobody_since = t
            return
        self.nobody_since = None
        st = {p.id: self.stats(p.id, t, RATE_DOWN_WIN_S) for p in present}
        if self.last_switch is not None and t - self.last_switch >= RATE_DOWN_WIN_S / 2:
            # (v38) each node's recent loss at this mode: the step-down rule asks whether a slower mode helped it
            la = getattr(self, 'loss_at', None)
            if la is None:
                la = self.loss_at = {}
            for p in present:
                if st[p.id]['ul'] is not None and st[p.id]['sent'] >= RATE_UP_MIN_FRAMES:
                    la[(self.cur(), p.id)] = st[p.id]['ul']
        lines = []
        for p in present:
            a = st[p.id]
            lines.append("%s ul %s (%d fr) dl %s reply %s" % (
                node_name(p.id), "-" if a['ul'] is None else "%.1f%%" % (100 * a['ul']), a['sent'],
                "-" if a['dl'] is None else ">10%" if a['dl'] > 1.0 else "<=%.1f%%" % (100 * a['dl']),
                "-" if a['reply'] is None else "%d%%" % (100 * a['reply'])))
            if hub.pilot is not None:                    # (v36) the SNR next to the loss: the calibration data
                up, dl = hub.pilot_link(p.id, t)
                lines[-1] += " snr up %s dn %s" % ("-" if up is None else "%.1f (n %d, crc fail %.0f%%)" % (
                    up['best'], up['n'], 100 * up['fer']), "-" if dl is None else "%.1f" % dl[0])
        log.info("RATE-STATS %s (last %.0f s): %s", hub.phy.rate_text(), RATE_DOWN_WIN_S, " | ".join(lines))
        # rollback right after a step up: a node got lost, or the links are bad
        if self.step_up is not None and t - self.step_up[0] < ROLLBACK_S + SWITCH_GRACE_S:
            lost = [n for n in self.step_up[1] if not hub.nodes[n].present]
            if busy is not None and any(n not in busy for n in lost):
                # (v36c) a node outside the transfer running now: handled when the transfer ends (as above)
                spare = [n for n in lost if n not in busy]
                if not set(spare) <= self.left_deferred:
                    log.warning("RATE-SPARE Node %s lost after the step up to %s, but it takes no part in the transfer "
                                "running now (%s): the network stays until the transfer ends",
                                ",".join(node_name(n) for n in spare), mode_text(self.cur()),
                                ",".join(node_name(n) for n in sorted(busy)))
                self.left_deferred |= set(spare)
                lost = [n for n in lost if n in busy]
            if lost and self.prev is not None:
                failed = self.cur()
                self._block(failed, t, "lost %s after switching up" % ",".join(node_name(n) for n in lost))
                self.step_up = None
                self._announce(self.prev, t, "Node %s was lost at %s" % (", ".join(node_name(n) for n in lost),
                                                                       mode_text(failed)))
                return
        bad, said = [], []
        lim = mode_limits(self.cur())            # (v33b) BPSK tolerant (ARQ repairs), QPSK strict
        for p in present:
            a = st[p.id]
            n = node_name(p.id)
            hard = a['reply'] is not None and a['polls'] >= 8 and a['reply'] < 0.5
            reasons = []
            # (v33b) only on clear evidence (lower confidence bound above the limit): 20 s at 12 % loss shows 21 %
            # now and then by chance, and that must not move the network down
            if a['ul'] is not None and a['sent'] >= 20 and a['lost'] >= 3 and \
                    self.loss_bounds(a)[0] > lim['down_loss']:
                below = (getattr(self, 'loss_at', None) or {}).get((self._neighbour(-1), p.id))
                if RATE_POLICY == 'careful' or below is None or a['ul'] > below + TRIAL_RISE or \
                        self.loss_bounds(a)[0] > DOWN_LOSS_ANYWAY:
                    reasons.append("Node %s lost %.0f%% of its frames" % (n, 100 * a['ul']))
                elif t - self.spare_logged.get(('loss', p.id), -1e9) >= 60.0:
                    self.spare_logged[('loss', p.id)] = t
                    log.info("RATE-KEEP Node %s loses %.0f%% of its frames at %s, but lost %.0f%% at %s too: a "
                             "slower mode would not help", n, 100 * a['ul'], self.cur_text(), 100 * below,
                             mode_text(self._neighbour(-1)))
            if a['dl'] is not None and a['dl'] > lim['down_dl']:
                reasons.append("Node %s missed more than %.0f%% of the polls" % (n, 100 * lim['down_dl']))
            if a['reply'] is not None and a['polls'] >= 8 and \
                    wilson(int(round(a['polls'] * (1 - a['reply']))), a['polls'])[0] > 1 - lim['down_reply']:
                reasons.append("Node %s answered %.0f%% of its polls" % (n, 100 * a['reply']))
            # one bad evaluation can be a fluke (a burst of interference): two in a row, unless replies are lost
            self.strikes[p.id] = self.strikes.get(p.id, 0) + 1 if (reasons or hard) else 0
            if hard or self.strikes[p.id] >= 2:
                if busy is not None and p.id not in busy:
                    # (v36c) its weak link does not slow down the transfer of the others: the node stays online,
                    # and is judged again when the transfer ends (its strikes are kept)
                    if t - self.spare_logged.get(p.id, -1e9) >= 30.0:
                        self.spare_logged[p.id] = t
                        log.warning("RATE-SPARE %s: not stepping down for Node %s (%s) - it takes no part in the "
                                    "transfer running now (%s)", mode_text(self.cur()), n,
                                    "; ".join(reasons) or "answered %.0f%% of its polls" % (100 * a['reply']),
                                    ",".join(node_name(x) for x in sorted(busy)))
                        hub.sys("<span style='color:gray;'><i>[Rate] Node %s's link is weak at %s, but it takes no "
                                "part in the transfer now - the network stays at %s and decides when the transfer "
                                "ends.</i></span>" % (n, mode_text(self.cur()), mode_text(self.cur())))
                    continue
                bad.append(p.id)
                said += reasons or ["Node %s answered %.0f%% of its polls" % (n, 100 * a['reply'])]
        lower = self._neighbour(-1)
        if bad and lower is not None:
            failed = self.cur()
            # (v33b) always a short block (BPSK 1 min, doubling): the network does not climb straight back into
            # the mode it just had to leave, but tries it again soon - links change during a demonstration
            self._block(failed, t, "too much loss: %s" % "; ".join(said), first=lim['down_block'], cap=lim['block_max'])
            self.step_up = None
            self._announce(lower, t, "; ".join(said))
            return
        ah = getattr(hub, 'ah', None)
        if (ah is not None and ah.round is not None) or getattr(hub, 'move_wish', None) is not None or \
                t - getattr(hub, 'move_hold', -1e9) < 10.0:
            return                    # (v35) link measurements / a role move under way: no step up (a step down still is)
        higher = self._neighbour(+1)
        if higher is None or t < self.blocked.get(higher, 0.0) or t - self.last_switch < max(RATE_HOLD_S, RATE_UP_WIN_S):
            return
        why = []
        # (v33) QPSK is the last resort: stepping up into it needs nearly perfect links at the current mode
        up_reply = mode_limits(higher)['up_reply']      # (v36d) into BPSK 90 % / 5 %, into QPSK 90 % / 3 %
        up_loss = mode_limits(higher)['up_loss']
        up_dl = mode_limits(higher)['up_dl']            # (v36d) nodes report in steps: <=5 %, <=10 %, >10 %
        # (v36d) a link whose pilot SNR is far above what the next mode needs does not have to wait for traffic.
        # (Tried and dropped the same day: judging reply/loss by confidence bounds instead of the measured share -
        # netsim v33_dynamic: it then tried 768k with B at 12 % loss, B collapsed there and was offline for 79 s.)
        if t - getattr(self, 'member_t', -1e9) < RATE_UP_WIN_S:
            why.append("a node joined or left %.0f s ago (waiting %.0f s)" % (t - self.member_t, RATE_UP_WIN_S))
        for n, ago in self.waiting_for(t):
            # (v37) a lost node searches every mode for the hub: stay where it will find the hub for a while
            why.append("waiting for Node %s to come back (lost %.0f s ago; up to %.0f s)" % (node_name(n), ago,
                                                                                       LOST_WAIT_S))
        clean = []
        fast = RATE_POLICY != 'careful'
        before = {}
        for p in present:
            for win in (RATE_UP_WIN_S, 2 * RATE_UP_WIN_S, RATE_UP_MAX_WIN_S):
                a = self.stats(p.id, t, win)          # (v32c) 30 s when there is traffic, longer when idle
                if a['sent'] >= RATE_UP_MIN_FRAMES:
                    break
            n = node_name(p.id)
            before[p.id] = a['ul'] if a['sent'] >= RATE_UP_MIN_FRAMES else None
            # (v38 fast) the trial measures the loss at the new mode: no traffic and no downlink report are needed
            # before it - an idle network climbs as long as every node answers its polls
            strong = fast or (hub.pilot is not None and hub.pilot_strong(p.id, higher, t))
            if a['reply'] is None or a['reply'] < up_reply:
                why.append("Node %s answered %s of its polls (needs %d%%)" % (
                    n, "-" if a['reply'] is None else "%d%%" % (100 * a['reply']), 100 * up_reply))
            if (a['ul'] is None or a['sent'] < RATE_UP_MIN_FRAMES) and not strong:
                why.append("too little traffic from Node %s to judge (%d frames, needs %d - keep chatting)" % (
                    n, a['sent'], RATE_UP_MIN_FRAMES))
            elif a['ul'] is not None and a['ul'] > up_loss and a['lost'] >= 2:
                why.append("Node %s -> hub loses %.1f%% of frames (needs <= %.0f%%)" % (n, 100 * a['ul'], 100 * up_loss))
            else:
                # (v33b) and over the time at this mode (up to 1 min): a lossy link checked every 5 s looks
                # clean over 20 s now and then by chance - that alone must not start a step up
                w = self.stats(p.id, t, min(RATE_UP_STAY_S, t - self.last_switch))
                if w['ul'] is not None and w['lost'] >= 2 and w['ul'] > up_loss:
                    why.append("Node %s -> hub lost %.1f%% of %d frames since the last switch (needs <= %.0f%%)"
                               % (n, 100 * w['ul'], w['sent'], 100 * up_loss))
            if a['dl'] is None:
                if not strong:
                    why.append("no downlink report from Node %s yet" % n)
            elif a['dl'] > up_dl:
                why.append("hub -> Node %s lost %s of polls (needs <= %.0f%%)" % (n, dl_text(a['dl']), 100 * up_dl))
            if a['reply'] is not None and a['ul'] is not None:
                clean.append("%s %d%% of polls answered, %.1f%% of frames lost" % (n, round(100 * a['reply']), 100 * a['ul']))
        gate = hub.pilot_gate(higher, t) if hub.pilot is not None and hub.phy.pilot_gate else []   # (v36)
        why += gate
        if why:
            # (2026-10-13) say why the network stays where it is (log every 30 s, chat at most every 5 min)
            text = "Staying at %s, not going up to %s: %s." % (self.cur_text(), mode_text(higher), "; ".join(why))
            if t - getattr(self, 'hold_logged', -1e9) >= 30.0:
                self.hold_logged = t
                log.info("RATE-HOLD %s", text)
            # (v36) the first time the SNR holds a mode back it is said at once, whatever was said before
            if t - getattr(self, 'hold_said', -1e9) >= 300.0 or \
                    (gate and t - getattr(self, 'hold_said_snr', -1e9) >= 300.0):
                self.hold_said = t
                if gate:
                    self.hold_said_snr = t
                hub.sys("<span style='color:gray;'><i>[Rate] %s</i></span>" % text)
            return
        self.up_before = before                       # (v38) the trial compares each node's loss with this
        self._announce(higher, t, "every link clean: %s" % "; ".join(clean) if not fast else
                       "every node answers its polls: %s" % ("; ".join(clean) or "no traffic to judge the loss by"))

    def switched(self, t):
        """the hub's flowgraph runs at the new rate"""
        self.last_switch = t
        self.strikes = {}
        for dq in self.samples.values():
            dq.clear()
        for dq in self.dl.values():
            dq.clear()
        if self.step_up is not None:
            self.step_up = (t, self.step_up[1])
        self.next_eval = t + RATE_EVAL_S
        if self.trial_next is not None:
            prev, members = self.trial_next
            self.trial_next = None
            self._trial_start(t, prev, members)

    # ---- (v33) trial of a step up
    def _track_members(self, t, present):
        """the set of present nodes; returns the nodes that left since the last call"""
        ids = frozenset(p.id for p in present)
        old = self.members
        if ids == old:
            return []
        if old is not None:
            self.member_t = t
        self.members = ids
        return sorted(old - ids) if old is not None else []

    def _trial_start(self, t, prev, members):
        mode = self.cur()
        lim = mode_limits(mode)
        loss = lim['trial_loss']
        fast = RATE_POLICY != 'careful'
        if (fast or as_mode(mode)[1] == 1) and mode_speed(mode) > mode_speed(prev):
            # (v33b) BPSK (v38 fast: every mode): it must also deliver GOODPUT_GAIN times what the old mode could
            loss = max(0.0, min(loss, 1.0 - GOODPUT_GAIN * mode_speed(prev) / float(mode_speed(mode))))
        loss_n = {}
        if fast:
            # (v38) per node: no more than TRIAL_RISE above its loss before the step (the SNR cliff)
            before = getattr(self, 'up_before', None) or {}
            for n in members:
                b = before.get(n)
                loss_n[n] = min(loss, max(TRIAL_RISE_FLOOR, (b or 0.0) + TRIAL_RISE))
        self.trial = {'t0': t, 'prev': prev, 'mode': mode, 'members': set(members), 'dur': lim['trial_s'],
                      'lim': lim, 'loss': loss, 'loss_n': loss_n, 'extended': False,
                      'st': {n: {'polls': 0, 'replies': 0, 'run': 0, 'run_max': 0, 'heard': False} for n in members}}
        log.warning("RATE-TRIAL %s started (from %s; nodes %s): %.0f s, needs >= %.0f%% of polls answered and <= %s "
                    "of frames lost", mode_text(mode), mode_text(prev),
                    ",".join(node_name(n) for n in sorted(members)) or "-", lim['trial_s'], 100 * lim['trial_reply'],
                    ", ".join("%s %.0f%%" % (node_name(n), 100 * v) for n, v in sorted(loss_n.items()))
                    or "%.0f%%" % (100 * loss))
        self.hub.sys("<span style='color:blue;'><i>[Rate] Trying %s (%s): every node must answer reliably for %.0f s, "
                     "otherwise the network goes back to %s by itself.</i></span>"
                     % (mode_text(mode), self.hub.phy.describe_short(), lim['trial_s'], mode_text(prev)))

    def _trial_report(self, t):
        tr = self.trial
        out = []
        for n in sorted(tr['members']):
            st = tr['st'][n]
            a = self.stats(n, t, t - tr['t0'] + 1.0)
            out.append("%s %d/%d polls answered%s%s" % (
                node_name(n), st['replies'], st['polls'],
                "" if a['ul'] is None else ", %.1f%% of %d frames lost" % (100 * a['ul'], a['sent']),
                ", max %d missed in a row" % st['run_max'] if st['run_max'] else ""))
            if self.hub.pilot is not None:               # (v36) the SNR of the trial's mode next to its loss
                up, dl = self.hub.pilot_link(n, t)
                if up is not None or dl is not None:
                    out[-1] += ", SNR up %s / down %s dB" % ("-" if up is None else "%.1f" % up['best'],
                                                             "-" if dl is None else "%.1f" % dl[0])
        return "; ".join(out) or "no nodes"

    def _trial_dl(self, nid, t):
        """the worst downlink report of a node that covers only the trial (the node clears its count at a switch)"""
        tr = self.trial
        reps = [v for (ts, v) in self.dl.get(nid, ()) if ts >= tr['t0'] + 10.0]
        return max(reps) if reps else None

    def _trial_check(self, t):
        tr = self.trial
        el = t - tr['t0']
        lim, loss_lim, dur = tr['lim'], tr['loss'], tr['dur']
        mem = sorted(tr['members'])
        # ---- clear failures: at once
        if mem and el > TRIAL_NOBODY_S and not any(tr['st'][n]['heard'] for n in mem) and \
                all(tr['st'][n]['polls'] >= 1 for n in mem):
            return self._trial_fail(t, "no node answered at %s" % mode_text(tr['mode']), mem, clear=True)
        for n in mem:
            st = tr['st'][n]
            name = node_name(n)
            if not st['heard']:
                # not heard yet: it may have missed the 'go' and follow a few seconds late; polls only count once
                # they were really sent (a long file on the uplink can delay them)
                if el > TRIAL_FIRST_S and st['polls'] >= TRIAL_MISS_RUN:
                    return self._trial_fail(t, "Node %s did not answer any of %d polls in %.0f s"
                                            % (name, st['polls'], el), [n], clear=True)
                continue
            if st['run'] >= TRIAL_MISS_RUN:
                return self._trial_fail(t, "Node %s missed %d polls in a row" % (name, st['run']), [n], clear=True)
            if st['polls'] >= TRIAL_EARLY_POLLS and st['replies'] < TRIAL_EARLY_REPLY * st['polls']:
                return self._trial_fail(t, "Node %s answered only %d of %d polls" % (name, st['replies'], st['polls']),
                                        [], clear=True)
        if el >= dur / 2:
            # clearly bad already: twice the allowed frame loss over enough frames - no need to wait for the end
            for n in mem:
                loss_lim = tr['loss_n'].get(n, tr['loss'])
                a = self.stats(n, t, el + 1.0)
                if a['sent'] >= 30 and a['lost'] >= 3 and a['ul'] > 2 * loss_lim and self.loss_bounds(a)[0] > loss_lim:
                    return self._trial_fail(t, "Node %s -> hub lost %.0f%% of %d frames (allowed %.0f%%)"
                                            % (node_name(n), 100 * a['ul'], a['sent'], 100 * loss_lim), [], clear=True)
        if el < dur:
            return
        if el < TRIAL_MAX_S and any(tr['st'][n]['polls'] < TRIAL_MIN_POLLS for n in mem):
            return                                       # not enough polls yet to judge
        # ---- (v33b) the verdict: on statistical evidence; when it is not clear yet, the trial goes on (up to
        # TRIAL_MAX_S) instead of failing a good mode by bad luck (35 idle frames: 3 lost happens at 3 % loss)
        last = el >= TRIAL_MAX_S
        unsure = []
        max_miss = 1.0 - lim['trial_reply']
        for n in mem:
            st = tr['st'][n]
            name = node_name(n)
            if st['polls']:
                miss = st['polls'] - st['replies']
                lo, hi = wilson(miss, st['polls'])
                if lo > max_miss or (last and miss > max_miss * st['polls']):
                    return self._trial_fail(t, "Node %s answered %d of %d polls (needs %d%%)"
                                            % (name, st['replies'], st['polls'], 100 * lim['trial_reply']), [])
                if hi > max_miss:
                    unsure.append("%s polls %d/%d" % (name, st['replies'], st['polls']))
            a = self.stats(n, t, el + 1.0)
            loss_lim = tr['loss_n'].get(n, tr['loss'])
            if a['sent'] >= 20:
                lo, hi = self.loss_bounds(a)
                if a['lost'] >= 3 and (lo > loss_lim or (last and a['ul'] > loss_lim)):
                    return self._trial_fail(t, "Node %s -> hub lost %.0f%% of %d frames (allowed %.0f%%)"
                                            % (name, 100 * a['ul'], a['sent'], 100 * loss_lim), [])
                if hi > loss_lim and a['lost'] >= 1:
                    unsure.append("%s frames %d/%d lost" % (name, a['lost'], a['sent']))
            dl = self._trial_dl(n, t)
            if dl is not None and dl > lim['trial_dl']:
                return self._trial_fail(t, "hub -> Node %s lost %s of the polls (allowed %.0f%%)"
                                        % (name, "more than 10%" if dl > 1.0 else "up to %.0f%%" % (100 * dl),
                                           100 * lim['trial_dl']), [])
        if unsure and not last:
            if not tr['extended']:
                tr['extended'] = True
                log.warning("RATE-TRIAL %s: not clear yet (%s) - the trial goes on (up to %.0f s)",
                            mode_text(tr['mode']), "; ".join(unsure), TRIAL_MAX_S)
            return
        self._trial_pass(t)

    def _trial_pass(self, t):
        tr = self.trial
        rep = self._trial_report(t)
        self.trial = None
        self.trials[(tr['mode'], 'pass')] += 1
        self.backoff.pop(tr['mode'], None)               # it works: a later failure starts the backoff afresh
        self.fails_in_row.pop(tr['mode'], None)
        log.warning("RATE-TRIAL %s passed after %.0f s: %s", mode_text(tr['mode']), t - tr['t0'], rep)
        self.hub.sys("<span style='color:green;'><i>[Rate] %s confirmed after %.0f s (%s) - the network stays at %s, "
                     "%s.</i></span>" % (mode_text(tr['mode']), t - tr['t0'], rep, mode_text(tr['mode']),
                                         self.hub.phy.describe_short()))

    def _trial_fail(self, t, why, lost, clear=False):
        tr = self.trial
        rep = self._trial_report(t)
        self.trial = None
        self.step_up = None
        self.trials[(tr['mode'], 'fail')] += 1
        failed = tr['mode']
        lim = tr['lim']
        # (v33b) BPSK: a short block (1.5 min, 3 min when the mode clearly did not work; doubling, max 15 min) -
        # the links may get better; QPSK: 15 min doubling (strict)
        # (v38 fast) both modulations: 1.5 min, 3 min when a node clearly could not follow (doubling, max 15 min)
        first = lim['block'] * (2 if clear and (as_mode(failed)[1] == 1 or RATE_POLICY != 'careful') else 1)
        self._block(failed, t, "its trial failed: %s" % why, first=first, cap=lim['block_max'])
        self.fails_in_row[failed] = self.fails_in_row.get(failed, 0) + 1
        stop = RATE_POLICY != 'careful' and self.fails_in_row[failed] >= STOP_AFTER_FAILS
        if stop:
            # (v38) twice in a row: the links are not good enough for it now - stop the jumps up and back.
            # 'Automatic' in the hub's Mode menu (e.g. after moving a node) lets the hub try it again.
            self.blocked[failed] = float('inf')
            self.stopped.add(failed)
            log.warning("RATE-STOP %s failed %d times in a row: not tried again until 'Automatic' is chosen",
                        mode_text(failed), self.fails_in_row[failed])
        for n in lost:
            self.expect_back[n] = t + EXPECT_BACK_S
        for n in tr['members']:
            if not self.hub.nodes[n].present:
                self.expect_back.setdefault(n, t + EXPECT_BACK_S)
        log.warning("RATE-TRIAL %s FAILED after %.0f s: %s (%s) - back to %s", mode_text(failed), t - tr['t0'], why,
                    rep, mode_text(tr['prev']))
        wait = self.blocked[failed] - t
        if stop:
            self.hub.sys("<span style='color:orange;'><i>[Rate] %s did not hold up: %s. Back to %s now. It failed %d "
                         "times in a row, so the hub does not try it again by itself: choose 'Automatic' in the Mode "
                         "menu to let it try again (for example after moving a node), or choose a mode by hand."
                         "</i></span>" % (mode_text(failed), why, mode_text(tr['prev']), self.fails_in_row[failed]))
        else:
            self.hub.sys("<span style='color:orange;'><i>[Rate] %s did not hold up: %s. Back to %s now; %s is tried "
                         "again in %s at the earliest.</i></span>"
                         % (mode_text(failed), why, mode_text(tr['prev']), mode_text(failed),
                            "%.0f s" % wait if wait < 120 else "%.0f min" % (wait / 60.0)))
        # straight to 'go' (no announce round): every node knows the old mode from the trial polls, and a node
        # that does not hear this 'go' goes back by itself when the hub falls silent
        self.target = tr['prev']
        self.reason = "the trial of %s failed" % mode_text(failed)
        self.acks = set()
        self._go(t)

    def describe(self):
        if self.trial is not None:
            return "rate %s on trial" % self.hub.phy.rate_text()
        if self.state == 'announce':
            return "rate %s -> %s? (%d confirmed)" % (self.hub.phy.rate_text(), mode_text(self.target), len(self.acks))
        if self.state == 'go':
            return "rate switching to %s" % mode_text(self.target)
        return "rate %s adaptive" % self.hub.phy.rate_text()


class HubEngine(LinkEngine):
    is_hub = True

    def __init__(self, phy=None, emit=None, send=None, rng=None, private_key=None, term=0, rank=0, holder=HUB_ID):
        super().__init__(HUB_ID, phy, emit, send, rng, private_key)
        # (v34) failover: who runs this hub (E, or a node acting as hub), its term and rank; the nodes' RSA keys
        # (for the succession list); the succession list; a role move in progress; a redirect from a node
        self.holder = holder
        self.term = term
        self.rank = rank
        self.local_id = None             # ActingHubEngine: its own node id (messages for it are for this window)
        self.node_pubs = {}
        self.hinf_raw = None
        self.hinf = None
        self.hinf_t = -1e9
        self._hinf_wait0 = None
        self.role_move = None
        self.move_wish = None            # (v35, --auto-hub) a role move waiting for the network to reach the lowest mode
        self.redirected = None
        self._fo_t0 = None
        self._fo_said = {}
        self.seq = self.rng.randrange(0, 0xFFFF)
        self.nodes = {n: PeerState(n) for n in PERIPHERALS}
        self.slot = None
        self._last_link_check = 0.0
        self.last_slot_end = -1e9
        self.last_slot_node = None
        self.settle_hold = None          # (v38) (node, grant, info, t): the uplink is kept quiet for this node
        self.small_since_bulk = 0.0
        self.ctrl = collections.deque()
        self.node_keys = {}
        self.status_sent = {}
        self.ghost_ack = {}
        self.ag = None
        self.rc = None                  # (v27) RateControl, when adaptive
        self.last_slot_by_end = False   # (v27) the last slot ended with the node's END (not by timeout)
        self.ah = None                  # (v35) AutoHub, with --auto-hub
        self.ah_away = set()            # (v35) stations taking a listening turn: not polled, nothing sent to them
        self._rx_sid = None             # (v35) sid of the uplink session being delivered (relay receipts)
        self.expected = None            # (v37) hub --nodes A,B: the nodes that should be there (None = A-D alike)

    def wants_ctl(self):
        return self.phy.auto_gain

    def wants_levels(self):
        return self.phy.auto_gain

    def attach_ctl(self, ctl):
        self.ctl = ctl
        if self.phy.auto_gain:
            self.ag = AutoGain(self, ctl)

    def _ag_call(self, name, *args):
        """Automatic gain is optional: an error in it must never stop the polling. Three errors: switch it off."""
        ag = self.ag
        if ag is None:
            return None
        try:
            return getattr(ag, name)(*args)
        except Exception:
            log.exception("automatic gain (%s)", name)
            self._ag_errors = getattr(self, '_ag_errors', 0) + 1
            if self._ag_errors >= 3:
                try:
                    ag.disable("internal error (see the protocol log)", args[-1] if args else 0.0)
                except Exception:
                    pass
                self.ag = None
            return None

    def on_level(self, vals, t):
        self._ag_call('on_level', vals, t)

    def _ah_call(self, name, *args):
        """(v35) the automatic hub choice is optional: an error in it must never stop the polling (3 errors: off)"""
        ah = self.ah
        if ah is None:
            return None
        try:
            return getattr(ah, name)(*args)
        except Exception:
            log.exception("AUTOHUB (%s)", name)
            ah.errors += 1
            if ah.errors >= 3:
                log.error("AUTOHUB switched off after 3 internal errors (see above) - the hub stays where it is")
                self.ah = None
                self.ah_away = set()
                if self.fo is not None:
                    self.fo.auto_hub = False
            return None

    def _key_for(self, peer):
        return self.node_keys.get(peer)

    def _fresh(self, ref, s):
        return seq_newer(ref, s.round_end_ref)

    def present_nodes(self):
        return [n for n, p in self.nodes.items() if p.present]

    def _e_member(self):
        """(v35) hub E is a member of this network (only an acting hub can have that)"""
        return False

    # ------------------------------------------------------------------ app layer
    def send_user(self, dest, header, payload, t, meta=None):
        meta = self._user_meta(header, meta)
        if dest == BROADCAST:
            recv = self.present_nodes()
            if not recv:
                self.sys("<span style='color:orange;'><i>No nodes are online - broadcast not sent.</i></span>")
                if meta.get('part'):
                    self.emit('delivery', {'part': meta['part'], 'dest': dest, 'delivered': False, 'ok': [],
                                           'missed': [], 'n_ok': 0, 'n_all': 0})
                return
            s = self._create_tx(header + payload, BROADCAST, HUB_ID, recv, t, meta)
            self._announce(s, dest, header)
            return
        if dest not in self.nodes:
            return
        key = self.node_keys.get(dest)
        if key is None:
            self.pending[dest].append((header, payload, meta, t))
            self.sys("<i>[Security] %s has not authenticated yet - message queued.</i>" % node_name(dest))
            if self.nodes[dest].present:
                self._ping(dest, t)
            return
        raw = self._encrypt(key, header + payload)
        self._enc_meta(meta, dest, raw, header, payload)
        s = self._create_tx(b'ENC:' + raw, dest, HUB_ID, [dest], t, meta)
        self._announce(s, dest, header)

    def _send_internal(self, header, payload, dest, t, meta=None):
        if dest not in self.nodes:
            return None
        return self._create_tx(header + payload, dest, HUB_ID, [dest], t, dict(meta or {}, internal=True))

    def _flush_pending(self, dest, t):
        items = self.pending.pop(dest, [])
        for header, payload, meta, _t0 in items:
            self.send_user(dest, header, payload, t, meta)

    def _deliver_app(self, src, dest, blob, t):
        header, body = blob[:4], blob[4:]
        if header == b'REQ:':
            self._send_internal(b'PUB:', self.pub_der, src, t)
        elif header == b'HMEA':
            # (v35) a station's link measurements from its listening turn (plain JSON, see docs/AUTOHUB.md)
            if self.ah is not None:
                self._ah_call('on_report', src, bytes(body), t)
            else:
                log.info("AUTOHUB report from %s ignored: this hub does not run --auto-hub", station_name(src))
        elif header == b'AES:':
            # (v34) 256 bytes: the session key, encrypted with our RSA key; then (v34 nodes) the node's own public key
            try:
                key = self.private_key.decrypt(body[:256], OAEP)
                Fernet(key)
            except Exception:
                self.sys("<span style='color:red;'><i>[Security] Bad key exchange from %s.</i></span>" % node_name(src))
                return
            if len(body) > 256:
                try:
                    serialization.load_der_public_key(bytes(body[256:]))
                    self.node_pubs[src] = bytes(body[256:])
                except Exception:
                    log.warning("FAILOVER %s sent an unreadable public key", node_name(src))
            self.node_keys[src] = key
            self.sys("<span style='color:blue;'><i>[Security] Node %s Authenticated.</i></span>" % node_name(src))
            if self.__dict__.get('names'):
                self._send_names(src, t)                 # (v38) the user names, for a node that (re)joins
            self._flush_pending(src, t)
            self._retry_held(src, t)
            if self.fo is not None and self.hinf_raw:
                self._send_internal(b'HINF', self.hinf_raw, src, t)    # (v34) the succession list for it
        elif header == b'ENC:':
            self._handle_enc(src, body, t)
        elif header == b'PING':
            self._on_ping(src, body, t)
        elif header == b'NAME':
            self._on_name(src, bytes(body), t)
        else:
            self._deliver_plain(src, header, body, dest == BROADCAST, t)

    # ------------------------------------------------------------------ (v38, 27 Nov) user names
    def set_my_name(self, name, t):
        LinkEngine.set_my_name(self, name, t)
        names = self.__dict__.setdefault('names', {})
        if self.my_name:
            clash = [k for k, v in names.items() if k != HUB_ID and v.casefold() == self.my_name.casefold()]
            for k in clash:                              # the hub's own name wins (it is set at start)
                names.pop(k, None)
                self.__dict__.setdefault('names_refused', {})[k] = self.my_name
            names[HUB_ID] = self.my_name
        else:
            names.pop(HUB_ID, None)
        self._names_changed(t)

    def _on_name(self, src, raw, t):
        """a node's user name (sent after its login, so only an authenticated node can claim one)"""
        if src not in self.node_keys:
            log.info("NAME from %s ignored: not authenticated", node_name(src))
            return
        name = clean_name(raw.decode('utf-8', errors='replace'))
        names = self.__dict__.setdefault('names', {})
        refused = self.__dict__.setdefault('names_refused', {})
        refused.pop(src, None)
        if not name:
            if names.pop(src, None) is None:
                return
        elif names.get(src) == name:
            self._send_names(src, t)                     # the same name again (a new login): just confirm it
            return
        else:
            owner = [k for k, v in names.items() if k != src and v.casefold() == name.casefold()]
            if owner:
                refused[src] = name
                names.pop(src, None)
                self.sys("<span style='color:orange;'><i>[Name] Node %s asked for the name %s, which %s already "
                         "uses: it stays Node %s.</i></span>" % (node_name(src), esc_html(name),
                                                                 who_text(owner[0]), node_name(src)))
            else:
                names[src] = name
                self.sys("<span style='color:gray;'><i>[Name] Node %s is %s.</i></span>"
                         % (node_name(src), esc_html(name)))
        self._names_changed(t)

    def _names_changed(self, t):
        names = self.__dict__.setdefault('names', {})
        log.warning("NAMES %s", ", ".join("%s=%s" % (station_name(k), v) for k, v in sorted(names.items())) or "none")
        self.emit('names', dict(names))
        for nid in list(self.node_keys):
            self._send_names(nid, t)

    def _send_names(self, nid, t):
        body = json.dumps({'n': {str(k): v for k, v in self.__dict__.get('names', {}).items()},
                           'r': {str(k): v for k, v in self.__dict__.get('names_refused', {}).items()}},
                          separators=(',', ':')).encode('ascii')
        self._send_internal(b'NMS:', body, nid, t)

    def _key_is_stale(self, src):
        return src not in self.node_keys          # node still uses a key from a previous hub run

    def _drop_key(self, peer, t):
        self.node_keys.pop(peer, None)
        # (v36) only the node can start a key exchange: ask it to, or the messages queued for it would wait until it
        # happens to send something (2026-11-03 simulation: 150 s, then "could not set up a secure channel")
        self._ping(peer, t)

    def _on_tx_finished(self, s, ok, bad, t):
        meta = s.meta
        if meta.get('fwd'):
            # a forwarded key request/reply means the receiver will answer at once: poll it soon
            hdr = s.chunks.get(0, b'')[:4]
            if hdr in (b'KREQ', b'KREP'):
                for r in ok:
                    self.nodes[r].urgent += 7 if hdr == b'KREQ' else 3
                    self.nodes[r].pending += 7 if hdr == b'KREQ' else 3
            cmd = ARQ_DELIVERED if ok else ARQ_FAILED
            # (v38) + which nodes it reached (bytes 3-6): the sender of a big file sends a missed part again
            data = bytes([s.dest, len(ok), len(s.rx)]) + struct.pack(">HH", node_mask(ok), node_mask(s.rx))
            f = self._arq(cmd, meta['orig_sid'], meta['orig_src'], data)
            self.ctrl.extend([f, f])
            self.stats['fwd_ok' if ok else 'fwd_fail'] += 1
        elif meta.get('notify'):
            missed = [r for r in s.rx if r not in ok]
            if meta.get('part'):
                # (v38) a part of a big file: the app shows it and sends a missed part again
                self.emit('delivery', {'part': meta['part'], 'dest': s.dest, 'delivered': bool(ok), 'ok': list(ok),
                                       'missed': missed, 'n_ok': len(ok), 'n_all': len(s.rx)})
            if s.dest == BROADCAST:
                if meta.get('part'):
                    return
                if missed:
                    self.sys("<span style='color:orange;'><i>Broadcast delivered to %d of %d nodes - %s did not get "
                             "it</i></span>" % (len(ok), len(s.rx), names_text(missed)))
                else:
                    self.sys("<span style='color:green;'><i>✓ Broadcast delivered to %d of %d node(s)</i></span>"
                             % (len(ok), len(s.rx)))
            elif ok:
                self.sys("<span style='color:green;'><i>✓ Delivered to Node %s</i></span>" % node_name(s.dest))
            else:
                self.sys("<span style='color:red;'><i>✗ Delivery to Node %s failed</i></span>" % node_name(s.dest))

    # ------------------------------------------------------------------ receive path
    def on_rx(self, raw, t):
        try:
            magic, sid, idx, total, plen, dest, src, data = unpack_frame(raw)
        except struct.error:
            return
        if magic != MAGIC_NODE or src not in self.nodes:
            return
        if not (valid_node(dest) or dest == BROADCAST):
            return
        self.stats['rx_frames'] += 1
        if log.isEnabledFor(logging.DEBUG):
            kind = {TOTAL_MAC: 'MAC', TOTAL_ARQ: 'ARQ'}.get(total, 'DATA')
            in_slot = self.slot is not None and self.slot.node == src
            log.debug("rx %s from %s idx %d/%d %s", kind, node_name(src), idx, total,
                      ("%.3f s after poll" % (t - self.slot.start)) if in_slot else "OUTSIDE its slot")
        p = self.nodes[src]
        p.last_heard = t
        p.n['frames'] += 1
        if self.ag is not None:
            self._ag_call('on_frame', t)
        if not p.present:
            if t - p.absent_since > 20.0:
                p.recent.clear()            # it was away for a while: start its link statistics afresh
            p.present = True
            p.misses = 0
            self.sys("<i>[Network] Node %s is online.</i>" % node_name(src))
        in_reply = self.slot is not None and self.slot.node == src
        if in_reply:
            # the second END copy of this node's PREVIOUS reply can arrive just after we polled it again:
            # it is not part of this reply
            if total == TOTAL_MAC and idx == MAC_END and plen >= 5:
                in_reply = struct.unpack(">H", data[3:5])[0] == self.slot.seq
            elif t - self.slot.start < 2 * self.phy.t_unit:
                in_reply = False
        if in_reply:
            self.slot.heard = True
            if self.slot.first_rx is None:
                self.slot.first_rx = t
            self.slot.last_rx = t
            if not (total == TOTAL_MAC and idx == MAC_END):
                self.slot.frames += 1
        elif self.slot is not None and self.slot.node != src:
            # (the second END copy of the previous slot's node, arriving just after this poll, does not count)
            if not (src == self.last_slot_node and t - self.slot.start < 3 * self.phy.t_unit + 0.1):
                self.slot.foreign = True
        if (self.slot is None or self.slot.node != src) and \
                p.timeout_deadline is not None and 0 < t - p.timeout_deadline < 10.0:
            # a reply that arrived after the hub had already given up waiting for it
            late = t - p.timeout_deadline
            p.late_count += 1
            p.n['late'] += 1
            p.late_max = max(p.late_max, late)
            self.stats['late_reply'] += 1
            log.info("late reply from %s: %.3f s after the slot deadline", node_name(src), late)
            need = min(AUTO_SLACK_MAX, late + 0.25)
            if need > p.extra_slack + 0.05:
                p.extra_slack = need
                log.warning("reply window for %s widened by %.2f s (automatic)", node_name(src), need)
                self.sys("<span style='color:orange;'><i>[Network] Replies from Node %s arrived %.2f s after the hub "
                         "stopped waiting. The hub now waits %.1f s longer for %s (automatic, no restart needed)."
                         "</i></span>" % (node_name(src), late, need, node_name(src)))
        if total == TOTAL_MAC:
            if idx == MAC_END and plen >= 9:
                if sid and self.fo is not None:
                    self._on_nodeinfo(p, sid, t)     # (v34)
                self._on_end(p, data, t, plen)
        elif total == TOTAL_ARQ:
            if idx in (ARQ_ACK, ARQ_NACK, ARQ_UNKNOWN, ARQ_SNACK) and dest == HUB_ID:
                self._apply_status(sid, src, idx, plen, data, t)
            elif idx == ARQ_CANCEL and dest == HUB_ID:
                self._on_cancel(src, sid, t)
        elif 0 < total <= MAX_CHUNKS and idx < total and plen <= PAYLOAD_SIZE:
            self._on_data(sid, idx, total, plen, dest, src, data, t)

    def _on_cancel(self, src, sid, t):
        """A node cancelled its session: forget what arrived and stop forwarding it."""
        key = (src, sid)
        if key in self.cancelled:
            return                                   # second copy
        self.cancelled[key] = t
        while len(self.cancelled) > 200:
            self.cancelled.popitem(last=False)
        rs = self.rx.pop(key, None)
        self._mark_done_rx(key, t)                   # chunks still in flight are acknowledged, not forwarded
        log.info("RX-CANCEL %08x from %s (%s)", sid, node_name(src),
                 ("%d of %d chunks had arrived" % (len(rs.chunks), rs.total)) if rs else "already complete")
        for s in list(self.tx.values()):
            if s.meta.get('fwd') and s.meta.get('orig_sid') == sid and s.meta.get('orig_src') == src:
                del self.tx[s.sid]
                s.state = 'DONE'
                log.info("TX-CANCEL %08x (forward of %s's %08x)", s.sid, node_name(src), sid)
                self._send_cancel(s, t)
        if rs is not None and rs.total >= PROGRESS_MIN_CHUNKS and rs.dest in (HUB_ID, BROADCAST):
            self.sys("<span style='color:gray;'><i>✖ %s cancelled a transfer (%d%% had arrived).</i></span>"
                     % (node_name(src), 100 * len(rs.chunks) // rs.total))

    def _send_cancel(self, s, t):
        dest = BROADCAST if s.dest == BROADCAST else s.dest
        f = self._arq(ARQ_CANCEL, s.sid, dest, b"\x00\x00")
        self.ctrl.extend([f, f, f])                 # no ACK for it: three copies

    def _on_end(self, p, data, t, plen=47):
        ver, epoch, seq, pending, urgent, n = struct.unpack(">BHHHBB", data[:9])
        build = struct.unpack(">H", data[45:47])[0] if plen >= 47 else None
        if build != self.build16 and p.warned_build != build:
            p.warned_build = build
            log.warning("VERSION node %s: sdr_link.py build %s, protocol v%d - the hub: build %04x, protocol v%d",
                        node_name(p.id), "?" if build is None else "%04x" % build, ver, self.build16, PROTOCOL_VERSION)
            self.sys("<span style='color:red;'><i>[Version] Node %s runs a different version of the program than "
                     "the hub. Copy the same program folder to every PC.</i></span>" % node_name(p.id))
        p.build = build
        if ver != PROTOCOL_VERSION and not p.warned_version:
            p.warned_version = True
            log.warning("VERSION node %s runs protocol v%d (hub v%d)", node_name(p.id), ver, PROTOCOL_VERSION)
        if p.epoch is not None and epoch != p.epoch:
            self._node_restarted(p, t)
        p.epoch = epoch
        if p.last_end_seq == seq:
            if self.rc is not None:
                self.rc.end_copy(p.id, seq, t)
            return                                   # second copy
        p.last_end_seq = seq
        p.pending = pending
        p.urgent = urgent
        if self.pilot is not None and plen >= 41 and n <= LIST_MAX - 1 and data[38] == PILOT_REPORT_MARK:
            p.pilot_dl = (t, pilot_unq(data[39]), pilot_unq(data[40]))     # (v36) the node's downlink SNR
        if plen >= 47:
            p.top = data[41] - 1 if data[41] else None
            p.bulk_cls = data[42] - 1 if data[42] else None
            p.has_urgent = bool(data[43] & 1)
            if self.rc is not None:
                self.rc.on_end_fields(p.id, (data[43] >> 1) & 15, data[43] >> 5, t)
        n = min(n, LIST_MAX + 1)
        sids = struct.unpack(">%dI" % n, data[9:9 + 4 * n]) if n else ()
        for sid in sids:
            key = (p.id, sid)
            if t - self.status_sent.get(key, -1e9) < 0.5:
                continue
            self.status_sent[key] = t
            self.ctrl.extend(self._status_frames(key, sid, seq, p.id))
            # the node will have retransmissions queued as soon as it hears this: poll it soon
            rs = self.rx.get(key)
            missing = (rs.total - len(rs.chunks)) if rs is not None else (0 if key in self.done_rx else 1)
            if 0 < missing <= SMALL_QUEUE:
                p.urgent += missing
                p.pending += missing
            elif missing:
                p.pending += missing
        if self.slot is not None and self.slot.node == p.id and self.slot.seq == seq:
            if plen >= 47:
                self.slot.burst = data[44]
            p.reply_max = max(p.reply_max, t - self.slot.start)
            p.n['replies'] += 1
            log.debug("END from %s seq %d after %.3f s (grant %d)", node_name(p.id), seq, t - self.slot.start,
                      self.slot.grant)
            self._end_slot(t)

    def _node_restarted(self, p, t):
        self.sys("<i>[Network] Node %s restarted.</i>" % node_name(p.id))
        self.node_keys.pop(p.id, None)
        for s in list(self.tx.values()):       # our unfinished encrypted messages: re-encrypt after re-auth
            if s.dest == p.id and 'plain' in s.meta and not s.meta.get('fwd'):
                del self.tx[s.sid]
                self.pending[p.id].append((s.meta['plain'][0], s.meta['plain'][1], s.meta, t))
            elif s.dest == p.id and s.meta.get('internal'):
                del self.tx[s.sid]
        for key, rs in list(self.rx.items()):
            if key[0] == p.id:
                del self.rx[key]
                if rs.fwd is not None and rs.fwd.sid in self.tx:
                    self._fail_session(rs.fwd, t)
        for s in self.tx.values():
            rs = s.rx.get(p.id)
            if rs is not None and rs.open:
                rs.missing = set(range(s.total))
        p.last_end_seq = None

    def _on_data(self, sid, idx, total, plen, dest, src, data, t):
        rs, done, ghost = self._rx_data(src, sid, idx, total, plen, dest, src, data, t)
        self._rx_sid = sid
        if ghost:
            key = (src, sid)
            if t - self.ghost_ack.get(key, -1e9) > 1.0:
                self.ghost_ack[key] = t
                self.ctrl.append(self._arq(ARQ_ACK, sid, src, struct.pack(">H", REF_NONE)))
            return
        if not done:
            return
        self.ctrl.append(self._arq(ARQ_ACK, sid, src, struct.pack(">H", REF_NONE)))
        if rs.fwd is not None:
            rs.fwd.upstream_done = True
            if rs.fwd.sid in self.tx:
                self._maybe_end_round(rs.fwd, self.seq, t)
        elif self.local_id is not None and rs.dest == self.local_id:
            # (v34) for the node that runs this (acting) hub: its own window
            f = self._arq(ARQ_DELIVERED, sid, src, bytes([rs.dest, 1, 1]))
            self.ctrl.extend([f, f])
            try:
                self._deliver_local(src, rs.blob(), t)
            except Exception:
                log.exception("deliver (local)")
        elif rs.dest not in (HUB_ID, BROADCAST):
            # destination unknown / no forward possible
            f = self._arq(ARQ_FAILED, sid, src, bytes([rs.dest, 0, 1]))
            self.ctrl.extend([f, f])
        if rs.dest in (HUB_ID, BROADCAST):
            try:
                self._deliver_app(src, rs.dest, rs.blob(), t)
            except Exception:
                log.exception("deliver")
            if rs.dest == BROADCAST and rs.fwd is None:
                f = self._arq(ARQ_DELIVERED, sid, src, bytes([BROADCAST, 0, 0]))
                self.ctrl.extend([f, f])

    def _on_rx_new(self, rs, t):
        """First chunk of an uplink session: start the cut-through forward if needed."""
        if rs.dest == HUB_ID:
            return
        if rs.dest == BROADCAST:
            recv = [n for n in self.present_nodes() if n != rs.src]
        elif rs.dest in self.nodes and rs.dest != rs.src:
            recv = [rs.dest]
        else:
            return
        if not recv:
            return
        meta = {'fwd': True, 'orig_sid': rs.sid, 'orig_src': rs.src}
        fwd = TxSession(self._new_sid(prio_of(rs.sid)), rs.chunks, rs.total, rs.dest, rs.src, recv, t, False, meta)
        self._register_tx(fwd)
        rs.fwd = fwd

    # ------------------------------------------------------------------ MAC
    def _status_reqs(self, nid):
        out = []
        for s in self.tx.values():
            rs = s.rx.get(nid)
            if rs is not None and rs.open and rs.need_status:
                out.append(s)
        out.sort(key=lambda s: s.created)
        return out

    def poll_cost(self):
        """Typical uplink time consumed by one poll of a node that has nothing to send."""
        p = self.phy
        return (p.t_frame * p.lead * p.bits_per_symbol + p.t_unit * (END_COPIES + POLL_COPIES)
                + 2 * (p.tx_start_nom + p.rx_buf_s / 2 + 0.02))

    def _window(self, grant, lead=None, extra=0.0):
        p = self.phy
        lead = p.lead if lead is None else lead
        return (p.rx_lat_max + p.react_max + p.tx_start_max +
                (lead * p.bits_per_symbol + grant + END_COPIES + 1) * p.t_frame + p.pack_slack + p.rx_lat_max + p.guard
                + extra)

    def _lead_for(self, p, t):
        base = self.phy.lead
        lead = base if p.lead is None else p.lead
        if not p.present:
            # a node that dropped out - or (v37) has not been heard yet, e.g. one that starts late: its first reply
            # comes from an SDR the hub's receiver has not locked onto before (its own frequency offset)
            lead = max(lead, PROBE_LEAD)
        if self.ag is not None and self.ag.extra_lead:
            lead = min(LEAD_MAX + self.ag.extra_lead, lead + self.ag.extra_lead)   # slow gain changes
        if self.ah_away:
            lead += SNIFF_LEAD_EXTRA           # (v35) a station is listening: give it time to lock on to each reply
        return lead

    def _choose_poll(self, t):
        if self.ag is not None and self._ag_call('holds_uplink', t):
            return None, 0, t + 0.05                 # automatic-gain self-test: uplink quiet for ~1.5 s
        rm = self.role_move
        if rm is not None and not rm['ack'] and getattr(self.fo, 'auto_hub', False):
            # (v35) a role move is announced: its confirmation must arrive in time - poll the new holder first (and no
            # discovery probes of absent stations, whose long windows at a low rate would fill the few seconds)
            p = self.nodes.get(rm['to'])
            if p is not None and p.present and (self.rc is None or not self.rc.holds_uplink(t)):
                if t - p.last_poll >= 0.3:
                    return p, min(self.phy.max_grant, self.phy.frames_for(IDLE_GRANT_S)), None
                return None, 0, p.last_poll + 0.3
        if self.rc is not None and self.rc.holds_uplink(t):
            return None, 0, t + 0.02                 # (v27) rate switch in progress
        if self.ag is not None and self.last_slot_by_end and self._ag_call('active', t):
            # (v27) the previous reply's second END copy is still arriving: changing the gain now (for the next
            # node) would destroy it - wait one frame
            ready = self.last_slot_end + (END_COPIES - 1) * self.phy.t_unit + 0.01
            if t < ready:
                return None, 0, ready
        if self.ah_away:
            # (v35) a station takes a listening turn: it tells the replies apart by the quiet between them
            ready = self.last_slot_end + SNIFF_POLL_GAP_S
            if t < ready:
                return None, 0, ready
        p, grant, info = self._choose_poll_from(t)
        hold = self.settle_hold
        if hold is not None:
            self.settle_hold = None
            q = self.nodes.get(hold[0])
            if q is not None and q.present and q.settle > 0 and self.last_slot_node != q.id and t - hold[3] < 10.0:
                # (v38) the uplink was kept quiet for q: q is polled now, not a node that became due meanwhile (rt
                # test 2026-11-25: with idle nodes due every ~2 s, a node with settle 2.5 s was never polled again)
                p, grant, info = q, hold[1], hold[2]
        if p is not None and p.settle > 0 and self.last_slot_node != p.id:
            ready = self.last_slot_end + p.settle
            if t < ready:
                # it is this node's turn, but its replies need the hub's gain to recover first:
                # keep the uplink quiet until then (nobody else is polled in between)
                self.settle_hold = (p.id, grant, info, hold[3] if hold is not None and hold[0] == p.id else t)
                return None, 0, ready
        return p, grant, info

    def _choose_poll_from(self, t):
        away = self.ah_away                       # (v35) stations taking a listening turn are not polled
        present = [p for p in self.nodes.values() if p.present and p.id not in away]
        absent = [p for p in self.nodes.values() if not p.present and p.id not in away]
        tr = self.rc.trial if self.rc is not None else None
        if tr is not None and present and t - tr['t0'] < TRIAL_NO_PROBES_S:
            absent = []                           # (v38) the first seconds of a trial belong to the trial's nodes
        forced = [p for p in absent if t >= p.last_poll + self._probe_gaps(p, t)[1]]
        if forced:                       # never let a busy network stop discovering new nodes
            return min(forced, key=lambda q: q.last_poll), 0, None
        shared = self.phy.frames_for(SLOT_SHARED_S)
        idle_grant = min(self.phy.max_grant, self.phy.frames_for(IDLE_GRANT_S))
        reqs = {p.id: self._status_reqs(p.id) for p in present}
        urgent = [p for p in present if p.urgent > 0 or reqs[p.id]]
        bulk = [p for p in present if p.pending > p.urgent]

        def status_need(q):
            # status answers must fit the grant (each status frame covers >= NACK_BITS chunks)
            return sum((s.total + NACK_BITS - 1) // NACK_BITS for s in reqs[q.id][:LIST_MAX])

        def short_cls(q):
            # class of the most important short traffic: what the node reported, or our own status request
            c = [q.top] if q.top is not None else []
            c += [s.prio for s in reqs[q.id][:LIST_MAX]]
            return min(c) if c else P_TEXT

        def bulk_cls(q):
            return q.bulk_cls if q.bulk_cls is not None else P_IMAGE
        busy = set(q.id for q in urgent) | set(q.id for q in bulk)
        hot = [q for q in urgent if q.has_urgent or any(s.prio == P_URGENT for s in reqs[q.id][:LIST_MAX])]
        if hot:
            # a message the user marked urgent: before anything else
            p = min(hot, key=lambda q: q.last_poll)
            st = status_need(p)
            return p, min(self.phy.max_grant, p.urgent + st + 4, max(shared, st + 4)), None
        if busy:
            # keep idle nodes responsive while others are busy (a new chat message must not wait
            # for an image transfer to finish), but cap the overhead of these polls
            idle = [q for q in present if q.id not in busy]
            gap = max(IDLE_MAX_GAP_S, len(idle) * self.poll_cost() / IDLE_OVERHEAD)
            due = [q for q in idle if t - q.last_poll >= gap]
            budget_left = not bulk or self.small_since_bulk < SMALL_POLL_BUDGET_S
            if due and budget_left:
                return min(due, key=lambda q: q.last_poll), idle_grant, None
        if urgent and (not bulk or self.small_since_bulk < SMALL_POLL_BUDGET_S):
            # latency-sensitive traffic (chat, ACKs, key exchange, status for our downlink) first - control and
            # urgent before the rest, otherwise round-robin - with a grant just big enough for it
            p = min(urgent, key=lambda q: (min(short_cls(q), P_TEXT), q.last_poll))
            st = status_need(p)
            need = p.urgent + st + 4
            return p, min(self.phy.max_grant, need, max(shared, st + 4)), None
        if bulk:
            # long transfers take turns; a node whose best long transfer is of a more important class
            # (audio > image > file) is chosen up to a few seconds earlier and, while it is busy, gets
            # longer turns than one that only has files
            p = min(bulk, key=lambda q: q.last_poll - 2.0 * (P_FILE - max(P_TEXT, bulk_cls(q))))
            if len(bulk) == 1:
                secs = SLOT_SOLO_S
            else:
                secs = min(SLOT_SHARED_S, max(SLOT_MIN_S, ROUND_TARGET_S / len(bulk) - self.poll_cost()))
                if bulk_cls(p) > min(bulk_cls(q) for q in bulk):
                    secs = max(SLOT_MIN_S, secs / 2)
            return p, min(self.phy.max_grant, max(self.phy.frames_for(secs), status_need(p) + 4)), 'bulk'
        probes = [p for p in absent if t >= p.next_probe]
        if probes:
            return min(probes, key=lambda q: q.next_probe), 0, None
        # (v35) while a station listens, the others are polled back to back (with the quiet gap): more replies to
        # measure in the few seconds of its turn
        due = [p for p in present if t - p.last_poll >= (0.0 if away else IDLE_POLL_INTERVAL)]
        if due:
            p = min(due, key=lambda q: q.last_poll)
            return p, idle_grant, None
        nxt = [p.last_poll + IDLE_POLL_INTERVAL for p in present] + [p.next_probe for p in absent]
        return None, 0, (min(nxt) if nxt else t + 1.0)

    def _start_slot(self, p, grant, t):
        self.seq = (self.seq + 1) & 0xFFFF
        reqs = []
        for s in self._status_reqs(p.id)[:LIST_MAX]:
            rs = s.rx[p.id]
            if p.present:
                # (v37) probes of a node that is offline do not count: it gets ABSENT_FAIL_S to come back (v36: 8
                # probes, 2 s apart, failed a chat message after ~16 s while the node was looking for the hub)
                rs.status_tries += 1
            if rs.status_tries > MAX_STATUS_TRIES:
                rs.failed = True
                self._check_done(s, t)
            else:
                reqs.append(s.sid)
        lead = self._lead_for(p, t)
        gain = self._ag_call('before_poll', p, t)
        payload = struct.pack(">BHHHB", PROTOCOL_VERSION, self.epoch, self.seq, grant, len(reqs))
        payload += b"".join(struct.pack(">I", x) for x in reqs)
        # fixed offsets: 40..43 rate fields (v27, zero when the rate is fixed), 44 lead, 45 build
        payload = payload.ljust(40, b"\x00") + self._rate_fields(t, p)
        payload = payload.ljust(44, b"\x00") + struct.pack(">BH", lead, self.build16)
        f = pack_frame(MAGIC_HUB, self._netinfo(), MAC_POLL, TOTAL_MAC, len(payload), p.id, self.holder, payload)
        _end, end_late = self.pacer.push([f] * POLL_COPIES, t)
        self.slot = Slot(p.id, self.seq, grant, t, end_late + self._window(grant, lead, p.extra_slack))
        self.slot.gain = gain
        p.n['polls'] += 1
        log.debug("POLL -> %s seq %d grant %d lead %d status-req %d, waiting %.2f s", node_name(p.id), self.seq,
                  grant, lead, len(reqs), self.slot.deadline - t)
        p.last_poll = t
        self.stats['polls'] += 1

    def _rate_fields(self, t, p=None):
        if self.role_move is not None:
            return self._role_fields(t)              # (v34) a role move outranks everything else in these bytes
        if self.ah is not None and p is not None:
            f = self._ah_call('poll_fields', p, t)   # (v35) "take a listening turn" (only in polls to that station)
            if f is not None:
                return f
        return self.rc.poll_fields(t) if self.rc is not None else b"\x00\x00\x00\x00"

    def rate_state_text(self, t):
        """(v37) one line for the hub window next to the mode chooser"""
        rc = self.rc
        cur = self.cur_mode()
        if self.switching is not None:
            return "switching to %s ..." % mode_label(cur)
        if rc is None:
            return mode_label(cur)
        if rc.state in ('announce', 'go') and rc.target is not None:
            return "%s - switching to %s ..." % (mode_label(cur), mode_text(rc.target))
        if rc.manual is not None:
            if cur != rc.manual:
                return "%s - going to %s (set by hand) ..." % (mode_label(cur), mode_text(rc.manual))
            return "%s - set by hand" % mode_label(cur)
        if rc.trial is not None:
            return "%s - on trial (%.0f s)" % (mode_label(cur), max(0.0, rc.trial['t0'] + rc.trial['dur'] - t))
        stop = rc.stop_text()
        return "%s - automatic%s" % (mode_label(cur), " (%s failed twice: not tried again)" % stop if stop else "")

    def manual_mode(self):
        """(v37) the mode set by hand, or None (automatic) - for the mode chooser"""
        rc = self.rc
        return None if rc is None else rc.manual

    def _send_beacon(self, t):
        """(v37) a poll to nobody, grant 0, with the current rate fields: the downlink is never silent for more than
        BEACON_S (FDD: it does not disturb the uplink slot running meanwhile)"""
        self.seq = (self.seq + 1) & 0xFFFF
        payload = struct.pack(">BHHHB", PROTOCOL_VERSION, self.epoch, self.seq, 0, 0)
        payload = payload.ljust(40, b"\x00") + self._rate_fields(t)
        payload = payload.ljust(44, b"\x00") + struct.pack(">BH", self.phy.lead, self.build16)
        f = pack_frame(MAGIC_HUB, self._netinfo(), MAC_POLL, TOTAL_MAC, len(payload), BROADCAST, self.holder, payload)
        self.pacer.push([f] * POLL_COPIES, t, trail=True)
        self.stats['beacons'] += 1

    def _send_go(self, t):
        """(v27) a poll to nobody that tells every node to switch rate (all nodes hear every poll)"""
        self.seq = (self.seq + 1) & 0xFFFF
        payload = struct.pack(">BHHHB", PROTOCOL_VERSION, self.epoch, self.seq, 0, 0)
        payload = payload.ljust(40, b"\x00") + self._rate_fields(t)
        payload = payload.ljust(44, b"\x00") + struct.pack(">BH", self.phy.lead, self.build16)
        f = pack_frame(MAGIC_HUB, self._netinfo(), MAC_POLL, TOTAL_MAC, len(payload), BROADCAST, self.holder, payload)
        self.pacer.push([f] * POLL_COPIES, t, trail=True)
        log.info("RATE-GO poll seq %d", self.seq)


    # ------------------------------------------------------------------ (v34) failover, hub side
    def _netinfo(self):
        if self.fo is None:
            return 0
        return netinfo(self.term, self.rank) | (NETINFO_E_MEMBER if self._e_member() else 0)

    def _rank_of(self, holder):
        """rank of a station that runs a hub: 0 for E, its place in the succession list, else 255"""
        if holder == HUB_ID:
            return 0
        succ = [a for a, _f in (self.hinf or {}).get('succ', [])]
        name = node_name(holder)
        return succ.index(name) + 1 if name in succ else 255

    def _fo_note(self, key, every, msg, *args):
        """log a FAILOVER line at most every `every` seconds per key"""
        t = time.time()
        if t - self._fo_said.get(key, -1e9) >= every:
            self._fo_said[key] = t
            log.warning("FAILOVER " + msg, *args)

    def _on_nodeinfo(self, p, sid, t):
        flags, oterm, oholder = parse_nodeinfo(sid)
        if flags & NI_OTHER_HUB and oholder != self.holder:
            other = hub_key(oterm, self._rank_of(oholder))
            if other > hub_key(self.term, self.rank):
                if self.redirected is None:
                    self.redirected = (oterm, oholder, p.id, t)
                    log.warning("FAILOVER redirect received from %s: it follows the hub run by %s (term %d), which "
                                "outranks this one (%s, term %d)", node_name(p.id), station_name(oholder), oterm,
                                station_name(self.holder), self.term)
            else:
                self._fo_note(('low', oholder), 60.0, "%s also hears a hub run by %s (term %d) - lower than this "
                              "one; it will step down", node_name(p.id), station_name(oholder), oterm)
        if flags & NI_WANTS_BACK and p.id == HUB_ID:
            p.wants_back = t
        if flags & NI_MOVE_ACK and self.role_move is not None and self.role_move['to'] == p.id \
                and not self.role_move['ack']:
            self.role_move['ack'] = True
            log.warning("FAILOVER role move: %s confirmed", station_name(p.id))
        if self.ah is not None:
            self._ah_call('on_nodeinfo', p, flags, t)    # (v35) listening turn confirmed / station runs --auto-hub

    def _fo_service(self, t):
        """every 0.5 s.  True = this engine has just handed the station over to another one"""
        if self.retired:
            return True
        if self._fo_t0 is None:
            self._fo_t0 = t
        if self.redirected is not None and self.role_move is None:
            return self._fo_step_down(t, "Node %s hears a hub run by %s (term %d), which outranks this one"
                                      % (node_name(self.redirected[2]), station_name(self.redirected[1]),
                                         self.redirected[0]))
        if self.role_move is not None:
            return self._role_move_tick(t)
        if self.move_wish is not None:
            self._fo_move_wish(t)                    # (v35)
        if self.fo.is_original and self.holder == HUB_ID:
            self._fo_issue_hinf(t)
            if t - getattr(self, '_alive_t', -1e9) >= ALIVE_EVERY_S:
                self._alive_t = t
                self.fo.store.set(alive=self.fo.store.clock())   # how long E was down, at its next start
        self._ah_service(t)
        return False

    def _ah_service(self, t):
        """(v35) automatic hub choice: link measurements and the decision (AutoHub)"""
        if not getattr(self.fo, 'auto_hub', False) or self.retired:
            return
        if self.ah is None:
            self.ah = AutoHub(self, t)
        try:
            self.ah.service(t)
        except Exception:
            log.exception("AUTOHUB")
            self.ah.errors += 1
            if self.ah.errors >= 3:
                log.error("AUTOHUB switched off after 3 internal errors (see above) - the hub stays where it is")
                self.sys("<span style='color:red;'><i>[Auto hub] Internal error - automatic hub choice is OFF until "
                         "this station restarts (the network runs on normally).</i></span>")
                self.ah.release(t)
                self.fo.auto_hub = False
                self.ah = None
                self.ah_away = set()

    def _fo_issue_hinf(self, t):
        """E: name the successors (authenticated nodes whose key we know), best link first, and sign the list"""
        cands = [p for p in self.nodes.values() if p.present and p.id in self.node_pubs and p.id in self.node_keys]

        def share(p):
            r = list(p.recent)
            return sum(r) / float(len(r)) if r else 0.0
        # keep the previous order unless a node answers clearly more polls than the one before it (no list churn
        # from small differences); newcomers go behind, best first.  A listed node that is away only briefly keeps
        # its place (with the key fingerprint the list has for it)
        old = [tuple(x) for x in (self.hinf or {}).get('succ', [])]
        old_fpr = dict(old)
        old_ids = [NODE_MAP.get(a) for a, _f in old]
        by_id = {p.id: p for p in cands}
        t_eng = self._fo_t0 if self._fo_t0 is not None else t
        for nid in old_ids:
            p = self.nodes.get(nid)
            if nid not in by_id and p is not None and t - max(p.last_heard, t_eng) < HINF_DROP_S:
                by_id[nid] = p
        order = [by_id[i] for i in old_ids if i in by_id] + sorted(
            [p for p in cands if p.id not in old_ids], key=lambda p: (-share(p), p.id))
        moved = True
        while moved:
            moved = False
            for i in range(len(order) - 1):
                # only with enough evidence for both (a node that has just joined - or just handed the hub role back -
                # has missed a few probes; that says nothing about its link)
                if len(order[i].recent) >= HINF_REORDER_MIN and len(order[i + 1].recent) >= HINF_REORDER_MIN and \
                        share(order[i + 1]) > share(order[i]) + HINF_REORDER:
                    order[i], order[i + 1] = order[i + 1], order[i]
                    moved = True
        order = order[:HINF_MAX_SUCC]
        succ = [(node_name(p.id), key_fpr(self.node_pubs[p.id]) if p.id in self.node_pubs else old_fpr[node_name(p.id)])
                for p in order]
        if not succ:
            return
        if self.hinf_t < 0 and len(cands) < len([p for p in self.nodes.values() if p.present]):
            # the first list: wait (up to HINF_FIRST_WAIT_S) until every node that answers has authenticated
            if self._hinf_wait0 is None:
                self._hinf_wait0 = t
            if t - self._hinf_wait0 < HINF_FIRST_WAIT_S:
                return
        if succ == old:
            return
        newcomer = not set(succ) <= set(old)
        if not newcomer and t - self.hinf_t < HINF_MIN_GAP_S:
            return
        raw = make_hinf(self.private_key, succ, self.fo.store.clock())
        self.hinf_raw = raw
        self.hinf = check_hinf(raw)
        self.hinf_t = t
        self.fo.store.set(hinf=raw.decode('utf-8'), hinf_issued=True, term=self.term)
        for n in [n for n in self.present_nodes() if n in self.node_keys]:
            # one copy per node (not a broadcast: a node that is still joining would hear an incomplete broadcast
            # it is not a receiver of, and keep that half-received session for RX_IDLE_TIMEOUT)
            self._send_internal(b'HINF', raw, n, t)
        log.warning("FAILOVER HINF issued (term %d): successors %s", self.term, ", ".join(a for a, _f in succ))
        self.sys("<span style='color:gray;'><i>[Failover] If this hub fails, %s take%s over (in this order).</i></span>"
                 % (", ".join("Node " + a for a, _f in succ), "s" if len(succ) == 1 else ""))

    def _start_role_move(self, to, t, why):
        if self.role_move is not None or self.switching is not None:
            return False
        rc = self.rc
        if rc is not None and rc.trial is not None and rc.state == 'steady' and getattr(self.fo, 'auto_hub', False) \
                and rc.rates and self.cur_mode() != rc.rates[0]:
            # (v38) the move goes to the lowest mode anyway: a step-up trial running now has nothing left to decide
            log.warning("RATE-TRIAL %s: ended - the hub role moves to %s (at the lowest mode)",
                        mode_text(rc.trial['mode']), station_name(to))
            rc.trial = None
        if self.rc is not None and (self.rc.state != 'steady' or self.rc.trial is not None):
            # (v38) the rate control starts no further step up while a role move waits (the fast policy climbs
            # often: a take-back could wait behind one trial after another)
            self.move_hold = t
            return False                             # not in the middle of a rate change: try again later
        if self.ah is not None and self._ah_call('holds', t):
            return False                             # (v35) not while a station takes a listening turn
        if getattr(self.fo, 'auto_hub', False) and self.rc is not None and self.rc.rates and \
                self.cur_mode() == self.rc.rates[0] and self.move_wish is not None and \
                t - (self.rc.last_switch or -1e9) < 8.0:
            return 'later'                           # (v35) just stepped down: let gains and receivers settle first
        if getattr(self.fo, 'auto_hub', False) and self.rc is not None and self.rc.rates and \
                self.cur_mode() != self.rc.rates[0]:
            # (v35) with --auto-hub the hub role moves at the LOWEST mode: the new hub's links may be weaker than this
            # hub's ('Take the hub role back', E back after a failure), and a node that cannot follow it at the
            # current mode would be left out for good (the new hub never knew it).  The network steps down first;
            # _fo_move_wish starts the move once it is there, and the new hub climbs as its own links allow.
            if self.move_wish is None:
                log.warning("FAILOVER role move to %s (%s): the network goes to %s first", station_name(to), why,
                            mode_text(self.rc.rates[0]))
                self.rc._announce(self.rc.rates[0], t, "the hub role moves to %s - at the lowest mode"
                                  % station_name(to))
            self.move_wish = (to, self.move_wish[1] if self.move_wish else t, why)
            return 'later'
        self.move_wish = None
        self.role_move = {'to': to, 't0': t, 'go': t + ROLE_ANNOUNCE_S, 'ack': False, 'why': why}
        log.warning("FAILOVER role move to %s announced (%s): term %d -> %d at %s", station_name(to), why, self.term,
                    self.term + 1, mode_text(self.cur_mode()))
        self.sys("<span style='color:blue;'><i>[Failover] The hub role moves to %s in %.0f s (%s).</i></span>"
                 % ("hub E" if to == HUB_ID else "Node " + node_name(to), ROLE_ANNOUNCE_S, why))
        return True

    def _fo_move_wish(self, t):
        """(v35) a role move waits for the network to reach the lowest mode (see _start_role_move)"""
        to, t0, why = self.move_wish
        p = self.nodes.get(to)
        if p is None or not p.present or t - t0 > 90.0:
            log.warning("FAILOVER role move to %s dropped: %s", station_name(to),
                        "it is not online any more" if p is None or not p.present else
                        "the network did not reach the lowest mode within 90 s")
            self.move_wish = None
            return
        self._start_role_move(to, t, why)

    def _role_fields(self, t):
        rm = self.role_move
        cc = (mode_code(self.cur_mode()) or 0) + 1
        cd = max(0, int(round((rm['go'] - t) / 0.1)))
        return bytes([cc, rm['to'] & 0xFF, ROLE_PHASE, min(255, cd)])

    def _role_move_tick(self, t):
        rm = self.role_move
        if t >= rm['go'] and rm['ack']:
            self.role_move = None
            log.warning("FAILOVER role move to %s done: this station steps back", station_name(rm['to']))
            self.sys("<span style='color:blue;'><i>[Failover] %s now runs the network.</i></span>"
                     % ("Hub E" if rm['to'] == HUB_ID else "Node " + node_name(rm['to'])))
            return self._fo_retire(t, "the hub role moved to %s" % station_name(rm['to']), handed=rm['to'])
        if t >= rm['go'] + ROLE_CONFIRM_WAIT_S:
            self.role_move = None
            self._move_cancelled = (rm['to'], t)     # (v35) it may have taken the role anyway (see _fo_retire)
            log.warning("FAILOVER role move to %s cancelled: no confirmation", station_name(rm['to']))
            self.sys("<span style='color:orange;'><i>[Failover] %s did not confirm - this station stays the hub."
                     "</i></span>" % ("Hub E" if rm['to'] == HUB_ID else "Node " + node_name(rm['to'])))
        return False

    def _fo_step_down(self, t, why):
        log.warning("FAILOVER step down: %s", why)
        self.sys("<span style='color:orange;'><i>[Failover] Stepping back: %s.</i></span>" % why)
        return self._fo_retire(t, why, handed=None)

    def _own_unsent(self):
        """(v36) this station's own user messages that have not arrived yet: (dest, header, payload)"""
        out = []
        for s in self.tx.values():
            if s.src == HUB_ID and s.meta.get('notify') and 'plain' in s.meta and s.dest not in (BROADCAST, HUB_ID):
                out.append((s.dest, s.meta['plain'][0], s.meta['plain'][1]))
        for d, items in self.pending.items():
            for header, payload, meta, _t0 in items:
                if meta.get('notify') and d not in (BROADCAST, HUB_ID):
                    out.append((d, header, payload))
        return out

    def _fo_retire(self, t, why, handed=None):
        """give the hub role up: E becomes a listener, an acting hub becomes its node again"""
        if self.fo.is_original and self.holder == HUB_ID:
            # after a planned hand-over E waits until its user asks for the role back; otherwise it wants it back.
            # (v35) with --auto-hub, after a planned hand-over E stays in the network as a member (its user can chat)
            mc = getattr(self, '_move_cancelled', None)
            if handed is None and self.fo.auto_hub and self.redirected is not None and mc is not None and \
                    self.redirected[1] == mc[0] and t - mc[1] < 120.0:
                # (v35) the move to that station was cancelled here for lack of a confirmation, but it took the role:
                # the move did happen - E stays a member, as after a confirmed move
                log.warning("FAILOVER the role move to %s happened after all (its confirmation was lost)",
                            station_name(mc[0]))
                handed = mc[0]
            # (v36) this station's own messages still on their way go along: as a member it sends them again
            # through the new hub once authenticated there; a listening E sends them when it runs the hub again
            mine = self._own_unsent()
            if self.fo.auto_hub and handed is not None:
                new = self._spawn(MemberEngine, startup=False)
                new.resend.extend(mine)
                where = "through the new hub as soon as this station has joined its network"
            else:
                new = self._spawn(ListenerEngine, wants_back=handed is None, startup=False)
                new.back_carry = list(mine)
                where = "when this station runs the hub again"
            if mine:
                log.warning("FAILOVER %d message(s) of this station still on their way go along (%s)", len(mine),
                            where)
                self.sys("<span style='color:gray;'><i>[Failover] %d of your message(s) had not been confirmed when "
                         "the hub role moved: they are sent again %s.</i></span>" % (len(mine), where))
            # if it reclaims the role later, it must outrank the hub it was redirected to
            new.max_term = max(self.term, self.redirected[0] if self.redirected else 0)
            # alive=None: if E is restarted while it listens, it must listen again first (e_start_plan)
            self.fo.store.set(term=self.term, alive=None)
            self.change_role(new, 'node', t, why)
            return True
        return False                                 # (ActingHubEngine overrides this)

    def on_cmd(self, cmd, t):
        if cmd and cmd[0] == 'handover':
            self._cmd_handover(t)
            return
        if cmd and cmd[0] == 'rate':
            # (v36e) the rate chosen in the hub window: ('rate', None) = automatic, ('rate', (samp_rate, bps))
            if self.rc is None and self.adaptive():
                self.rc = RateControl(self, self.rates)
            if self.rc is None:
                self.sys("<i>[Rate] Start every station with --adaptive-rate --rates ... (the same list) to choose "
                         "the rate here.</i>")
                return
            self.rc.set_manual(cmd[1] if len(cmd) > 1 else None, t)
            return
        if cmd and cmd[0] == 'autohub':
            # (v35) "Choose the best hub now"
            if self.ah is not None:
                self._ah_call('cmd_now', t)
            else:
                self.sys("<i>[Auto hub] Start every station with run_station.py ... --failover --auto-hub for the "
                         "automatic hub choice.</i>")
            return
        super().on_cmd(cmd, t)

    def _cmd_handover(self, t):
        """(v34) the user asked to hand the hub role over (to successor #1, if it is online)"""
        if self.fo is None:
            self.sys("<i>[Failover] Start every station with --failover to hand the hub role over.</i>")
            return
        succ = [a for a, _f in (self.hinf or {}).get('succ', [])]
        for a in succ:
            nid = NODE_MAP.get(a)
            p = self.nodes.get(nid)
            if p is not None and p.present and nid != self.local_id:
                if not self._start_role_move(nid, t, "asked for by the user"):
                    self.sys("<i>[Failover] Busy (a rate change is under way) - try again in a few seconds.</i>")
                return
        self.sys("<span style='color:orange;'><i>[Failover] No successor is online to take the hub role.</i></span>")

    def _switched(self, sw, t):
        if self.rc is None or self.rc.trial_next is None:
            super()._switched(sw, t)                 # (v33) a trial says it itself
        for p in self.nodes.values():
            if p.present:
                p.grace_until = t + SWITCH_GRACE_S
                p.misses = 0
        if self.ag is not None:
            self.ag.restarted(t)                     # (v33) the new flowgraph starts with the SDR's own AGC
        if self.rc is not None:
            self.rc.switched(t)

    def _end_slot(self, t):
        sl = self.slot
        self.slot = None
        self._ag_call('slot_done', sl, t)
        if self.ah is not None:
            self._ah_call('slot_done', sl, t)        # (v35) replies heard while a station listens; a missed ack
        if self.rc is not None:
            if sl.burst is not None:
                before = sl.frames + ((sl.burst - sl.frames) & 0xFF)     # frames sent before END (exact mod 256)
                self.rc.slot_result(sl.node, t, True, before + END_COPIES, sl.frames + 1, sl.seq)
            else:
                self.rc.slot_result(sl.node, t, bool(sl.heard), seq=sl.seq)
        timed_out = t >= sl.deadline
        self.last_slot_by_end = not timed_out
        self.nodes[sl.node].timeout_deadline = sl.deadline if timed_out else None
        if timed_out:
            log.info("slot %s seq %d grant %d timed out after %.3f s (heard=%s)", node_name(sl.node), sl.seq,
                     sl.grant, t - sl.start, sl.heard)
        if sl.bulk:
            self.small_since_bulk = 0.0
        else:
            self.small_since_bulk += t - sl.start
        p = self.nodes[sl.node]
        base = self.phy.lead
        cur = base if p.lead is None else p.lead
        if p.present or t - p.last_heard < RECENT_S:
            p.recent.append(bool(sl.heard))
        other_before = self.last_slot_node not in (None, sl.node)
        self.last_slot_end, self.last_slot_node = t, sl.node
        if sl.heard:
            p.misses = 0
            p.ok_streak += 1
            if p.ok_streak >= LEAD_DECAY_OK:
                if p.settle > 0:
                    p.settle = max(0.0, p.settle - SETTLE_STEP / 2)
                    p.ok_streak = 0
                    log.info("settle time for %s reduced to %.2f s", node_name(p.id), p.settle)
                elif cur > base:
                    p.lead = cur - 1
                    p.ok_streak = 0
                    log.info("lead-in for %s shortened to %d", node_name(p.id), p.lead)
            return
        p.ok_streak = 0
        if t < p.grace_until:
            return                         # (v27) just switched rate: the node may still be restarting
        if t - p.last_heard < RECENT_S:
            # a node we know is there did not answer: most often its reply was not locked onto in
            # time (e.g. hub gain still set for a stronger node) - first lengthen its lead-in, and if
            # even the longest one fails after another node's slot, keep the uplink quiet a moment first
            if cur < LEAD_MAX:
                p.lead = min(LEAD_MAX, cur + LEAD_STEP)
                log.info("lead-in for %s raised to %d after an unanswered poll", node_name(p.id), p.lead)
            elif other_before and p.settle < SETTLE_MAX and not (self.ag is not None and self.ag.state == 'on'):
                # (with automatic gain on, the hub's gain is already right for p: no need to wait)
                p.settle = min(SETTLE_MAX, p.settle + SETTLE_STEP)
                log.info("settle time before polling %s raised to %.2f s", node_name(p.id), p.settle)
        p.misses += 1
        p.n['missed'] += 1
        self.stats['poll_miss'] += 1
        if p.present:
            if p.misses >= ABSENT_AFTER_MISSES:
                p.present = False
                p.pending = 0
                p.urgent = 0
                p.top = p.bulk_cls = None
                p.has_urgent = False
                p.absent_since = t
                p.fast_until = t + FAST_PROBE_FOR_S
                p.next_probe = t + FAST_PROBE_S
                self.sys("<i>[Network] Node %s is offline.</i>" % node_name(p.id))
        else:
            p.next_probe = t + self._probe_gaps(p, t)[0]

    def _probe_gaps(self, p, t):
        """(v37) (interval while the uplink is idle, interval while other nodes have traffic) for probing an absent
        node: a node that just dropped out often; with --nodes, the listed nodes often and the others rarely"""
        if t < p.fast_until:
            return FAST_PROBE_S, FAST_PROBE_FORCE_S
        exp = self.expected
        if exp is None:
            # a node that needs a quiet period is expensive to probe: do it less often
            return (PROBE_FORCE_S if p.settle > 0 else PROBE_INTERVAL), PROBE_FORCE_S
        if p.id in exp:
            return PROBE_EXPECTED_S, PROBE_EXPECTED_FORCE_S
        return PROBE_OTHER_S, PROBE_OTHER_FORCE_S

    # ------------------------------------------------------------------ downlink scheduler
    def _eligible(self, s):
        for r, rs in s.rx.items():
            if rs.open and self.nodes[r].present and r not in self.ah_away:   # (v35) a listener cannot hear us
                return True
        return False

    def _data_frames(self, room, t):
        # short messages (chat, receipts, key exchange) first, so they never wait behind an image or a file;
        # long ones by weighted round-robin (see LinkEngine._take_data)
        return self._take_data(room, self.seq, t, DATA_PER_TURN, self._eligible)

    def _downlink_pending(self):
        if self.ctrl:
            return True
        for s in self.tx.values():
            if s.has_queued() and self._eligible(s):
                return True
        return False

    def _fill_downlink(self, t):
        room = self.pacer.room(t)
        frames = []
        while room > 0 and self.ctrl:
            frames.append(self.ctrl.popleft())
            room -= 1
        if room > 0:
            frames.extend(self._data_frames(room, t))
        more = self._downlink_pending()
        if frames:
            self.pacer.push(frames, t, trail=not more)
        elif not more:
            self.pacer.flush_tail(t)
        return more

    # ------------------------------------------------------------------ timers
    def _session_timers(self, t):
        for s in list(self.tx.values()):
            changed = False
            for r, rs in s.rx.items():
                if not rs.open:
                    continue
                if self.nodes[r].present:
                    rs.absent_since = None
                elif rs.absent_since is None:
                    rs.absent_since = t
                elif t - rs.absent_since > (ABSENT_FAIL_FWD_S if s.meta.get('fwd') else
                                            ABSENT_FAIL_BULK_S if s.total >= BULK_CHUNKS else ABSENT_FAIL_S):
                    log.warning("TX %08x: receiver %s offline for %.0f s - giving up on it", s.sid, node_name(r),
                                t - rs.absent_since)
                    rs.failed = True
                    changed = True
            if changed:
                self._check_done(s, t)
            elif s.sid in self.tx:
                self._maybe_end_round(s, self.seq, t)

    def service(self, t):
        if self.adaptive() and self.rc is None:
            self.rc = RateControl(self, self.rates)
            log.info("RATE: adaptive, ladder %s, starting at %s", ", ".join(mode_text(r) for r in self.rc.rates),
                     self.phy.rate_text())
        if self.switching is not None:
            if self._switch_progress(t):
                self.slot = None
                return t + 0.05               # (v27) the flowgraph restarts at the new rate: nothing to send now
        if self.rc is not None:
            try:
                self.rc.check(t)
            except Exception:
                log.exception("rate control")
            if self.switching is not None:
                return t + 0.05
        if t - self._last_house > 0.5:
            self._last_house = t
            self._housekeeping(t)
            self._session_timers(t)
            for k, v in list(self.status_sent.items()):
                if t - v > 5:
                    del self.status_sent[k]
            for k, v in list(self.ghost_ack.items()):
                if t - v > 5:
                    del self.ghost_ack[k]
            self._progress(t)
            self._ag_call('check', t)
            if self.fo is not None:
                try:
                    if self._fo_service(t):
                        return t + 0.05          # (v34) this engine handed the station to another role
                except Exception:
                    log.exception("FAILOVER (hub)")
            if t - self._last_link_check > LINK_CHECK_S:
                self._last_link_check = t
                self._check_links(t)
        if self.slot is not None and t >= self.slot.deadline:
            self._end_slot(t)
        self._ag_call('service', t)
        next_poll = None
        if self.slot is None:
            # control frames (NACKs, ACKs, receipts) go out before the next poll, so a node that is
            # polled right after we NACKed it already knows what to resend
            if self.ctrl:
                self.pacer.push([self.ctrl.popleft() for _ in range(len(self.ctrl))], t)
            p, grant, next_poll = self._choose_poll(t)
            if p is not None:
                self._start_slot(p, grant, t)
                self.slot.bulk = next_poll == 'bulk'
                next_poll = None
        more = self._fill_downlink(t)
        beacon_ok = self.switching is None and not (self.rc is not None and self.rc.holds_uplink(t))
        if not more and beacon_ok and t - self.pacer.busy_until >= BEACON_S:
            self._send_beacon(t)                 # (v37) nothing on the downlink for BEACON_S: a beacon
        wake = [t + 0.25]
        if beacon_ok:
            wake.append(max(t + 0.02, self.pacer.busy_until + BEACON_S))
        if self.ag is not None and self.ag.todo:
            wake.append(self.ag.todo[0].end + LEVEL_EVAL_DELAY)
        if self.ag is not None and self.ag.test in ('wait', 'high', 'low'):
            wake.append(t + 0.05)
        if self.slot is not None:
            wake.append(self.slot.deadline)
        elif next_poll is not None:
            wake.append(next_poll)
        if more:
            # top the TX stream up in steps of >= 20 ms: at high rates a frame is only a few ms, and waking up for
            # every single frame would cost CPU for nothing
            wake.append(max(t + 0.002, self.pacer.busy_until - self.phy.tx_lead_target + max(self.phy.t_unit, 0.02)))
        return min(wake)

    def _check_links(self, t):
        """Per-node reply statistics -> plain-language advice (near-far, weak link)."""
        stats = {}
        for n, p in self.nodes.items():
            if not p.present and t - p.absent_since > 20.0:
                continue                    # switched off / out of range, not a flaky link
            if len(p.recent) >= 15 and t - p.last_heard < RECENT_S:
                stats[n] = sum(p.recent) / float(len(p.recent))
        good = [n for n, r in stats.items() if r >= 0.9]
        for n, r in stats.items():
            p = self.nodes[n]
            if r >= 0.7 or t - p.warned_link < 180.0:
                continue
            p.warned_link = t
            lead = self.phy.lead if p.lead is None else p.lead
            if self.ag is not None and self.ag.active(t):
                msg = ("[Link] Only %d%% of Node %s's replies reach the hub although automatic gain is on (%s). "
                       "Check Node %s's antenna, distance and frequency."
                       % (int(r * 100), node_name(n), self.ag.describe(p), node_name(n)))
            elif good:
                g = max(good, key=lambda m: stats[m])
                msg = ("[Link] Only %d%% of Node %s's replies reach the hub, but %d%% of Node %s's. Most likely %s "
                       "arrives much weaker than %s (distance/antenna) and the hub's automatic receive gain is set by "
                       "%s. The hub has lengthened %s's lead-in to %d frames%s. Lasting fix: run the hub with "
                       "run_station.py hub --auto-gain or --rx-gain-mode manual (README, 'Near-far'), or raise "
                       "%s's --tx-atten."
                       % (int(r * 100), node_name(n), int(stats[g] * 100), node_name(g), node_name(n), node_name(g),
                          node_name(g), node_name(n), lead,
                          (" and waits %.1f s before polling it" % p.settle) if p.settle else "", node_name(g)))
            else:
                msg = ("[Link] Only %d%% of Node %s's replies reach the hub. Weak link: check distance, antennas, "
                       "TX attenuation and the hub's RX gain (README, 'Near-far')." % (int(r * 100), node_name(n)))
            log.warning(msg)
            self.sys("<span style='color:orange;'><i>%s</i></span>" % msg)

    def health(self, t):
        out = []
        for n, p in self.nodes.items():
            if p.present or p.n['polls']:
                out.append("%s:%s polls=%d replies=%d missed=%d late=%d frames=%d lead=%d settle=%.1f slack+%.2f "
                           "heard=%s%s" % (
                    node_name(n), "ON" if p.present else "off", p.n['polls'], p.n['replies'], p.n['missed'],
                    p.n['late'], p.n['frames'], self.phy.lead if p.lead is None else p.lead, p.settle, p.extra_slack,
                    ("%.1fs ago" % (t - p.last_heard)) if p.last_heard > 0 else "never",
                    (" " + self.ag.describe(p)) if self.ag is not None else ""))
                p.n.clear()
        q = sum(len(x.queue) for x in self.tx.values()) + len(self.ctrl)
        nodes_q = " ".join("%s:%d/%d%s" % (node_name(n), p.pending, p.urgent,
                                           ("/" + PRIO_NAMES[p.top]) if p.top is not None else "")
                           for n, p in self.nodes.items() if p.present and p.pending)
        return "  ".join(out) + "  | sessions tx=%d rx=%d downlink-queue=%d ctrl=%d %s | uplink pending %s%s" % (
            len(self.tx), len(self.rx), q, len(self.ctrl), self._queues_text(), nodes_q or "-",
            (" | autohub " + (self._ah_call('describe', t) or "?")) if self.ah is not None else "")

    def status_text(self, t):
        parts = []
        for n, p in self.nodes.items():
            if p.present:
                gain = (" %d dB" % p.rx_gain) if self.ag is not None and self.ag.state == 'on' and \
                    p.rx_gain is not None else ""
                parts.append(node_name(n) + ("*" if n in self.node_keys else "") + gain)
        s = "%s | Online: " % self.phy.rate_text() + (", ".join(parts) if parts else "none")
        if self.fo is not None and self.local_id is None:
            s = "Hub E (term %d) | " % self.term + s            # (v34)
        if self.slot is not None:
            s += "   |   uplink: %s" % node_name(self.slot.node)
        q = sum(len(x.queue) for x in self.tx.values())
        s += "   |   downlink queue: %d frames" % (q + len(self.ctrl))
        if self.ag is not None:
            s += "   |   auto gain %s" % ("ON" if self.ag.state == 'on' else
                                         "self-test" if self.ag.test in ('wait', 'high', 'low') else "OFF")
        if self.switching is not None:
            s += "   |   SWITCHING to %s" % self.phy.rate_text()
        elif self.rc is not None:
            s += "   |   " + self.rc.describe()
        if self.ah is not None:
            s += "   |   " + (self._ah_call('describe', t) or "auto hub")      # (v35)
        if self.pilot is not None:
            s += "   |   " + self.pilot_status(t)                          # (v36)
        return s + "   (* = authenticated)"

    # ------------------------------------------------------------------ (v36) pilot SNR, hub side
    def pilot_link(self, nid, t):
        """(uplink summary measured here or None, (SINR, noise-only SNR) the node reported for its downlink or
        None) - only measurements made in the current mode"""
        up = self.pilot.summary(nid, t) if self.pilot is not None else None
        if up is not None and up['n'] < PILOT_MIN_FRAMES:
            up = None
        p = self.nodes.get(nid)
        dl = None
        if p is not None and p.pilot_dl is not None and t - p.pilot_dl[0] <= PILOT_REPORT_MAX_AGE_S and \
                p.pilot_dl[0] >= self.pilot.ignore_until and p.pilot_dl[1] is not None:
            dl = (p.pilot_dl[1], p.pilot_dl[2])
        return up, dl

    def pilot_status(self, t):
        parts = []
        for n, p in self.nodes.items():
            if p.present:
                up, dl = self.pilot_link(n, t)
                parts.append("%s %s/%s" % (node_name(n), "-" if up is None else "%.0f" % up['best'],
                                           "-" if dl is None else "%.0f" % dl[0]))
        return "SNR up/down: " + (", ".join(parts) + " dB" if parts else "-")

    def pilot_lines(self, t):
        out = []
        for n, p in sorted(self.nodes.items()):
            if not p.present and n not in self.pilot.recs:
                continue
            up, dl = self.pilot_link(n, t)
            s = self.pilot.summary(n, t)
            if s is None and dl is None:
                continue
            out.append("PILOT Node %s at %s: uplink SNR %s | downlink (its report) %s"
                       % (node_name(n), self.phy.rate_text(), PilotStats.text(s),
                          "-" if dl is None else "SINR %.1f dB%s" % (dl[0], (", noise only %.1f dB" % dl[1])
                                                                     if dl[1] is not None else "")))
        return out

    def pilot_strong(self, nid, higher, t, margin=UP_SNR_MARGIN_DB):
        """(v36d) True when node nid's uplink (and its downlink, if it reports one) is predicted at least `margin` dB
        above what `higher` needs: a step up can be tried without waiting for traffic"""
        try:
            cur = self.cur_mode()
            ratio = float(higher[0]) / float(cur[0])
            need = PILOT_MIN_DB[higher[1]] + margin
            up, dl = self.pilot_link(nid, t)
            if not up or up.get('best') is None:
                return False
            if pilot_predict(up['best'], up['snr_n'], ratio) < need:
                return False
            return not (dl and dl[0] is not None and pilot_predict(dl[0], dl[1], ratio) < need)
        except Exception:
            log.exception("pilot_strong")
            return False

    def pilot_gate(self, higher, t):
        """(v36) reasons not to try `higher`: the SNR expected there (from the SNR measured now, docs/PILOT.md 5)
        is below what that modulation needs.  Links without enough measurements do not stop anything."""
        cur = self.cur_mode()
        ratio = float(higher[0]) / float(cur[0])
        need = PILOT_MIN_DB[higher[1]]
        out = []
        for n, p in sorted(self.nodes.items()):
            if not p.present:
                continue
            up, dl = self.pilot_link(n, t)
            for what, sinr, snr_n in (("Node %s -> hub" % node_name(n), up and up['best'], up and up['snr_n']),
                                      ("hub -> Node %s" % node_name(n), dl and dl[0], dl and dl[1])):
                if sinr is None:
                    continue
                pr = pilot_predict(sinr, snr_n, ratio)
                if pr < need:
                    out.append("predicted SNR %s at %s: %.1f dB (needs >= %.0f dB; %.1f dB now at %s)"
                               % (what, mode_text(higher), pr, need, sinr, mode_text(cur)))
        return out


# --------------------------------------------------------------------------- peripheral
class NodeEngine(LinkEngine):
    is_hub = False

    def __init__(self, my_id, phy=None, emit=None, send=None, rng=None, private_key=None):
        super().__init__(my_id, phy, emit, send, rng, private_key)
        self.ctrl = collections.deque()       # ('ack', sid) / ('cancel', sid)
        self.ctrl_keys = set()
        self.cancel_left = {}                 # sid -> bursts that still repeat its CANCEL
        # (v27) adaptive rate
        self.rate_ack = None                  # rate the hub announced and we can follow (confirmed in END)
        self.pending_switch = None            # (rate, time) from the hub's 'go'
        self.prev_rate = None                 # the rate before the last switch (scanned first)
        self.dl_polls = collections.deque()   # (t, unwrapped seq) of every POLL copy heard: downlink loss
        self._seq_last = None
        self._seq_unwrapped = 0
        self.scan = None                      # {'order': [...], 'i': n, 'since': t} while looking for the hub
        self.hub_manual = None                # (v37) (mode, t): the hub said its mode was set by hand (it stays there)
        self.heard_hub_ever = False           # (v37) this node has heard the hub since it started
        self.heard_since_switch = True        # (v37) ... and since the last switch the hub ordered
        self.mode_file = None                 # (v37) file to remember the hub's mode in (set by the app, not netsim)
        self.mem_mode = None                  # (v37) the mode remembered from an earlier run (start the search there)
        self._mem_loaded = False
        self._mem_saved = (None, -1e9)
        self._started = None
        self.poll_todo = None
        self.last_seq = None
        self.hub_epoch = None
        self.last_poll_heard = -1e9
        self.hub_frame_t = -1e9               # (v37) last frame of ANY kind from the hub this node follows (data to
                                              # others, beacons, ACKs ...): the hub is alive at this mode
        self.hub_rx_t = -1e9                  # (v38) last frame or poll of the hub decoded by the running flowgraph
        self.mode_t = -1e9                    # (v38) when this node last (re)started its flowgraph in another mode
        self.relock_t = -1e9                  # (v38) last restart at the same mode after losing the hub's signal
        self.relock_wait = False
        self.probes_unanswered = 0            # polls for us with grant 0 since the hub last granted us
        self.warned_one_way = False
        self.hub_key = None
        self.auth_state = None                # None | 'REQ' | 'AES'
        self.auth_t = -1e9
        self.aes_sid = None
        self.peer_keys = {}
        self.kreq_out = {}                    # peer -> [t_sent, tries]
        self.warned_version = False
        self.warned_build = False            # sentinel: an old hub sends no build id (None)
        # (v34) failover: the hub this node follows ({'holder', 'key', 'term', 'rank', 't'}), the highest term seen,
        # another (lower) hub heard, the succession list and this node's rank in it, a role move for this node
        self.fol = None
        self.hub_holder = HUB_ID
        self.max_term = 0
        self.other_hub = None
        self.refused_hub = None              # (holder, hub key) of a hub whose key was refused: ignored
        self.deaf_hub = None                 # (holder, hub key, until): a hub that did not let this node in
        self._fo_sdr_dead = False            # our own SDR delivered no samples (see _fo_own_sdr_ok) ...
        self._fo_sdr_back = -1e9             # ... and since when it delivers again
        self.fol_since = None                # when this node started to follow its hub (None once authenticated)
        self.fol_heard_me = False            # that hub has polled this node with a grant (so it hears this node)
        self.fol_probes = 0                  # discovery probes (grant 0) this node got from that hub meanwhile
        self._fo_alive_hub_t = -1e9          # last poll of a hub this node ignores as "deaf": a hub is alive
        self.redirect_t = {}
        self.hinf = None
        self.hinf_raw = None
        self.my_rank = None
        self.last_real_poll = -1e9           # last poll heard from the followed hub (rate switches do not count)
        self.refused_epoch = None
        self.move_for_me = None
        self._fo_ready = False
        self._fo_t0 = None
        self._fo_said = -1e9
        self.resend = []                     # (v34) messages to send again once a hub is back (custody)
        self.sniff_req = None                # (v35) the hub asked for a listening turn: {'gain', 't', 'start'}
        self.sniff_last = -1e9               # end of this station's last listening turn
        self.sniff_turns = 0

    def _key_for(self, peer):
        return self.hub_key if peer == HUB_ID else self.peer_keys.get(peer)

    def _alt_keys(self, peer):
        # (v36) the session keys this node sent to the current hub recently (key exchanges that overlapped)
        return getattr(self, 'hub_keys_sent', ()) if peer == HUB_ID else ()

    def _fresh(self, ref, s):
        return seq_ge(ref, s.round_end_ref)

    def _key_is_stale(self, src):
        # no key and no negotiation in progress: the peer is using a key from before our restart
        return src != HUB_ID and src not in self.peer_keys and src not in self.kreq_out

    def _drop_key(self, peer, t):
        if peer == HUB_ID:
            self.hub_key = None
            if (self.auth_state == 'AES' and self.aes_sid in self.tx) or \
                    (self.auth_state == 'REQ' and t - self.auth_t < KEY_RETRY_S):
                # (v36) a key exchange is under way already: its key replaces the old one.  Starting a second
                # one here gave the hub two keys one after the other, and messages it sent in between could not be
                # read (2026-11-03 simulation, after a take-back under load)
                return
            self.auth_state = None
            self._hub_auth(t)
        else:
            self.peer_keys.pop(peer, None)

    def hub_alive_t(self):
        """(v37) the last sign of life of the hub at this node's current mode: a poll, any other frame from the hub,
        or this node's own burst on the air (the hub granted it, so the hub is listening to it right now)"""
        own = self.pacer.busy_until_late if self.pacer.busy_until_late > -1e8 else -1e9
        return max(self.last_poll_heard, self.hub_frame_t, min(self._now, own))

    @property
    def hub_online(self):
        # while it hears nobody, the hub only probes each node every ~8 s, so allow for that (v37: beacons every 1 s)
        return self._now - self.hub_alive_t() < 12.0

    _now = 0.0

    # ------------------------------------------------------------------ app layer
    def send_user(self, dest, header, payload, t, meta=None):
        meta = self._user_meta(header, meta)
        if dest == self.my_id:
            return
        if dest == BROADCAST:
            if self.fo is not None:
                meta['plain'] = (header, payload)    # (v34) kept for a re-send after a hub change
            s = self._create_tx(header + payload, BROADCAST, self.my_id, [HUB_ID], t, meta)
            self._announce(s, dest, header)
            return
        key = self._key_for(dest)
        if key is None:
            if not self.pending.get(dest):
                self.sys("<i>[Security] Negotiating key with %s...</i>" % node_name(dest))
            self.pending[dest].append((header, payload, meta, t))
            self._ensure_key(dest, t)
            return
        raw = self._encrypt(key, header + payload)
        self._enc_meta(meta, dest, raw, header, payload)
        s = self._create_tx(b'ENC:' + raw, dest, self.my_id, [HUB_ID], t, meta)
        self._announce(s, dest, header)

    def _send_internal(self, header, payload, dest, t, meta=None):
        return self._create_tx(header + payload, dest, self.my_id, [HUB_ID], t, dict(meta or {}, internal=True))

    def _flush_pending(self, dest, t):
        items = self.pending.pop(dest, [])
        for header, payload, meta, _t0 in items:
            self.send_user(dest, header, payload, t, meta)

    def _ensure_key(self, dest, t):
        if dest == HUB_ID:
            self._hub_auth(t, force=False)
            return
        st = self.kreq_out.get(dest)
        if st is not None and t - st[0] < KEY_RETRY_S:
            return
        tries = (st[1] if st else 0) + 1
        if tries > KEY_MAX_TRIES:
            self.kreq_out.pop(dest, None)
            if self.pending.pop(dest, None):
                self.sys("<span style='color:red;'><i>✗ %s did not answer the key exchange - "
                         "message not sent.</i></span>" % node_name(dest))
            return
        self.kreq_out[dest] = [t, tries]
        self._send_internal(b'KREQ', self.pub_der, dest, t)

    def _hub_auth(self, t, force=False):
        if self.hub_key is not None and not force:
            return
        if not self.hub_online:
            return
        if self.refused_epoch is not None and self.refused_epoch == self.hub_epoch:
            return                            # (v34) this hub was refused (endorsement check)
        if self.auth_state == 'AES' and self.aes_sid in self.tx:
            return                            # key exchange in flight - never run two at once
        if self.auth_state is not None and t - self.auth_t < KEY_RETRY_S and not force:
            return
        self.auth_state = 'REQ'
        self.auth_t = t
        if not force:
            self.sys("<i>[Network] Authenticating with Hub...</i>")
        self._send_internal(b'REQ:', b'KEY_PLEASE', HUB_ID, t)

    def _deliver_app(self, src, dest, blob, t):
        header, body = blob[:4], blob[4:]
        if header == b'PING':
            self._on_ping(src, body, t)
            return
        if header == b'PUB:' and src == HUB_ID:
            if self.auth_state == 'AES' and self.aes_sid in self.tx:
                return                        # duplicate PUB (answer to a repeated REQ)
            if self.fo is not None and not self._fo_endorsed(bytes(body), t):
                return                        # (v34) not a hub this node trusts
            try:
                hub_pub = serialization.load_der_public_key(body)
                key = Fernet.generate_key()
                enc = hub_pub.encrypt(key, OAEP)
            except Exception:
                return
            # (v36) remember the keys sent to this hub: if two key exchanges overlap, the hub may use the first key for
            # a moment after this node took the second - such messages are still readable (_alt_keys)
            self.hub_keys_sent = (list(getattr(self, 'hub_keys_sent', ())) + [key])[-3:]
            self.auth_state = 'AES'
            self.auth_t = t
            # (v34) with failover our own public key follows the session key: the hub needs it to name us as a
            # successor (without failover the message is exactly as in v33)
            self.aes_sid = self._send_internal(b'AES:', enc + (self.pub_der if self.fo is not None else b''), HUB_ID,
                                               t, {'hub_key': key}).sid
            return
        if header == b'HINF' and src == HUB_ID:
            if self.fo is not None:
                self._on_hinf(bytes(body), t)
            return
        if header == b'KREQ' and src in PERIPHERALS:
            try:
                peer_pub = serialization.load_der_public_key(body)
            except Exception:
                return
            key = self.peer_keys.get(src)
            if key is None:
                if src in self.kreq_out and self.my_id > src:
                    return            # both asked at once: the lower id generates the key
                key = Fernet.generate_key()
                self.peer_keys[src] = key
                self.kreq_out.pop(src, None)
                self.sys("<span style='color:blue;'><i>[Security] E2EE channel with Node %s established.</i></span>"
                         % node_name(src))
            self._send_internal(b'KREP', peer_pub.encrypt(key, OAEP), src, t)
            self._flush_pending(src, t)
            self._retry_held(src, t)
            return
        if header == b'KREP' and src in PERIPHERALS:
            try:
                key = self.private_key.decrypt(body, OAEP)
                Fernet(key)
            except Exception:
                return
            fresh = self.peer_keys.get(src) != key
            self.peer_keys[src] = key
            self.kreq_out.pop(src, None)
            if fresh:
                self.sys("<span style='color:blue;'><i>[Security] E2EE Channel Locked with Node %s.</i></span>"
                         % node_name(src))
            self._flush_pending(src, t)
            self._retry_held(src, t)
            return
        if header == b'ENC:':
            self._handle_enc(src, body, t)
            return
        if header == b'NMS:' and src == HUB_ID:
            self._on_names(bytes(body), t)
            return
        self._deliver_plain(src, header, body, dest == BROADCAST, t)

    # ------------------------------------------------------------------ (v38, 27 Nov) user names
    def set_my_name(self, name, t):
        LinkEngine.set_my_name(self, name, t)
        if self.my_name and self.hub_key is not None and self.auth_state is None:
            self._send_internal(b'NAME', self.my_name.encode('ascii'), HUB_ID, t)

    def _on_names(self, raw, t):
        """the hub's list of user names"""
        try:
            d = json.loads(raw.decode('ascii'))
            names = {int(k): clean_name(v) for k, v in d.get('n', {}).items()}
            refused = {int(k): clean_name(v) for k, v in d.get('r', {}).items()}
        except Exception:
            log.info("NAMES from the hub unreadable")
            return
        names = {k: v for k, v in names.items() if v}
        log.warning("NAMES %s", ", ".join("%s=%s" % (station_name(k), v) for k, v in sorted(names.items())) or "none")
        self.emit('names', names)
        told = self.__dict__.get('name_told')
        if self.my_name and refused.get(self.my_id) == self.my_name and told != ('refused', self.my_name):
            self.name_told = ('refused', self.my_name)
            owner = [k for k, v in names.items() if v.casefold() == self.my_name.casefold()]
            self.sys("<span style='color:orange;'><i>[Name] %s is already used by %s, so the others see you as "
                     "Node %s. Choose another name in the Ether window to change it.</i></span>"
                     % (esc_html(self.my_name), who_text(owner[0]) if owner else "another station",
                        node_name(self.my_id)))
        elif self.my_name and names.get(self.my_id) == self.my_name and told != ('ok', self.my_name):
            self.name_told = ('ok', self.my_name)
            self.sys("<span style='color:gray;'><i>[Name] The others see you as %s (%s).</i></span>"
                     % (esc_html(self.my_name), node_name(self.my_id)))

    def _on_tx_finished(self, s, ok, bad, t):
        meta = s.meta
        if 'hub_key' in meta:
            if s.sid != self.aes_sid:
                return
            if ok:
                self.hub_key = meta['hub_key']
                self.auth_state = None
                self.sys("<span style='color:blue;'><i>[Security] Hub Connection Authenticated (AES Secured).</i></span>")
                if self.my_name:
                    self._send_internal(b'NAME', self.my_name.encode('ascii'), HUB_ID, t)   # (v38) user name
                self._flush_pending(HUB_ID, t)
                self._retry_held(HUB_ID, t)
                if self.resend:
                    self._fo_flush_resend(t)         # (v34) custody
            else:
                self.auth_state = None
            return
        if not meta.get('notify'):
            if not ok and meta.get('internal') and s.dest == HUB_ID:
                self.auth_state = None
            return
        d = node_name(s.dest)
        if meta.get('part') and (not ok or s.dest == HUB_ID):
            self.emit('delivery', {'part': meta['part'], 'dest': s.dest, 'delivered': bool(ok), 'ok': None,
                                   'missed': None, 'n_ok': None, 'n_all': None})
        if not ok:
            self.sys("<span style='color:red;'><i>✗ Could not reach the hub - message to %s not sent.</i></span>" % d)
        elif s.dest == HUB_ID:
            self.sys("<span style='color:green;'><i>✓ Delivered to Hub</i></span>")
        elif not meta.get('receipt'):
            what = "the broadcast" if s.dest == BROADCAST else "%s for %s" % (meta.get('label') or "the message", d)
            meta['hub_has'] = s.dest                  # waiting for the hub's DELIVERED / FAILED receipt
            self.sys("<span style='color:gray;'><i>✓ Hub has %s - forwarding…</i></span>" % what)

    def _on_receipt(self, cmd, sid, data, t, plen=3):
        meta = self.sent_meta.get(sid)
        s = self.tx.get(sid)
        if s is not None:                     # receipt implies the hub had it: treat as ACK
            rs = s.rx.get(HUB_ID)
            if rs is not None and rs.open:
                s.meta['receipt'] = True
                rs.acked = True
                self._check_done(s, t)
        if meta is None or meta.get('receipt_shown') or not meta.get('notify'):
            return
        meta['receipt'] = True
        meta['receipt_shown'] = True
        dest, n_ok, n_all = data[0], data[1], data[2]
        got = missed = None                   # (v38) which nodes got it, which did not (a v37 hub does not say)
        if plen >= 7:
            ok_m, all_m = struct.unpack(">HH", bytes(data[3:7]))
            got, missed = mask_nodes(ok_m), mask_nodes(all_m & ~ok_m)
        if meta.get('part'):
            self.emit('delivery', {'part': meta['part'], 'dest': dest, 'delivered': cmd == ARQ_DELIVERED, 'ok': got,
                                   'missed': missed, 'n_ok': n_ok, 'n_all': n_all, 'other': True})
            if dest == BROADCAST:
                return                        # the app shows it (and sends a missed part again)
        if dest == BROADCAST:
            if n_ok >= n_all:
                self.sys("<span style='color:green;'><i>✓✓ Broadcast delivered to %d of %d other node(s)</i></span>"
                         % (n_ok, n_all))
            else:
                self.sys("<span style='color:orange;'><i>Broadcast delivered to %d of %d other nodes%s</i></span>"
                         % (n_ok, n_all, (" - %s did not get it" % names_text(missed)) if missed else ""))
        elif cmd == ARQ_DELIVERED:
            self.sys("<span style='color:green;'><i>✓✓ Delivered to %s</i></span>" % node_name(dest))
        else:
            self.sys("<span style='color:red;'><i>✗ %s did not receive the message (offline?)</i></span>"
                     % node_name(dest))

    # ------------------------------------------------------------------ receive path
    def on_rx(self, raw, t):
        try:
            magic, sid, idx, total, plen, dest, src, data = unpack_frame(raw)
        except struct.error:
            return
        if magic != MAGIC_HUB or (src == self.my_id and not self._accept_own_src(dest)):
            return
        if not (valid_node(src) and (valid_node(dest) or dest == BROADCAST)):
            return
        self.stats['rx_frames'] += 1
        if total == TOTAL_MAC:
            if idx == MAC_POLL and plen >= 8:
                self._on_poll(dest, data, t, plen, src, sid)
            return
        if self.fo is None or src == self.hub_holder:
            # (v37) the hub is alive at this mode, even if this frame is for another node (only hubs send MAGIC_HUB;
            # forwarded data carries its original sender in src - with failover only the followed hub's own frames)
            self.hub_frame_t = t
            if self.switching is None:
                # (v38) any frame of the hub shows it runs this mode - not only a poll (2026-11-20 15:58: node C
                # decoded the hub's data after the switch but no poll, and went back to the old mode for 30 s first)
                self.hub_rx_t = t
                self.heard_since_switch = True
                self._relock_found(t)
        if dest != self.my_id and dest != BROADCAST:
            return
        if total == TOTAL_ARQ:
            if idx in (ARQ_ACK, ARQ_NACK, ARQ_UNKNOWN, ARQ_SNACK):
                self._apply_status(sid, HUB_ID, idx, plen, data, t)
            elif idx in (ARQ_DELIVERED, ARQ_FAILED):
                self._on_receipt(idx, sid, data, t, plen)
            elif idx == ARQ_CANCEL:
                self._on_cancel(sid, t)
            return
        if 0 < total <= MAX_CHUNKS and idx < total and plen <= PAYLOAD_SIZE:
            rs, done, ghost = self._rx_data(HUB_ID, sid, idx, total, plen, dest, src, data, t)
            if ghost or done:
                if ('ack', sid) not in self.ctrl_keys:
                    self.ctrl_keys.add(('ack', sid))
                    self.ctrl.append(('ack', sid))
            if done:
                try:
                    self._deliver_app(rs.src, rs.dest, rs.blob(), t)
                except Exception:
                    log.exception("deliver")

    def _accept_own_src(self, dest):
        """(v35) frames with this station's own id as sender are its own echo - except for hub E as a member of a
        network run by a node (MemberEngine): the acting hub's own frames carry src = HUB_ID too"""
        return False

    def _on_cancel(self, sid, t):
        key = (HUB_ID, sid)
        if key in self.cancelled:
            return                                   # second copy
        self.cancelled[key] = t
        while len(self.cancelled) > 200:
            self.cancelled.popitem(last=False)
        rs = self.rx.pop(key, None)
        self._mark_done_rx(key, t)
        log.info("RX-CANCEL %08x from %s (%s)", sid, node_name(rs.src) if rs else "?",
                 ("%d of %d chunks had arrived" % (len(rs.chunks), rs.total)) if rs else "not receiving it")
        if rs is not None and rs.total >= PROGRESS_MIN_CHUNKS:
            self.sys("<span style='color:gray;'><i>✖ %s cancelled a transfer to you (%d%% had arrived).</i></span>"
                     % (node_name(rs.src), 100 * len(rs.chunks) // rs.total))

    def _send_cancel(self, s, t):
        self._send_cancel_sid(s.sid, t)

    def _send_cancel_sid(self, sid, t):
        if ('cancel', sid) not in self.ctrl_keys:
            self.ctrl_keys.add(('cancel', sid))
            self.ctrl.append(('cancel', sid))

    def _forwarding(self, t):
        if t is None:
            return []
        return [m for m in self.sent_meta.values()
                if m.get('hub_has') is not None and m.get('notify') and not m.get('receipt')
                and not m.get('receipt_shown') and not m.get('cancelled') and m.get('sid') not in self.tx
                and m.get('bytes', 0) >= PROGRESS_MIN_CHUNKS * PAYLOAD_SIZE and t - m.get('t', t) < 3600.0]

    def _on_poll(self, dest, data, t, plen=47, src=HUB_ID, sid=0):
        ver, epoch, seq, grant, n = struct.unpack(">BHHHB", data[:8])
        if self.fo is not None and not self._fo_poll(dest, seq, t, src, sid):
            return                               # (v34) a poll of a lower hub: only a redirect, nothing else
        self.last_poll_heard = t
        lead, hub_build = (struct.unpack(">BH", data[44:47]) if plen >= 47 else (0, None))
        if hub_build != self.build16 and self.warned_build != hub_build:
            self.warned_build = hub_build
            log.warning("VERSION the hub: sdr_link.py build %s, protocol v%d - this node: build %04x, protocol v%d",
                        "?" if hub_build is None else "%04x" % hub_build, ver, self.build16, PROTOCOL_VERSION)
            self.sys("<span style='color:red;'><i>[Version] The hub runs a different version of the program than "
                     "this node. Copy the same program folder to every PC.</i></span>")
        if ver != PROTOCOL_VERSION and not self.warned_version:
            self.warned_version = True
            log.warning("VERSION the hub runs protocol v%d (this node v%d)", ver, PROTOCOL_VERSION)
        if self.hub_epoch is not None and epoch != self.hub_epoch:
            self._hub_restarted(t)
            self.dl_polls.clear()
            self._seq_last = None
        self.hub_epoch = epoch
        self._dl_note(seq, t)
        if plen >= 47:
            self._on_rate_fields(data[40:44], t)
        first = not self.heard_hub_ever
        self.heard_hub_ever = True
        self.heard_since_switch = True
        if self.switching is None:
            self.hub_rx_t = t                    # (v38)
            self._relock_found(t)
        if self.scan is not None:
            log.warning("RATE-SCAN: found the hub at %s after %.0f s", self.phy.rate_text(), t - self.scan.get('t0', t))
            self.sys("<span style='color:blue;'><i>[Rate] Found the hub at %s.</i></span>" % self.phy.rate_text())
            self.scan = None
            self._mode_remember(t)
        elif first:
            self._mode_remember(t)
        if dest != self.my_id or self.switching is not None or self.pending_switch is not None:
            return
        if self.last_seq is not None and not seq_newer(seq, self.last_seq):
            return                               # second copy of a poll we already answered
        self.last_seq = seq
        log.debug("POLL for us seq %d grant %d", seq, grant)
        self.stats['polls_for_us'] += 1
        n = min(n, LIST_MAX + 1)
        reqs = struct.unpack(">%dI" % n, data[8:8 + 4 * n]) if n else ()
        self.poll_todo = (seq, min(grant, self.phy.max_grant), reqs, t, lead or None)
        # grant 0 = discovery probe: the hub has not heard us. Repeated probes mean our replies
        # are not reaching the hub (uplink problem), even though we hear the hub fine.
        if grant == 0:
            self.probes_unanswered += 1
            self.fol_probes += 1                 # (v34) evidence for _fo_deaf_check
            if self.probes_unanswered >= 3 and not self.warned_one_way:
                self.warned_one_way = True
                self.sys("<span style='color:red;'><i>[Network] This node hears the hub, but the hub does not hear "
                         "this node (%d discovery polls, no reply received). Check this node's TX antenna and "
                         "attenuation, the same --band on every PC, and the hub's RX.</i></span>"
                         % self.probes_unanswered)
        else:
            self.probes_unanswered = 0
            self.warned_one_way = False
            self.fol_heard_me = True             # (v34) this hub hears this node (a real grant, not a probe)


    # ------------------------------------------------------------------ (v34) failover, node side
    def _fo_load(self, t):
        """first service with failover: what this station kept from an earlier run"""
        self._fo_ready = True
        self._fo_t0 = t
        st = self.fo.store
        self.max_term = max(self.max_term, int(st.get('term', 0) or 0))
        raw = st.get('hinf')
        if raw:
            try:
                self._set_hinf(check_hinf(raw.encode('utf-8'), st.get('orig')), raw.encode('utf-8'), t, quiet=True)
            except ValueError as e:
                log.warning("FAILOVER the stored succession list is not used: %s", e)

    def _set_hinf(self, d, raw, t, quiet=False):
        self.hinf = d
        self.hinf_raw = bytes(raw)
        letters = [a for a, _f in d['succ']]
        rank = letters.index(self.fo.letter) + 1 if self.fo.letter in letters else None
        changed = rank != self.my_rank
        self.my_rank = rank
        log.warning("FAILOVER HINF from E accepted (issued %s, successors %s): my rank %s",
                    time.strftime("%H:%M:%S", time.localtime(d['issued'])), ", ".join(letters) or "-", rank or "-")
        if changed and not quiet and rank is not None and not isinstance(self, ListenerEngine):
            self.sys("<span style='color:gray;'><i>[Failover] Hub E named this node successor #%d: if the hub fails, "
                     "this node takes over after %.0f s without it.</i></span>"
                     % (rank, TAKEOVER_BASE_S + (rank - 1) * TAKEOVER_STEP_S))

    def _on_hinf(self, raw, t):
        st = self.fo.store
        pinned = st.get('orig')
        try:
            d = check_hinf(raw, pinned)
        except ValueError as e:
            log.warning("FAILOVER HINF refused: %s", e)
            self.sys("<span style='color:orange;'><i>[Security] A succession list that hub E did not sign was "
                     "ignored (%s).</i></span>" % e)
            return
        if self.hinf is not None and d['issued'] < self.hinf['issued']:
            return                                   # an older list (forwarded by an acting hub)
        if not pinned:
            st.set(orig=d['orig'])
            log.warning("FAILOVER key of the original hub E pinned (%s...)", d['orig'][:16])
        st.set(hinf=bytes(raw).decode('utf-8'))
        self._set_hinf(d, raw, t)

    def _fo_poll(self, dest, seq, t, src, sid):
        """a poll arrived: which hub sent it, and does this node follow that hub?  False = ignore the poll"""
        term, rank, on = parse_netinfo(sid)
        if not on:
            term, rank = 0, 0
        key = hub_key(term, rank)
        rf = self.refused_hub
        if rf is not None and rf == (src, key):
            return False                         # a hub this node refused: as if not heard (the takeover countdown runs)
        dh = self.deaf_hub
        if dh is not None and src == dh[0] and t < dh[2]:
            if self.fol is not None and t - self.fol['t'] < FOLLOW_TIMEOUT_S:
                self._fo_alive_hub_t = t         # (no takeover while a hub is heard, even one ignored here)
                return False                     # a hub that did not let this node in (see _fo_deaf_check)
            # the hub this node went back to is gone: better this one than none - try it again
            log.warning("FAILOVER the hub run by %s is heard again and no other hub is - trying it again",
                        station_name(src))
            self.deaf_hub = None
        f = self.fol
        if f is not None and src != f['holder'] and key < f['key'] and t - f['t'] < FOLLOW_TIMEOUT_S:
            # a lower hub (split brain): do not answer it - except, now and then, to tell it about the better one.
            # Only once the better hub has let this node in: a hub that cannot hear the nodes (e.g. a node that
            # took over because its own receiver failed) must not make a working hub step down.
            self.other_hub = (term, src, t)
            # (a member, or at least polled with a grant: the better hub hears this node - two-way link proven)
            if dest == self.my_id and t - self.redirect_t.get(src, -1e9) >= REDIRECT_EVERY_S and \
                    (self._fo_member() or self.fol_heard_me):
                self.redirect_t[src] = t
                self._send_redirect(seq, t)
                log.warning("FAILOVER redirect sent to the hub run by %s (term %d): this node follows the one run "
                            "by %s (term %d)", station_name(src), term, station_name(f['holder']), f['term'])
            return False
        if f is None or src != f['holder'] or key != f['key']:
            self.fol_since = t
            self.fol_heard_me = False
            self.fol_probes = 0
            if f is not None:
                log.warning("FAILOVER hub change: the network is run by %s, term %d (was %s, term %d)",
                            station_name(src), term, station_name(f['holder']), f['term'])
                if src != f['holder']:
                    self.sys("<span style='color:blue;'><i>[Failover] The network is now run by %s (term %d)."
                             "</i></span>" % ("hub E" if src == HUB_ID else "Node " + node_name(src), term))
                self.last_hub_change = t
            self.hub_holder = src
        t0 = f['t0'] if f is not None and src == f['holder'] and key == f['key'] else self.last_real_poll
        self.fol = {'holder': src, 'key': key, 'term': term, 'rank': rank, 't': t, 't0': t0,
                    'e_member': bool(on and sid & NETINFO_E_MEMBER)}       # (v35)
        self.last_real_poll = t
        if term > self.max_term:
            self.max_term = term
            self.fo.store.set(term=term)
        return True

    def _send_redirect(self, seq, t):
        f = self.fol
        payload = struct.pack(">BHHHBB", PROTOCOL_VERSION, self.epoch, seq, 0, 0, 0).ljust(45, b"\x00") + \
            struct.pack(">H", self.build16)
        end = pack_frame(MAGIC_NODE, nodeinfo(NI_OTHER_HUB, f['term'], f['holder']), MAC_END, TOTAL_MAC, len(payload),
                         HUB_ID, self.my_id, payload)
        self.pacer.push([end] * END_COPIES, t, trail=True)

    def _end_nodeinfo(self, t):
        """END frame sid: another hub heard; role move confirmed"""
        if self.fo is None:
            return 0
        flags = term = holder = 0
        oh = self.other_hub
        if oh is not None and t - oh[2] < OTHER_HUB_KEEP_S:
            flags |= NI_OTHER_HUB
            term, holder = oh[0], oh[1]
        if self.move_for_me is not None:
            flags |= NI_MOVE_ACK
        if self.fo.auto_hub:
            flags |= NI_AUTOHUB                      # (v35) this station can take listening turns / be chosen as hub
            if self.sniff_req is not None and self.sniff_req.get('start') is None:
                flags |= NI_SNIFF_ACK                # (v35) "my listening turn starts right after this reply"
        return nodeinfo(flags, term, holder)

    def _fo_endorsed(self, pub, t):
        """the hub sent its public key (PUB:): may this node authenticate with it?"""
        fpr = key_fpr(pub)
        holder = self.hub_holder
        st = self.fo.store
        pinned = st.get('orig')
        if holder == HUB_ID:
            if pinned and pinned != fpr:
                return self._fo_refuse(t, "its key is not the key of hub E that this node knows")
            if not pinned:
                st.set(orig=fpr)
                log.warning("FAILOVER key of the original hub E pinned at first contact (%s...)", fpr[:16])
            log.info("FAILOVER endorsement OK: hub E (key %s...)", fpr[:12])
            return True
        name = node_name(holder)
        listed = dict((self.hinf or {}).get('succ', []))
        if name in listed:
            if listed[name] == fpr:
                log.warning("FAILOVER endorsement OK: Node %s was named successor by hub E", name)
                self.sys("<span style='color:blue;'><i>[Security] Node %s is a successor endorsed by hub E - "
                         "authenticating.</i></span>" % name)
                return True
            return self._fo_refuse(t, "Node %s's key is not the one hub E named for it" % name)
        log.warning("FAILOVER NOT ENDORSED: Node %s runs the hub, but hub E did not name it (%s) - connecting anyway",
                    name, "no succession list known" if self.hinf is None else "not in the list")
        self.sys("<span style='color:orange;'><i>[Security] Node %s runs the network, but hub E never named it as a "
                 "successor - connecting anyway.</i></span>" % name)
        return True

    def _fo_refuse(self, t, why):
        self.refused_epoch = self.hub_epoch
        self.auth_state = None
        if self.fol is not None:
            self.refused_hub = (self.hub_holder, self.fol['key'])
            self.last_real_poll = self.fol.get('t0', self.fol['t'])  # the countdown runs from the last good hub
        log.warning("FAILOVER REFUSED the hub run by %s: %s - its polls are ignored from now on",
                    station_name(self.hub_holder), why)
        hint = ""
        if self.hub_holder == HUB_ID and self.fo.store.folder:
            hint = (" If hub E's key was renewed on purpose (its failover_state folder deleted), delete %s on this PC "
                    "too and restart." % self.fo.store.folder)
        self.sys("<span style='color:red;'><i>[Security] Not connecting to the hub run by %s: %s.%s</i></span>"
                 % (station_name(self.hub_holder), why, hint))
        return False

    def _fo_member(self):
        """authenticated with the hub this node follows"""
        return self.hub_key is not None and self.auth_state is None

    def _fo_deaf_check(self, t):
        """(v34) this node follows a new hub but has not been let in for HUB_PROVE_S while it still hears another
        hub: the new one probably cannot hear the nodes - go back to the other one"""
        f = self.fol
        if self.fol_since is None or f is None:
            return
        if self._fo_member():
            self.fol_since = None
            return
        if self.fol_heard_me:
            return                               # it hears this node: authentication is only slow (collisions...)
        if self.fol_probes < DEAF_MIN_PROBES:
            return                               # too few of its probes arrived to judge (two hubs at once collide)
        oh = self.other_hub
        if t - self.fol_since < HUB_PROVE_S or oh is None or t - oh[2] > OTHER_HUB_KEEP_S:
            return
        self.deaf_hub = (f['holder'], f['key'], t + DEAF_IGNORE_S)
        log.warning("FAILOVER the hub run by %s (term %d) has not heard this node for %.0f s (only discovery probes) "
                    "while the hub run by %s (term %d) is still heard - going back to that one, ignoring the first "
                    "for %.0f s",
                    station_name(f['holder']), f['term'], t - self.fol_since, station_name(oh[1]), oh[0],
                    DEAF_IGNORE_S)
        self.sys("<span style='color:orange;'><i>[Failover] %s claims the hub role but does not answer this node - "
                 "staying with %s.</i></span>" % (station_name(f['holder']), station_name(oh[1])))
        self.fol = None
        self.fol_since = None

    def _fo_tick(self, t):
        """every service call.  True = this station changes role now"""
        if not self._fo_ready:
            self._fo_load(t)
        if self.sniff_req is not None and self._sniff_tick(t):
            return True                              # (v35) a listening turn starts: another engine runs now
        if not isinstance(self, ListenerEngine):
            self._fo_deaf_check(t)
        mv = self.move_for_me
        if mv is not None:
            if t >= mv['go']:
                self.move_for_me = None
                if t - mv['last'] <= 2.5:
                    self._fo_moved = True            # (v35) the new hub knows it got the role by a planned move
                    return self._fo_become_hub(t, mv['term'] + 1, "the hub role was handed to this station")
                log.warning("FAILOVER role move for this station dropped: its announcement stopped")
            return False
        return self._fo_takeover_check(t)

    # ------------------------------------------------------------------ (v35) listening turns, node side
    def _sniff_asked(self, gain, t, expect=0):
        """the hub asks for a listening turn (poll phase 5).  Accepted: the next END says so (NI_SNIFF_ACK) and the
        turn starts once that reply is on the air (_respond sets 'start')."""
        req = self.sniff_req
        if req is not None:
            req['t'] = t                             # (repeated in every poll until our confirmation arrives)
            return
        why = None
        if self.switching is not None or self.pending_switch is not None or getattr(self, 'trial', None) is not None:
            why = "a rate change is under way"
        elif self.move_for_me is not None:
            why = "the hub role is moving to this station"
        elif t - self.sniff_last < SNIFF_COOLDOWN_S:
            why = "this station had a listening turn %.0f s ago" % (t - self.sniff_last)
        elif self.engine_request is None:
            why = "no platform to switch engines (internal)"
        if why is not None:
            if t - getattr(self, '_sniff_refused_t', -1e9) > 20.0:
                self._sniff_refused_t = t
                log.warning("SNIFF request from the hub not taken: %s", why)
            return
        self.sniff_req = {'gain': int(gain), 't': t, 't0': t, 'start': None, 'expect': int(expect)}
        log.warning("SNIFF the hub asks for a listening turn (start gain %d dB) - confirming in the next reply", gain)

    def _sniff_tick(self, t):
        """True = the listening turn starts now (this engine is suspended)"""
        req = self.sniff_req
        if req['start'] is None:
            if t - req['t'] > 3.0 or t - req['t0'] > SNIFF_ASK_S + 2.0:
                log.warning("SNIFF request dropped: the hub stopped asking before this station could confirm")
                self.sniff_req = None
            return False
        if t < req['start']:
            return False
        self.sniff_req = None
        new = SniffEngine(self, req['gain'], t, req.get('expect', 0))
        log.warning("SNIFF listening turn #%d starts (start gain %d dB): RX on this station's own TX frequency, TX "
                    "parked at %.3f GHz", self.sniff_turns + 1, req['gain'], SNIFF_PARK_HZ / 1e9)
        self.sys("<span style='color:gray;'><i>[Auto hub] Measuring how well this station hears the others (about "
                 "%.0f s; messages wait meanwhile).</i></span>" % (2 * SNIFF_PHASE_S + 2))
        self.sniff_turns += 1
        try:
            self.engine_request(new)
        except Exception:
            log.exception("SNIFF could not start the listening turn")
            return False
        return True

    def _sniff_resume(self, t, report):
        """the listening turn is over: this engine runs again and sends the hub what it measured"""
        self.sniff_last = t
        # the hub knew we were away: no "hub lost" (scan, takeover countdown), no downlink loss for the missed polls
        self.last_poll_heard = max(self.last_poll_heard, t)
        self.last_real_poll = max(self.last_real_poll, t)
        if self.fol is not None:
            self.fol['t'] = max(self.fol['t'], t)
        self.dl_polls.clear()
        self._seq_last = None
        self.poll_todo = None
        self._last_house = -1e9
        try:
            raw = json.dumps(report, separators=(",", ":"), sort_keys=True).encode('utf-8')
            self._send_internal(b'HMEA', raw, HUB_ID, t)
            log.warning("SNIFF report queued for the hub (%d bytes): %s", len(raw), raw.decode('utf-8')[:600])
        except Exception:
            log.exception("SNIFF report")

    def _fo_home_track(self, t):
        """(v38) since when this node's flowgraph has been up at the lowest mode (None: it is not there)"""
        if not self.rates or self.switching is not None or self.pending_switch is not None or \
                self.cur_mode() != mode_ladder(self.rates)[0]:
            self._fo_home_t = None
        elif getattr(self, '_fo_home_t', None) is None:
            self._fo_home_t = t
        return getattr(self, '_fo_home_t', None)

    def _fo_due(self, t):
        """(v38) this node is a successor and its "no hub heard" wait has run out: the search for the hub stays at
        the lowest mode (where an acting hub starts) instead of trying the other modes again"""
        if self.fo is None or self.my_rank is None or self.last_real_poll < 0 or t < self.fo.cooldown_until:
            return False
        wait = TAKEOVER_BASE_S + (self.my_rank - 1) * TAKEOVER_STEP_S
        return t - max(self.last_real_poll, self._fo_sdr_back, self._fo_alive_hub_t) >= wait

    def _fo_takeover_check(self, t):
        home_t = self._fo_home_track(t)
        if self.my_rank is None or self.last_real_poll < 0 or t < self.fo.cooldown_until:
            return False                 # not a successor / never had a network in this run / just gave a role up
        if self.switching is not None or self.pending_switch is not None or getattr(self, 'trial', None) is not None:
            return False
        if not self._fo_own_sdr_ok(t):
            return False                 # our own SDR delivers nothing: that is not the hub's fault
        wait = TAKEOVER_BASE_S + (self.my_rank - 1) * TAKEOVER_STEP_S
        if self.fol is not None and self.fol.get('e_member'):
            wait += E_MEMBER_EXTRA_S         # (v35) hub E was a member of the silent hub's network: E goes first
        quiet = t - max(self.last_real_poll, self._fo_sdr_back, self._fo_alive_hub_t)
        if quiet < wait:
            if quiet > 10.0 and t - self._fo_said >= 10.0:
                self._fo_said = t
                log.warning("FAILOVER takeover in %.0f s (rank %d) unless a hub is heard", wait - quiet, self.my_rank)
            return False
        if self.rates and self.cur_mode() != mode_ladder(self.rates)[0]:
            return False                 # looking at another rate: take over at the lowest one (all go there)
        if self.rates:
            # (v38) the ranks' head start is kept at the lowest mode too: #1 listens there FO_HOME_LISTEN_S, #2
            # FO_HOME_STEP_S longer - by then #1 is the acting hub and #2 hears its polls and joins it
            need = FO_HOME_LISTEN_S + (self.my_rank - 1) * FO_HOME_STEP_S
            if home_t is None or t - home_t < need:
                if t - self._fo_said >= 10.0:
                    self._fo_said = t
                    log.warning("FAILOVER takeover in %.0f s (rank %d): listening at %s first in case a successor "
                                "ranked higher has taken over", need - (0 if home_t is None else t - home_t),
                                self.my_rank, mode_text(mode_ladder(self.rates)[0]))
                return False
        return self._fo_become_hub(t, self.max_term + 1, "no hub heard for %.0f s" % quiet, takeover=True)

    def _fo_own_sdr_ok(self, t):
        """(v34) does this station's own SDR deliver samples (level output)?  While it does not, no takeover; and when
        it delivers again, the "no hub heard" countdown starts afresh - the hub was not heard because our own radio
        was dead (2026-10-29 simulation: a node whose SDR was unplugged for 100 s took over the moment it was back)"""
        if self.phy.watch_levels and (self.last_level_t is None or t - self.last_level_t > 3.0):
            if not self._fo_sdr_dead:
                self._fo_sdr_dead = True
                log.warning("FAILOVER this station's own SDR delivers no samples - no takeover while it is so")
            return False
        if self._fo_sdr_dead:
            self._fo_sdr_dead = False
            self._fo_sdr_back = t
            log.warning("FAILOVER this station's own SDR delivers samples again - the takeover countdown starts afresh")
        return True

    def _fo_carry(self, t, handover=False):
        """what the acting hub takes over from this node: keys, queued and unconfirmed messages, the list.
        (v36) After a planned hand-over (`handover`) hub E is not gone: it joins as a member (--auto-hub) or takes the
        role back later - this node's messages for E go along and reach E then (ActingHubEngine._fo_resend).  Only
        after a takeover (E fell silent) are they dropped, with the orange line as before."""
        resend = list(self.resend)
        for meta in self.sent_meta.values():
            if meta.get('hub_has') is not None and meta.get('notify') and not meta.get('receipt') \
                    and not meta.get('resent') and 'plain' in meta and meta.get('sid') not in self.tx:
                meta['resent'] = True
                resend.append((meta['hub_has'], meta['plain'][0], meta['plain'][1]))
        for s in self.tx.values():
            if s.meta.get('notify') and 'plain' in s.meta and (s.dest != HUB_ID or handover):
                resend.append((s.dest, s.meta['plain'][0], s.meta['plain'][1]))
        if handover:
            for header, payload, meta, _t0 in self.pending.get(HUB_ID, ()):
                if meta.get('notify'):
                    resend.append((HUB_ID, header, payload))
            kept = sum(1 for d, _h, _p in resend if d == HUB_ID)
            if kept:
                log.warning("FAILOVER %d message(s) for hub E kept: they go to E once it is in the network again",
                            kept)
                self.sys("<span style='color:gray;'><i>[Failover] %d message(s) for hub E will be delivered when E is "
                         "in the network again (as a member, or as the hub).</i></span>" % kept)
        else:
            dropped = len(self.pending.get(HUB_ID, ())) + sum(1 for s in self.tx.values() if s.dest == HUB_ID
                                                              and s.meta.get('notify'))
            if dropped:
                self.sys("<span style='color:orange;'><i>[Failover] %d message(s) for hub E could not be delivered "
                         "(hub E is gone).</i></span>" % dropped)
        return {'peer_keys': dict(self.peer_keys), 'resend': resend, 'hinf': self.hinf, 'hinf_raw': self.hinf_raw,
                'pending': {d: list(v) for d, v in self.pending.items() if d != HUB_ID}}

    def _fo_become_hub(self, t, term, why, takeover=False):
        new = self._spawn(ActingHubEngine, local_id=self.my_id, term=term, rank=self.my_rank or 255,
                          carry=self._fo_carry(t, handover=not takeover))
        new.last_hub_change = t                      # messages re-sent to this node now may be duplicates
        self.fo.store.set(term=term)
        log.warning("FAILOVER %s: %s - this node becomes the hub (term %d, rank %s)",
                    "TAKEOVER" if takeover else "HAND-OVER", why, term, self.my_rank or "-")
        self.sys("<span style='color:blue;'><b>[Failover] %s - this node now runs the network (term %d).</b> Chat "
                 "goes on as before; the other nodes join in a few seconds.</span>"
                 % ("No hub heard for a while" if takeover else "The hub role was handed to this node", term))
        self.change_role(new, 'hub', t, why)
        return True

    def _fo_custody(self, t):
        """(v34) a new hub: messages the old hub had but did not confirm are sent again once authenticated"""
        n = 0
        for meta in list(self.sent_meta.values()):
            if meta.get('hub_has') is not None and meta.get('notify') and not meta.get('receipt') \
                    and not meta.get('receipt_shown') and not meta.get('resent') and 'plain' in meta \
                    and meta.get('sid') not in self.tx:
                meta['resent'] = True
                meta['receipt_shown'] = True
                self.resend.append((meta['hub_has'], meta['plain'][0], meta['plain'][1]))
                n += 1
        if n:
            log.warning("FAILOVER %d unconfirmed message(s) will be re-sent through the new hub", n)

    def _fo_flush_resend(self, t):
        items, self.resend = self.resend, []
        for dest, header, payload in items:
            log.warning("FAILOVER re-sending a %s to %s (the hub changed before confirming it) | msg %s",
                        KIND_NAMES.get(split_header(header)[0], 'message'), node_name(dest), msg_id(header, payload))
            self.sys("<span style='color:gray;'><i>[Failover] Re-sending your %s to %s (the hub changed before it "
                     "confirmed delivery).</i></span>" % (KIND_NAMES.get(split_header(header)[0], 'message'),
                                                         "everyone" if dest == BROADCAST else node_name(dest)))
            self.send_user(dest, header, payload, t, {'resent': True})

    # ------------------------------------------------------------------ adaptive rate (v27)
    def _dl_note(self, seq, t):
        """Every POLL goes out in POLL_COPIES copies, and every poll has the next sequence number (all nodes hear
        all polls): counting the copies we hear per sequence number gives the downlink frame loss, which we report
        to the hub in every END."""
        if self._seq_last is None:
            self._seq_unwrapped = seq
        else:
            d = (seq - self._seq_last) & 0xFFFF
            if d < 0x8000:
                self._seq_unwrapped += d
            else:
                return                                    # an old copy
        self._seq_last = seq
        self.dl_polls.append((t, self._seq_unwrapped))
        while self.dl_polls and t - self.dl_polls[0][0] > 30.0:
            self.dl_polls.popleft()

    def dl_loss(self):
        """(v33) share of POLLS of which no copy arrived, over the last 30 s (the first and the last sequence number
        in the window are left out).  v27..v32 counted lost COPIES: one lost copy of two still delivers the poll,
        and a node that sends a lot loses single copies to its own transmitter (2026-10-15: B reported ">10%"
        while it answered 100% of its polls) - that made the hub hold or step down for nothing."""
        if len(self.dl_polls) < 12:
            return None
        lo, hi = self.dl_polls[0][1], self.dl_polls[-1][1]
        if hi - lo < 11:
            return None
        got = len({q for (_t, q) in self.dl_polls if lo < q < hi})
        return max(0.0, 1.0 - got / float(hi - lo - 1))

    def _on_rate_fields(self, f, t):
        cur, tgt, phase, cd = f[0], f[1], f[2], f[3]
        if phase == SNIFF_PHASE:
            # (v35) the hub asks station `tgt` for a listening turn, starting at gain `cd` dB; byte 40 = the stations
            # it should hear (bit n-1 = node n, bit 7 = E) - docs/AUTOHUB.md 3
            if self.fo is not None and self.fo.auto_hub and tgt == (self.my_id & 0xFF):
                self._sniff_asked(cd, t, cur)
            return
        if phase == ROLE_PHASE:
            # (v34) role move: the hub role goes to station `tgt` when the countdown ends
            self.rate_ack = None
            if self.fo is not None and tgt == (self.my_id & 0xFF):
                if self.move_for_me is None:
                    log.warning("FAILOVER role move: the hub role comes to this station in %.1f s - confirming", cd * 0.1)
                self.move_for_me = {'go': t + cd * 0.1, 'last': t,
                                    'term': self.fol['term'] if self.fol else self.max_term}
            return
        # (v37) bit 7 of byte 40: the hub's mode was set by hand (it stays there; no trial for a switch to it)
        manual = bool(cur & 0x80)
        cur &= 0x7F
        if manual and 1 <= cur <= len(MODE_TABLE):
            self.hub_manual = (MODE_TABLE[cur - 1], t)
        elif not manual:
            self.hub_manual = None
        tr = getattr(self, 'trial', None)
        if phase == 3:
            # (v33) the hub is trying the mode we run at; tgt is the mode it goes back to if the trial fails
            self.rate_ack = None
            if tr is not None:
                tr['hub_says'] = t
            return
        if not tgt or not phase:
            self.rate_ack = None                  # nothing announced (or the hub cancelled)
            if tr is not None and tr.get('up_t') is not None and cur == (mode_code(self.cur_mode()) or 0) + 1:
                # (v33) the hub polls at our mode without 'trial': it kept the mode, the trial is over
                log.warning("RATE-TRIAL: the hub kept %s - trial over", mode_text(self.cur_mode()))
                self.trial = None
            return
        rate = MODE_TABLE[tgt - 1] if 1 <= tgt <= len(MODE_TABLE) else None
        if not self.adaptive() or rate is None or rate not in self.rates or rate == self.cur_mode():
            return                                # we cannot follow: we do not confirm, so the hub will not switch
        if phase == 1:
            if self.rate_ack != rate:
                log.warning("RATE-ANNOUNCE heard: the hub wants %s - confirming", mode_text(rate))
            self.rate_ack = rate
        elif phase == 2 and self.pending_switch is None:
            self.pending_switch = (rate, t + cd * 0.1, manual)   # (v37) manual: the hub does not try it, it stays
            self.poll_todo = None
            log.warning("RATE-GO heard: switching to %s in %.1f s", mode_text(rate), cd * 0.1)

    def _rate_service(self, t):
        """True while the node cannot take part (switching, or waiting for the moment to switch)."""
        if self.switching is not None:
            if self._switch_progress(t):
                return True
        if self.pending_switch is not None:
            if t < self.pending_switch[1]:
                return True
            rate = self.pending_switch[0]
            manual = len(self.pending_switch) > 2 and self.pending_switch[2]
            self.pending_switch = None
            self.rate_ack = None
            self.prev_rate = self.cur_mode()
            self._apply_rate(rate, t, "the hub switched the network" + (" (set by hand)" if manual else ""))
            self.heard_since_switch = False
            self.switch_missed_go = False
            if manual:
                self.trial = None                # (v37) a mode set by hand is no trial: the hub stays there
                self.hub_manual = (as_mode(rate), t)
            else:
                self._trial_begin(self.prev_rate, rate, t)
            self.last_poll_heard = t                 # look for the hub at the new rate from now
            return True
        if not self.adaptive():
            return False
        if self._started is None:
            self._started = t
        if not self._mem_loaded:
            self._mode_load(t)                       # (v37) where the hub was in the last run
        quiet = t - max(self.hub_alive_t(), self._started)      # (v37: any frame of the hub, and our own burst)
        if self.scan is None:
            if self.rate_ack is not None and quiet > MISSED_GO_S and self.rate_ack != self.cur_mode():
                # the hub announced a switch and then went quiet: we missed its 'go' - follow it now
                rate = self.rate_ack
                self.rate_ack = None
                self.prev_rate = self.cur_mode()
                log.warning("RATE: the hub announced %s and has not been heard for %.0f s - missed its 'go', "
                            "following", mode_text(rate), quiet)
                self._apply_rate(rate, t, "the hub switched the network (its 'go' was missed)")
                self.heard_since_switch = False
                self.switch_missed_go = True         # (v37) the hub may be gone, not switched: no 'go back' guess
                self._trial_begin(self.prev_rate, rate, t)
                self.last_poll_heard = t
                return True
            tr = getattr(self, 'trial', None)
            if tr is not None:
                # (v33) during the hub's trial of a step up: if the hub falls silent, the trial failed (or the new
                # mode does not reach us) - go back to the old mode by ourselves, where the hub goes too
                if self.cur_mode() != tr['mode']:
                    self.trial = None
                elif tr.get('up_t') is not None and t - max(self.hub_alive_t(), tr['up_t']) > NODE_TRIAL_LOST_S:
                    self.trial = None
                    gone = t - max(self.hub_alive_t(), tr['up_t'])
                    log.warning("RATE-TRIAL: hub not heard for %.0f s at %s during its trial - back to %s",
                                gone, mode_text(tr['mode']), mode_text(tr['prev']))
                    self.sys("<span style='color:orange;'><i>[Rate] The hub is not heard at %s - going back to %s "
                             "with it.</i></span>" % (mode_text(tr['mode']), mode_text(tr['prev'])))
                    self.prev_rate = self.cur_mode()
                    self._apply_rate(tr['prev'], t, "the hub's trial of %s ended" % mode_text(tr['mode']))
                    self.last_poll_heard = t
                    self.trial_back_t = t                # (v37) the hub comes back here: wait for it a while
                    return True
                elif t - tr['t0'] > TRIAL_MAX_S + 30.0:
                    self.trial = None                # the hub never said: carry on normally
            sdr_down = self.phy.watch_levels and (self.last_level_t is None or t - self.last_level_t > 3.0)
            if not self.heard_hub_ever:
                scan_after = SCAN_START_S            # (v37) never heard since the start: it may run elsewhere
            elif self.cur_mode() == mode_ladder(self.rates)[0]:
                scan_after = SCAN_AFTER_S
            else:
                scan_after = SCAN_AFTER_HIGH_S
            if not self.heard_since_switch:
                # (v37) just switched by the hub's order: its flowgraph restart may take a few seconds longer
                scan_after = max(scan_after, 12.0)
            if t - getattr(self, 'trial_back_t', -1e9) < SCAN_BACK_S + 15.0:
                # (v37) back from a trial the hub was not heard in: the hub returns here too (or, with failover, a
                # new hub starts at the lowest mode) - do not leave at once
                scan_after = max(scan_after, SCAN_BACK_S)
            tr_now = getattr(self, 'trial', None)
            if tr_now is not None and tr_now.get('up_t') is not None and self.cur_mode() == tr_now['mode']:
                scan_after = 1e9                     # (v37) during a trial its own watchdog above decides
            hm = self.hub_manual
            if hm is not None and hm[0] == self.cur_mode() and t - hm[1] < 600.0 and self.heard_hub_ever and \
                    self.heard_since_switch:
                # (v37) the hub's mode was set by hand and this node runs it: the hub stays here - wait longer
                # (its SDR may be restarting) before searching the other modes
                scan_after = max(scan_after, MANUAL_WAIT_S)
            if self._relock_due(t, quiet, sdr_down, tr_now):
                return True
            if quiet > min(scan_after, SCAN_AFTER_S) and sdr_down:
                # (v32b) our own SDR delivers no samples (2026-10-15: node A's SDR dropped off Ethernet): the hub
                # did not change rate - wait for the flowgraph to come back instead of restarting it at other rates
                if t - getattr(self, 'scan_hold_said', -1e9) > 30.0:
                    self.scan_hold_said = t
                    log.warning("RATE-SCAN held: no samples from our own SDR - waiting for it, not searching other rates")
            elif quiet > scan_after:
                self._scan_start(t, quiet)
                return True
            elif self.heard_hub_ever and quiet < 2.0:
                self._mode_remember(t)
            return False
        sc = self.scan
        rest = sc.get('rest_until')
        if rest is not None:
            if t < rest:
                return False
            sc['rest_until'] = None
            self._scan_next(t)
            return False
        dwell = sc['first_dwell'] if sc.get('first_dwell') and sc['i'] == 1 else SCAN_DWELL_S
        if t - sc['since'] > dwell:
            if self._fo_due(t):
                # (v38) a successor whose wait ran out goes to (and stays at) the lowest mode, where it takes over
                if self.cur_mode() != sc['home']:
                    log.warning("FAILOVER no hub heard for the successor's wait: back to %s, where an acting hub "
                                "starts", mode_text(sc['home']))
                    self._apply_rate(sc['home'], t, "failover: back to the lowest mode")
                    sc['since'] = t + SWITCH_MAX_WAIT_S
                return False
            self._scan_next(t)
        return False

    # ---- (v38) the hub was here a moment ago: restart our own receiver at the same mode before searching
    def _relock_due(self, t, quiet, sdr_down, tr_now):
        if sdr_down or quiet <= RELOCK_AFTER_S or self.scan is not None or self.rate_ack is not None:
            return False
        if self.fo is not None:
            return False                         # with --failover a silent hub may have handed over: v37 as it was
        if tr_now is not None and tr_now.get('up_t') is not None and self.cur_mode() == tr_now['mode']:
            return False                         # during the hub's trial its own watchdog decides
        if self.hub_rx_t <= self.mode_t or t - self.hub_rx_t > RELOCK_AFTER_S + 30.0:
            return False                         # not heard at this mode since this flowgraph started
        if t - self.relock_t < RELOCK_EVERY_S:
            return False
        self.relock_t = t
        self.relock_wait = True
        log.warning("RATE-RELOCK: hub not heard for %.0f s at %s (heard there until %.0f s ago) - restarting this "
                    "node's receiver at the same mode before searching the others", quiet, self.phy.rate_text(),
                    t - self.hub_rx_t)
        self.sys("<span style='color:orange;'><i>[Rate] Lost the hub's signal at %s - restarting the receiver."
                 "</i></span>" % self.phy.rate_text())
        self._apply_rate(self.cur_mode(), t, "restarting the receiver after losing the hub's signal")
        self.switching['relock'] = True
        self.last_poll_heard = t
        return True

    def _relock_found(self, t):
        if self.relock_wait:
            self.relock_wait = False
            log.warning("RATE-RELOCK: hub heard again at %s, %.1f s after the restart", self.phy.rate_text(),
                        t - self.relock_t)
            self.sys("<span style='color:blue;'><i>[Rate] Hub heard again.</i></span>")

    # ---- (v37) looking for the hub: every mode in turn, the likeliest first
    def _scan_order(self, t):
        """the modes to look at, the likeliest first, then the others from the fastest down; the current mode
        comes last (this node has just been listening there)"""
        ladder = mode_ladder(self.rates)
        cur = self.cur_mode()
        hm = self.hub_manual
        if not self.heard_hub_ever:
            # a node that starts late: where the hub was in the last run, then where a hub starts
            first = [self.mem_mode, ladder[0]]
        else:
            # lost it: a mode set by hand stays; a switch it announced; otherwise the hub goes to the LOWEST mode
            # when it loses a node (automatic) - then the mode before the last switch
            first = [hm[0] if hm is not None and t - hm[1] < 600.0 else None, self.rate_ack, ladder[0],
                     self.prev_rate, self.mem_mode]
        order = [r for r in dict.fromkeys(first + ladder[::-1]) if r is not None and r in ladder and r != cur]
        return order + [cur]

    def _scan_start(self, t, quiet):
        self.relock_wait = False                 # (v38) the restart at the same mode did not bring the hub back
        order = self._scan_order(t)
        first_dwell = None
        prev = self.prev_rate
        home = mode_ladder(self.rates)[0]
        hm = self.hub_manual
        if not self.heard_since_switch and prev is not None and prev in order and prev != self.cur_mode() and \
                mode_speed(self.cur_mode()) > mode_speed(prev) and not getattr(self, 'switch_missed_go', False):
            # (v37) not a single frame of the hub since the switch it ordered: it goes back to the mode before it
            # (failed trial, nobody heard, or a mode set by hand no node could follow) - wait there first
            order = [prev] + [r for r in order if r != prev]
            first_dwell = SCAN_BACK_S
        elif self.heard_hub_ever and (hm is None or t - hm[1] > 600.0) and home in order and order[0] == home:
            # (v37) lost an automatic hub: it comes down to the lowest mode for a lost node - wait there first
            first_dwell = SCAN_HOME_WAIT_S
        self.scan = {'order': order, 'i': 0, 'since': t, 'home': home, 'round': 0,
                     'rest_until': None, 't0': t, 'first_dwell': first_dwell}
        log.warning("RATE-SCAN: hub not heard for %.0f s at %s%s - looking at %s (%.0f s each%s)",
                    quiet, self.phy.rate_text(), "" if self.heard_hub_ever else " (not heard since this node started)",
                    ", ".join(mode_text(r) for r in order), SCAN_DWELL_S,
                    ", %.0f s at %s first" % (first_dwell, mode_text(order[0])) if first_dwell else "")
        self.sys("<span style='color:orange;'><i>[Rate] Hub not heard for %.0f s at %s - looking for it at the other "
                 "modes (%s), %.0f s each.</i></span>" % (quiet, self.phy.rate_text(),
                                                         ", ".join(mode_text(r) for r in order), SCAN_DWELL_S))
        self._scan_next(t)

    def _scan_next(self, t):
        sc = self.scan
        n = len(sc['order'])
        if sc['i'] and sc['i'] % n == 0:
            sc['round'] += 1
            if sc['round'] >= SCAN_FAST_ROUNDS and sc.get('rest_until') is None and not sc.get('rested'):
                # (v37) the hub was not found in SCAN_FAST_ROUNDS rounds (it may be off): wait at the lowest mode,
                # where a hub starts, before the next round - fewer flowgraph restarts
                home = sc['home']
                sc['rested'] = True
                sc['rest_until'] = t + SCAN_REST_S + (SWITCH_MAX_WAIT_S if home != self.cur_mode() else 0.0)
                if home != self.cur_mode():
                    self._apply_rate(home, t, "waiting for the hub at the lowest mode")
                log.warning("RATE-SCAN: no hub in %d rounds (%.0f s) - waiting %.0f s at %s, then the next round",
                            sc['round'], t - sc['t0'], SCAN_REST_S, mode_text(home))
                return
            sc['rested'] = False
        rate = sc['order'][sc['i'] % n]
        sc['i'] += 1
        if rate != self.cur_mode():
            self._apply_rate(rate, t, "looking for the hub")
        sc['since'] = t + (SWITCH_MAX_WAIT_S if self.switching is not None else 0.0)

    # ---- (v37) the hub's mode, remembered across runs
    def _mode_load(self, t):
        self._mem_loaded = True
        if not self.mode_file:
            return
        try:
            with open(self.mode_file, "r", encoding="utf-8") as f:
                d = json.load(f)
            mode = (int(d['mode'][0]), int(d['mode'][1]))
            age = time.time() - float(d['wall'])
            if mode in mode_ladder(self.rates) and 0 <= age < MODE_MEMORY_S:
                self.mem_mode = mode
                if d.get('manual'):
                    self.hub_manual = (mode, t)       # the hub was set to it by hand: it is probably still there
                log.warning("RATE-MEMORY the hub ran at %s %.0f min ago%s: looked at first if it is not heard here",
                            mode_text(mode), age / 60.0, " (set by hand)" if d.get('manual') else "")
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            pass

    def _mode_remember(self, t):
        if not self.mode_file:
            return
        mode = self.cur_mode()
        manual = self.hub_manual is not None and self.hub_manual[0] == mode
        if self._mem_saved[0] == (mode, manual) and t - self._mem_saved[1] < 60.0:
            return
        self._mem_saved = ((mode, manual), t)
        try:
            os.makedirs(os.path.dirname(self.mode_file), exist_ok=True)
            tmp = self.mode_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({'mode': list(mode), 'wall': time.time(), 'manual': manual, 'station': node_name(self.my_id)}, f)
            os.replace(tmp, self.mode_file)
        except OSError:
            pass

    def _trial_begin(self, old, new, t):
        """(v33) a step up: the hub tries the new mode; we keep the old one in mind to go back by ourselves"""
        if mode_speed(new) > mode_speed(old):
            self.trial = {'prev': as_mode(old), 'mode': as_mode(new), 't0': t, 'up_t': None, 'hub_says': None}
        else:
            self.trial = None

    def _switched(self, sw, t):
        super()._switched(sw, t)
        tr = getattr(self, 'trial', None)
        if tr is not None and self.cur_mode() == tr['mode']:
            tr['up_t'] = t                          # (v33) the trial clock starts when our flowgraph runs
        if self.scan is not None:
            self.scan['since'] = t                  # the dwell starts when the flowgraph runs
            if self.scan.get('rest_until') is not None:
                self.scan['rest_until'] = t + SCAN_REST_S
        # (v37) the hub's silence counts from the moment this node's flowgraph runs again (v36: 5 s earlier - with the
        # shorter search delays of v37 a node could leave a new mode before the hub's own, slower restart was done)
        self.last_poll_heard = max(self.last_poll_heard, t)
        self.dl_polls.clear()
        self._seq_last = None

    def _hub_restarted(self, t):
        self.sys("<i>[Network] Hub restarted - re-authenticating.</i>")
        if self.fo is not None:
            self._fo_custody(t)                      # (v34) re-sent automatically instead of the warning below
        for meta in self.sent_meta.values():
            # the hub had our message but restarted before confirming delivery: it was probably lost there
            if meta.get('hub_has') is not None and meta.get('notify') and not meta.get('receipt_shown') \
                    and t - meta.get('t', t) < 600.0:
                meta['receipt_shown'] = True
                dest = meta['hub_has']
                self.sys("<span style='color:orange;'><i>⚠ The hub restarted before it confirmed your %s (sent "
                         "%.0f s ago). It may not have arrived - please send it again if it matters.</i></span>"
                         % ("broadcast" if dest == BROADCAST else "message to %s" % node_name(dest),
                            t - meta.get('t', t)))
        self.last_seq = None
        self.hub_key = None
        self.hub_keys_sent = []                      # (v36) keys of the old hub are of no use with the new one
        self.auth_state = None
        self.rx = {k: v for k, v in self.rx.items() if k[0] != HUB_ID}
        for s in list(self.tx.values()):
            plain = s.meta.get('plain')
            if s.dest == HUB_ID and plain is not None:
                del self.tx[s.sid]               # re-encrypt with the new hub key
                self.pending[HUB_ID].append((plain[0], plain[1], s.meta, t))
                continue
            if 'hub_key' in s.meta or s.meta.get('internal') and s.dest == HUB_ID:
                del self.tx[s.sid]
                continue
            rs = s.rx[HUB_ID]
            rs.missing = set(range(s.total))
            s.state = 'WAIT'
            s.round_end_ref = None
            s.round = 0
            self._start_round(s, t)

    # ------------------------------------------------------------------ uplink burst
    def _respond(self, seq, grant, reqs, t_rx, t, lead=None):
        if t - t_rx > self.phy.react_max:
            self.stats['late_poll'] += 1
            log.info("dropped poll seq %d: %.3f s after reception (react_max %.3f)", seq, t - t_rx, self.phy.react_max)
            if self.stats['late_poll'] == 3:
                self.sys("<span style='color:red;'><i>[Network] This PC answered polls too slowly (%.0f ms, limit %.0f ms) "
                         "and skipped them. Close other heavy programs, or restart hub AND nodes with a larger "
                         "--react-max.</i></span>" % ((t - t_rx) * 1000, self.phy.react_max * 1000))
            return
        frames = []
        for sid in reqs:
            frames.extend(self._status_frames((HUB_ID, sid), sid, seq, HUB_ID))
        frames = frames[:grant]
        budget = grant - len(frames)
        rp = struct.pack(">H", seq)
        again = []
        while budget > 0 and self.ctrl:
            kind, sid = self.ctrl.popleft()
            self.ctrl_keys.discard((kind, sid))
            if kind == 'cancel':
                frames.extend([self._arq(ARQ_CANCEL, sid, HUB_ID, rp)] * min(2, budget))
                budget -= min(2, budget)
                self.cancel_left[sid] = self.cancel_left.get(sid, 3) - 1
                if self.cancel_left[sid] > 0:
                    again.append(sid)             # repeat it in the next bursts too (it has no ACK)
                else:
                    del self.cancel_left[sid]
                continue
            frames.append(self._arq(ARQ_ACK, sid, HUB_ID, rp))
            budget -= 1
        for sid in again:
            self.ctrl_keys.add(('cancel', sid))
            self.ctrl.append(('cancel', sid))
        # short sessions first (by class), then long ones by weighted round-robin
        data_frames = self._take_data(budget, seq, t, 16)
        frames.extend(data_frames)
        budget -= len(data_frames)
        for s in list(self.tx.values()):        # sessions whose queue emptied without sending
            if s.state == 'SEND' and not s.queue:
                self._maybe_end_round(s, seq, t)
        waiting = sorted((s for s in self.tx.values() if s.state == 'WAIT'), key=lambda s: s.created)
        listed = []
        for s in waiting[:LIST_MAX]:
            rs = s.rx[HUB_ID]
            rs.status_tries += 1
            if rs.status_tries > MAX_STATUS_TRIES:
                rs.failed = True
                self._check_done(s, t)
            else:
                listed.append(s.sid)
        sending = [s for s in self.tx.values() if s.state == 'SEND']
        pending = len(self.ctrl) + sum(len(s.queue) for s in sending)
        urgent = len(self.ctrl) + sum(len(s.queue) for s in sending if len(s.queue) <= SMALL_QUEUE)
        if len(waiting) > len(listed):
            pending += 1
        queued = [s for s in sending if s.queue]
        top = min([s.prio for s in queued] + ([P_CONTROL] if self.ctrl else []), default=None)
        bulk = min([s.prio for s in queued if len(s.queue) > SMALL_QUEUE], default=None)
        payload = struct.pack(">BHHHBB", PROTOCOL_VERSION, self.epoch, seq, min(pending, 0xFFFF),
                              min(urgent, 255), len(listed))
        payload += b"".join(struct.pack(">I", x) for x in listed)
        if self.pilot is not None and len(listed) <= LIST_MAX - 1:
            # (v36) bytes 38-40 (free when at most 7 sessions are listed): the downlink SNR this node measures
            ps = self.pilot.summary(HUB_ID, t)
            if ps is not None and ps['n'] >= PILOT_MIN_FRAMES:
                payload = payload.ljust(38, b"\x00") + bytes([PILOT_REPORT_MARK, pilot_q(ps['best']),
                                                              pilot_q(ps['snr_n'])])
        flags = 1 if any(s.prio == P_URGENT for s in queued) else 0
        if self.rate_ack is not None and mode_code(self.rate_ack) is not None:
            flags |= (mode_code(self.rate_ack) + 1) << 1           # (v27/v29: 4 bits) confirms the announced mode
        flags |= dl_bucket(self.dl_loss()) << 5                    # (v27/v29: 3 bits) downlink frame loss we see
        # fixed offsets: 41 best queued class + 1, 42 best class of a long session + 1 (0 = none),
        # 43 flags (bit 0: an urgent user message is waiting; bits 1-4: rate/mode confirmation; bits 5-7: downlink
        # loss), 44 frames in this burst before the END (mod 256, v27), 45 build
        payload = payload.ljust(41, b"\x00") + bytes([0 if top is None else top + 1, 0 if bulk is None else bulk + 1,
                                                      flags, len(frames) & 0xFF])
        payload = payload.ljust(45, b"\x00") + struct.pack(">H", self.build16)
        ni = self._end_nodeinfo(t)
        end = pack_frame(MAGIC_NODE, ni, MAC_END, TOTAL_MAC, len(payload), HUB_ID, self.my_id, payload)
        frames.extend([end] * END_COPIES)
        self.pacer.push(frames, t, trail=True, lead=lead)
        if (ni >> 24) & NI_SNIFF_ACK and self.sniff_req is not None:
            # (v35) the listening turn starts once this reply - including the trailing fillers that push it out of
            # the SDR's TX buffer - is on the air: then the TX moves to another frequency
            self.sniff_req['start'] = max(t, self.pacer.busy_until_late) + 0.15
            log.warning("SNIFF confirmed to the hub (poll seq %d): the listening turn starts in %.2f s",
                        seq, self.sniff_req['start'] - t)
        self.stats['bursts'] += 1
        log.debug("reply to seq %d: %d frames (grant %d, lead %s) sent %.0f ms after the poll arrived",
                  seq, len(frames), grant, lead or self.phy.lead, (t - t_rx) * 1000)

    def service(self, t):
        self._now = t
        if self.retired:
            return t + 0.25
        if self.fo is not None:
            try:
                if self._fo_tick(t):
                    return t + 0.05                  # (v34) this station changes role now
            except Exception:
                log.exception("FAILOVER (node)")
        if self._rate_service(t):
            self.poll_todo = None
            return t + 0.05
        if self.poll_todo is not None:
            seq, grant, reqs, t_rx, lead = self.poll_todo
            self.poll_todo = None
            self._respond(seq, grant, reqs, t_rx, t, lead)
        if t - self._last_house > 0.5:
            self._last_house = t
            self._housekeeping(t)
            self._progress(t)
            if self.hub_key is None:
                self._hub_auth(t)
            for peer in list(self.kreq_out):
                if self.pending.get(peer):
                    self._ensure_key(peer, t)
                elif t - self.kreq_out[peer][0] > KEY_RETRY_S:
                    del self.kreq_out[peer]
        return t + 0.25

    def health(self, t):
        st = self.stats
        line = ("hub %s, auth=%s, polls-for-us=%d replies=%d late-polls=%d unanswered-probes=%d rx-frames=%d"
                " | sessions tx=%d rx=%d ctrl=%d %s" % (
                    ("heard %.1fs ago" % (t - self.hub_alive_t())) if self.hub_alive_t() > 0 else "never heard",
                    "yes" if self.hub_key else "no", st['polls_for_us'] - st.get('_p', 0),
                    st['bursts'] - st.get('_b', 0), st['late_poll'] - st.get('_l', 0), self.probes_unanswered,
                    st['rx_frames'] - st.get('_r', 0), len(self.tx), len(self.rx), len(self.ctrl),
                    self._queues_text()))
        st['_p'], st['_b'], st['_l'], st['_r'] = st['polls_for_us'], st['bursts'], st['late_poll'], st['rx_frames']
        return line

    def status_text(self, t):
        return NodeEngine._status_text(self, t) + self._pilot_status(t)

    def _pilot_status(self, t):
        """(v36) '   |   SNR from the hub 17 dB'"""
        if self.pilot is None:
            return ""
        s = self.pilot.summary(HUB_ID, t)
        return "   |   SNR from the hub %s" % ("-" if s is None else "%.0f dB" % s['best'])

    def _status_text(self, t):
        self._now = t
        if self.switching is not None:
            return "Switching to %s (the flowgraph restarts)..." % self.phy.rate_text()
        if self.scan is not None:
            if self.scan.get('rest_until') is not None:
                return "Hub not heard - waiting for it at %s (a hub starts there)" % self.phy.rate_text()
            return "Hub not heard - looking for it at %s (%.0f s so far)" % (self.phy.rate_text(),
                                                                         t - self.scan.get('t0', t))
        if not self.hub_online:
            return ("Hub not heard" + ("" if self.hub_alive_t() < 0 else " for %.0f s" % (t - self.hub_alive_t()))
                    + " (this node runs %s: every PC needs the same --samp-rate and --modulation)"
                    % self.phy.rate_text())
        if self.probes_unanswered >= 2 and not self.hub_key:
            return ("Hub heard, but the hub does not hear this node (%d probes unanswered) - "
                    "check this node's TX / the hub's RX" % self.probes_unanswered)
        tr = getattr(self, 'trial', None)
        if self.fo is not None and self.fol is not None and self.fol['holder'] != HUB_ID:
            s = "Hub = Node %s (term %d), " % (node_name(self.fol['holder']), self.fol['term'])     # (v34)
        else:
            s = ""
        hm = self.hub_manual
        s += "Hub online (%s%s%s), " % (self.phy.rate_text(), ", on trial" if tr is not None and tr.get('up_t') else "",
                                       ", set by hand on the hub" if hm is not None and hm[0] == self.cur_mode() else "") + \
            ("authenticated" if self.hub_key else "authenticating...")
        q = sum(len(x.queue) for x in self.tx.values() if x.state == 'SEND')
        if q:
            s += "   |   uplink queue: %d frames (~%.0f s)" % (q, q * self.phy.t_frame)
        peers = [node_name(p) for p in sorted(self.peer_keys)]
        if peers:
            s += "   |   E2EE with: " + ", ".join(peers)
        return s



# --------------------------------------------------------------------------- (v34) failover roles
class ActingHubEngine(HubEngine):
    """A node that runs the network after the hub failed (docs/FAILOVER.md 5.2).  On the air it is the hub (address
    HUB_ID, polls with src = its node id and its term).  Its window keeps the node's identity: messages from it carry
    the node's id and are encrypted end to end as before; messages for the node's id - and for "E (Hub)" - are shown
    in it."""

    def __init__(self, phy=None, emit=None, send=None, rng=None, private_key=None, local_id=None, term=1, rank=255,
                 carry=None):
        super().__init__(phy, emit, send, rng, private_key, term=term, rank=rank, holder=local_id)
        self.local_id = local_id
        self.nodes = {n: PeerState(n) for n in PERIPHERALS if n != local_id}
        self.nodes[HUB_ID] = PeerState(HUB_ID)          # hub E, when it comes back and listens
        carry = carry or {}
        self.local_peer_keys = dict(carry.get('peer_keys') or {})
        self.local_pending = collections.defaultdict(list)
        for d, items in (carry.get('pending') or {}).items():
            self.local_pending[d].extend(items)
        self.resend = list(carry.get('resend') or [])
        self.hinf = carry.get('hinf')
        self.hinf_raw = carry.get('hinf_raw')
        self.local_kreq = {}
        self.t_up = None
        self.handback_t = None
        self.e_hold = []                 # (v36) other stations' messages for E, kept until E has joined: (src, h, p, t)
        self.e_out_hold = []             # (v36) member E's messages for a node not authenticated yet: (dst, h, p, sid, t)
        self.e_wait_t = None             # (v36) since when messages for E wait

    def _e_expected(self, t):
        """(v36) E handed the role to this station in an --auto-hub network: it joins as a member shortly"""
        return bool(self.ah_moved and self.fo is not None and getattr(self.fo, 'auto_hub', False) and
                    (self.t_up is None or t - self.t_up < E_JOIN_S))

    def present_nodes(self):
        # (v35) hub E counts as a node here only as a member (authenticated, MemberEngine) - a listening E does not
        return [n for n, p in self.nodes.items() if p.present and (n != HUB_ID or self._e_member())]

    def _e_member(self):
        p = self.nodes.get(HUB_ID)
        return p is not None and p.present and HUB_ID in self.node_keys

    # ---- (v35) hub E as a member: its messages go through this hub (docs/AUTOHUB.md 6)
    def _relay_to_e(self, origin, header, payload, t, meta=None):
        """a message for E: encrypted with E's key with this hub; the frames name the original sender"""
        raw = self._encrypt(self.node_keys[HUB_ID], bytes(header) + bytes(payload))
        meta = dict(meta or {})
        meta.setdefault('prio', header_prio(header))
        meta.setdefault('kind', KIND_NAMES.get(split_header(header)[0]))
        return self._create_tx(b'RLY:' + bytes([origin & 0xFF]) + raw, HUB_ID, origin, [HUB_ID], t, meta)

    def _relay_from_e(self, blob, t):
        """E sent a message through this hub: 'RLY:' + destination + Fernet(E's key, header + payload)"""
        sid = self._rx_sid
        target = blob[4] if len(blob) > 5 else None
        inner = None
        try:
            inner = self._decrypt(self.node_keys[HUB_ID], bytes(blob[5:]))
        except Exception:
            inner = None
        if inner is None or target is None:
            log.warning("AUTOHUB a message from E for %s could not be decrypted - dropped",
                        node_name(target) if target is not None else "?")
            return
        header, payload = inner[:4], inner[4:]

        def receipt(ok_n, all_n):
            f = self._arq(ARQ_DELIVERED if ok_n else ARQ_FAILED, sid, HUB_ID, bytes([target, ok_n, all_n]))
            self.ctrl.extend([f, f])
        if target == self.local_id:
            self._deliver_plain(HUB_ID, header, payload, False, t)       # for this window
            receipt(1, 1)
        elif target in self.nodes and target != HUB_ID and target in self.node_keys:
            self._relay_e_out(target, header, payload, sid, t)
        elif target in self.nodes and target != HUB_ID:
            # (v36) that node has not authenticated with this hub yet (it joins right after a hub change): wait
            self.e_out_hold.append((target, header, payload, sid, t))
            log.info("AUTOHUB a message from E for %s waits until %s has authenticated here", node_name(target),
                     node_name(target))
        else:
            log.warning("AUTOHUB a message from E for %s cannot be relayed (not online / not authenticated)",
                        node_name(target))
            receipt(0, 1)

    def _relay_e_out(self, target, header, payload, sid, t):
        """E's message for `target`: encrypted with target's key with this hub, sent as from E (Hub)"""
        raw = self._encrypt(self.node_keys[target], bytes(header) + bytes(payload))
        meta = {'notify': False, 'relay_sid': sid, 'relay_target': target, 'prio': header_prio(header),
                'kind': KIND_NAMES.get(split_header(header)[0])}
        self._create_tx(b'ENC:' + raw, target, HUB_ID, [target], t, meta)     # from "E (Hub)", as from a hub
        log.info("AUTOHUB relaying a %s from E to %s (%d bytes) | msg %s", meta['kind'] or 'message', node_name(target),
                 len(payload), msg_id(header, payload))

    def _deliver_app(self, src, dest, blob, t):
        header = bytes(blob[:4])
        if header == b'RLY:' and src == HUB_ID and HUB_ID in self.node_keys:
            self._relay_from_e(blob, t)
            return
        if header == b'ENC:' and dest == HUB_ID and src != HUB_ID and not self._e_member() and self._e_expected(t):
            # (v36) a node's message for "E (Hub)" while E is still joining after handing the role over: kept for E
            # (shown in this window only if E has not joined within E_JOIN_S, as before v36)
            key = self.node_keys.get(src)
            inner = None
            if key is not None:
                try:
                    inner = self._decrypt(key, bytes(blob[4:]))
                except Exception:
                    inner = None
            if inner is not None and split_header(inner[:4])[0] in USER_HEADERS:
                if not self._is_dup(src, inner, t):
                    self.e_hold.append((src, inner[:4], inner[4:], t))
                    if self.e_wait_t is None:
                        self.e_wait_t = t
                    log.info("AUTOHUB a message from %s for E is kept until E has joined (%d bytes) | msg %s",
                             node_name(src), len(inner), msg_id(inner[:4], inner[4:]))
                return
        if header == b'ENC:' and dest == HUB_ID and src != HUB_ID and self._e_member():
            # a node's message for "E (Hub)": E is a member now - pass it on (re-encrypted with E's key)
            key = self.node_keys.get(src)
            inner = None
            if key is not None:
                try:
                    inner = self._decrypt(key, bytes(blob[4:]))
                except Exception:
                    inner = None
            if inner is not None:
                if not self._is_dup(src, inner, t):
                    self._relay_to_e(src, inner[:4], inner[4:], t)
                    log.info("AUTOHUB relaying a message from %s to E (%d bytes) | msg %s", node_name(src), len(inner),
                             msg_id(inner[:4], inner[4:]))
                return
        super()._deliver_app(src, dest, blob, t)

    def _on_tx_finished(self, s, ok, bad, t):
        if s.meta.get('relay_sid') is not None:
            # (v35) E's message reached its destination (or not): the receipt goes to E
            f = self._arq(ARQ_DELIVERED if ok else ARQ_FAILED, s.meta['relay_sid'], HUB_ID,
                          bytes([s.meta['relay_target'], len(ok), len(s.rx)]))
            self.ctrl.extend([f, f])
            return
        if s.dest == HUB_ID and s.meta.get('notify') and 'plain' in s.meta:
            self.sys("<span style='color:green;'><i>✓ Delivered to E (Hub)</i></span>" if ok else
                     "<span style='color:red;'><i>✗ Delivery to E (Hub) failed</i></span>")
            return
        super()._on_tx_finished(s, ok, bad, t)

    # ---- this window's user (the node that runs the hub)
    def send_user(self, dest, header, payload, t, meta=None):
        meta = self._user_meta(header, meta)
        if dest == HUB_ID and self._e_member():
            # (v35) hub E is a member: through E's key with this hub
            meta['plain'] = (header, payload)
            s = self._relay_to_e(self.local_id, header, payload, t, meta)
            self._announce(s, dest, header)
            return
        if dest == HUB_ID and meta.get('notify') and self._e_expected(t):
            # (v36) E handed the role over and joins as a member in a few seconds: the message waits for it
            self.resend.append((HUB_ID, header, payload))
            if self.e_wait_t is None:
                self.e_wait_t = t
            self.sys("<span style='color:gray;'><i>[Auto hub] Hub E is joining this network as a member - your "
                     "message waits until it is there.</i></span>")
            return
        if dest in (HUB_ID, self.local_id):
            self.sys("<i>[Failover] This node runs the network now - pick another destination.</i>")
            return
        if dest == BROADCAST:
            recv = self.present_nodes()
            if not recv:
                self.sys("<span style='color:orange;'><i>No nodes are online - broadcast not sent.</i></span>")
                return
            meta['plain'] = (header, payload)
            s = self._create_tx(header + payload, BROADCAST, self.local_id, recv, t, meta)
            self._announce(s, dest, header)
            return
        if dest not in self.nodes:
            return
        key = self.local_peer_keys.get(dest)
        if key is None:
            if not self.local_pending.get(dest):
                self.sys("<i>[Security] Negotiating key with %s...</i>" % node_name(dest))
            self.local_pending[dest].append((header, payload, meta, t))
            self._local_kreq(dest, t)
            return
        raw = self._encrypt(key, header + payload)
        self._enc_meta(meta, dest, raw, header, payload)
        s = self._create_tx(b'ENC:' + raw, dest, self.local_id, [dest], t, meta)
        self._announce(s, dest, header)

    def _local_kreq(self, dest, t):
        last = self.local_kreq.get(dest)
        if last is not None and t - last < KEY_RETRY_S:
            return
        self.local_kreq[dest] = t
        self._create_tx(b'KREQ' + self.pub_der, dest, self.local_id, [dest], t, {'internal': True})

    def _flush_local(self, dest, t):
        for header, payload, meta, _t0 in self.local_pending.pop(dest, []):
            self.send_user(dest, header, payload, t, meta)

    def _deliver_local(self, src, blob, t):
        """a message for this node (as a node): the node-to-node key exchange and end-to-end encryption"""
        header, body = bytes(blob[:4]), bytes(blob[4:])
        if header == b'KREQ':
            try:
                peer_pub = serialization.load_der_public_key(body)
            except Exception:
                return
            key = self.local_peer_keys.get(src)
            if key is None:
                if src in self.local_kreq and self.local_id > src:
                    return                       # both asked at once: the lower id generates the key
                key = Fernet.generate_key()
                self.local_peer_keys[src] = key
                self.sys("<span style='color:blue;'><i>[Security] E2EE channel with Node %s established.</i></span>"
                         % node_name(src))
            self._create_tx(b'KREP' + peer_pub.encrypt(key, OAEP), src, self.local_id, [src], t, {'internal': True})
            self.local_kreq.pop(src, None)
            self._flush_local(src, t)
        elif header == b'KREP':
            try:
                key = self.private_key.decrypt(body, OAEP)
                Fernet(key)
            except Exception:
                return
            fresh = self.local_peer_keys.get(src) != key
            self.local_peer_keys[src] = key
            self.local_kreq.pop(src, None)
            if fresh:
                self.sys("<span style='color:blue;'><i>[Security] E2EE Channel Locked with Node %s.</i></span>"
                         % node_name(src))
            self._flush_local(src, t)
        elif header == b'ENC:':
            key = self.local_peer_keys.get(src)
            inner = None
            if key is not None:
                try:
                    inner = self._decrypt(key, body)
                except Exception:
                    inner = None
            if inner is None:
                log.warning("FAILOVER a message from %s for this node could not be decrypted (key unknown here)",
                            node_name(src))
                self.sys("<span style='color:orange;'><i>[Security] A message from Node %s could not be read here (its "
                         "key is not known on this node) - please ask %s to send it again.</i></span>"
                         % (node_name(src), node_name(src)))
                self.local_peer_keys.pop(src, None)
                return
            self._deliver_plain(src, inner[:4], inner[4:], False, t)
        elif header == b'PING':
            return
        else:
            self._deliver_plain(src, header, body, False, t)

    # ---- failover
    def _fo_service(self, t):
        if self.retired:
            return True
        if self.t_up is None:
            self.t_up = t
            log.warning("FAILOVER acting hub %s running (term %d, rank %s) at %s", node_name(self.local_id), self.term,
                        self.rank if self.rank != 255 else "-", self.phy.rate_text())
        if self.redirected is not None and self.role_move is None:
            self.fo.cooldown_until = t + TAKEOVER_COOLDOWN_S
            return self._fo_step_down(t, "Node %s hears a hub run by %s (term %d), which outranks this one"
                                      % (node_name(self.redirected[2]), station_name(self.redirected[1]),
                                         self.redirected[0]))
        if self.role_move is not None:
            return self._role_move_tick(t)
        if self.move_wish is not None:
            self._fo_move_wish(t)                    # (v35)
        heard = max([p.last_heard for n, p in self.nodes.items() if n != HUB_ID or self._e_member()] + [self.t_up])
        if t - heard > DESERTED_S + DESERTED_STEP_S * min(2, max(0, self.rank - 1)):
            # nobody came: this station may be alone - or its own receiver is broken.  Each time it waits longer
            # before it takes over again (5, 10, 20 ... min, at most 1 h)
            self.fo.deserted += 1
            self.fo.cooldown_until = t + min(3600.0, TAKEOVER_COOLDOWN_S * 2 ** (self.fo.deserted - 1))
            return self._fo_step_down(t, "no node has answered for %.0f s" % (t - heard))
        self._fo_resend(t)
        e = self.nodes.get(HUB_ID)
        if e is not None and e.present and t - e.wants_back < 10.0:
            if self.handback_t is None:
                self.handback_t = t
                log.warning("FAILOVER hub E is back and asks for the hub role")
                self.sys("<span style='color:blue;'><i>[Failover] Hub E is back - handing the network back to it in a "
                         "few seconds.</i></span>")
            elif t - self.handback_t >= HANDBACK_DELAY_S:
                self._start_role_move(HUB_ID, t, "hub E is back")
        else:
            self.handback_t = None
        self._ah_service(t)                          # (v35)
        return False

    def _fo_resend(self, t):
        """custody: this node's messages that the old hub had not confirmed, once their receiver is here.
        (v36) Messages for hub E (this node's, and other nodes' kept in e_hold) wait until E is a member of this
        network; member E's messages for a node wait until that node has authenticated here."""
        if self.e_out_hold:
            keep_out = []
            for target, header, payload, sid, t0 in self.e_out_hold:
                if target in self.node_keys:
                    self._relay_e_out(target, header, payload, sid, t)
                elif t - t0 > E_OUT_WAIT_S or HUB_ID not in self.node_keys:
                    log.warning("AUTOHUB a message from E for %s dropped: %s did not authenticate within %.0f s",
                                node_name(target), node_name(target), E_OUT_WAIT_S)
                    if HUB_ID in self.node_keys:
                        f = self._arq(ARQ_FAILED, sid, HUB_ID, bytes([target, 0, 1]))
                        self.ctrl.extend([f, f])
                else:
                    keep_out.append((target, header, payload, sid, t0))
            self.e_out_hold = keep_out
        if self.e_hold and self._e_member():
            items, self.e_hold = self.e_hold, []
            for src, header, payload, _t0 in items:
                log.info("AUTOHUB passing on a kept message from %s to E (%d bytes) | msg %s", node_name(src),
                         len(payload), msg_id(header, payload))
                self._relay_to_e(src, header, payload, t)
        elif self.e_hold and not self._e_expected(t):
            # E did not join: as before v36, a message for "E (Hub)" is shown at the station that runs the hub
            items, self.e_hold = self.e_hold, []
            log.warning("FAILOVER hub E did not join within %.0f s: %d kept message(s) for E are shown here",
                        E_JOIN_S, len(items))
            for src, header, payload, _t0 in items:
                self._deliver_plain(src, header, payload, False, t)
        if not self.resend:
            if not self.e_hold:
                self.e_wait_t = None
            return
        keep = []
        for dest, header, payload in self.resend:
            if dest == HUB_ID:
                if self._e_member():
                    log.warning("FAILOVER sending a %s to hub E now that it is a member of this network | msg %s",
                                KIND_NAMES.get(split_header(header)[0], 'message'), msg_id(header, payload))
                    self.send_user(HUB_ID, header, payload, t, {'resent': True})
                else:
                    keep.append((dest, header, payload))   # E joins, or gets the role back (then _fo_retire)
                continue
            if (dest == BROADCAST and self.present_nodes()) or (dest in self.nodes and self.nodes[dest].present):
                log.warning("FAILOVER re-sending a %s to %s (the old hub had not confirmed it) | msg %s",
                            KIND_NAMES.get(split_header(header)[0], 'message'), node_name(dest), msg_id(header, payload))
                self.sys("<span style='color:gray;'><i>[Failover] Re-sending your %s to %s (the old hub had not "
                         "confirmed delivery).</i></span>" % (KIND_NAMES.get(split_header(header)[0], 'message'),
                                                              "everyone" if dest == BROADCAST else node_name(dest)))
                self.send_user(dest, header, payload, t, {'resent': True})
            else:
                keep.append((dest, header, payload))
        self.resend = keep
        for_e = sum(1 for d, _h, _p in self.resend if d == HUB_ID)
        if not for_e and not self.e_hold:
            self.e_wait_t = None
        elif self.e_wait_t is None:
            self.e_wait_t = t
        elif for_e and t - self.e_wait_t > E_WAIT_S:
            self.resend = [x for x in self.resend if x[0] != HUB_ID]
            self.e_wait_t = t if self.e_hold else None
            log.warning("FAILOVER %d message(s) for hub E not delivered: E has not been in this network for %.0f s",
                        for_e, E_WAIT_S)
            self.sys("<span style='color:orange;'><i>[Failover] %d message(s) for hub E were not delivered: E has not "
                     "been in this network for %.0f min.</i></span>" % (for_e, E_WAIT_S / 60.0))

    def _fo_retire(self, t, why, handed=None):
        """back to being the node"""
        if self.e_hold:
            # (v36) other nodes' messages for E kept here: E did not join before the role moved on - shown here, as
            # before v36 (the senders already count them as delivered to the hub)
            for src, header, payload, _t0 in self.e_hold:
                self._deliver_plain(src, header, payload, False, t)
            self.e_hold = []
        new = self._spawn(NodeEngine, my_id=self.local_id)
        new.peer_keys = dict(self.local_peer_keys)
        for d, items in self.local_pending.items():
            new.pending[d].extend(items)
        resend = list(self.resend)
        for s in self.tx.values():
            if s.src == self.local_id and s.meta.get('notify') and 'plain' in s.meta:
                resend.append((s.dest, s.meta['plain'][0], s.meta['plain'][1]))
        new.resend = resend
        new.max_term = max(self.term, new.max_term)
        new.last_hub_change = t
        self.change_role(new, 'node', t, why)
        return True

    def status_text(self, t):
        return "ACTING HUB (Node %s, term %d) | " % (node_name(self.local_id), self.term) + super().status_text(t)


class ListenerEngine(NodeEngine):
    """The original hub E while it does not run the network (docs/FAILOVER.md 5.3); its flowgraph runs on the node
    frequencies.  At start it listens for an acting hub before it becomes the hub.  While an acting hub runs the
    network it answers that hub's probes (asking for the role back unless its user handed the role over), follows its
    rate, and takes the role itself when that hub falls silent."""

    def __init__(self, phy=None, emit=None, send=None, rng=None, private_key=None, wants_back=True, startup=False):
        super().__init__(HUB_ID, phy, emit, send, rng, private_key)
        self.wants_back = wants_back
        self.startup = startup
        self.plan = None
        self.plan_i = 0
        self.plan_since = None
        self.l_t0 = None
        self.saw_hub = False

    def _hub_auth(self, t, force=False):
        return                                       # E never joins the network as a node

    def _ensure_key(self, dest, t):
        return

    def _hub_restarted(self, t):
        self.last_seq = None

    def send_user(self, dest, header, payload, t, meta=None):
        holder = self.fol['holder'] if self.fol else None
        self.sys("<span style='color:orange;'><i>[Failover] Not sent: %s, and hub E is only listening. Use 'Take the "
                 "hub role back' first.</i></span>" % ("Node %s runs the network" % node_name(holder)
                                                       if holder not in (None, HUB_ID) else "no network is running"))

    def on_cmd(self, cmd, t):
        if cmd and cmd[0] == 'takeback':
            if not self.wants_back:
                self.wants_back = True
                log.warning("FAILOVER E asks for the hub role back (user)")
            self.sys("<span style='color:blue;'><i>[Failover] Asking for the hub role back...</i></span>")
            return
        if cmd and cmd[0] == 'handover':
            self.sys("<i>[Failover] This station is not the hub at the moment.</i>")
            return
        super().on_cmd(cmd, t)

    def _end_nodeinfo(self, t):
        v = super()._end_nodeinfo(t)
        return v | (NI_WANTS_BACK << 24) if self.wants_back else v

    def _fo_takeover_check(self, t):
        if self.switching is not None or self.pending_switch is not None or getattr(self, 'trial', None) is not None:
            return False
        if not self._fo_own_sdr_ok(t):
            self.plan_since = None                   # E's own SDR is dead: the listening (and its timers) wait
            return False
        if self.l_t0 is None:
            self.l_t0 = t
            self._plan_init(t)
            if not self.startup:
                # after a hand-over or a step-down the new holder is about to start: give it E_RECLAIM_S to appear
                self.saw_hub = True
                self.last_real_poll = t
        if self.last_real_poll >= self.l_t0:
            if not self.saw_hub:
                self.saw_hub = True
                if self.plan is not None:
                    log.warning("FAILOVER E heard a hub run by %s (term %d) while listening - waiting for the role "
                                "to come back", station_name(self.fol['holder']), self.fol['term'])
                    self.sys("<span style='color:blue;'><i>[Failover] Node %s runs the network (term %d). Hub E "
                             "waits for it to hand the network back.</i></span>"
                             % (node_name(self.fol['holder']), self.fol['term']))
                self.plan = None
        if self.plan is not None or not self.saw_hub:
            self._started = t                        # no v33 search while the start-up listening runs
        if self.plan is not None:
            return self._plan_step(t)
        if not self.saw_hub:
            return self._become_original(t, "no other hub heard")
        quiet = t - max(self.last_real_poll, self._fo_sdr_back)
        if quiet >= E_RECLAIM_S:
            return self._become_original(t, "the hub run by %s has been silent for %.0f s"
                                         % (station_name(self.fol['holder']) if self.fol else "?", quiet))
        return False

    def _plan_init(self, t):
        if not self.startup:
            self.plan = None
            return
        plan, why = e_start_plan(self.fo.store)
        if plan == 'hub':
            self.plan = []                           # (only if hub.py was started without run_station.py)
            log.warning("FAILOVER E: %s - becoming the hub at once", why)
            return
        lad = mode_ladder(self.rates) if self.rates else [self.cur_mode()]
        alive = self.fo.store.get('alive')
        try:
            down = self.fo.store.clock() - float(alive) if alive else None
        except (TypeError, ValueError):
            down = None
        if down is not None and 0 <= down < E_QUICK_S:
            # a quick restart: an acting hub, if any, has only just taken over, at the lowest mode
            self.plan = [(lad[0], LISTEN_FIRST_S)]
            log.warning("FAILOVER E was down for %.0f s only: listening at %s", down, mode_text(lad[0]))
        else:
            # down for long (or unknown): an acting hub may have climbed to a faster mode - look there too
            self.plan = [(lad[0], LISTEN_FIRST_S)] + [(m, LISTEN_PEEK_S) for m in reversed(lad[1:])]
            if down is not None:
                log.warning("FAILOVER E was down for %.0f s", down)
        self.plan_i = 0
        self.plan_since = None
        log.warning("FAILOVER E listens for an acting hub before taking the role: %s",
                    ", ".join("%s %.0f s" % (mode_text(m), d) for m, d in self.plan))
        self.sys("<i>[Failover] Listening for about %.0f s whether a node runs the network already...</i>"
                 % sum(d + (4.0 if i else 0.0) for i, (_m, d) in enumerate(self.plan)))

    def _plan_step(self, t):
        if self.plan_i >= len(self.plan):
            self.plan = None
            return False if self.saw_hub else self._become_original(t, "no other hub heard while listening")
        mode, dwell = self.plan[self.plan_i]
        if self.cur_mode() != mode:
            self._apply_rate(mode, t, "listening for an acting hub")
            self.plan_since = None
            return False
        if self.plan_since is None:
            self.plan_since = t
        if t - self.plan_since >= dwell:
            self.plan_i += 1
            self.plan_since = None
        return False

    def _fo_become_hub(self, t, term, why, takeover=False):
        return self._become_original(t, why, term)

    def _become_original(self, t, why, term=None):
        st = self.fo.store
        if term is None:
            term = max(int(st.get('term', 0) or 0), self.max_term) + 1
        lad = mode_ladder(self.rates) if self.rates else [self.cur_mode()]
        mode = self.cur_mode() if self.saw_hub and t - self.last_real_poll < E_RECLAIM_S else lad[0]
        new = self._spawn(HubEngine, mode=mode, term=term, rank=0, holder=HUB_ID)
        new.last_hub_change = t
        # (v36) its user's messages that have not arrived yet: sent as soon as each node has authenticated with it
        back = list(getattr(self, 'back_carry', []) or [])
        back += [x for x in self.resend if x[0] != HUB_ID]
        for s in self.tx.values():
            tgt = s.meta.get('relay_dest', s.dest)
            if s.meta.get('notify') and 'plain' in s.meta and tgt != HUB_ID:
                back.append((tgt, s.meta['plain'][0], s.meta['plain'][1]))
        for header, payload, meta, _t0 in self.pending.get(HUB_ID, ()):
            tgt = meta.get('relay_dest')
            if meta.get('notify') and tgt is not None and tgt != HUB_ID:
                back.append((tgt, header, payload))
        taken = 0
        for meta in self.sent_meta.values():
            # (v36) a member's messages that the acting hub had taken ("✓ Hub has ... - forwarding…") but not yet
            # confirmed when the role came back: sent again (a receiver that has one already drops the copy, _is_dup)
            tgt = meta.get('hub_has')
            if tgt is not None and tgt != HUB_ID and meta.get('notify') and not meta.get('receipt') \
                    and not meta.get('receipt_shown') and not meta.get('resent') and 'plain' in meta \
                    and meta.get('sid') not in self.tx and t - meta.get('t', t) < DEDUP_S:
                meta['resent'] = True
                meta['receipt_shown'] = True
                back.append((tgt, meta['plain'][0], meta['plain'][1]))
                taken += 1
        n = 0
        for dest, header, payload in back:
            for d in (sorted(new.nodes) if dest == BROADCAST else [dest]):     # a broadcast: to every node
                if d in new.nodes:
                    new.pending[d].append((header, payload, {}, t))
                    n += 1
        if n:
            log.warning("FAILOVER %d message(s) of this station go out once the nodes have authenticated (%d of them "
                        "the acting hub had taken but not confirmed)", n, taken)
        load_stored_hinf(new, st)
        st.set(term=term)
        log.warning("FAILOVER E becomes the hub (term %d) at %s: %s", term, mode_text(mode), why)
        self.sys("<span style='color:blue;'><b>[Failover] Hub E runs the network (term %d).</b> (%s)</span>"
                 % (term, why))
        if taken:
            self.sys("<span style='color:gray;'><i>[Failover] %d of your message(s) had not been confirmed when the hub "
                     "role came back: they are sent again as soon as the nodes have authenticated.</i></span>" % taken)
        self.change_role(new, 'hub', t, why)
        return True

    def status_text(self, t):
        if self.saw_hub and self.fol is not None:
            return ("Hub E LISTENING - Node %s runs the network (term %d) at %s%s"
                    % (node_name(self.fol['holder']), self.fol['term'], self.phy.rate_text(),
                       "" if self.wants_back else " (role handed over; 'Take the hub role back' to get it)"))
        return "Hub E listening for an acting hub at %s..." % self.phy.rate_text()


# --------------------------------------------------------------------------- (v35) automatic hub choice
def _station_id(letter):
    """'E' -> HUB_ID, 'A' -> 1 ... (None if unknown)"""
    return HUB_ID if letter == 'E' else NODE_MAP.get(letter) if letter in PERIPHERAL_NAMES else None


class MemberEngine(ListenerEngine):
    """(v35) Hub E while a node runs the network because the hub role was handed to it - by the automatic hub choice
    or by E's user (docs/AUTOHUB.md 6).  Unlike a listening E (v34) it is a full member of that network: it
    authenticates with the acting hub, takes listening turns, and its user can chat.  It talks only through the acting
    hub: its messages, and messages for "E (Hub)", are encrypted with E's session key with that hub (like any message to
    or from a hub), not end to end.  Like a listening E it takes the hub role back when the acting hub falls silent
    (E_RECLAIM_S), when the acting hub moves the role back, or when its user asks ('Take the hub role back')."""

    def __init__(self, phy=None, emit=None, send=None, rng=None, private_key=None, wants_back=False, startup=False):
        super().__init__(phy, emit, send, rng, private_key, wants_back=wants_back, startup=startup)

    def _hub_auth(self, t, force=False):
        return NodeEngine._hub_auth(self, t, force)

    def _ensure_key(self, dest, t):
        NodeEngine._hub_auth(self, t, force=False)   # E needs only its key with the acting hub

    def _key_is_stale(self, src):
        return False                                 # E keeps no keys with the nodes

    def _hub_restarted(self, t):
        NodeEngine._hub_restarted(self, t)           # authenticate again (a listening E only forgets the sequence)

    def _accept_own_src(self, dest):
        return dest == HUB_ID                        # the acting hub's own frames for E carry src = HUB_ID

    def send_user(self, dest, header, payload, t, meta=None):
        meta = self._user_meta(header, meta)
        target = meta.get('relay_dest', dest)
        if target in (HUB_ID, self.my_id):
            self.sys("<i>[Auto hub] This is hub E - pick another destination.</i>")
            return
        if target == BROADCAST:
            meta['plain'] = (header, payload)
            s = self._create_tx(header + payload, BROADCAST, self.my_id, [HUB_ID], t, meta)
            self._announce(s, BROADCAST, header)
            return
        if self.hub_key is None:
            if not self.pending.get(HUB_ID):
                self.sys("<i>[Security] Waiting for the key with the acting hub...</i>")
            self.pending[HUB_ID].append((header, payload, dict(meta, relay_dest=target), t))
            self._hub_auth(t)
            return
        # 'RLY:' + the other end (here: the destination) + Fernet(E's key with the acting hub, header + payload)
        raw = self._encrypt(self.hub_key, header + payload)
        meta = dict(meta, relay_dest=target, plain=(header, payload))
        s = self._create_tx(b'RLY:' + bytes([target & 0xFF]) + raw, HUB_ID, self.my_id, [HUB_ID], t, meta)
        self._announce(s, target, header)

    def _deliver_app(self, src, dest, blob, t):
        if bytes(blob[:4]) == b'RLY:':
            inner = None
            if len(blob) > 5:
                # (v36) the current key first, then the ones this station sent recently (overlapping exchanges)
                for k in ([self.hub_key] if self.hub_key is not None else []) + \
                        [k for k in self._alt_keys(HUB_ID) if k != self.hub_key]:
                    try:
                        inner = self._decrypt(k, bytes(blob[5:]))
                        break
                    except Exception:
                        inner = None
            if inner is None:
                log.warning("AUTOHUB a relayed message from %s could not be decrypted (key with the acting hub "
                            "changed?) - dropped", node_name(src))
                self.sys("<span style='color:orange;'><i>[Security] A message from %s could not be read (the key "
                         "with the acting hub changed) - please ask for it again.</i></span>" % node_name(src))
                return
            origin = blob[4]
            self._deliver_plain(origin if valid_node(origin) else src, inner[:4], inner[4:], False, t)
            return
        super()._deliver_app(src, dest, blob, t)

    def _on_tx_finished(self, s, ok, bad, t):
        target = s.meta.get('relay_dest')
        if target is not None and s.meta.get('notify'):
            if not ok:
                self.sys("<span style='color:red;'><i>✗ Could not reach the hub - message to %s not sent.</i></span>"
                         % node_name(target))
            elif not s.meta.get('receipt'):
                s.meta['hub_has'] = target          # the acting hub's DELIVERED / FAILED receipt follows
                self.sys("<span style='color:gray;'><i>✓ Hub has %s for %s - forwarding…</i></span>"
                         % (s.meta.get('label') or "the message", node_name(target)))
            return
        super()._on_tx_finished(s, ok, bad, t)

    def status_text(self, t):
        f = self.fol
        if f is None or f['holder'] == HUB_ID:
            return "Hub E (member) - looking for the network..."
        return ("Hub E (member) - Node %s runs the network (term %d) at %s, %s   |   'Take the hub role back' makes E "
                "the hub again%s" % (node_name(f['holder']), f['term'], self.phy.rate_text(),
                                     "authenticated" if self.hub_key else "authenticating...", self._pilot_status(t)))


class SniffEngine(LinkEngine):
    """(v35) A station's listening turn (docs/AUTOHUB.md 4).  For about 9 s its receiver listens on the uplink
    frequency - where the other stations answer the hub - and its transmitter is parked on SNIFF_PARK_HZ, which nobody
    here uses.  It measures how strongly it hears each of them: received level minus its own RX gain = path gain (the
    same quantity the hub's automatic gain keeps for every node, "level at gain 0 dB").  Then it hands the station back
    to the engine it interrupted (`home`), which sends the result to the hub (HMEA).  The flowgraph is NOT restarted:
    frequencies and gain change through its XML-RPC control (run_station.py adds set_rx_freq / set_tx_freq to it), and
    the flowgraph's own settings are put back at the end - if that cannot be confirmed, run_station.py restarts the
    flowgraph (which starts with the station's normal frequencies and gain mode)."""

    is_hub = False

    def __init__(self, home, gain, t, expect=0):
        super().__init__(home.my_id, phy=home.phy, emit=home.emit, send=home.pacer.send_fn, rng=home.rng,
                         private_key=home.private_key)
        self.home = home
        self.fo = home.fo
        self.role_request = home.role_request
        self.engine_request = home.engine_request
        self.last_level_t = home.last_level_t
        self.rates = None                    # never switches rate (it does not transmit at all)
        self.rate_request = None
        self.t0 = t
        self.gmin = int(home.phy.gain_min)
        self.gmax = max(self.gmin + 1, int(home.phy.gain_max))
        self.gain = self._clamp(gain)
        self.expect = [n for n in PERIPHERALS if expect & (1 << (n - 1))] + ([HUB_ID] if expect & 0x80 else [])
        self.expect = [n for n in self.expect if n != self.my_id]
        self.state = 'wait_ctl'
        self.samples = collections.deque()   # (time, dBFS) from the level output
        self.frames = []                     # (arrival time, sender id) of every uplink frame decoded
        self.phases = []
        self.cur = None
        self.orig = None
        self.want = {}
        self.t_req = None
        self.restore_t = None
        self.restored = None                 # True / False once the turn is over (None: nothing was changed)
        self.error = None
        self.handed = False
        log.warning("SNIFF engine for %s: start gain %d dB (range %d..%d), expecting %s", station_name(self.my_id),
                    self.gain, self.gmin, self.gmax, ", ".join(station_name(n) for n in self.expect) or "anyone")

    @property
    def listen_magic(self):
        return MAGIC_NODE                    # it hears the other stations' uplink, like the hub

    def _clamp(self, g):
        return int(min(self.gmax, max(self.gmin, int(round(g)))))

    def wants_ctl(self):
        return True

    def wants_levels(self):
        return True

    def attach_ctl(self, ctl):
        self.ctl = ctl

    def on_level(self, vals, t):
        n = len(vals)
        for i, v in enumerate(vals):
            if not (v == v and 0.0 <= v < 1e6):
                continue
            self.samples.append((t - (n - 1 - i) * LEVEL_DT, 10.0 * math.log10(v) if v > 1e-15 else -150.0))
        while self.samples and self.samples[0][0] < t - 30.0:
            self.samples.popleft()
        self.last_level_t = t

    def on_rx(self, raw, t):
        try:
            magic, sid, idx, total, plen, dest, src, data = unpack_frame(raw)
        except struct.error:
            return
        if magic != MAGIC_NODE or src == self.my_id or not valid_node(src):
            return
        self.frames.append((t, src))
        self.stats['rx_frames'] += 1

    def on_cmd(self, cmd, t):
        self.home.on_cmd(cmd, t)             # the user's messages wait in the interrupted engine until the turn ends

    def _send_internal(self, header, payload, dest, t, meta=None):
        return None

    def send_user(self, dest, header, payload, t, meta=None):
        self.home.send_user(dest, header, payload, t, meta)

    def _send_cancel(self, s, t):
        pass

    def _send_cancel_sid(self, sid, t):
        pass

    # ---- the turn
    def service(self, t):
        if self.handed:
            return t + 0.25
        try:
            self._step(t)
        except Exception:
            log.exception("SNIFF")
            self.error = self.error or "internal error (see the protocol log)"
            try:
                if self.state not in ('restore', 'done'):
                    self._begin_restore(t)
                else:
                    self.state = 'done'
            except Exception:
                log.exception("SNIFF restore")
                self.state = 'done'
        if self.state != 'done' and t - self.t0 > SNIFF_MAX_S + SNIFF_RESTORE_S + 2.0:
            # last safety net: whatever happened, the station is handed back; the flowgraph restart (run_station.py)
            # puts its normal frequencies and gain mode back
            log.error("SNIFF the listening turn did not end by itself (state %s) - handing the station back and asking "
                      "run_station.py to restart the flowgraph", self.state)
            self.error = (self.error + "; " if self.error else "") + "did not end by itself"
            if self.orig is not None and not self.restored:
                self.restored = False
                try:
                    print("[sdr_link] FLOWGRAPH-STALLED: listening turn did not end by itself", flush=True)
                except Exception:
                    pass
            self.state = 'done'
        if self.state == 'done':
            try:
                self._finish(t)
            except Exception:
                log.exception("SNIFF finish")
                if not self.handed:
                    self.handed = True
                    try:
                        self.engine_request(self.home)
                    except Exception:
                        log.exception("SNIFF could not hand the station back")
        return t + 0.05

    def _request(self, want, t):
        self.want = dict(want)
        self.t_req = t
        for n, v in want.items():
            self.ctl.set(n, v)

    def _applied(self, t):
        """the time the last of the requested values was applied, or None while one is still missing"""
        latest = self.t_req
        for n, v in self.want.items():
            h = self.ctl.value_at(n, t)
            if h is None or h[0] is None or h[1] < self.t_req - 1e-6:
                return None
            if isinstance(v, str):
                if h[0] != v:
                    return None
            elif abs(float(h[0]) - float(v)) > 0.5:
                return None
            latest = max(latest, h[1])
        return latest

    def _step(self, t):
        ctl = self.ctl
        if self.state not in ('restore', 'done') and t - self.t0 > SNIFF_MAX_S:
            log.warning("SNIFF turn cut short after %.0f s (state %s)", t - self.t0, self.state)
            if self.cur is not None and self.state == 'measure' and t > self.cur['t_from'] + 1.0:
                self.cur['t_to'] = min(self.cur['t_to'], t - 0.2)
                self._close_phase(t)
            self.error = self.error or "cut short after %.0f s" % (t - self.t0)
            self._begin_restore(t)
            return
        if self.state == 'wait_ctl':
            if ctl is not None and ctl.ok is True:
                missing = [n for n in ('rx_freq', 'tx_freq', 'rx_gain') if not ctl.has(n)]
                if missing:
                    self.error = ("this station's flowgraph cannot change %s - start it with the v35 run_station.py "
                                  "(it adds that to the flowgraph copy)" % "/".join(missing))
                    self.state = 'done'                       # nothing was changed: nothing to put back
                    return
                self.orig = {n: ctl.value(n) for n in ('rx_freq', 'tx_freq', 'rx_gain_mode', 'rx_gain') if ctl.has(n)}
                if self.orig.get('rx_freq') is None or self.orig.get('tx_freq') is None:
                    self.error = "the flowgraph did not report its frequencies"
                    self.orig = None
                    self.state = 'done'
                    return
                self.listen_hz = float(self.orig['tx_freq'])
                want = {'tx_freq': float(SNIFF_PARK_HZ), 'rx_freq': self.listen_hz, 'rx_gain': float(self.gain)}
                if ctl.has('rx_gain_mode'):
                    want['rx_gain_mode'] = 'manual'
                self._request(want, t)
                self.state = 'tune'
                log.warning("SNIFF retuning: RX %.3f -> %.3f GHz, TX %.3f -> %.3f GHz (parked), RX gain %s/%s -> manual "
                            "%d dB", float(self.orig['rx_freq']) / 1e9, self.listen_hz / 1e9,
                            float(self.orig['tx_freq']) / 1e9, SNIFF_PARK_HZ / 1e9, self.orig.get('rx_gain_mode'),
                            self.orig.get('rx_gain'), self.gain)
            elif t - self.t0 > SNIFF_TUNE_MAX_S:
                self.error = ("the flowgraph's control (%s) is not reachable (%s)"
                              % (self.phy.ctl_url, getattr(ctl, 'error', None) if ctl is not None else "no control"))
                self.state = 'done'
            return
        if self.state == 'tune':
            ta = self._applied(t)
            if ta is not None:
                self.cur = {'gain': self.gain, 't_from': ta + SNIFF_SETTLE_S, 't_to': ta + SNIFF_SETTLE_S + SNIFF_PHASE_S}
                self.state = 'measure'
                log.info("SNIFF measuring at %d dB from %.2f s", self.gain, self.cur['t_from'] - self.t0)
            elif t - self.t_req > SNIFF_TUNE_MAX_S:
                self.error = "the flowgraph did not apply %s within %.0f s" % (
                    ", ".join("%s=%s" % kv for kv in sorted(self.want.items())), SNIFF_TUNE_MAX_S)
                self._begin_restore(t)
            return
        if self.state == 'measure':
            if t >= self.cur['t_to'] + LEVEL_EVAL_DELAY + 0.1:     # the last level samples and frames have arrived
                ph = self._close_phase(t)
                if len(self.phases) == 1:
                    self.gain = self._second_gain(ph)
                    self._request({'rx_gain': float(self.gain)}, t)
                    self.state = 'tune'
                else:
                    self._begin_restore(t)
            return
        if self.state == 'restore':
            if self._applied(t) is not None:
                self.restored = True
                self.state = 'done'
                log.warning("SNIFF the flowgraph's own settings are back (RX %.3f GHz, TX %.3f GHz, gain %s)",
                            float(self.orig['rx_freq']) / 1e9, float(self.orig['tx_freq']) / 1e9,
                            self.orig.get('rx_gain_mode') or self.orig.get('rx_gain'))
            elif t - self.restore_t > SNIFF_RESTORE_S:
                self.restored = False
                self.error = (self.error + "; " if self.error else "") + "settings not confirmed back - flowgraph restart"
                log.error("SNIFF the flowgraph's own settings could not be confirmed within %.0f s - asking run_station.py "
                          "to restart the flowgraph (it starts with this station's normal frequencies)", SNIFF_RESTORE_S)
                try:
                    print("[sdr_link] FLOWGRAPH-STALLED: listening turn could not restore the frequencies", flush=True)
                except Exception:
                    pass
                self.state = 'done'

    def _begin_restore(self, t):
        if self.orig is None:
            self.state = 'done'
            return
        want = {'rx_freq': float(self.orig['rx_freq']), 'tx_freq': float(self.orig['tx_freq'])}
        mode = self.orig.get('rx_gain_mode')
        if mode and mode != 'manual':
            want['rx_gain_mode'] = mode              # the SDR's own AGC again (its gain value does not matter then)
        elif self.orig.get('rx_gain') is not None:
            if mode:
                want['rx_gain_mode'] = mode
            want['rx_gain'] = float(self.orig['rx_gain'])
        self._request(want, t)
        self.restore_t = t
        self.state = 'restore'

    def _close_phase(self, t):
        """the levels of every reply heard at this gain (docs/AUTOHUB.md 4.3)"""
        ph = self.cur
        self.cur = None
        t0, t1 = ph['t_from'], ph['t_to']
        vals = sorted(d for (ts, d) in self.samples if t0 <= ts <= t1)
        ph['nsamp'] = len(vals)
        ph['floor'] = vals[len(vals) // 5] if len(vals) >= 20 else None
        fr = [(ts, src) for (ts, src) in self.frames if t0 + 0.25 <= ts <= t1 + 0.1]
        ph['frames'] = collections.Counter(src for _ts, src in fr)
        runs = []                                    # replies: frames of one sender close together
        for ts, src in fr:
            r = runs[-1] if runs else None
            if r is not None and r['src'] == src and ts - r['t1'] <= 0.25:
                r['t1'] = ts
                r['n'] += 1
            else:
                runs.append({'src': src, 't0': ts, 't1': ts, 'n': 1})
        levels = collections.defaultdict(list)
        ph['ambiguous'] = 0
        for i, r in enumerate(runs):
            # the reply's samples: from a little before its first decoded frame (lead-in; the frames arrive after
            # their samples) to just after the last one.  Skipped if another sender's reply is that close.
            w0, w1 = max(t0, r['t0'] - 0.30), min(t1 + 0.1, r['t1'] + 0.03)
            prev = runs[i - 1] if i > 0 else None
            nxt = runs[i + 1] if i + 1 < len(runs) else None
            if (prev is not None and prev['src'] != r['src'] and prev['t1'] > w0 - 0.1) or \
                    (nxt is not None and nxt['src'] != r['src'] and nxt['t0'] - 0.30 < w1 + 0.1):
                ph['ambiguous'] += 1
                continue
            win = sorted(d for (ts, d) in self.samples if w0 <= ts <= w1)
            if len(win) < 4:
                continue
            top = win[(9 * len(win)) // 10]
            burst = [d for d in win if d >= top - 6.0]
            if len(burst) < 2:
                continue
            levels[r['src']].append(burst[len(burst) // 2])
        links = {}
        floor = ph['floor']
        for src, lv in levels.items():
            lv.sort()
            level = lv[len(lv) // 2]
            fl = floor if floor is not None else level - 30.0
            snr = level - fl
            if snr > 20.0:
                sig = level
            elif snr > 0.5:
                sig = 10.0 * math.log10(10 ** (level / 10.0) - 10 ** (fl / 10.0))    # take the noise out
            else:
                sig = level - 10.0
            links[src] = {'pg': round(sig - ph['gain'], 1), 'lvl': round(level, 1), 'snr': round(snr, 1),
                          'clip': level > SNIFF_CLIP_DBFS, 'n': len(lv)}
        ph['links'] = links
        self.phases.append(ph)
        log.warning("SNIFF phase %d at %d dB: floor %s dBFS, %d level samples, frames %s, %s%s", len(self.phases),
                    ph['gain'], "?" if floor is None else "%.1f" % floor, len(vals),
                    ", ".join("%s:%d" % (station_name(s), c) for s, c in sorted(ph['frames'].items())) or "none",
                    ", ".join("%s %.1f dBFS (path %.1f dB, snr %.0f, %d replies%s)"
                              % (station_name(s), l['lvl'], l['pg'], l['snr'], l['n'], ", CLIPPED" if l['clip'] else "")
                              for s, l in sorted(links.items())) or "no reply measured",
                    (" (%d replies too close to another's)" % ph['ambiguous']) if ph['ambiguous'] else "")
        return ph

    def _second_gain(self, ph):
        """weak links matter most (the weakest link decides): more gain if an expected station was not measured
        well, less only if something clipped and everything was measured"""
        links = ph['links']
        weak = [n for n in (self.expect or list(links)) if n not in links or links[n]['snr'] < SNIFF_SNR_OK]
        if weak or not links:
            g = self._clamp(ph['gain'] + SNIFF_GAIN_STEP)
            why = "not measured well: %s" % (", ".join(station_name(n) for n in weak) or "nobody")
        elif any(l['clip'] for l in links.values()):
            g = self._clamp(ph['gain'] - SNIFF_GAIN_STEP)
            why = "clipped: %s" % ", ".join(station_name(n) for n, l in links.items() if l['clip'])
        else:
            g = ph['gain']
            why = "all measured"
        log.info("SNIFF second half at %d dB (%s)", g, why)
        return g

    def report(self, t):
        out = {}
        frames = collections.Counter()
        for ph in self.phases:
            frames.update(ph['frames'])
        for src in set(s for ph in self.phases for s in ph['links']):
            ms = [ph['links'][src] for ph in self.phases if src in ph['links']]
            ok = [m for m in ms if not m['clip'] and m['snr'] >= SNIFF_SNR_OK]
            if ok:
                n = sum(m['n'] for m in ok)
                pg, q = sum(m['pg'] * m['n'] for m in ok) / float(n), 'ok'
            elif any(m['clip'] for m in ms):
                pg, q = max(m['pg'] for m in ms if m['clip']), 'clip'      # at least this strong
            else:
                pg, q = max(m['pg'] for m in ms), 'weak'
            out[station_name(src)] = {'pg': round(pg, 1), 'q': q, 'n': sum(m['n'] for m in ms), 'f': frames[src]}
        detect = [ph['floor'] + 6.0 - ph['gain'] for ph in self.phases if ph['floor'] is not None]
        return {'v': 1, 'by': station_name(self.my_id), 'mode': self.phy.rate_text(), 'dur': round(t - self.t0, 1),
                'gains': [ph['gain'] for ph in self.phases],
                'floors': [None if ph['floor'] is None else round(ph['floor'], 1) for ph in self.phases],
                'detect_pg': round(min(detect), 1) if detect else None, 'links': out,
                'frames': {station_name(s): c for s, c in frames.items()}, 'err': self.error,
                'restored': self.restored}

    def _finish(self, t):
        try:
            rep = self.report(t)
        except Exception:
            log.exception("SNIFF report")
            rep = {'v': 1, 'by': station_name(self.my_id), 'links': {}, 'err': "internal error in the report",
                   'restored': self.restored}
        self.handed = True
        log.warning("SNIFF turn over after %.1f s%s: %s", t - self.t0,
                    (" (problem: %s)" % self.error) if self.error else "",
                    ", ".join("%s %.1f dB (%s)" % (k, v['pg'], v['q']) for k, v in sorted(rep['links'].items()))
                    or "nobody measured")
        heard = ", ".join("%s %.0f dB" % (k, v['pg']) for k, v in sorted(rep['links'].items()))
        self.home.sys("<span style='color:gray;'><i>[Auto hub] Listening turn done: %s.</i></span>"
                      % (("hears " + heard) if heard else ("nothing measured" + (" - " + self.error if self.error
                                                                               else ""))))
        self.home._sniff_resume(t, rep)
        try:
            self.engine_request(self.home)
        except Exception:
            log.exception("SNIFF could not hand the station back")

    def health(self, t):
        return "LISTENING TURN %s %.0f s, gain %d dB, frames %d, level samples %d%s" % (
            self.state, t - self.t0, self.gain, len(self.frames), len(self.samples),
            (" | " + self.error) if self.error else "")

    def status_text(self, t):
        return "Measuring links (listening turn, %.0f s) - messages wait until it ends" % (t - self.t0)


class AutoHub:
    """(v35) The hub's automatic hub choice (docs/AUTOHUB.md).  Every AH_ROUND_EVERY_S, while the network is idle,
    each member station in turn takes a listening turn (SniffEngine) and reports how strongly it hears the others; the
    hub adds its own row: its automatic gain knows every node's level at gain 0 dB.  Together that is the path gain of
    every pair of stations (the same antennas and TX power everywhere, so a link is as strong both ways).  The best
    hub is the station whose weakest link is the strongest - the network runs at one rate, so the weakest link decides
    it.  The hub role moves there (v34's planned role move) if that weakest link is at least AH_GAIN_DB stronger than
    the current hub's (hub E counts AH_HOME_DB stronger), and the network does not already run at its fastest mode."""

    def __init__(self, hub, t):
        self.hub = hub
        self.t_start = t
        self.errors = 0
        self.cap = {}                # station id -> last time its END said NI_AUTOHUB
        self.round = None
        self.turn = None
        first = AH_START_S
        if hub.ah_moved:
            first = max(AH_START_S, AH_DWELL_S - 90.0)    # no decision before the dwell time anyway
        self.next_round = t + first
        self.idle_since = None
        self.reports = {}            # station id -> {'t', 'd' (its report), 'heard' (replies the hub heard meanwhile)}
        self.forced = False
        self.pending_move = None
        self.redecide_at = None      # a decision held back by the dwell time is taken again then (same measurements)
        self.noag_since = None
        self.rounds = 0
        self.moves = 0
        self.last = None             # text of the last decision
        self._said = {}
        log.warning("AUTOHUB on (hub run by %s, term %d%s): first link measurements in %.0f s, then every %.0f s; the "
                    "role moves if the weakest link gets %.0f dB stronger (hub E counts %.0f dB stronger)",
                    station_name(hub.holder), hub.term, ", got the role by a move" if hub.ah_moved else "", first,
                    AH_ROUND_EVERY_S, AH_GAIN_DB, AH_HOME_DB)

    def _note(self, key, every, msg, *args):
        t = time.time()
        if t - self._said.get(key, -1e9) >= every:
            self._said[key] = t
            log.warning("AUTOHUB " + msg, *args)
            return True
        return False

    # ---- who
    def members(self):
        """the stations of this network now (authenticated; an acting hub counts E only as a member)"""
        h = self.hub
        out = []
        for n, p in h.nodes.items():
            if not (p.present or n in h.ah_away) or n not in h.node_keys:
                continue
            if n == HUB_ID and not h._e_member():
                continue
            out.append(n)
        return sorted(out)

    def capable(self, n, t):
        return t - self.cap.get(n, -1e9) < AH_CAP_KEEP_S

    def candidates(self, t, members):
        h = self.hub
        succ = [a for a, _f in (h.hinf or {}).get('succ', [])]
        out = [h.holder]
        for n in members:
            if n == h.holder or not self.capable(n, t):
                continue
            if n == HUB_ID or station_name(n) in succ:   # E, or a node hub E named (the others accept it)
                out.append(n)
        return out

    # ---- state
    def holds(self, t):
        """True while a station is asked for / takes a listening turn (no rate change, no role move meanwhile)"""
        return self.turn is not None and self.turn['state'] in ('ask', 'away')

    def release(self, t):
        self.hub.ah_away = set()
        self.turn = None

    def _idle(self, t):
        """the network is quiet enough for a listening turn: no rate change or role move, no long transfer (short
        chat messages may go on: the hub keeps polling the others during the turn)"""
        h = self.hub
        if h.switching is not None or h.role_move is not None or h.redirected is not None:
            return False
        if h.rc is not None and (h.rc.state != 'steady' or h.rc.trial is not None):
            return False
        if h.ag is not None and h.ag.holds_uplink(t):
            return False
        if any(s.total >= PROGRESS_MIN_CHUNKS for s in h.tx.values()) or \
                any(rs.total >= PROGRESS_MIN_CHUNKS for rs in h.rx.values()):
            return False
        for p in h.nodes.values():
            if p.present and p.pending > max(p.urgent, SMALL_QUEUE):
                return False                         # a node has a long transfer queued
        return True

    def _free(self, n):
        """nothing is under way to or from station n (its listening turn would hold it up)"""
        h = self.hub
        p = h.nodes.get(n)
        if p is None or p.pending or p.urgent or p.has_urgent or h.pending.get(n):
            return False
        if any(rs.open for s in h.tx.values() for r, rs in s.rx.items() if r == n):
            return False
        if any(k[0] == n for k in h.rx):
            return False
        if n == HUB_ID and getattr(h, 'local_pending', {}).get(HUB_ID):
            return False
        return True

    def describe(self, t):
        if self.turn is not None:
            return "auto hub: %s %s" % ({'ask': "asking", 'away': "listening turn of", 'report': "waiting for the "
                                         "report of"}[self.turn['state']], station_name(self.turn['id']))
        if self.round is not None:
            left = [n for n in self.round['todo'] if n not in self.round['done']]
            return "auto hub: measuring (next: %s)" % (", ".join(station_name(n) for n in left) or "decision")
        return "auto hub: next check in %s" % fmt_dur(max(0.0, self.next_round - t))

    # ---- inputs
    def on_nodeinfo(self, p, flags, t):
        if flags & NI_AUTOHUB:
            self.cap[p.id] = t
        tr = self.turn
        if flags & NI_SNIFF_ACK and tr is not None and tr['id'] == p.id and tr['state'] == 'ask':
            self._away(t, "confirmed")

    def poll_fields(self, p, t):
        tr = self.turn
        if tr is None or tr['state'] != 'ask' or tr['id'] != p.id:
            return None
        tr['asked'] += 1
        return bytes([tr['expect'] & 0xFF, p.id & 0xFF, SNIFF_PHASE, max(0, min(255, tr['gain']))])

    def slot_done(self, sl, t):
        tr = self.turn
        if tr is None:
            return
        if tr['state'] == 'away' and sl.heard and sl.node != tr['id']:
            tr['heard'][sl.node] += 1
        elif tr['state'] == 'ask' and sl.node == tr['id'] and not sl.heard and tr['asked']:
            # its reply - which would carry the confirmation - did not arrive: it may have started its turn anyway
            self._away(t, "its reply to the request did not arrive (it may have confirmed)")

    def on_report(self, src, body, t):
        try:
            d = json.loads(bytes(body).decode('utf-8'))
            if not isinstance(d, dict) or not isinstance(d.get('links', {}), dict):
                raise ValueError("not a report")
        except Exception as e:
            log.warning("AUTOHUB unreadable report from %s: %s", station_name(src), e)
            return
        if src not in self.hub.node_keys:
            log.warning("AUTOHUB report from %s ignored: not authenticated", station_name(src))
            return
        tr = self.turn
        heard = dict(tr['heard']) if tr is not None and tr['id'] == src else {}
        self.reports[src] = {'t': t, 'd': d, 'heard': heard}
        log.warning("AUTOHUB report from %s: %s; the hub heard meanwhile %s", station_name(src),
                    json.dumps(d, sort_keys=True)[:700],
                    ", ".join("%s %d replies" % (station_name(n), c) for n, c in sorted(heard.items())) or "-")
        if tr is not None and tr['id'] == src:
            self._turn_done(t, "error: %s" % d['err'] if d.get('err') and not d.get('links') else "ok")

    def cmd_now(self, t):
        h = self.hub
        if self.round is not None or self.turn is not None:
            h.sys("<i>[Auto hub] Already measuring - the decision follows when every station has had its turn.</i>")
            if self.round is not None:
                self.round['forced'] = True
            return
        self.forced = True
        self.next_round = t
        n = len([m for m in self.members() if self.capable(m, t)])
        log.warning("AUTOHUB measuring now (asked for by the user)")
        h.sys("<i>[Auto hub] Measuring the links now (%d listening turn%s of about 10 s each, while the network is "
              "idle) - the decision follows.</i>" % (n, "" if n == 1 else "s"))

    # ---- the round
    def service(self, t):
        if self._idle(t):
            if self.idle_since is None:
                self.idle_since = t
        else:
            self.idle_since = None
        if self.pending_move is not None:
            self._retry_move(t)
            return
        if self.turn is not None:
            self._turn_tick(t)
            return
        if self.round is None:
            if self.redecide_at is not None and t >= self.redecide_at:
                self.redecide_at = None
                log.warning("AUTOHUB the dwell time is over: deciding again with the last measurements")
                try:
                    self._decide(t, False)
                except Exception:
                    log.exception("AUTOHUB decision")
                return
            if t >= self.next_round:
                self._start_round(t)
            return
        rd = self.round
        if t - rd['t0'] > AH_ROUND_MAX_S:
            self._end_round(t, "time limit (%.0f s)" % AH_ROUND_MAX_S)
            return
        if t < rd['next_turn']:
            return
        todo = [n for n in rd['todo'] if n not in rd['done']]
        if not todo:
            self._end_round(t, None)
            return
        if self.idle_since is None or t - self.idle_since < AH_IDLE_S:
            self._note('busy', 30.0, "waiting for the network to be quiet for %.0f s (no long transfer, no rate "
                       "change) before %s's listening turn", AH_IDLE_S, station_name(todo[0]))
            return
        n = todo[0]
        if n not in self.members():
            rd['done'][n] = 'gone'
            return
        if not self._free(n):
            self._note(('free', n), 30.0, "waiting until nothing is under way to or from %s before its listening "
                       "turn", station_name(n))
            return
        self._start_turn(n, t)

    def _start_round(self, t):
        h = self.hub
        forced = self.forced
        if h.ag is None or not h.ag.active(t):
            # the hub's automatic gain measures the hub's own links.  Just after a rate switch it is briefly not
            # active (the new flowgraph starts in the SDR's AGC): try again soon, complain only if it stays off
            if self.noag_since is None:
                self.noag_since = t
            self.next_round = t + 5.0
            if h.ag is None or t - self.noag_since > 30.0:
                self.next_round = t + 60.0
                self.forced = False
                if h.ag is None:
                    what = ("hub E was not started with --auto-gain" if h.holder == HUB_ID else
                            "this node's flowgraph copies have no gain control - start it with run_station.py "
                            "node --failover")
                else:
                    what = "state %s, self-test %s%s" % (h.ag.state, h.ag.test,
                                                         (", " + h.ag.disabled) if h.ag.disabled else "")
                if self._note('noag', 600.0, "no measurements: the hub's automatic gain is not on (%s) - it gives the "
                              "hub's own links; start hub E with run_station.py hub --auto-gain --failover --auto-hub",
                              what) or forced:
                    h.sys("<span style='color:orange;'><i>[Auto hub] No automatic hub choice: this hub's automatic "
                          "receive gain is not on (%s), and it measures the hub's own links.</i></span>" % what)
            return
        self.noag_since = None
        self.forced = False
        mem = self.members()
        todo = [n for n in mem if self.capable(n, t)]
        todo.sort(key=lambda n: (n == HUB_ID, n))
        if not todo:
            self.next_round = t + AH_ROUND_EVERY_S
            if self._note('nobody', 600.0, "no station can take a listening turn (members %s; none started with "
                          "--auto-hub?)", ", ".join(station_name(n) for n in mem) or "none") or forced:
                h.sys("<span style='color:orange;'><i>[Auto hub] No station can measure its links (start every station "
                      "with --auto-hub).</i></span>")
            return
        self.rounds += 1
        self.round = {'t0': t, 'todo': todo, 'done': {}, 'forced': forced, 'next_turn': t}
        log.warning("AUTOHUB round %d: listening turns for %s (members %s, hub %s at %s)", self.rounds,
                    ", ".join(station_name(n) for n in todo), ", ".join(station_name(n) for n in mem),
                    station_name(h.holder), h.phy.rate_text())

    def _gain_hint(self, n):
        h = self.hub
        lv = sorted(p.level0 for m, p in h.nodes.items() if m != n and p.present and p.level0 is not None)
        if not lv:
            return 50
        target = (h.ag.target if h.ag is not None else GAIN_TARGET) - 5.0
        return int(round(min(70, max(0, target - lv[len(lv) // 2]))))

    def _start_turn(self, n, t):
        h = self.hub
        mem = self.members()
        expect = 0
        for m in mem + [h.holder]:
            if m in (n, h.holder):
                continue                              # the hub itself sends on the downlink only
            expect |= 0x80 if m == HUB_ID else (1 << (m - 1))
        self.turn = {'id': n, 'state': 'ask', 't0': t, 'gain': self._gain_hint(n), 'expect': expect,
                     'heard': collections.Counter(), 'asked': 0}
        log.warning("AUTOHUB asking %s for a listening turn (start gain %d dB, it should hear %s)", station_name(n),
                    self.turn['gain'], ", ".join(station_name(m) for m in mem if m != n) or "nobody")

    def _away(self, t, why):
        tr = self.turn
        tr['state'] = 'away'
        tr['t_ack'] = t
        tr['until'] = t + SNIFF_AWAY_S
        self.hub.ah_away = {tr['id']}
        log.warning("AUTOHUB %s takes its listening turn (%s): not polled for %.1f s; the others are polled with %.1f s "
                    "of quiet between replies", station_name(tr['id']), why, SNIFF_AWAY_S, SNIFF_POLL_GAP_S)

    def _turn_tick(self, t):
        tr = self.turn
        if tr['state'] == 'ask':
            if t - tr['t0'] > SNIFF_ASK_S:
                log.warning("AUTOHUB %s did not confirm the listening turn within %.0f s (%d request polls)",
                            station_name(tr['id']), SNIFF_ASK_S, tr['asked'])
                self._turn_done(t, "no confirmation")
            return
        if tr['state'] == 'away':
            if t >= tr['until']:
                self.hub.ah_away = set()
                tr['state'] = 'report'
                tr['t_back'] = t
                log.warning("AUTOHUB %s's listening turn is over: polled again, waiting for its report",
                            station_name(tr['id']))
            return
        if t - tr['t_back'] > AH_REPORT_WAIT_S:
            log.warning("AUTOHUB no report from %s within %.0f s after its listening turn", station_name(tr['id']),
                        AH_REPORT_WAIT_S)
            self._turn_done(t, "no report")

    def _turn_done(self, t, result):
        tr = self.turn
        self.turn = None
        self.hub.ah_away = set()
        if self.round is not None and tr is not None:
            self.round['done'][tr['id']] = result
            self.round['next_turn'] = t + AH_TURN_GAP_S
        log.warning("AUTOHUB listening turn of %s: %s", station_name(tr['id']) if tr else "?", result)

    def _end_round(self, t, why):
        rd = self.round
        self.round = None
        self.next_round = t + AH_ROUND_EVERY_S
        log.warning("AUTOHUB round %d finished%s: %s", self.rounds, (" (%s)" % why) if why else "",
                    ", ".join("%s %s" % (station_name(n), r) for n, r in sorted(rd['done'].items())) or "no turns")
        try:
            self._decide(t, rd['forced'])
        except Exception:
            log.exception("AUTOHUB decision")

    # ---- the decision
    def links(self, t, members):
        """{(a, b): (path gain dB, quality, number of estimates)} for every pair of stations measured (a < b)"""
        h = self.hub
        ests = collections.defaultdict(list)
        for n in members:
            p = h.nodes.get(n)
            if p is not None and p.level0 is not None and p.meas and t - p.meas[-1][0] < AH_MAX_AGE_S:
                ests[tuple(sorted((h.holder, n)))].append((p.level0, 'ok'))
        for rx, rep in self.reports.items():
            if t - rep['t'] > AH_MAX_AGE_S:
                continue
            d = rep['d']
            got = d.get('links') or {}
            for name, l in got.items():
                tx = _station_id(name)
                if tx is None or tx == rx:
                    continue
                try:
                    ests[tuple(sorted((rx, tx)))].append((float(l['pg']), str(l.get('q', 'ok'))))
                except (KeyError, TypeError, ValueError):
                    continue
            # replied at least twice during the turn, but not heard at all: below what the listener could detect
            for tx, cnt in rep['heard'].items():
                if cnt >= 2 and station_name(tx) not in got and d.get('detect_pg') is not None:
                    ests[tuple(sorted((rx, tx)))].append((float(d['detect_pg']), 'none'))
        out = {}
        for key, es in ests.items():
            oks = [v for v, q in es if q == 'ok']
            if oks:
                v = sum(oks) / len(oks) if max(oks) - min(oks) <= 6.0 else min(oks)
                q = 'ok'
            else:
                v = min(v for v, _q in es)
                q = min((q for _v, q in es), key=lambda x: ['none', 'weak', 'clip'].index(x)
                        if x in ('none', 'weak', 'clip') else 3)
            out[key] = (v, q, len(es))
        return out

    def _decide(self, t, forced):
        h = self.hub
        members = self.members()
        stations = sorted(set(members) | {h.holder})
        links = self.links(t, members)
        cands = self.candidates(t, members)
        score = {}
        for c in cands:
            worst = None
            for j in stations:
                if j == c:
                    continue
                l = links.get(tuple(sorted((c, j))))
                if l is None:
                    worst = None
                    break
                if worst is None or l[0] < worst[0]:
                    worst = (l[0], j, l[1])
            if worst is not None:
                score[c] = worst
        table = ", ".join("%s-%s %.1f (%s%s)" % (station_name(a), station_name(b), v, q, ", %d" % n if n > 1 else "")
                          for (a, b), (v, q, n) in sorted(links.items(), key=lambda kv: (station_name(kv[0][0]),
                                                                                         station_name(kv[0][1]))))
        log.warning("AUTOHUB links (path gain in dB, higher = stronger; quality, estimates): %s", table or "none")

        def eff(c):
            return score[c][0] + (AH_HOME_DB if c == HUB_ID else 0.0)
        txt = "; ".join("hub %s: weakest %s-%s %.1f dB%s" % (station_name(c), station_name(c), station_name(score[c][1]),
                                                             score[c][0], " (+%.0f home)" % AH_HOME_DB if c == HUB_ID
                                                             else "") for c in sorted(score, key=station_name))
        log.warning("AUTOHUB scores: %s", txt or "none")
        holder = h.holder
        if holder not in score:
            self.last = "the hub's own links are not all measured yet"
            log.warning("AUTOHUB no decision: %s", self.last)
            if forced:
                h.sys("<i>[Auto hub] No decision yet: this hub's own links are not all measured.</i>")
            return
        best = max(score, key=lambda c: (eff(c), c == HUB_ID, c == holder))
        gain = eff(best) - eff(holder)
        reason = None
        if best == holder:
            reason = "%s is already the best hub" % station_name(holder)
        elif gain < AH_GAIN_DB:
            reason = ("hub %s would make the weakest link only %.1f dB stronger (%.0f dB needed%s)"
                      % (station_name(best), score[best][0] - score[holder][0],
                         AH_GAIN_DB + (AH_HOME_DB if holder == HUB_ID else 0.0) - (AH_HOME_DB if best == HUB_ID else 0.0),
                         ", hub E counts %.0f dB better" % AH_HOME_DB if HUB_ID in (holder, best) else ""))
        elif score[best][2] not in ('ok', 'clip'):
            reason = ("hub %s's weakest link (to %s) is only estimated (%s)"
                      % (station_name(best), station_name(score[best][1]), score[best][2]))
        elif h.ah_moved and t - self.t_start < AH_DWELL_S and not forced:
            reason = "this hub got the role by a move only %.0f s ago (deciding again at %.0f s)" % (
                t - self.t_start, AH_DWELL_S)
            self.redecide_at = self.t_start + AH_DWELL_S
        elif h.rc is not None and h.rc.rates and h.rc.cur() == h.rc.rates[-1]:
            reason = "the network already runs at its fastest mode (%s)" % mode_text(h.rc.cur())
        lt = lambda c: "%s-%s %.0f dB" % (station_name(c), station_name(score[c][1]), score[c][0])
        summary = "weakest link with hub %s: %s" % (station_name(holder), lt(holder))
        if best != holder:
            summary += "; with hub %s: %s" % (station_name(best), lt(best))
        if reason is not None:
            self.last = "stays: " + reason
            log.warning("AUTOHUB decision: the hub stays with %s - %s", station_name(holder), reason)
            if forced or self.rounds == 1:
                h.sys("<span style='color:gray;'><i>[Auto hub] Links measured (%s). The hub stays: %s.</i></span>"
                      % (summary, reason))
            return
        real = score[best][0] - score[holder][0]      # (without hub E's bonus)
        why = "automatic hub choice: weakest link %.0f dB stronger" % real
        self.last = "moves to %s (+%.1f dB)" % (station_name(best), real)
        log.warning("AUTOHUB decision: the hub role moves from %s to %s (%s; %s; %.1f dB counting hub E's bonus, %.0f "
                    "needed)", station_name(holder), station_name(best), summary, why, gain, AH_GAIN_DB)
        h.sys("<span style='color:blue;'><i>[Auto hub] Links measured (%s). The hub role moves to %s: its weakest link "
              "is %.0f dB stronger.</i></span>" % (summary, "hub E" if best == HUB_ID else "Node " + station_name(best),
                                                   real))
        self.pending_move = (best, t, why)
        self._retry_move(t)

    def _retry_move(self, t):
        to, t0, why = self.pending_move
        h = self.hub
        p = h.nodes.get(to)
        if p is None or not p.present:
            log.warning("AUTOHUB move to %s dropped: it is not online any more", station_name(to))
            self.pending_move = None
            return
        if h._start_role_move(to, t, why):
            self.moves += 1
            self.pending_move = None
            return
        if t - t0 > 60.0:
            log.warning("AUTOHUB move to %s dropped: the network was busy (rate change) for 60 s", station_name(to))
            self.pending_move = None


# --------------------------------------------------------------------------- frame parser
class FrameParser:
    """Re-aligns the CRC-checked byte stream from the flowgraph into 60-byte frames.  (v38 protocol 8) Items of up to
    four chunks (QPSK modes) come out as one 60-byte frame per chunk; the padding at the end of a packet is skipped.
    want_magic None: frames of both directions (the simulator)."""

    def __init__(self, want_magic):
        self.want = struct.pack(">H", want_magic) if want_magic is not None else None
        self.known = (struct.pack(">H", MAGIC_HUB), struct.pack(">H", MAGIC_NODE), b"\x55\x55")
        self.olds = (struct.pack(">H", OLD_MAGIC_HUB), struct.pack(">H", OLD_MAGIC_NODE))
        self.buf = bytearray()
        self.resyncs = 0
        self.old = 0             # (v38) frames in the old format (v37, first v38 build), met where a frame starts
        self.items = 0           # (v38 protocol 8) items of more than one chunk

    def _expand(self, b, pos, c):
        if c == 1:
            return [bytes(b[pos:pos + PKT_SIZE])]
        self.items += 1
        head, plen = bytes(b[pos:pos + 10]), b[pos + 10]
        idx = (head[6] << 8) | head[7]
        out = []
        for j in range(c):
            d = bytes(b[pos + 12 + PAYLOAD_SIZE * j:pos + 12 + PAYLOAD_SIZE * (j + 1)])
            out.append(head[:6] + struct.pack(">H", (idx + j) & 0xFFFF) + head[8:10]
                       + bytes([PAYLOAD_SIZE if j < c - 1 else plen & 0x3F]) + bytes(b[pos + 11:pos + 12]) + d)
        return out

    def feed(self, data):
        self.buf += data
        b = self.buf
        out = []
        pos = 0
        n = len(b)
        while n - pos >= 2:
            h = bytes(b[pos:pos + 2])
            if h in self.known[:2]:
                if n - pos < 12:
                    break
                c = (b[pos + 10] >> 6) + 1
                ln = 12 + PAYLOAD_SIZE * c
                if n - pos < ln:
                    break
                if self.want is None or h == self.want:
                    out.extend(self._expand(b, pos, c))
                pos += ln
            elif h == PAD_MARK:
                if n - pos < 3:
                    break
                ln = b[pos + 2]
                if ln < 3:
                    self.resyncs += 1
                    pos += 2
                    continue
                if n - pos < ln:
                    break
                pos += ln
            elif h == self.known[2] or h in self.olds:
                if n - pos < PKT_SIZE:
                    break
                if h in self.olds:
                    self.old += 1    # (v38) another station runs an older version (not searched for when re-aligning)
                pos += PKT_SIZE
            else:
                self.resyncs += 1
                nxt = [j for j in (b.find(k, pos + 1) for k in self.known[:2]) if j >= 0]
                if not nxt:
                    nxt = [j for j in (b.find(self.known[2], pos + 1),) if j >= 0]
                if not nxt:
                    pos = n - 1
                    break
                pos = min(nxt)
        del b[:pos]
        if len(b) > 64 * PKT_SIZE:
            del b[:-PACK_LEN]
        return out


def packet_frames(raw):
    """(v38 protocol 8) the 60-byte frames (both directions) in one radio packet - for the simulator"""
    return FrameParser(None).feed(raw)


# --------------------------------------------------------------------------- runner
class _TimeoutTransport(xmlrpc.client.Transport):
    def __init__(self, timeout):
        super().__init__()
        self._timeout = timeout

    def make_connection(self, host):
        conn = super().make_connection(host)
        conn.timeout = self._timeout
        return conn


class FlowgraphControl:
    """Changes flowgraph settings while it runs, through the XML-RPC server that run_station.py --auto-gain
    adds to the hub flowgraph (get/set_rx_gain, get/set_rx_gain_mode).  All calls happen on a worker thread so
    the protocol engine never waits; the latest requested value wins.  If the flowgraph restarts, the last
    requested values are applied again."""

    # applied in this order (gain needs manual mode first).  (v35) rx_freq / tx_freq: the frequencies (Hz, as floats:
    # XML-RPC integers stop at 2^31) for a listening turn - only flowgraph copies made by the v35 run_station.py have
    # them; nothing sets them except SniffEngine
    NAMES = ('rx_freq', 'tx_freq', 'rx_gain_mode', 'rx_gain')
    TYPES = {'rx_freq': float, 'tx_freq': float, 'rx_gain_mode': str, 'rx_gain': float}
    OPTIONAL = ('rx_gain_mode', 'rx_freq', 'tx_freq')

    def __init__(self, url, clock=time.perf_counter, timeout=1.0):
        self.url = url
        self.clock = clock
        self.timeout = timeout
        self.ok = None              # None: not checked yet; True / False
        self.error = None
        self.initial = {}           # values the flowgraph had when we first reached it
        self.history = {n: collections.deque(maxlen=64) for n in self.NAMES}   # (value, time applied)
        self.calls = 0
        self.failures = 0
        self.max_latency = 0.0
        self._lat = collections.deque(maxlen=20)       # (time, seconds) of recent calls
        self._have = set()
        self._want = {}
        self._last = {}
        self._cv = threading.Condition()
        self._running = False

    def start(self):
        self._running = True
        threading.Thread(target=self._run, name="fg-control", daemon=True).start()

    def stop(self, forget=False):
        """forget=True (v34): also drop the requested values, so nothing is applied to the flowgraph any more - the
        station no longer controls the gain (it changed role; its new flowgraph keeps its own gain mode)"""
        self._running = False
        with self._cv:
            if forget:
                self._want.clear()
                self._last.clear()
            self._cv.notify()

    def has(self, name):
        return name in self._have

    def restarted(self):
        """(v33) the flowgraph was restarted (rate switch): it runs with its own default gain settings (normally
        the Pluto's fast_attack AGC) until ours are applied again.  Forget what was applied and reconnect at once;
        the reconnect re-applies the requested values.  (2026-10-15 12:40: the hub measured B's replies under the
        SDR's AGC, believed B was 12 dB weaker, set 60 dB and clipped B's next replies.)"""
        now = self.clock()
        for n in self.NAMES:
            if n in self._have:
                self.history[n].append((None, now))
        with self._cv:
            self._reconnect = True
            self._fast_retry_until = now + 20.0
            self._cv.notify()

    def set(self, name, value):
        with self._cv:
            self._want[name] = value
            self._last[name] = value
            self._cv.notify()

    def value(self, name):
        h = self.history.get(name)
        return h[-1][0] if h else None

    def value_at(self, name, t):
        """(value, time it was applied) of the last change at or before t, or None."""
        for v, ta in reversed(list(self.history.get(name, ()))):    # list(): the worker may be appending
            if ta <= t:
                return v, ta
        return None

    def recent_latency_s(self, now):
        """Slowest call of the last 30 s (0 if none)."""
        return max([lat for (ta, lat) in list(self._lat) if now - ta < 30.0] or [0.0])

    @classmethod
    def _same(cls, n, a, b):
        if a is None or b is None:
            return a is b
        return abs(a - b) <= 0.01 if cls.TYPES[n] is float else a == b

    def _get(self, proxy, n):
        return self.TYPES[n](getattr(proxy, 'get_' + n)())

    def _connect(self):
        proxy = xmlrpc.client.ServerProxy(self.url, transport=_TimeoutTransport(self.timeout), allow_none=True)
        vals = {}
        for n in self.NAMES:
            try:
                vals[n] = self._get(proxy, n)
            except xmlrpc.client.Fault:
                if n not in self.OPTIONAL:
                    raise
        return proxy, vals

    def _run(self):
        proxy = None
        next_check = 0.0
        while self._running:
            if getattr(self, '_reconnect', False):
                self._reconnect = False
                proxy = None
            if proxy is None:
                try:
                    proxy, vals = self._connect()
                except Exception as e:
                    if self.ok is not False or self.error != str(e):
                        log.info("flowgraph control %s not available: %s", self.url, e)
                    self.ok = False
                    self.error = str(e).splitlines()[0][:120] if str(e) else e.__class__.__name__
                    proxy = None
                    # (v33) just after a flowgraph restart: retry quickly (its XML-RPC server is coming up)
                    time.sleep(0.5 if self.clock() < getattr(self, '_fast_retry_until', 0.0) else 3.0)
                    continue
                self._have = set(vals)
                if not self.initial:
                    self.initial = dict(vals)
                for n, v in vals.items():
                    if not self.history[n] or not self._same(n, self.history[n][-1][0], v):
                        self.history[n].append((v, self.clock()))
                with self._cv:
                    for n, v in self._last.items():      # after a flowgraph restart: re-apply
                        if n in vals and not self._same(n, vals[n], v):
                            self._want.setdefault(n, v)
                log.info("flowgraph control %s ok: %s", self.url, vals)
                self.ok = True
                self.error = None
                next_check = self.clock() + 5.0
            with self._cv:
                if not self._want and self._running:
                    self._cv.wait(max(0.0, min(1.0, next_check - self.clock())))
                todo = [(n, self._want.pop(n)) for n in self.NAMES if n in self._want]
                self._want.clear()
            try:
                for n, v in todo:
                    if n not in self._have:
                        continue                          # this flowgraph cannot do that
                    t0 = self.clock()
                    try:
                        getattr(proxy, 'set_' + n)(v)
                    except xmlrpc.client.Fault as e:      # the flowgraph refused this value: skip it
                        self.failures += 1
                        log.warning("flowgraph refused set_%s(%s): %s", n, v, e.faultString[:200])
                        continue
                    t1 = self.clock()
                    self.calls += 1
                    self.max_latency = max(self.max_latency, t1 - t0)
                    self._lat.append((t1, t1 - t0))
                    if t1 - t0 > 0.2:
                        log.warning("flowgraph control: set_%s(%s) took %.0f ms", n, v, (t1 - t0) * 1000)
                    self.history[n].append((v, t1))
                if self.clock() >= next_check:
                    next_check = self.clock() + 5.0
                    for n in self.NAMES:              # did the flowgraph restart with its default values?
                        if n not in self._have:
                            continue
                        v = self._get(proxy, n)
                        applied = self.history[n][-1][0] if self.history[n] else None
                        if applied is not None and not self._same(n, v, applied):
                            log.warning("flowgraph %s is %s, expected %s (flowgraph restarted?) - re-applying",
                                        n, v, applied)
                            self.history[n].append((v, self.clock()))
                            if n in self._last:
                                with self._cv:
                                    self._want.setdefault(n, self._last[n])
            except Exception as e:
                self.failures += 1
                log.warning("flowgraph control call failed: %s", e)
                with self._cv:
                    for n, v in todo:
                        self._want.setdefault(n, v)
                self.ok = False
                self.error = str(e).splitlines()[0][:120] if str(e) else e.__class__.__name__
                proxy = None
                time.sleep(1.0)


class RadioLink:
    """Runs an engine against the flowgraph's ZeroMQ ports.

    rx thread : SUB socket -> FrameParser -> inbox
    engine    : inbox (frames + GUI commands) -> engine -> PUSH socket (paced)
    """

    def __init__(self, engine, tx_addr="tcp://127.0.0.1:5555", rx_addr="tcp://127.0.0.1:5556",
                 status_cb=None, zmq_module=None, clock=time.perf_counter):
        if zmq_module is None:
            import zmq as zmq_module
        self.zmq = zmq_module
        self.engine = engine
        self.tx_addr = tx_addr
        self.rx_addr = rx_addr
        self.status_cb = status_cb
        self.clock = clock
        self.inbox = queue.Queue()
        self.running = False
        self.dropped_sends = 0
        self._last_drop_warn = -1e9
        self.rx_bytes = 0
        self.tx_bytes = 0
        self.last_rx = None
        self.silent_reported = False
        self.rx_magic = MAGIC_NODE if engine.is_hub else MAGIC_HUB
        self._rate_q = queue.Queue()          # (v27) rate requests from the engine thread to the rx thread
        self.role = 'hub' if engine.is_hub else 'node'   # (v34) which frequencies the flowgraph uses
        self.on_engine = None                 # (v34) callback(engine) after a role change (the window updates itself)

    def start(self):
        zmq = self.zmq
        if sys.platform == 'win32':
            try:
                import ctypes
                ctypes.windll.winmm.timeBeginPeriod(1)   # 1 ms timer resolution for the pacer
            except Exception:
                pass
        self.ctx = zmq.Context()
        self.tx_sock = self.ctx.socket(zmq.PUSH)
        self.tx_sock.setsockopt(zmq.SNDHWM, 10000)
        self.tx_sock.setsockopt(zmq.LINGER, 0)
        try:
            self.tx_sock.setsockopt(zmq.IMMEDIATE, 1)    # do not queue for a flowgraph that is not running
        except Exception:
            pass
        self.tx_sock.connect(self.tx_addr)
        self.rx_sock = self.ctx.socket(zmq.SUB)
        self.rx_sock.setsockopt(zmq.RCVHWM, 0)
        self.rx_sock.connect(self.rx_addr)
        self.rx_sock.setsockopt(zmq.SUBSCRIBE, b"")
        self.lvl_sock = None
        self.levels_to_engine = self.engine.wants_levels()
        if (self.levels_to_engine or self.engine.phy.watch_levels) and self.engine.phy.level_addr:
            self.lvl_sock = self.ctx.socket(zmq.SUB)
            self.lvl_sock.setsockopt(zmq.RCVHWM, 0)
            self.lvl_sock.connect(self.engine.phy.level_addr)
            self.lvl_sock.setsockopt(zmq.SUBSCRIBE, b"")
        self.pilot_sock = None                    # (v36) --pilot: per-frame SNR records from the flowgraph
        if getattr(self.engine.phy, 'pilot_addr', None):
            self.pilot_sock = self.ctx.socket(zmq.SUB)
            self.pilot_sock.setsockopt(zmq.RCVHWM, 0)
            self.pilot_sock.connect(self.engine.phy.pilot_addr)
            self.pilot_sock.setsockopt(zmq.SUBSCRIBE, b"")
            log.info("PILOT reading the flowgraph's pilot estimator on %s", self.engine.phy.pilot_addr)
        if self.engine.wants_ctl():
            if self.engine.phy.ctl_url:
                self.ctl = FlowgraphControl(self.engine.phy.ctl_url, clock=self.clock)
                self.engine.attach_ctl(self.ctl)
                self.ctl.start()
            else:
                self.engine.attach_ctl(None)          # --ctl none: automatic gain reports itself OFF
        self.engine.pacer.send_fn = self._send
        self.engine.role_request = self.request_role     # (v34)
        self.engine.engine_request = self.request_engine     # (v35)
        self.running = True
        self.rx_thread = threading.Thread(target=self._rx_loop, name="sdr-rx", daemon=True)
        self.eng_thread = threading.Thread(target=self._engine_loop, name="sdr-engine", daemon=True)
        self.rx_thread.start()
        self.eng_thread.start()
        threading.Thread(target=self._watchdog, name="sdr-watchdog", daemon=True).start()

    ctl = None

    def stop(self):
        self.running = False
        self.inbox.put(None)
        if self.ctl is not None:
            self.ctl.stop()

    def submit(self, *cmd):
        """Thread-safe: called from the GUI."""
        self.inbox.put(('cmd', cmd))

    RECONNECT_AFTER_S = 1.5      # (v27) the app connects to the flowgraph ports again this long after a rate request

    def request_rate(self, rate):
        """(v27) Called in the engine thread: ask run_station.py (it reads our console) to restart the flowgraph at
        another rate.  Before that, this app closes its own connections to the flowgraph's ZeroMQ ports.  Reason: on
        Windows ZeroMQ binds its ports exclusively, and a port whose connection was closed by the flowgraph's side
        (because the flowgraph was stopped) can stay blocked for minutes (TIME_WAIT) - the new flowgraph could then
        not open it.  When the app closes first, that wait stays on the app's side.  The rx thread closes the
        receive sockets, prints the request, and connects everything again RECONNECT_AFTER_S later (ZeroMQ then
        keeps trying until the new flowgraph is up)."""
        rate = as_mode(rate)
        log.warning("RATE-REQUEST %s: closing the connections to the flowgraph, then asking run_station.py "
                    "for the flowgraph in that mode", mode_text(rate))
        if not self._tx_down:
            self._tx_down = True
            try:
                self.tx_sock.disconnect(self.tx_addr)
            except Exception as e:
                log.info("tx disconnect: %s", e)
        self._rate_q.put(rate)

    _tx_down = False
    _tx_reconnect = False
    _rx_down_until = None

    def request_role(self, new, role, mode):
        """(v34) Called in the engine thread: this station changes role (failover).  `new` becomes the engine at once
        (it waits for the new flowgraph like after a rate switch); run_station.py restarts the flowgraph with the
        frequencies of `role` - the same close / announce / reconnect sequence as request_rate."""
        mode = as_mode(mode)
        log.warning("ROLE-REQUEST %s at %s: closing the connections to the flowgraph, then asking run_station.py for "
                    "the flowgraph with the %s frequencies", role, mode_text(mode), role)
        self._install(new)
        self.role = role
        self.rx_magic = MAGIC_NODE if role == 'hub' else MAGIC_HUB
        if not self._tx_down:
            self._tx_down = True
            try:
                self.tx_sock.disconnect(self.tx_addr)
            except Exception as e:
                log.info("tx disconnect: %s", e)
        self._rate_q.put(('role', role, mode))

    def request_engine(self, new):
        """(v35) Called in the engine thread: this station runs `new` from now on with the SAME flowgraph (a listening
        turn and back - the engine retunes the flowgraph through its XML-RPC control).  Only the frames it receives
        change (a listening station hears the uplink, like the hub)."""
        log.warning("ENGINE %s -> %s (same flowgraph)", type(self.engine).__name__, type(new).__name__)
        self._install(new)
        self.rx_magic = new.listen_magic

    def _install(self, e):
        """(v34) make `e` the engine of this link (a role change)"""
        self.engine = e
        e.pacer.send_fn = self._send
        e.role_request = self.request_role
        e.engine_request = self.request_engine
        if e.rates:
            e.rate_request = self.request_rate
        e.last_level_t = self.last_lvl
        self.levels_to_engine = e.wants_levels()
        if self.levels_to_engine and self.lvl_sock is None:
            log.warning("FAILOVER the new hub role wants level data, but this station has no level connection "
                        "(started without --watch-levels) - automatic gain stays OFF")
        if e.wants_ctl():
            if self.ctl is None and e.phy.ctl_url:
                self.ctl = FlowgraphControl(e.phy.ctl_url, clock=self.clock)
                self.ctl.start()
            e.attach_ctl(self.ctl)
        elif self.ctl is not None:
            # (v34) the station gave the hub role up: stop controlling the gain.  The gain control would otherwise
            # notice the restarted flowgraph's own gain mode (every 5 s) and set the hub's last manual gain again -
            # E listening, or a node, would then receive with a gain chosen for some node's uplink.
            log.warning("FAILOVER gain control stopped: %s does not set the RX gain (the flowgraph keeps its own "
                        "gain mode)", type(e).__name__)
            self.ctl.stop(forget=True)
            self.ctl = None
        if self.on_engine is not None:
            try:
                self.on_engine(e)
            except Exception:
                log.exception("on_engine")

    def announce_role(self, role, mode):
        """(v34) the role request itself: run_station.py reads this line ("ROLE-SWITCH hub 192000 1")"""
        r, b = as_mode(mode)
        try:
            print("[sdr_link] ROLE-SWITCH %s %d %d" % (role, r, b), flush=True)
        except Exception:
            log.exception("could not print the role request")

    def announce_rate(self, rate):
        """(v27) the request itself: run_station.py reads this line from our console.  (v29: rate and bits per
        symbol, e.g. "RATE-SWITCH 768000 2")"""
        r, b = as_mode(rate)
        try:
            print("[sdr_link] RATE-SWITCH %d %d" % (r, b), flush=True)
        except Exception:
            log.exception("could not print the rate request")

    def _rx_rate_requests(self):
        """(v27, rx thread) handle rate requests: True while the receive sockets are disconnected."""
        try:
            while True:
                rate = self._rate_q.get_nowait()
                if self._rx_down_until is None:
                    for sock, addr in ((self.rx_sock, self.rx_addr), (self.lvl_sock, self.engine.phy.level_addr),
                                       (self.pilot_sock, getattr(self.engine.phy, 'pilot_addr', None))):
                        if sock is None:
                            continue
                        try:
                            sock.disconnect(addr)
                        except Exception as e:
                            log.info("rx disconnect %s: %s", addr, e)
                time.sleep(0.2)                  # let the closing handshakes finish before the flowgraph is stopped
                if isinstance(rate, tuple) and rate and rate[0] == 'role':
                    self.announce_role(rate[1], rate[2])         # (v34)
                else:
                    self.announce_rate(rate)
                self._rx_down_until = self.clock() + self.RECONNECT_AFTER_S
        except queue.Empty:
            pass
        if self._rx_down_until is None:
            return False
        if self.clock() < self._rx_down_until:
            return True
        self._rx_down_until = None
        for sock, addr in ((self.rx_sock, self.rx_addr), (self.lvl_sock, self.engine.phy.level_addr),
                           (self.pilot_sock, getattr(self.engine.phy, 'pilot_addr', None))):
            if sock is None:
                continue
            try:
                sock.connect(addr)
            except Exception:
                log.exception("rx reconnect %s", addr)
        self._tx_reconnect = True
        log.info("RATE-REQUEST: connected to the flowgraph ports again (waiting for the new flowgraph)")
        return False

    def enable_adaptive(self, rates):
        """(v27) the engine may switch between these modes; run_station.py restarts the flowgraph for it"""
        self.engine.rates = mode_ladder(rates)
        self.engine.rate_request = self.request_rate
        log.info("adaptive rate: %s", ", ".join(mode_text(r) for r in self.engine.rates))
        out = ladder_left_out(rates)
        if out:
            log.warning("adaptive rate: %s left out - BPSK reaches that speed, and QPSK is only used beyond the "
                        "fastest BPSK rate (v33)", ", ".join(mode_text(r) for r in out))

    def _send(self, data):
        if self._tx_down:
            log.info("not sent (%d bytes): the flowgraph is being restarted at another rate", len(data))
            return
        pl = getattr(self.engine.phy, 'pkt_len', PKT_SIZE)
        step = max(1, 1800 // pl) * pl          # (v38) whole packets: a send the flowgraph refuses loses whole packets
        for i in range(0, len(data), step):
            try:
                self.tx_sock.send(data[i:i + step], self.zmq.NOBLOCK)
                self.tx_bytes += len(data[i:i + step])
            except self.zmq.Again:
                self.dropped_sends += 1
                log.warning("flowgraph did not accept %d bytes on %s", len(data[i:i + step]), self.tx_addr)
                t = self.clock()
                if t - self._last_drop_warn > 5.0:
                    self._last_drop_warn = t
                    self.engine.sys("<span style='color:red;'><i>[Radio] Flowgraph is not accepting data on %s "
                                    "- is it running?</i></span>" % self.tx_addr)

    def _rx_loop(self):
        zmq = self.zmq
        parser = FrameParser(self.rx_magic)
        old_told = False
        poller = zmq.Poller()
        poller.register(self.rx_sock, zmq.POLLIN)
        if self.lvl_sock is not None:
            poller.register(self.lvl_sock, zmq.POLLIN)
        if self.pilot_sock is not None:
            poller.register(self.pilot_sock, zmq.POLLIN)
        while self.running:
            try:
                if self._rx_rate_requests():
                    time.sleep(0.05)
                    continue
                ev = dict(poller.poll(200))
                if self.lvl_sock is not None and self.lvl_sock in ev:
                    while True:
                        try:
                            msg = self.lvl_sock.recv(zmq.NOBLOCK)
                        except zmq.Again:
                            break
                        now_l = self.clock()
                        if self.last_lvl is None or now_l - self.last_lvl > 3.0:
                            self.lvl_back_t = now_l          # (v38) the level output (re)started: a new flowgraph
                        self.last_lvl = now_l
                        vals = array('f')
                        vals.frombytes(msg[:len(msg) - len(msg) % 4])
                        if len(self._lvl_acc) < 20000:
                            self._lvl_acc.extend(vals)       # for the level statistics in the HEALTH lines
                        if self.levels_to_engine:
                            self.inbox.put(('lvl', vals, self.last_lvl))
                if self.pilot_sock is not None and self.pilot_sock in ev:
                    while True:
                        try:
                            msg = self.pilot_sock.recv(zmq.NOBLOCK)
                        except zmq.Again:
                            break
                        self.pilot_msgs += 1
                        self.inbox.put(('pilot', msg, self.clock()))
                if self.rx_sock not in ev:
                    continue
                while True:
                    try:
                        msg = self.rx_sock.recv(zmq.NOBLOCK)
                    except zmq.Again:
                        break
                    t = self.clock()
                    self.rx_bytes += len(msg)
                    self.last_rx = t
                    for f in parser.feed(msg):
                        self.inbox.put(('rx', f, t))
                    if parser.old >= OLD_FORMAT_WARN and not old_told:
                        old_told = True
                        self.inbox.put(('oldfmt', parser.old, t))
            except Exception:
                if not self.running:
                    break
                log.exception("rx loop")
                time.sleep(0.05)
            if parser.want != struct.pack(">H", self.rx_magic):
                parser = FrameParser(self.rx_magic)      # (v34) role change: frames of the other direction now

    _beat = None
    _lag_max = 0.0
    _h_cpu = None

    def _watchdog(self):
        """If the engine thread stops going round its loop (deadlock, endless loop, a call that never returns),
        record where every thread is, tell the user, and keep watching."""
        said = False
        while self.running:
            time.sleep(2.0)
            b = self._beat
            if b is None:
                continue
            stuck = self.clock() - b
            if stuck > 15.0 and not said:
                said = True
                log.warning("WATCHDOG: the protocol engine has not run for %.0f s (thread alive: %s) - stacks follow",
                            stuck, self.eng_thread.is_alive())
                dump_threads("protocol engine stuck for %.0f s" % stuck)
                try:
                    self.engine.sys("<span style='color:red;'><i>[Internal] The protocol engine stopped for %.0f s - "
                                    "please close the app and upload the diagnostics zip.</i></span>" % stuck)
                except Exception:
                    pass
            elif stuck < 5.0 and said:
                said = False
                log.warning("WATCHDOG: the protocol engine runs again")

    def _engine_loop(self):
        next_wake = 0.0
        last_status = -1e9
        while self.running:
            eng = self.engine                      # (v34) it changes when the station changes role
            self._beat = self.clock()
            if self._tx_reconnect:                 # (v27) after a rate request (see request_rate)
                self._tx_reconnect = False
                try:
                    self.tx_sock.connect(self.tx_addr)
                except Exception:
                    log.exception("tx reconnect")
                self._tx_down = False
            timeout = min(max(0.0, next_wake - self.clock()), 0.25)
            items = []
            try:
                items.append(self.inbox.get(timeout=timeout))
                while True:
                    items.append(self.inbox.get_nowait())
            except queue.Empty:
                pass
            w0 = self.clock()                      # how long one round of work takes (CPU starvation shows here)
            eng.last_level_t = self.last_lvl       # (v27) shows when a flowgraph restart is done
            for it in items:
                if it is None:
                    continue
                try:
                    if it[0] == 'rx':
                        eng.on_rx(it[1], it[2])
                    elif it[0] == 'lvl':
                        eng.on_level(it[1], it[2])
                    elif it[0] == 'pilot':
                        eng.on_pilot(it[1], it[2])
                    elif it[0] == 'oldfmt':
                        eng.on_old_format(it[1], it[2])
                    elif it[0] == 'cmd':
                        log_user_command(it[1])              # (v36) every user action in protocol.log
                        eng.on_cmd(it[1], self.clock())
                except Exception:
                    log.exception("engine input")
                    eng.sys("<span style='color:red;'><i>[Internal] %s</i></span>"
                            % traceback.format_exc().splitlines()[-1])
            t = self.clock()
            try:
                next_wake = eng.service(t)
            except Exception:
                log.exception("engine service")
                eng.sys("<span style='color:red;'><i>[Internal] %s</i></span>"
                        % traceback.format_exc().splitlines()[-1])
                next_wake = t + 0.05
            self._health(t)
            if self.status_cb is not None and t - last_status > 1.0:
                last_status = t
                try:
                    self.status_cb(eng.status_text(t))
                except Exception:
                    pass
            self._lag_max = max(self._lag_max, self.clock() - w0)


    pilot_sock = None
    pilot_msgs = 0
    _pilot_said = None

    def _pilot_check(self, t):
        """(v36) --pilot: say once when the SNR readings start, and once if frames arrive but no readings do"""
        pi = getattr(self.engine, 'pilot', None)
        if pi is None or self.pilot_sock is None:
            return
        if self._pilot_said is None:
            self._pilot_said = {'on': False, 'none': False, 't0': t}
        said = self._pilot_said
        if pi.total and not said['on']:
            said['on'] = True
            self.engine.sys("<span style='color:gray;'><i>[Pilot] Measuring the SNR of every received frame (its "
                            "first 64 bits are known in advance, and the whole frame once its CRC passes) - the "
                            "status line shows it; docs/PILOT.md.</i></span>")
        elif not pi.total and not said['none'] and t - said['t0'] > PILOT_NO_RECORDS_S and \
                self.last_rx is not None and t - self.last_rx < 5.0:
            said['none'] = True
            log.warning("PILOT no records from the flowgraph's pilot estimator on %s although frames arrive (%d "
                        "messages) - is its copy made with --pilot? (station.log 'contains: ... pilot estimator', "
                        "flowgraph.log 'pilot estimator')", self.engine.phy.pilot_addr, self.pilot_msgs)
            self.engine.sys("<span style='color:orange;'><i>[Pilot] No SNR readings from the flowgraph although "
                            "frames arrive: its copy may lack the estimator (station.log: 'contains: ... pilot "
                            "estimator'). Everything else works as before.</i></span>")

    _h_next = 0.0
    _h_rx = 0
    _h_tx = 0
    last_lvl = None
    lvl_flowed = False
    stall_said = -1e9
    _lvl_acc = []
    lvl_back_t = None
    deaf_asked = None

    def _level_stats(self):
        """Received power over the last HEALTH period (dBFS): median / 90th percentile / max."""
        vals, self._lvl_acc = self._lvl_acc, []
        good = sorted(v for v in vals if v == v and 0.0 <= v < 1e6)
        if not good:
            return "level -" if self.lvl_sock is None else "level NONE (no samples from the flowgraph)"
        db = lambda v: 10.0 * math.log10(v) if v > 1e-15 else -150.0
        n = len(good)
        return "level med %.1f p90 %.1f max %.1f dBFS" % (db(good[n // 2]), db(good[(9 * n) // 10]), db(good[-1]))

    def _check_stall(self, t):
        """The flowgraph's level output (one value per 5 ms, also when nothing is received) flowed and then
        stopped: GNU Radio has stalled (e.g. after an SDR stream error) although its window may still be
        open.  Tell run_station.py (it reads our console), which then restarts the flowgraph."""
        if self.last_lvl is None:
            return
        quiet = t - self.last_lvl
        if quiet < 3.0:
            self.lvl_flowed = True
            return
        sw = self.engine.switching
        if sw is not None and t - sw['t'] < SWITCH_MAX_WAIT_S:
            return                                   # (v27) the flowgraph is being restarted at another rate
        if self.last_rx is not None and t - self.last_rx < STALL_S:
            return                                   # frames are still decoded: the flowgraph is not stalled
        if self.lvl_flowed and quiet > STALL_S and t - self.stall_said > 30.0:
            # (repeated every 30 s while it lasts: run_station.py ignores it for a flowgraph that is just starting)
            self.stall_said = t
            log.warning("FLOWGRAPH-STALLED: no samples from the flowgraph for %.0f s - asking for a restart", quiet)
            self.engine.sys("<span style='color:red;'><i>[Radio] The flowgraph stopped delivering samples %.0f s "
                            "ago - it is being restarted (if you started it with run_station.py).</i></span>"
                            % quiet)
            try:
                print("[sdr_link] FLOWGRAPH-STALLED: no samples from the SDR for %.0f s" % quiet, flush=True)
            except Exception:
                pass

    def _check_deaf(self, t):
        """(v38, 27 Nov) hub E's SDR dropped off the network for 105 s; run_station.py restarted the flowgraph while
        the SDR was still booting.  The new flowgraph delivered samples and sent polls, but decoded nothing for
        3 min (zmq rx 0 B), so E never heard that a node had taken over.  The hub app: it decoded frames before,
        the flowgraph has been restarted since the last one, and in 60 s since that restart nothing at all came out
        of the receiver -> ask run_station.py for one more restart (once per flowgraph start)"""
        e = self.engine
        if not e.is_hub or self.last_rx is None or self.lvl_back_t is None or self.deaf_asked == self.lvl_back_t:
            return
        if self.last_lvl is None or t - self.last_lvl > 3.0 or self.last_rx >= self.lvl_back_t:
            return
        if e.switching is not None or t - self.lvl_back_t < DEAF_RESTART_S:
            return
        self.deaf_asked = self.lvl_back_t
        log.warning("FLOWGRAPH-STALLED (deaf): the flowgraph restarted %.0f s ago and delivers samples, but its "
                    "receiver has decoded nothing since - asking for a restart", t - self.lvl_back_t)
        e.sys("<span style='color:red;'><i>[Radio] The receiver has decoded nothing for %.0f s since the flowgraph "
              "restarted - restarting it once more.</i></span>" % (t - self.lvl_back_t))
        try:
            print("[sdr_link] FLOWGRAPH-STALLED: the receiver decodes nothing since the restart", flush=True)
        except Exception:
            pass

    def _health(self, t):
        self._check_stall(t)
        try:
            self._check_deaf(t)
        except Exception:
            log.exception("deaf check")
        # alarm: the flowgraph stopped delivering anything (crash, frozen RX chain, SDR link down)
        if self.last_rx is not None:
            silent = t - self.last_rx
            sw = self.engine.switching
            if sw is not None or getattr(self.engine, 'scan', None) is not None or \
                    t - getattr(self.engine, 'switch_done_t', -1e9) < 10.0:
                silent = 0.0                         # (v27) restarting / scanning / (v30) just restarted: expected
            if silent > 6.0 and not self.silent_reported:
                self.silent_reported = True
                if self.last_lvl is not None and t - self.last_lvl < 3.0:
                    # the flowgraph is alive (its level output flows) - so nobody we can decode is transmitting
                    log.warning("NO FRAMES for %.0f s although the flowgraph delivers samples (%s)", silent,
                                self._level_stats())
                    # (2026-10-13) the hub: 6 s without frames is normal while it probes absent nodes, and a node
                    # that stops answering gets its own "is offline" line - so the chat line waits until 20 s
                    self.silent_chat_due = t + (14.0 if self.engine.is_hub else 0.0)
                else:
                    log.warning("NO DATA from the flowgraph for %.0f s (flowgraph crashed/frozen or SDR link down?)",
                                silent)
                    self.engine.sys("<span style='color:red;'><i>[Radio] No data from the flowgraph for %.0f s - "
                                    "check its console (crashed? SDR connection lost?)</i></span>" % silent)
            if self.silent_reported and getattr(self, 'silent_chat_due', None) is not None and t >= self.silent_chat_due:
                self.silent_chat_due = None
                if silent > 6.0:
                    self.engine.sys("<span style='color:red;'><i>[Radio] Nothing decoded for %.0f s, although the "
                                    "SDR delivers samples. The other side is not transmitting, or out of range, or "
                                    "on another frequency, or runs another --samp-rate (this station: %s).</i></span>"
                                    % (silent, self.engine.phy.rate_text()))
            if silent < 1.0 and self.silent_reported:
                self.silent_reported = False
                self.silent_chat_due = None
                log.warning("data from the flowgraph is back")
        if t < self._h_next:
            return
        if self._h_next:
            try:
                eng_h = self.engine.health(t)
            except Exception:
                eng_h = "?"
            try:
                lvl = self._level_stats()
            except Exception:
                lvl = "level ?"
            cpu = ""
            try:
                c = time.process_time()
                if self._h_cpu is not None:
                    cpu = " | app cpu %d%% engine work max %.0f ms" % (
                        100.0 * (c - self._h_cpu[0]) / max(1e-3, t - self._h_cpu[1]), self._lag_max * 1000)
                self._h_cpu = (c, t)
                self._lag_max = 0.0
            except Exception:
                pass
            eng = self.engine
            try:                                         # (v37) the mode was chosen by hand on the hub
                rc_ = getattr(eng, 'rc', None)
                by_hand = (rc_ is not None and getattr(rc_, 'manual', None) is not None) or \
                    getattr(eng, 'hub_manual', None) is not None
            except Exception:
                by_hand = False
            rate = eng.phy.rate_text() + (" adaptive" if eng.adaptive() else "") + \
                (" set-by-hand" if by_hand else "") + \
                (" SWITCHING" if eng.switching is not None else "") + \
                (" SCANNING" if getattr(eng, 'scan', None) is not None else "")
            try:
                pil = eng.pilot_text(t)                  # (v36)
            except Exception:
                pil = " | pilot ?"
            log.info("HEALTH %s | zmq rx %d B tx %d B dropped-sends %d | %s | %s%s%s", rate,
                     self.rx_bytes - self._h_rx, self.tx_bytes - self._h_tx, self.dropped_sends, lvl, eng_h, cpu, pil)
            self._pilot_check(t)
        else:
            try:
                self._h_cpu = (time.process_time(), t)
            except Exception:
                pass
        self._h_rx, self._h_tx = self.rx_bytes, self.tx_bytes
        self._h_next = t + 10.0


def add_link_args(parser):
    """Common command-line options for hub.py and the node app."""
    parser.add_argument('--tx', default="tcp://127.0.0.1:5555", help="flowgraph ZMQ PULL address (we PUSH)")
    parser.add_argument('--rx', default="tcp://127.0.0.1:5556", help="flowgraph ZMQ PUB address (we SUB)")
    parser.add_argument('--samp-rate', type=float, default=48000, help="baseband samp_rate in the flowgraph")
    parser.add_argument('--sps', type=int, default=4, help="samples per symbol in the flowgraph")
    parser.add_argument('--bps', type=int, default=1, choices=(1, 2),
                        help="bits per symbol: 1 = BPSK, 2 = QPSK (run_station.py --modulation sets it)")
    parser.add_argument('--usrp-rate', type=float, default=768000, help="Pluto sample rate")
    parser.add_argument('--tx-buffer', type=int, default=32768, help="Pluto sink buffer_size in the flowgraph")
    parser.add_argument('--rx-buffer', type=int, default=32768, help="Pluto source buffer_size in the flowgraph")
    parser.add_argument('--slack', type=float, default=0.0,
                        help="extra seconds the hub waits for each reply (use the value the hub suggests; "
                             "give the same value to hub and nodes)")
    parser.add_argument('--react-max', type=float, default=0.15,
                        help="max seconds a node may take to answer a poll (same value on hub and nodes)")
    parser.add_argument('--name', default="",
                        help="(v38) this station's user name, shown to the others as 'Name (A)'; unique in the network "
                             "(letters, digits, space . _ -, at most %d characters)" % NAME_MAX)
    parser.add_argument('--rate-policy', choices=['fast', 'careful'], default='fast',
                        help="(v38, hub) fast: climb whenever every node answers its polls and let a trial at the new "
                             "mode decide by goodput; careful: the v33-v37 limits (climb only on nearly loss-free "
                             "links)")
    parser.add_argument('--no-packing', action='store_true',
                        help="(v38) QPSK modes send one chunk per radio packet, like BPSK (run_station.py --packing "
                             "off; the same on every PC)")
    parser.add_argument('--lead', type=int, default=3,
                        help="filler frames before every burst that starts from silence (receiver lock-in time; "
                             "same value on hub and nodes)")
    g = parser.add_argument_group("automatic receive gain at the hub (start the hub with run_station.py --auto-gain)")
    g.add_argument('--auto-gain', action='store_true',
                   help="hub: set the hub's RX gain for each node before it answers (the hub flowgraph must run "
                        "with RX gain mode 'manual' - run_station.py --auto-gain does that)")
    g.add_argument('--gain-target', type=float, default=GAIN_TARGET, help="hub: received level to aim for, dBFS")
    g.add_argument('--gain-min', type=int, default=0, help="hub: lowest RX gain to use (dB)")
    g.add_argument('--gain-max', type=int, default=70, help="hub: highest RX gain to use (dB)")
    g.add_argument('--ctl', default=CTL_URL, help="flowgraph XML-RPC server ('none' = off)")
    g.add_argument('--levels', default=LEVEL_ADDR, help="flowgraph signal-level PUB address")
    g.add_argument('--watch-levels', action='store_true',
                   help="watch the flowgraph's level output to notice a stalled flowgraph (run_station.py sets it)")
    g = parser.add_argument_group("adaptive rate (v27; start every station with run_station.py --adaptive-rate)")
    g.add_argument('--adaptive-rate', action='store_true',
                   help="switch the network rate automatically (run_station.py restarts the flowgraph for it)")
    g.add_argument('--rates', default="", help="rates this station may switch to, e.g. 48000,96000,192000")
    g = parser.add_argument_group("hub failover (v34; start EVERY station with run_station.py --failover)")
    g.add_argument('--failover', action='store_true',
                   help="a node takes over when the hub fails, and gives the network back when it returns")
    g.add_argument('--state-dir', default=None,
                   help="folder for this station's key and failover state (default: failover_state next to this file)")
    g.add_argument('--start-role', choices=('hub', 'listen'), default=None,
                   help="hub with --failover: start as the hub at once, or listen first (run_station.py sets it; it "
                        "starts the flowgraph with the matching frequencies)")
    g.add_argument('--hub-auto-gain', action='store_true',
                   help="node: use automatic gain while acting as hub (run_station.py sets it when the flowgraph "
                        "copies have the gain control)")
    g.add_argument('--auto-hub', action='store_true',
                   help="(v35, needs --failover, on EVERY station) the network measures its links now and then and "
                        "moves the hub role to the best-placed station (docs/AUTOHUB.md)")
    g = parser.add_argument_group("pilot SNR (v36; start EVERY station with run_station.py --pilot)")
    g.add_argument('--pilot', action='store_true',
                   help="read the flowgraph's pilot estimator: the SNR of every received frame, shown per link, "
                        "reported to the hub, and used to skip faster modes that cannot work (docs/PILOT.md)")
    g.add_argument('--pilot-addr', default=PILOT_ADDR, help="the pilot estimator's PUB address")
    g.add_argument('--pilot-no-gate', action='store_true',
                   help="hub: measure and show the SNR, but do not use it to skip faster modes (to see every mode's "
                        "frame loss at its SNR - the calibration of docs/PILOT.md 9)")
    parser.add_argument('--nodes', default=None,
                        help="(v37) hub: the nodes that take part, e.g. A,B - the hub looks for those every few "
                             "seconds and for the others only now and then (default: A,B,C,D alike, as before)")
    parser.add_argument('--log', default='auto',
                        help="debug log file ('auto' = logs/<app>_<time>.log next to this file, 'none' = off)")
    return parser


FAILOVER_NEEDS_LAUNCHER = ("--failover works only when the station is started with run_station.py (it restarts the "
                           "flowgraph with the other frequencies when the station changes role) - failover is OFF")


def nodes_from_args(args):
    """(v37) hub --nodes A,B -> {node ids}, or None (every node alike)"""
    text = (getattr(args, 'nodes', None) or "").replace(" ", "").upper()
    if not text:
        return None
    ids = set()
    for x in text.split(","):
        if x in NODE_MAP and x in PERIPHERAL_NAMES:
            ids.add(NODE_MAP[x])
        elif x:
            log.warning("--nodes: %r is not a node letter (%s) - ignored", x, ",".join(PERIPHERAL_NAMES))
    return ids or None


def failover_from_args(args, letter):
    """(v34) the station's failover settings (None without --failover).  Only under run_station.py (it sets
    SDR_LAUNCHER=1): an app started by hand cannot change its flowgraph's frequencies, so it must not take a role."""
    if not getattr(args, 'failover', False):
        if getattr(args, 'auto_hub', False):
            log.warning("AUTOHUB %s", AUTOHUB_NEEDS_FAILOVER)
        return None
    if os.environ.get('SDR_LAUNCHER') != '1':
        log.warning("FAILOVER %s", FAILOVER_NEEDS_LAUNCHER)
        return None
    folder = getattr(args, 'state_dir', None) or os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                             "failover_state")
    fo = FailoverCfg(FailoverStore(folder, letter), letter, hub_auto_gain=bool(getattr(args, 'hub_auto_gain', False)))
    fo.auto_hub = bool(getattr(args, 'auto_hub', False))           # (v35)
    if fo.auto_hub:
        log.warning("AUTOHUB on for %s (--auto-hub)", letter)
    return fo


def make_engine(letter, phy, emit=None, fo=None, rng=None, send=None, start_role=None):
    """(v34) the engine a station starts with.  Without failover: HubEngine for E, NodeEngine for a node.  With
    failover every station uses its saved RSA key, and E starts as decided by e_start_plan (run_station.py passes
    the decision as --start-role, because it starts the flowgraph with the matching frequencies): 'hub' = HubEngine
    at once; 'listen' (or no decision) = ListenerEngine, which listens first on the node frequencies."""
    key = fo.store.private_key() if fo is not None else None
    if letter == 'E':
        if fo is None:
            return HubEngine(phy=phy, emit=emit, rng=rng, send=send)
        if start_role == 'hub':
            plan, why = e_start_plan(fo.store)
            return original_hub_at_start(phy, emit, rng, send, key, fo,
                                         why if plan == 'hub' else "new session (--new-session)")
        e = ListenerEngine(phy=phy, emit=emit, rng=rng, send=send, private_key=key, wants_back=True, startup=True)
    else:
        e = NodeEngine(NODE_MAP[letter], phy=phy, emit=emit, rng=rng, send=send, private_key=key)
    e.fo = fo
    return e


CRASH_FILE = None


def _enable_crash_dump(log_path):
    """Python's faulthandler writes every thread's stack to <log>_crash.txt if the app crashes hard (access
    violation etc.); the RadioLink watchdog writes there too if the protocol engine stops running."""
    global CRASH_FILE
    try:
        import faulthandler
        base = log_path[:-4] if log_path.lower().endswith('.log') else log_path
        CRASH_FILE = open(base + "_crash.txt", "w", encoding="utf-8")
        CRASH_FILE.write("crash / hang dumps of %s (empty = none)\n" % " ".join(sys.argv))
        CRASH_FILE.flush()
        faulthandler.enable(file=CRASH_FILE, all_threads=True)
    except Exception:
        CRASH_FILE = None


def dump_threads(why):
    """Write every thread's current stack to the crash file and the log (diagnosing a freeze)."""
    try:
        import faulthandler
        if CRASH_FILE is not None:
            CRASH_FILE.write("\n==== %s  %s ====\n" % (time.strftime("%H:%M:%S"), why))
            CRASH_FILE.flush()
            faulthandler.dump_traceback(file=CRASH_FILE, all_threads=True)
            CRASH_FILE.flush()
        frames = sys._current_frames()
        for th in threading.enumerate():
            fr = frames.get(th.ident)
            if fr is not None:
                log.warning("thread %s:\n%s", th.name, "".join(traceback.format_stack(fr))[-3000:])
    except Exception:
        pass


def rates_from_args(args, phy):
    """(v27) The rates this station may switch between with --adaptive-rate, or None (fixed rate)."""
    if not getattr(args, 'adaptive_rate', False):
        return None
    if not (getattr(args, 'watch_levels', False) or getattr(args, 'auto_gain', False)) or \
            not getattr(args, 'levels', None) or str(args.levels).lower() == 'none':
        # the app sees a flowgraph restart in the level output; without it a switch could not be followed
        log.warning("--adaptive-rate needs the flowgraph's level output (run_station.py adds it and passes "
                    "--watch-levels) - adaptive rate OFF")
        return None
    text = (getattr(args, 'rates', "") or "").replace(" ", "")
    rates = set()
    for x in text.split(","):
        if not x:
            continue
        try:
            rates.add(parse_mode(x, default_bps=phy.bits_per_symbol))     # (v29) 96000 / 96000b / 96000q
        except ValueError as e:
            log.warning("--rates: %s - ignored", e)
    if not rates:
        rates = {(r, phy.bits_per_symbol) for r in RATE_LADDER}
    cur = (int(phy.samp_rate), int(phy.bits_per_symbol))
    if mode_code(cur) is None:
        log.warning("adaptive rate needs one of the ladder rates %s, but this station runs at %d - adaptive OFF",
                    ",".join(str(v) for v in RATE_LADDER), cur[0])
        return None
    rates.add(cur)
    ladder = mode_ladder(rates)
    if cur not in ladder:
        # the start mode has the same speed as another one in the list (e.g. 48000q and 96000b): keep the start one
        ladder = mode_ladder([m for m in rates if mode_speed(m) != mode_speed(cur)] + [cur])
        ladder = sorted(set(ladder) | {cur}, key=mode_speed)
    return ladder


def phy_from_args(args):
    if args.log and args.log.lower() == 'auto':
        import os
        d = os.environ.get('SDR_LOG_DIR') or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'logs')
        os.makedirs(d, exist_ok=True)
        tag = os.path.splitext(os.path.basename(sys.argv[0]))[0]
        if getattr(args, 'node', None):
            tag += "_" + args.node
        args.log = os.path.join(d, "%s_%s.log" % (tag, time.strftime("%Y%m%d_%H%M%S")))
    if args.log and args.log.lower() != 'none':
        _enable_crash_dump(args.log)
        h = logging.FileHandler(args.log, mode='w', encoding='utf-8')
        h.setFormatter(logging.Formatter("%(asctime)s.%(msecs)03d %(levelname)-5s %(message)s", "%H:%M:%S"))
        log.addHandler(h)
        log.setLevel(logging.DEBUG)
        log.propagate = False
    global PACKING, RATE_POLICY
    RATE_POLICY = getattr(args, 'rate_policy', None) or 'fast'
    if getattr(args, 'no_packing', False):
        PACKING = False                  # (v38 protocol 8) before any PhyParams: every mode then sends 60-byte packets
    phy = PhyParams(samp_rate=args.samp_rate, sps=args.sps, bits_per_symbol=args.bps, usrp_rate=args.usrp_rate,
                    tx_buffer=args.tx_buffer, rx_buffer=args.rx_buffer)
    phy.guard += max(0.0, args.slack)
    phy.react_max = args.react_max
    phy.lead = max(1, args.lead)
    phy.auto_gain = bool(getattr(args, 'auto_gain', False))
    phy.gain_target = getattr(args, 'gain_target', GAIN_TARGET)
    phy.gain_min = getattr(args, 'gain_min', 0)
    phy.gain_max = max(phy.gain_min + 1, getattr(args, 'gain_max', 70))
    ctl = getattr(args, 'ctl', CTL_URL)
    phy.ctl_url = None if not ctl or ctl.lower() == 'none' else ctl
    phy.level_addr = getattr(args, 'levels', LEVEL_ADDR)
    phy.watch_levels = bool(getattr(args, 'watch_levels', False))
    phy.pilot_addr = (getattr(args, 'pilot_addr', None) or PILOT_ADDR) if getattr(args, 'pilot', False) else None
    phy.pilot_gate = not getattr(args, 'pilot_no_gate', False)
    if phy.gain_max > 71 or phy.gain_min < 0:
        log.warning("gain range %d..%d clipped to 0..71 dB (Pluto RX gain range)", phy.gain_min, phy.gain_max)
        phy.gain_min, phy.gain_max = max(0, phy.gain_min), min(71, phy.gain_max)
    log.info("START build %s | %s | %s | slack %.2f react_max %.2f lead %d | packing %s | args %s",
             BUILD_ID, " ".join(sys.argv), phy.describe(), args.slack, phy.react_max, phy.lead,
             ("QPSK modes: %d chunks per %d-byte packet" % (CHUNKS_PER_ITEM, PACK_LEN) if PACKING else "off")
             + " | rate policy %s" % RATE_POLICY, vars(args))
    return phy
