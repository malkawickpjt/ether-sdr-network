#!/usr/bin/env python3
"""
dashboard.py - live dashboard of the SDR star network (reads the logs of v33 ... v37).

A separate window that only READS: it never sends anything to the app, the flowgraph or the radio, so it cannot
disturb the network. If it is closed or crashes, the station keeps running. Start it on any PC, normally the hub's,
in a second radioconda prompt in the same folder as run_station.py:

    python dashboard.py                      follow the newest station run in .\\logs (live)
    python dashboard.py --station A          ... the newest run of node A on this PC (hub | A | B | C | D)
    python dashboard.py --replay logs\\hub_20261120_101002        replay a finished run (folder, diag zip or protocol.log)
    python dashboard.py --selftest           checks itself, prints DASHBOARD SELF-TEST PASSED
    python dashboard.py --dark               dark colours (light is the default)

(v37) One page, nothing else:
  * the top line: this station, the mode (e.g. 192 kS/s BPSK, 31 kbit/s), automatic or set by hand, nodes online;
    under it one sentence on what the network is doing now (switching, trying a mode, why it does not step up,
    which node is offline, a node looking for the hub);
  * Links: one row per node (on a node: the hub) - online, polls answered, frames lost, SNR, RX gain, last heard;
  * History: the mode and the polls answered over the last 5 min ... whole run;
  * Transfers: images, files and audio clips - progress, status, speed;
  * Events: what happened, newest first (the same event again within 15 min is counted, not listed again).
  The details (every poll, the radio level, failover, pilot taps, counters) stay in the logs; triage.py reads them.

What it reads: logs\\<station>_<time>\\protocol.log (and station.log, flowgraph.log, cpu.log when present).
Needs PyQt5 (in radioconda). Details: docs/DASHBOARD.md.
"""
import argparse
import array
import warnings
import ast
import collections
import math
import os
import re
import struct
import sys
import time
import traceback
import zipfile

warnings.filterwarnings("ignore", category=DeprecationWarning)     # PyQt5/sip on Python 3.12 prints some
DASH_VERSION = "2.0 (2026-11-19, v37: one plain page)"
HERE = os.path.dirname(os.path.abspath(__file__))
BUILDS = {'ff588d': 'v33', '7cfddc': 'v34', 'b76260': 'v35', '48b903': 'v36', 'dbe37d': 'v37', '3dd049': 'v37 (2026-11-20 evening: resend fix)', 'b2cca8': 'v38 (first build, 47-byte payload)',
          '56c504': 'v38 (26 Nov, before --band)', '06384c': 'v38 (26 Nov, before packing)', '6d8220': 'v38 (26 Nov, careful rate policy)', '875dcc': 'v38 (26 Nov, before stop after 2 fails)', 'eb6f29': 'v38 (26 Nov, before one gain for all)', '23cb92': 'v38 (27 Nov, before user names)', '0d77e5': 'v38', '8d27de': 'v38', '80355f': 'v38 (27 Nov, before the failover fix)', 'dd4ae4': 'v38', '9a90fe': 'v38', '6ddfb4': 'v38', 'cefc45': 'v39',
          '796c25': 'v36 OLD', '636adc': 'v36 OLD', 'bb4243': 'v36 OLD', 'f9671d': 'v36 OLD',
          '9e2200': 'v36 OLD'}   # earlier v36 builds (2026-11-02 ... 11-17) - copy the newest folder again
NODE_LETTERS = ['A', 'B', 'C', 'D']
NODE_IDS = {1: 'A', 2: 'B', 3: 'C', 4: 'D', 254: 'E'}
LEVEL_ADDR = "tcp://127.0.0.1:5557"
PILOT_ADDR = "tcp://127.0.0.1:5558"
PILOT_REC = struct.Struct("<2sBBId6f16s4B")      # sdr_link.PILOT_REC (v36), 60 bytes
PAYLOAD_BYTES = 48                                # user bytes per data frame (sdr_link.PAYLOAD_SIZE): 48 since 26 Nov
FRAME48_BUILDS = {'56c504', '06384c', '6d8220', '875dcc', 'eb6f29', '23cb92', '0d77e5', '8d27de', '80355f', 'dd4ae4', '9a90fe', '6ddfb4', 'cefc45'}   # (v38, 26 Nov) the builds with the 12-byte header (48-byte payload)
PACKED_BUILDS = {'6d8220', '875dcc', 'eb6f29', '23cb92', '0d77e5', '8d27de', '80355f', 'dd4ae4', '9a90fe', '6ddfb4', 'cefc45'}                     # (v38 protocol 8) QPSK modes: 4 chunks per 204-byte radio packet


def packing_on(build, opts):
    """(v38 protocol 8) does this run send the QPSK modes 4 chunks to a packet? Builds before it never do."""
    if build in BUILDS and build not in PACKED_BUILDS:
        return False
    return not (opts or {}).get('no_packing', False)


def payload_bytes(build):
    """(v38, 26 Nov) 47 bytes per frame in every build up to v38 b2cca8, 48 since (a build not listed: 48)"""
    return 47 if build in BUILDS and build not in FRAME48_BUILDS else PAYLOAD_BYTES
KEEP_S = 4 * 3600                                 # history kept for the charts
RUN_DIR = re.compile(r"^(hub|node[A-D])(_test[A-D]?)?_(\d{8}_\d{6})$")


# =============================================================================================== small helpers
def say(text):
    """print that never fails on a console or file that cannot show every character"""
    try:
        print(text, flush=True)
    except UnicodeEncodeError:
        print(text.encode("ascii", "replace").decode("ascii"), flush=True)


def sname(x):
    """'E (Hub)' / 'Hub' / 'E' -> 'E'; 'A' -> 'A'"""
    if x is None:
        return None
    x = x.strip()
    if x.startswith('E') or x.lower().startswith('hub'):
        return 'E'
    return x[:1] if x[:1] in NODE_LETTERS else x


MODE_RE = re.compile(r"(\d+) kS/s( QPSK)?")


def mode_of(text):
    """'192 kS/s QPSK' -> (192000, 2); None if no mode in the text"""
    m = MODE_RE.search(text or "")
    if not m:
        return None
    return int(m.group(1)) * 1000, 2 if m.group(2) else 1


def mode_text(mode):
    if not mode:
        return "-"
    return "%d kS/s%s" % (mode[0] // 1000, " QPSK" if mode[1] == 2 else "")


def mode_short(mode):
    if not mode:
        return "-"
    return "%dk%s" % (mode[0] // 1000, " Q" if mode[1] == 2 else "")


def mode_kbps(mode, payload=48, packed=True):
    """payload rate of a mode (kbit/s): what the status lines print. 48 payload bytes per 72-byte frame: 48k BPSK 8.0
    ... 384k BPSK 64; (v38 protocol 8) the QPSK modes with 4 chunks (192 bytes) per 216-byte packet: 192k 85,
    384k 171, 768k 341 (without packing 64 / 128 / 256). Older builds: 47 bytes, no packing."""
    if not mode:
        return None
    k = payload / 72.0 * mode[0] / 4.0 * mode[1] / 1000.0        # payload share x symbol rate x bits per symbol
    if packed and mode[1] == 2:
        k *= (192 / 216.0) / (48 / 72.0)
    return k


def mode_speed(mode):
    return mode[0] * mode[1] if mode else 0


def mode_label(mode):
    """(v37) '192 kS/s BPSK' - the same words as the hub's mode chooser"""
    if not mode:
        return "-"
    return "%d kS/s %s" % (mode[0] // 1000, "QPSK" if mode[1] == 2 else "BPSK")


def fnum(x):
    try:
        return float(x)
    except Exception:
        return None


def hms(t):
    t = int(t) % 86400
    return "%02d:%02d:%02d" % (t // 3600, (t // 60) % 60, t % 60)


def dur(s):
    if s is None:
        return "-"
    s = int(s)
    if s < 60:
        return "%d s" % s
    if s < 3600:
        return "%d min %02d s" % (s // 60, s % 60)
    return "%d h %02d min" % (s // 3600, (s // 60) % 60)


class Points:
    """(t, value) samples, oldest dropped after KEEP_S"""

    def __init__(self, maxlen=20000):
        self.d = collections.deque(maxlen=maxlen)

    def add(self, t, v):
        if v is None:
            return
        self.d.append((t, v))

    def last(self):
        return self.d[-1] if self.d else None

    def since(self, t0):
        out = []
        for p in reversed(self.d):
            if p[0] < t0:
                break
            out.append(p)
        out.reverse()
        return out


class Counts:
    """events per whole second (for rates over any window)"""

    def __init__(self):
        self.b = collections.OrderedDict()
        self.total = 0

    def add(self, t, n=1):
        k = int(t)
        self.b[k] = self.b.get(k, 0) + n
        self.total += n
        if len(self.b) > KEEP_S + 600:
            for _ in range(600):
                self.b.popitem(last=False)

    def window(self, t1, w):
        """sum over [t1 - w, t1)"""
        s = 0
        k1 = int(t1)
        for k in range(k1 - int(w), k1):
            s += self.b.get(k, 0)
        return s

    def series(self, t0, t1, w=10, step=None):
        """(t, sum over the last w s / w) every `step` s from t0 to t1"""
        step = step or max(1, int((t1 - t0) / 240))
        out = []
        k = int(t0)
        while k <= t1:
            out.append((k, self.window(k, w) / float(w)))
            k += step
        return out


# =============================================================================================== the model
class Peer:
    """what this station knows about another station (the hub's view of a node, or a node's view of the hub)"""

    def __init__(self, name):
        self.name = name
        self.online = None
        self.ever_online = False
        self.auth = False
        self.last_heard = None
        self.heard_txt = "never"
        self.h = {}                       # the last HEALTH entry: polls, replies, missed, late, frames, gain, level
        self.answered = Points()          # % of polls answered per 10-s HEALTH interval
        self.frames10 = Points()          # frames per 10 s
        self.gain = Points()              # RX gain the hub uses for it (dB)
        self.level = Points()             # its replies' level (dBFS)
        self.level_est = Points()         # (v37) its level at the hub without --auto-gain: HEALTH p90 of a 10-s window
                                          # in which it sent >= 80 % of the frames and was on the air >= 1.5 s
        self.ul_loss = Points()           # RATE-STATS: uplink frame loss (%)
        self.dl_loss = Points()           # RATE-STATS: downlink loss bound (%)
        self.reply_rs = Points()          # RATE-STATS: polls answered (%)
        self.snr_up = Points()            # SNR of its frames measured here (dB)
        self.snr_dn = Points()            # SNR it reports for our frames (dB)
        self.snr_frame = Points(6000)     # (live, v36) per-frame SNR from the estimator
        self.evm_frame = Points(6000)
        self.polls = Counts()
        self.replies = Counts()
        self.timeouts = Counts()
        self.frames = Counts()
        self.data_frames = Counts()
        self.latency = collections.deque(maxlen=200)
        self.last_poll = None             # time of the last poll to it (animation)
        self.last_reply = None
        self.last_frame = None
        self.rank = None                  # failover successor rank
        self.rs = {}                      # last RATE-STATS entry
        self.pilot = {}                   # last PILOT summary

    def answered_now(self):
        p = self.answered.last()
        return p[1] if p else None


class Model:
    """Everything the dashboard shows, built from the log lines (and the live ZMQ feeds)."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.t = None                     # time of the newest line (s since the first day's midnight)
        self.t0 = None                    # time of the first line
        self.station = None               # 'E' or a node letter: whose log this is
        self.app = None                   # 'hub' / 'node'
        self.build = None
        self.version = None
        self.opts = {}                    # START args
        self.argv = ""
        self.phy = ""
        self.engine = None                # HubEngine, NodeEngine, ActingHubEngine, ListenerEngine, MemberEngine...
        self.role = None                  # 'hub', 'node', 'acting hub', 'listening', 'member', 'listening turn'
        self.holder = None                # who runs the network
        self.holder_hist = Points(2000)   # (t, holder) at every change
        self.term = None
        self.mode = None
        self.mode_hist = Points(5000)     # (t, (rate, bps)) at every change
        self.state = None                 # 'steady', 'on trial', 'switching', 'announced'
        self.trial = None                 # (mode, start time)
        self.clips = collections.deque(maxlen=200)   # (v37) (t, max dBFS, node that sent most, or None)
        self.manual = None                # (v37) the mode chosen by hand on the hub (None = automatic)
        self.expected = []                # (v37) hub --nodes A,B: the nodes of this network
        self.scan = None                  # (v37) (t, text) while a node looks for the hub at other modes
        self.scanning = False             # (v37) HEALTH says SCANNING
        self.ladder = []
        self.hold = None                  # (t, text) of the last RATE-HOLD
        self.marks = collections.deque(maxlen=800)       # (t, kind, text)
        self.events = collections.deque(maxlen=5000)     # (t, cat, sev, text)
        self.peers = collections.OrderedDict()
        self.tx = collections.OrderedDict()             # sid -> transfer (outgoing / relayed)
        self.rx = collections.OrderedDict()             # sid -> transfer (incoming)
        self.n = collections.Counter()
        self.zmq_rx = Points()            # bytes per 10 s from the flowgraph (decoded frames)
        self.zmq_tx = Points()            # bytes per 10 s to the flowgraph (everything sent)
        self.delivered = Counts()         # user bytes delivered to this station
        self.delivered_kind = collections.Counter()
        self.relayed = Counts()           # user bytes received by the hub for others (RX-DONE chunks * payload)
        self.level_stats = Points()       # (t, (median, p90, max)) from HEALTH
        self.level_live = collections.deque(maxlen=12000)   # (t, dBFS) from the level output
        self.slots = collections.deque(maxlen=400)          # (start, node, end) poll slots (hub)
        self.health_t = None
        self.cpu_app = Points()
        self.cpu_fg = Points()
        self.app_cpu = Points()           # HEALTH "app cpu"
        self.work_ms = Points()
        self.sessions = ""
        self.pilot_on = False
        self.pilot_frames = 0
        self.pilot_taps = None            # (t, sender, [h-2, h-1, h1, h2] relative to h0)
        self.pilot_est = collections.deque(maxlen=200)      # flowgraph's 60-s estimator lines (t, text)
        self.pilot_link = {}              # sender -> last per-frame record dict
        self.fo = {'on': False, 'successors': [], 'my_rank': None, 'switches': [], 'takeovers': 0, 'handovers': 0}
        self.ah = {'on': False, 'rounds': 0, 'links': {}, 'links_t': None, 'scores': "", 'decision': None,
                   'decisions': [], 'turns': [], 'next': None, 'desc': ""}
        self.fg = {'starts': 0, 'O': 0, 'U': 0, 'contains': "", 'errors': 0, 'freqs': "", 'ping_bad': 0,
                   'last_start': None}
        self.lines = 0
        self.bad_lines = 0
        self.last_err = None
        self.kinds = collections.Counter()
        self._clock = {}
        self._wall = None                 # wall clock when the newest line was read (live)
        self._last_ev = {}

    # ---------------------------------------------------------------------------------------- time
    def ts(self, tag, s):
        """seconds of the day in file `tag` -> continuous time (midnight wraps forward)"""
        c = self._clock.get(tag)
        if c is None:
            c = self._clock[tag] = [0, s]
            # a file that starts long after another one started before midnight
            for other in self._clock.values():
                if other is not c and other[0] > 0 and s < other[1] - 43200:
                    c[0] = other[0]
        elif s < c[1] - 43200:
            c[0] += 1
        c[1] = s
        return c[0] * 86400 + s

    def now(self):
        if self.t is None:
            return 0.0
        if self._wall is not None:
            return self.t + max(0.0, min(3600.0, time.time() - self._wall))
        return self.t

    def peer(self, name):
        name = sname(name)
        if name is None:
            return None
        p = self.peers.get(name)
        if p is None:
            p = self.peers[name] = Peer(name)
        return p

    def event(self, t, cat, sev, text, key=None, every=0.0):
        """sev: 'info', 'good', 'warn', 'bad'"""
        if key is not None:
            last = self._last_ev.get(key)
            if last is not None and t - last < every:
                return
            self._last_ev[key] = t
        self.events.append((t, cat, sev, text))

    def mark(self, t, kind, text):
        self.marks.append((t, kind, text))

    def set_mode(self, t, mode):
        if mode is None:
            return
        if mode != self.mode:
            self.mode = mode
            self.mode_hist.add(t, mode)

    def set_holder(self, t, h):
        if h and h != self.holder:
            self.holder = h
            self.holder_hist.add(t, h)
        elif h and not self.holder_hist.d:
            self.holder_hist.add(t, h)

    def is_hub_view(self):
        return self.role in ('hub', 'acting hub') or (self.role is None and self.app == 'hub')

    # ---------------------------------------------------------------------------------------- input
    def feed_line(self, tag, line, wall=None):
        """one line of a log file; tag: 'p' protocol.log, 's' station.log, 'f' flowgraph.log, 'c' cpu.log"""
        line = line.rstrip("\r\n")
        if len(line) < 9 or line[2] != ':' or line[5] != ':':
            return
        try:
            hh, mm, ss = int(line[0:2]), int(line[3:5]), int(line[6:8])
        except ValueError:
            return
        s = hh * 3600 + mm * 60 + ss
        rest = line[8:]
        if rest.startswith('.'):
            j = 1
            while j < len(rest) and rest[j].isdigit():
                j += 1
            try:
                s += float("0" + rest[:j])
            except ValueError:
                pass
            rest = rest[j:]
        rest = rest[1:] if rest.startswith(' ') else rest
        t = self.ts(tag, s)
        if self.t is None or t > self.t:
            self.t = t
            self._wall = wall
        if self.t0 is None or t < self.t0:
            self.t0 = t
        self.lines += 1
        try:
            if tag == 'p':
                self._protocol(t, rest)
            elif tag == 's':
                self._station(t, rest)
            elif tag == 'f':
                self._flowgraph(t, rest)
            elif tag == 'c':
                self._cpu(t, rest)
        except Exception as e:                       # one odd line must never stop the dashboard
            self.bad_lines += 1
            self.last_err = "%s: %s | %s" % (type(e).__name__, e, line[:160])

    # ---------------------------------------------------------------------------------------- protocol.log
    def _protocol(self, t, rest):
        sp = rest.find(' ')
        lvl = rest[:sp] if sp > 0 else rest
        msg = rest[sp:].lstrip() if sp > 0 else ""
        if lvl not in ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'):
            return
        word = msg.split(' ', 1)[0]
        self.kinds[word] += 1
        h = self.HANDLERS.get(word)
        if h is not None:
            h(self, t, msg)
        elif word.startswith('RATE'):
            self._rate(t, msg)
        if lvl in ('ERROR', 'CRITICAL') or msg.startswith('Traceback'):
            self.n['errors'] += 1
            self.event(t, 'Error', 'bad', msg[:300])
        elif lvl == 'WARNING' and word not in self.QUIET_WARN and not word.startswith('RATE'):
            self.n['warnings'] += 1
            self.event(t, 'Warning', 'warn', msg[:300], key=msg[:40], every=30.0)

    QUIET_WARN = {'FAILOVER', 'AUTOHUB', 'SNIFF', 'ENGINE', 'TX', 'RX-IDLE-DROP', 'TX-TIMEOUT', 'flowgraph', 'PILOT',
                  'START', 'NO', 'adaptive', 'gain', 'MSG'}

    START_RE = re.compile(r"START build (\w+) \| (.*?) \| (.*?) \| slack .*? \| args (\{.*\})\s*$")

    def _start(self, t, msg):
        m = self.START_RE.match(msg)
        if not m:
            m2 = re.match(r"START build (\w+)", msg)
            if m2:
                self._build(m2.group(1))
            return
        self._build(m.group(1))
        self.argv = m.group(2)
        self.phy = m.group(3)
        try:
            self.opts = ast.literal_eval(m.group(4))
        except Exception:
            self.opts = {}
        self.expected = [x for x in str(self.opts.get('nodes') or "").replace(" ", "").upper().split(",")
                         if x in NODE_LETTERS]
        node = self.opts.get('node')
        if node:
            self.app, self.station = 'node', sname(node)
        else:
            self.app, self.station = 'hub', 'E'
        if self.role is None:
            self.role = 'hub' if self.app == 'hub' else 'node'
            self.set_holder(t, 'E')
        self.set_mode(t, (int(float(self.opts.get('samp_rate') or 48000)), int(self.opts.get('bps') or 1)))
        if self.opts.get('failover'):
            self.fo['on'] = True
        if self.opts.get('auto_hub'):
            self.ah['on'] = True
        if self.opts.get('pilot'):
            self.pilot_on = True
        self.event(t, 'System', 'info', "%s started%s" % (
            "Hub E" if self.app == 'hub' else "Node %s" % self.station, (": " + self.options_text()) if self.opts else ""))

    def options_text(self):
        o = self.opts
        out = []
        if o.get('auto_gain'):
            out.append("--auto-gain")
        if o.get('adaptive_rate'):
            out.append("--adaptive-rate %s" % (o.get('rates') or ""))
        else:
            out.append("--samp-rate %d" % int(float(o.get('samp_rate') or 48000)))
        if o.get('failover'):
            out.append("--failover")
        if o.get('auto_hub'):
            out.append("--auto-hub")
        if o.get('pilot'):
            out.append("--pilot" + (" (no gate)" if o.get('pilot_no_gate') else ""))
        return " ".join(out)

    def _build(self, b):
        self.build = b
        self.version = BUILDS.get(b, self.version)

    ENGINE_RE = re.compile(r"engine (.+?) started \(epoch (\d+), protocol v(\d+), build (\w+)\)")

    def _engine(self, t, msg):
        m = self.ENGINE_RE.match(msg)
        if m:
            self._build(m.group(4))
            who = sname(m.group(1))
            if self.station is None:
                self.station = who
                self.app = 'hub' if who == 'E' else 'node'
                self.role = self.role or ('hub' if who == 'E' else 'node')
                self.set_holder(t, self.holder or 'E')

    ROLES = {'HubEngine': 'hub', 'NodeEngine': 'node', 'ActingHubEngine': 'acting hub', 'ListenerEngine': 'listening',
             'MemberEngine': 'member', 'SniffEngine': 'listening turn'}

    def _set_engine(self, t, cls):
        self.engine = cls
        role = self.ROLES.get(cls)
        if role:
            self.role = role
            if role in ('hub', 'acting hub'):
                self.set_holder(t, self.station)

    def _ENGINE(self, t, msg):
        m = re.match(r"ENGINE (\w+) -> (\w+)", msg)
        if m:
            self._set_engine(t, m.group(2))

    MSG_CATS = (('[Network]', 'Network'), ('[Security]', 'Security'), ('[Gain]', 'Gain'), ('[Rate]', 'Rate'),
                ('[Failover]', 'Failover'), ('[Auto hub]', 'Auto hub'), ('[Pilot]', 'Pilot'), ('[Radio]', 'Radio'),
                ('[Internal]', 'Error'), ('[Link]', 'Link'), ('[Version]', 'Version'), ('[System]', 'System'))

    def _msg(self, t, msg):
        text = msg[4:].strip()
        colour = None
        m = re.search(r" \{([a-z]+)\}$", text)              # (v36 from 2026-11-03) the line's colour in the window
        if m:
            colour, text = m.group(1), text[:m.start()]
        cat = 'Chat'
        for pre, c in self.MSG_CATS:
            if text.startswith(pre):
                cat = c
                break
        sev = 'info'
        low = text.lower()
        if cat in ('Error',) or 'internal' in low[:12]:
            sev = 'bad'
        elif ' is offline' in text or 'did not hold up' in text or 'not accepting data' in text or \
                'could not be delivered' in text or 'were not delivered' in text or 'not heard' in low or \
                'failed' in low or 'stopped' in low:
            sev = 'warn'
        elif ' is online' in text or 'Authenticated' in text or 'confirmed after' in text or 'Delivered' in text:
            sev = 'good'
        if colour == 'red' and sev != 'bad':
            sev = 'bad'
        elif colour == 'orange' and sev == 'info':
            sev = 'warn'
        self.n['window_lines'] += 1
        # state from the window lines
        m = re.match(r"\[Network\] Node ([A-D]|E \(Hub\)) is (online|offline)\.", text)
        if m:
            p = self.peer(m.group(1))
            on = m.group(2) == 'online'
            p.online = on
            p.ever_online = p.ever_online or on
            self.n['online_events' if on else 'offline_events'] += 1
            if not on:
                p.auth = False
            self.mark(t, 'online' if on else 'offline', "%s %s" % (p.name, m.group(2)))
        m = re.match(r"\[Security\] Node ([A-D]|E \(Hub\)) Authenticated", text)
        if m:
            self.peer(m.group(1)).auth = True
        if text.startswith("[Security] Hub Connection Authenticated"):
            self.peer(self.holder or 'E').auth = True
        if text.startswith("[Network] Hub restarted") or text.startswith("[Network] Authenticating with Hub"):
            p = self.peer(self.holder or 'E')
            p.auth = False
        m = re.match(r"\[Gain\] Node ([A-D]|E \(Hub\)): replies arrive at (-?[\d.]+) dBFS with RX gain (\d+) dB; the hub now "
                     r"uses (\d+) dB", text)
        if m:
            p = self.peer(m.group(1))
            p.gain.add(t, float(m.group(4)))
            p.level.add(t, float(m.group(2)))
        m = re.match(r"\[Rate\] Now running at (\d+ kS/s(?: QPSK)?)", text)
        if m:
            self.set_mode(t, mode_of(m.group(1)))
            if self.state == 'switching':
                self.state = 'steady'
        if text.startswith("[Failover]"):
            mm = re.match(r"\[Failover\] (?:Node ([A-D]) now runs the network|The network is now run by (?:Node ([A-D])|hub (E))"
                          r"(?: \(term (\d+)\))?|Hub (E) (?:now )?runs the network(?: \(term (\d+)\))?|Node ([A-D]) runs the "
                          r"network \(term (\d+)\))", text)
            if mm:
                g = mm.groups()
                who = g[0] or g[1] or g[2] or g[4] or g[6]
                term = g[3] or g[5] or g[7]
                if who:
                    self.set_holder(t, who)
                if term:
                    self.term = int(term)
            mm = re.match(r"\[Failover\] Hub E named this node successor #(\d+)", text)
            if mm:
                self.fo['my_rank'] = mm.group(1)
        if 'chat' in cat.lower():
            return
        self.event(t, cat, sev, text[:400])

    # ---- HEALTH
    NODE_H = re.compile(r"([A-D]):(ON|off) (.*?)(?=\s{2}[A-D]:(?:ON|off) |$)")
    KV = re.compile(r"([a-z-]+)=([^\s,]+)")

    def _health(self, t, msg):
        self.n['health'] += 1
        self.health_t = t
        parts = msg[7:].split(" | ")
        m = mode_of(parts[0])
        if m:
            self.set_mode(t, m)
        win_frames = {}
        self.scanning = 'SCANNING' in parts[0]
        if 'set-by-hand' in parts[0]:             # (v37)
            self.saw_by_hand = True
            if self.manual is None:
                self.manual = m
        elif 'adaptive' in parts[0] and (getattr(self, 'saw_by_hand', False) or
                                         (self.version or '').startswith(('v37', 'v38'))):
            self.manual = None                    # (v36 HEALTH lines never say set-by-hand: keep RATE-MANUAL's word)
        if not self.scanning and self.scan is not None and t - self.scan[0] > 15:
            self.scan = None
        for seg in parts[1:]:
            seg = seg.strip()
            if seg.startswith("zmq rx"):
                mm = re.match(r"zmq rx (\d+) B tx (\d+) B", seg)
                if mm:
                    self.zmq_rx.add(t, int(mm.group(1)))
                    self.zmq_tx.add(t, int(mm.group(2)))
            elif seg.startswith("level med"):
                mm = re.match(r"level med (-?[\d.]+) p90 (-?[\d.]+) max (-?[\d.]+)", seg)
                if mm:
                    self.level_stats.add(t, (float(mm.group(1)), float(mm.group(2)), float(mm.group(3))))
            elif re.match(r"[A-D]:(ON|off) ", seg):
                for nm in self.NODE_H.finditer(seg):
                    self._health_node(t, nm.group(1), nm.group(2) == 'ON', nm.group(3))
                    win_frames[nm.group(1)] = self.peer(nm.group(1)).h.get('frames', 0)
            elif seg.startswith("hub heard") or seg.startswith("hub never heard"):
                self._health_hub(t, seg)
            elif seg.startswith("sessions"):
                self.sessions = seg
            elif seg.startswith("app cpu"):
                mm = re.match(r"app cpu (\d+)%(?: engine work max (\d+) ms)?", seg)
                if mm:
                    self.app_cpu.add(t, int(mm.group(1)))
                    if mm.group(2):
                        self.work_ms.add(t, int(mm.group(2)))
            elif seg.startswith("autohub"):
                self.ah['desc'] = seg[8:].strip()
            elif seg.startswith("pilot"):
                self.pilot_on = True
                for pm in re.finditer(r"([A-E]) (-?[\d.]+)/(-?[\d.]+) dB n=(\d+) fer (\d+)%", seg):
                    who = pm.group(1)
                    if who == self.station:
                        continue
                    p = self.peer(who)
                    p.snr_up.add(t, float(pm.group(2)))
        try:
            self._levels(t, m, parts[0], win_frames)
        except Exception as e:                       # never let an estimate stop the model
            self.bad_lines += 1
            self.last_err = "levels: %s" % e

    CLIP_DBFS = -1.0                      # (v37) a 5-ms level this close to full scale: the receiver clips
    STRONG_DBFS = -6.0                    # (v37) a node whose replies reach this (p90) is the one that clips

    def strong_nodes(self, t):
        """(v37) nodes whose estimated level at the hub (last 10 min) is near full scale: [(name, dBFS)], strongest
        first. (A clip is not blamed on the node that sent most decoded frames: a clipped reply is often not decoded.)"""
        out = []
        for n, p in self.peers.items():
            v = last_val(p.level, t, 600)
            if v is None:
                v = last_val(p.level_est, t, 600)
            if v is not None and v >= self.STRONG_DBFS:
                out.append((n, v))
        return sorted(out, key=lambda x: -x[1])

    def _levels(self, t, mode, head, win_frames):
        """(v37) without --auto-gain the hub logs no level per node: estimate it from the HEALTH window, and note
        when the receiver clips (2026-11-17 15:09: node B arrived at 0 dBFS at the hub, 15 dB stronger than at 13:13
        and 14:13; its QPSK replies were lost). The node that sent most of the window's frames is named."""
        lv = self.level_stats.last()
        if lv is None or lv[0] != t:
            return
        _med, p90, mx = lv[1]
        hub = self.is_hub_view()
        dom = None
        tot = sum(win_frames.values())
        if hub and tot > 0:
            n, f = max(win_frames.items(), key=lambda kv: kv[1])
            if f >= 0.8 * tot:
                dom = n
                if mode and f * 576.0 / (mode[0] / 4.0 * mode[1]) >= 1.5:
                    self.peer(n).level_est.add(t, p90)
        if mx < self.CLIP_DBFS or 'SWITCHING' in head:
            return
        if hub and tot == 0:
            return                            # no frame at all: a flowgraph starting somewhere, not a reply
        self.clips.append((t, mx, dom))
        if hub:
            self.n['clips'] += 1
            strong = self.strong_nodes(t)
            self.event(t, 'Radio', 'warn', "The hub's receiver clips (%+.1f dBFS%s): a node too close to the hub loses "
                       "replies. Move it further away or turn its antenna, or start the hub with --rx-gain 40." % (
                           mx, (" - Node %s arrives at about %d dBFS" % (strong[0][0], int(round(strong[0][1]))))
                           if strong else ""),
                       key='clip', every=120.0)
        else:
            self.event(t, 'Radio', 'warn', "This node's receiver clips (%+.1f dBFS): the hub is too close or too strong."
                       % mx, key='clip', every=120.0)

    def _health_node(self, t, name, on, rest):
        p = self.peer(name)
        kv = dict(self.KV.findall(rest))
        polls = int(kv.get('polls', 0))
        rep = int(kv.get('replies', 0))
        frames = int(kv.get('frames', 0))
        mh = re.search(r"heard=(never|[\d.]+s ago)", rest)
        p.heard_txt = mh.group(1) if mh else p.heard_txt
        p.h = {'polls': polls, 'replies': rep, 'missed': int(kv.get('missed', 0)), 'late': int(kv.get('late', 0)),
               'frames': frames, 'lead': kv.get('lead'), 'gain': kv.get('gain'), 'level': kv.get('level')}
        if on:
            p.ever_online = True
        if p.online is None or (on != p.online and (on or p.ever_online)):
            p.online = on
        if polls and (on or p.ever_online):
            p.answered.add(t, min(100.0, 100.0 * rep / polls))
        if on or p.ever_online:
            p.frames10.add(t, frames)
        g = kv.get('gain')
        if g and g.isdigit():
            p.gain.add(t, int(g))
        lv = kv.get('level')
        if lv and lv.endswith('dBFS'):
            p.level.add(t, fnum(lv[:-4]))

    def _health_hub(self, t, seg):
        p = self.peer(self.holder or 'E')
        kv = dict(self.KV.findall(seg))
        mh = re.search(r"hub (?:heard ([\d.]+)s ago|never heard)", seg)
        if mh:
            ago = fnum(mh.group(1)) if mh.group(1) else None
            p.heard_txt = ("%ss ago" % mh.group(1)) if ago is not None else "never"
            p.online = ago is not None and ago < 10.0
            p.ever_online = p.ever_online or bool(p.online)
        p.auth = kv.get('auth') == 'yes'
        polls = int(kv.get('polls-for-us', 0) or 0)
        rep = int(kv.get('replies', 0) or 0)
        p.h = {'polls': polls, 'replies': rep, 'late': int(kv.get('late-polls', 0) or 0),
               'frames': int(kv.get('rx-frames', 0) or 0), 'probes': int(kv.get('unanswered-probes', 0) or 0)}
        if polls:
            p.answered.add(t, min(100.0, 100.0 * rep / polls))
        p.frames10.add(t, p.h['frames'])

    # ---- polls, replies, frames (DEBUG)
    POLL_RE = re.compile(r"POLL -> (\S+(?: \(Hub\))?) seq (\d+) grant (\d+) lead (\d+) status-req (\d+), waiting ([\d.]+) s")

    def _poll(self, t, msg):
        if msg.startswith("POLL for us"):
            self.n['polls_for_us'] += 1
            p = self.peer(self.holder or 'E')
            p.polls.add(t)
            p.last_poll = t
            return
        m = self.POLL_RE.match(msg)
        if m:
            p = self.peer(m.group(1))
            p.polls.add(t)
            p.last_poll = t
            self.n['polls'] += 1
            self.slots.append((t, p.name, t + float(m.group(6))))

    def _slot(self, t, msg):
        m = re.match(r"slot (\S+(?: \(Hub\))?) seq \d+ grant \d+ timed out after ([\d.]+) s \(heard=(\w+)\)", msg)
        if m:
            p = self.peer(m.group(1))
            p.timeouts.add(t)
            self.n['timeouts'] += 1

    def _end(self, t, msg):
        m = re.match(r"END from (\S+(?: \(Hub\))?) seq \d+ after ([\d.]+) s", msg)
        if m:
            p = self.peer(m.group(1))
            p.replies.add(t)
            p.last_reply = t
            p.latency.append(float(m.group(2)))
            self.n['replies'] += 1

    def _rx(self, t, msg):
        m = re.match(r"rx (\w+) from (\S+(?: \(Hub\))?) idx", msg)
        if m:
            p = self.peer(m.group(2))
            p.frames.add(t)
            p.last_frame = t
            if m.group(1) == 'DATA':
                p.data_frames.add(t)
            self.n['rx_frames'] += 1
            return
        if msg.startswith("RX gain"):
            self.event(t, 'Gain', 'info', msg[:200], key='rxgain', every=20.0)

    def _reply(self, t, msg):
        m = re.match(r"reply to seq \d+: (\d+) frames", msg)
        if m:
            p = self.peer(self.holder or 'E')
            p.replies.add(t)
            p.last_reply = t
            self.n['reply_frames'] += int(m.group(1))
            self.n['replies_sent'] += 1

    def _late(self, t, msg):
        if msg.startswith("late reply"):
            self.n['late_replies'] += 1

    def _dropped(self, t, msg):
        if msg.startswith("dropped poll"):
            self.n['dropped_polls'] += 1

    # ---- transfers
    TXN = re.compile(r"TX-NEW (\w{8}) (\w+) (\S+(?: \(Hub\))?)->(\S+(?: \(Hub\))?) via (\S+(?: \(Hub\))?): (\d+) chunks(.*)$")
    TXE = re.compile(r"TX-END (\w{8}) (\w+) (\S+(?: \(Hub\))?)->(\S+(?: \(Hub\))?): ok=(.*?) failed=(.*?), (\d+) chunks, "
                     r"(\d+) frames sent \((-?\d+)% extra\), (\d+) rounds, ([\d.]+) s")
    TXP = re.compile(r"TX-PROG (\w{8}) \w+ \S+(?: \(Hub\))?->\S+(?: \(Hub\))?: (\d+)%, round (\d+)")
    RXN = re.compile(r"RX-NEW (\w{8}) (\w+) from (\S+(?: \(Hub\))?) \(hop (\S+(?: \(Hub\))?)\) to (\S+(?: \(Hub\))?): (\d+) chunks")
    RXD = re.compile(r"RX-DONE (\w{8}) (\w+) from (\S+(?: \(Hub\))?) \(hop (\S+(?: \(Hub\))?)\): (\d+) chunks in ([\d.]+) s")
    RXP = re.compile(r"RX-PROG (\w{8}) from \S+(?: \(Hub\))? \(hop \S+(?: \(Hub\))?\): (\d+) of (\d+) chunks")
    KIND = {'ctl': 'control', 'urg': 'urgent', 'txt': 'text', 'aud': 'audio', 'img': 'image', 'fil': 'file'}

    def _txnew(self, t, msg):
        m = self.TXN.match(msg)
        if not m:
            return
        sid = m.group(1)
        self.tx[sid] = {'sid': sid, 'kind': m.group(2), 'src': sname(m.group(3)), 'dst': m.group(4).replace(' (Hub)', ''),
                        'via': sname(m.group(5)), 'chunks': int(m.group(6)), 't0': t, 'pct': 0, 'round': 1,
                        'status': 'sending', 'frames': None, 'extra': None, 'rounds': None, 'dur': None, 'dir': 'out'}
        self.n['tx_new'] += 1
        if m.group(2) != 'ctl':
            self.n['user_tx'] += 1
        self._trim(self.tx)

    def _txend(self, t, msg):
        m = self.TXE.match(msg)
        if not m:
            return
        sid = m.group(1)
        tr = self.tx.get(sid) or {'sid': sid, 'kind': m.group(2), 'src': sname(m.group(3)), 'dst': m.group(4),
                                  't0': t - float(m.group(11)), 'dir': 'out', 'via': None}
        bad = m.group(6) != '-'
        tr.update({'chunks': int(m.group(7)), 'frames': int(m.group(8)), 'extra': int(m.group(9)),
                   'rounds': int(m.group(10)), 'dur': float(m.group(11)), 'pct': 100,
                   'status': ('failed for %s' % m.group(6)) if bad else 'ok', 't1': t, 'ok': m.group(5)})
        self.tx[sid] = tr
        self.n['tx_failed' if bad else 'tx_ok'] += 1
        self.n['frames_sent_data'] += int(m.group(8))
        self.n['chunks_sent'] += int(m.group(7))
        if bad and tr['kind'] != 'ctl':
            self.event(t, 'Transfer', 'warn', "%s %s -> %s failed for %s" % (self.KIND.get(tr['kind'], tr['kind']),
                                                                       tr['src'], tr['dst'], m.group(6)))
        elif not bad and tr['kind'] in ('img', 'fil', 'aud'):           # (v37) the events list shows these
            self.event(t, 'Transfer', 'good', "%s %s -> %s sent: %.1f kB in %.0f s (%d %% sent again)" % (
                self.KIND.get(tr['kind'], tr['kind']).capitalize(), tr['src'], tr['dst'],
                tr['chunks'] * payload_bytes(self.build) / 1000.0, tr['dur'], tr['extra']))

    def _txprog(self, t, msg):
        m = self.TXP.match(msg)
        if m and m.group(1) in self.tx:
            self.tx[m.group(1)]['pct'] = int(m.group(2))
            self.tx[m.group(1)]['round'] = int(m.group(3))

    def _txcancel(self, t, msg):
        m = re.match(r"TX-CANCEL (\w{8})", msg)
        if m:
            tr = self.tx.get(m.group(1))
            if tr is not None:
                tr['status'] = 'cancelled'
                tr['t1'] = t
            self.n['tx_cancel'] += 1

    def _txtimeout(self, t, msg):
        m = re.match(r"TX-TIMEOUT (\w{8})", msg)
        if m:
            tr = self.tx.get(m.group(1))
            if tr is not None:
                tr['status'] = 'timed out'
                tr['t1'] = t
            self.n['tx_timeout'] += 1

    def _rxnew(self, t, msg):
        m = self.RXN.match(msg)
        if not m:
            return
        sid = m.group(1)
        self.rx[sid] = {'sid': sid, 'kind': m.group(2), 'src': sname(m.group(3)), 'hop': sname(m.group(4)),
                        'dst': m.group(5).replace(' (Hub)', ''), 'chunks': int(m.group(6)), 't0': t, 'got': 0,
                        'status': 'receiving', 'dir': 'in'}
        self._trim(self.rx)

    def _rxprog(self, t, msg):
        m = self.RXP.match(msg)
        if m and m.group(1) in self.rx:
            self.rx[m.group(1)]['got'] = int(m.group(2))

    def _rxdone(self, t, msg):
        m = self.RXD.match(msg)
        if not m:
            return
        sid = m.group(1)
        tr = self.rx.get(sid) or {'sid': sid, 'kind': m.group(2), 'src': sname(m.group(3)), 'hop': sname(m.group(4)),
                                  'dst': '?', 't0': t - float(m.group(6)), 'dir': 'in'}
        tr.update({'chunks': int(m.group(5)), 'got': int(m.group(5)), 'status': 'done', 't1': t,
                   'dur': float(m.group(6))})
        self.rx[sid] = tr
        self.n['rx_done'] += 1
        if tr['kind'] in ('img', 'fil', 'aud'):                       # (v37) the events list shows these
            self.event(t, 'Transfer', 'good', "%s from %s received: %.1f kB in %.0f s" % (
                self.KIND.get(tr['kind'], tr['kind']).capitalize(), tr['src'],
                tr['chunks'] * payload_bytes(self.build) / 1000.0, tr['dur']))
        if tr['kind'] != 'ctl':
            self.relayed.add(t, int(m.group(5)) * payload_bytes(self.build))

    def _rxcancel(self, t, msg):
        m = re.match(r"RX-(CANCEL|IDLE-DROP) (\w{8})", msg)
        if m:
            tr = self.rx.get(m.group(2))
            if tr is not None:
                tr['status'] = 'cancelled' if m.group(1) == 'CANCEL' else 'dropped'
                tr['t1'] = t
            self.n['rx_dropped'] += 1

    def _deliver(self, t, msg):
        m = re.match(r"DELIVER (\w+)( URGENT)? from (\S+(?: \(Hub\))?).*?: (\d+) bytes", msg)
        if m:
            b = int(m.group(4))
            self.delivered.add(t, b)
            self.delivered_kind[m.group(1)] += 1
            self.delivered_kind[m.group(1) + '_bytes'] += b
            self.n['delivered'] += 1

    def _trim(self, d):
        while len(d) > 400:
            d.popitem(last=False)

    # ---- adaptive rate
    def _rate(self, t, msg):
        word = msg.split(' ', 1)[0].rstrip(':')
        if word == 'RATE-STATS':
            self._rate_stats(t, msg)
        elif word == 'RATE-ANNOUNCE':
            m = re.match(r"RATE-ANNOUNCE (\d+ kS/s(?: QPSK)?) -> (\d+ kS/s(?: QPSK)?): (.*)$", msg)
            if m:
                self.state = 'announced'
                self.n['announce'] += 1
                self.mark(t, 'announce', "%s -> %s" % (m.group(1), m.group(2)))
                self.event(t, 'Rate', 'info', "switch announced %s -> %s: %s" % (m.group(1), m.group(2), m.group(3)[:200]))
        elif word == 'RATE-SWITCH':
            m = re.match(r"RATE-SWITCH (\d+ kS/s(?: QPSK)?) -> (\d+ kS/s(?: QPSK)?) \((.*)\): restarting", msg)
            if m:
                self.state = 'switching'
                self.n['switches'] += 1
                old, new = mode_of(m.group(1)), mode_of(m.group(2))
                self.mark(t, 'up' if mode_speed(new) > mode_speed(old) else 'down', "%s -> %s" % (m.group(1), m.group(2)))
                self._switch_to = new
                if 'set by hand' in m.group(3):         # (v37) a node: the hub's mode was chosen by hand
                    self.manual = new
                elif 'the hub switched the network' in m.group(3):
                    self.manual = None
                return
            m = re.match(r"RATE-SWITCH: flowgraph at (\d+ kS/s(?: QPSK)?) is up after ([\d.]+) s", msg)
            if m:
                self.set_mode(t, mode_of(m.group(1)))
                if self.state == 'switching':
                    self.state = 'on trial' if self.trial else 'steady'
        elif word == 'RATE-TRIAL':
            m = re.match(r"RATE-TRIAL (\d+ kS/s(?: QPSK)?) (started|passed|FAILED)", msg)
            if m:
                mode = mode_of(m.group(1))
                if m.group(2) == 'started':
                    self.trial = (mode, t)
                    self.state = 'on trial'
                    self.n['trials'] += 1
                    self.mark(t, 'trial', "trial %s" % m.group(1))
                elif m.group(2) == 'passed':
                    self.trial = None
                    self.state = 'steady'
                    self.n['trials_passed'] += 1
                    self.mark(t, 'pass', "%s confirmed" % m.group(1))
                else:
                    self.trial = None
                    self.state = 'steady'
                    self.n['trials_failed'] += 1
                    self.mark(t, 'fail', "%s failed" % m.group(1))
                rest = msg.split(':', 1)[1].strip() if ':' in msg else ""
                self.event(t, 'Rate', {'started': 'info', 'passed': 'good', 'FAILED': 'warn'}[m.group(2)],
                           "trial %s %s%s" % (m.group(1), m.group(2).lower(), (": " + rest[:220]) if rest else ""))
        elif word == 'RATE-HOLD':
            self.hold = (t, msg[10:].strip())
            self.n['holds'] += 1
            if 'predicted SNR' in msg:
                self.n['holds_snr'] += 1
            self.event(t, 'Hold', 'info', msg[10:].strip()[:300], key='hold', every=120.0)
        elif word == 'RATE-CANCEL':
            self.n['cancel'] += 1
            self.state = 'steady'
            self.event(t, 'Rate', 'warn', msg[:250])
        elif word == 'RATE-GO':
            m = re.match(r"RATE-GO (\d+ kS/s(?: QPSK)?)", msg)
            if m:
                self.state = 'switching'
        elif word == 'RATE':
            m = re.match(r"RATE: adaptive, ladder (.*?), starting at (.*)$", msg)
            if m:
                self.ladder = [x for x in (mode_of(s) for s in m.group(1).split(", ")) if x]
        elif word == 'RATE-SCAN':
            m = re.match(r"RATE-SCAN: found the hub at (\d+ kS/s(?: QPSK)?) after ([\d.]+) s", msg)
            if m:                                       # (v37)
                self.scan = None
                self.event(t, 'Rate', 'good', "Found the hub at %s (after %s s)." % (m.group(1), m.group(2)))
                return
            self.n['scans'] += 1
            body = re.sub(r"^RATE-SCAN:?\s*", "", msg)
            self.scan = (t, body)
            self.event(t, 'Rate', 'warn', body[:250], key='scan', every=20.0)
        elif word == 'RATE-MANUAL':                     # (v37) the mode chosen by hand on the hub
            body = msg[12:].strip()
            m = re.match(r"the user chose (\d+ kS/s(?: QPSK)?)", body)
            if m:
                self.manual = mode_of(m.group(1))
                self.n['manual'] += 1
                self.event(t, 'Rate', 'info', "Mode set by hand: %s." % m.group(1))
                return
            if body.startswith("automatic rate again"):
                self.manual = None
                self.event(t, 'Rate', 'info', "Mode: automatic again.")
                return
            m = re.match(r"no node heard at (\d+ kS/s(?: QPSK)?) for ([\d.]+) s after the switch - back to "
                         r"(\d+ kS/s(?: QPSK)?)", body)
            if m:
                self.manual = mode_of(m.group(3))
                self.event(t, 'Rate', 'warn', "No node followed to %s - back to %s." % (m.group(1), m.group(3)))
                return
            self.event(t, 'Rate', 'warn', body[:250])
        elif word == 'RATE-STOP':                       # (v38) a mode failed twice in a row: not tried again
            m = re.match(r"RATE-STOP (\d+ kS/s(?: QPSK)?) failed", msg)
            self.event(t, 'Rate', 'warn', "%s failed twice in a row - not tried again until 'Automatic' is chosen."
                       % (m.group(1) if m else "A mode"))
        elif word == 'RATE-MEMORY':                     # (v37) a node remembers the hub's mode across runs
            self.event(t, 'Rate', 'info', msg[12:].strip()[:250])

    RS_NODE = re.compile(r"([A-D]) ul (-|[\d.]+)%? \((\d+) fr\) dl (-|<=[\d.]+%) reply (-|\d+)%?"
                         r"(?: snr up (-|[\d.-]+)(?: \(n (\d+), crc fail (\d+)%\))? dn (-|[\d.-]+))?")

    def _rate_stats(self, t, msg):
        self.n['rate_stats'] += 1
        m = re.match(r"RATE-STATS (\d+ kS/s(?: QPSK)?) \(last [\d.]+ s\): (.*)$", msg)
        if not m:
            return
        self.set_mode(t, mode_of(m.group(1)))
        for seg in m.group(2).split(" | "):
            n = self.RS_NODE.search(seg)
            if not n:
                continue
            p = self.peer(n.group(1))
            p.rs = {'ul': fnum(n.group(2)), 'fr': int(n.group(3)), 'dl': fnum(n.group(4).replace('<=', '').rstrip('%'))
                    if n.group(4) != '-' else None, 'reply': fnum(n.group(5)), 'up': fnum(n.group(6)),
                    'n': n.group(7), 'cf': n.group(8), 'dn': fnum(n.group(9))}
            p.ul_loss.add(t, p.rs['ul'])
            p.dl_loss.add(t, p.rs['dl'])
            p.reply_rs.add(t, p.rs['reply'])
            if p.rs['up'] is not None:
                p.snr_up.add(t, p.rs['up'])
                self.pilot_on = True
            if p.rs['dn'] is not None:
                p.snr_dn.add(t, p.rs['dn'])

    def _adaptive(self, t, msg):
        m = re.match(r"adaptive rate: (.*)$", msg)
        if m and 'left out' not in msg:
            modes = [x for x in (mode_of(s) for s in m.group(1).split(", ")) if x]
            if modes:
                self.ladder = modes

    # ---- failover (v34)
    def _failover(self, t, msg):
        self.fo['on'] = True
        self.n['failover_lines'] += 1
        body = msg[9:]
        m = re.match(r"ROLE-SWITCH (\w+) -> (\w+) as (\w+) at (.+?) \((.*)\)$", body)
        if m:
            self._set_engine(t, m.group(2))
            self.fo['switches'].append((t, m.group(1), m.group(2), m.group(5)))
            self.n['role_switches'] += 1
            self.mark(t, 'role', "%s -> %s" % (self.ROLES.get(m.group(1), m.group(1)), self.ROLES.get(m.group(2), m.group(2))))
            self.event(t, 'Failover', 'info', "this station: %s -> %s (%s)" % (
                self.ROLES.get(m.group(1), m.group(1)), self.ROLES.get(m.group(2), m.group(2)), m.group(5)[:160]))
            return
        m = re.match(r"hub change: the network is run by (\S+), term (\d+) \(was (\S+), term (\d+)\)", body)
        if m:
            self.set_holder(t, sname(m.group(1)))
            self.term = int(m.group(2))
            self.mark(t, 'hub', "hub %s (term %s)" % (self.holder, m.group(2)))
            self.event(t, 'Failover', 'info', "the network is run by %s now (term %s, was %s)" % (
                self.holder, m.group(2), sname(m.group(3))))
            return
        m = re.match(r"HINF issued \(term (\d+)\): successors (.*)$", body)
        if m:
            self.term = int(m.group(1))
            self.fo['successors'] = [sname(x) for x in m.group(2).split(", ") if x.strip()]
            for k, s in enumerate(self.fo['successors']):
                self.peer(s).rank = k + 1
            return
        m = re.match(r"HINF from \S+ accepted \(issued [^,]*, successors (.*?)\): my rank (\S+)", body)
        if m:
            self.fo['successors'] = [sname(x) for x in m.group(1).split(", ") if x.strip()]
            self.fo['my_rank'] = m.group(2)
            return
        m = re.match(r"(TAKEOVER|HAND-OVER): (.*?) - this node becomes the hub \(term (\d+)", body)
        if m:
            self.term = int(m.group(3))
            self.set_holder(t, self.station)
            self.n['takeovers' if m.group(1) == 'TAKEOVER' else 'handovers'] += 1
            self.mark(t, 'hub', "%s: %s runs the hub" % (m.group(1).lower(), self.station))
            self.event(t, 'Failover', 'warn' if m.group(1) == 'TAKEOVER' else 'info',
                       "%s: this node runs the network now (term %s) - %s" % (m.group(1).lower(), m.group(3), m.group(2)[:150]))
            return
        m = re.match(r"role move to (\S+) (done|announced)(?:.*?term (\d+) -> (\d+))?", body)
        if m:
            if m.group(2) == 'done':
                self.set_holder(t, sname(m.group(1)))
                self.mark(t, 'hub', "role moved to %s" % sname(m.group(1)))
            elif m.group(4):
                self.term = int(m.group(4))
            self.event(t, 'Failover', 'info', body[:250])
            return
        m = re.match(r"acting hub (\S+) running \(term (\d+)", body)
        if m:
            self.set_holder(t, sname(m.group(1)))
            self.term = int(m.group(2))
            return
        m = re.match(r"E becomes the hub \(term (\d+)\)|this station becomes the hub \(term (\d+)\)|.*? runs the network \(term (\d+)\)", body)
        if m:
            g = [x for x in m.groups() if x]
            if g:
                self.term = int(g[0])
        if 'role move' in body and 'done' in body:
            self.mark(t, 'hub', body[:60])
        if any(k in body for k in ('role move to', 'TAKEOVER', 'hand', 'Take', 'back')):
            self.event(t, 'Failover', 'info', body[:250], key='fo:' + body[:30], every=10.0)

    # ---- auto hub (v35)
    LINK_RE = re.compile(r"([A-E])-([A-E]) (-?[\d.]+) \(([^,)]*)(?:, (\d+))?\)")

    def _autohub(self, t, msg):
        self.ah['on'] = True
        body = msg[8:]
        if body.startswith("round"):
            m = re.match(r"round (\d+):", body)
            if m:
                self.ah['rounds'] = int(m.group(1))
                self.mark(t, 'round', "auto-hub round %s" % m.group(1))
                self.event(t, 'Auto hub', 'info', body[:250])
        elif body.startswith("links"):
            links = {}
            for lm in self.LINK_RE.finditer(body.split(":", 1)[1] if ":" in body else body):
                links[(lm.group(1), lm.group(2))] = (float(lm.group(3)), lm.group(4))
            if links:
                self.ah['links'] = links
                self.ah['links_t'] = t
        elif body.startswith("scores"):
            self.ah['scores'] = body[8:].strip()
        elif body.startswith("decision"):
            text = body[10:].strip()
            self.ah['decision'] = (t, text)
            self.ah['decisions'].append((t, text))
            self.n['ah_decisions'] += 1
            moves = 'moves from' in text
            self.mark(t, 'decision', "move" if moves else "stays")
            self.event(t, 'Auto hub', 'good' if moves else 'info', "decision: " + text[:300])
        elif body.startswith("no decision") or body.startswith("no measurements") or body.startswith("on "):
            self.event(t, 'Auto hub', 'info', body[:250], key='ah:' + body[:12], every=60.0)

    def _sniff(self, t, msg):
        body = msg[6:]
        if body.startswith("listening turn #"):
            self.n['turns'] += 1
            self.mark(t, 'turn', "listening turn")
            self.event(t, 'Auto hub', 'info', "this station's listening turn starts")
        elif body.startswith("turn over"):
            self.ah['turns'].append((t, body))
            self.event(t, 'Auto hub', 'info', body[:250])

    # ---- pilot SNR (v36)
    PILOT_HUB = re.compile(r"PILOT Node ([A-D]) at (\d+ kS/s(?: QPSK)?): uplink SNR (-?[\d.]+) dB \((.*?)\), EVM (\d+) %, (\d+) "
                           r"frames, (\d+) failed the CRC(?: \| downlink \(its report\) (?:SINR (-?[\d.]+) dB(?:, noise only "
                           r"(-?[\d.]+) dB)?|-))?")
    PILOT_HUB0 = re.compile(r"PILOT Node ([A-D]) at (\d+ kS/s(?: QPSK)?): uplink SNR - \| downlink \(its report\) SINR (-?[\d.]+) dB")
    PILOT_NODE = re.compile(r"PILOT frames from (.+?): SNR (-?[\d.]+) dB \((.*?)\), EVM (\d+) %, (\d+) frames, (\d+) failed the CRC")

    def _pilot(self, t, msg):
        self.pilot_on = True
        m = self.PILOT_HUB.match(msg)
        if m:
            p = self.peer(m.group(1))
            p.snr_up.add(t, float(m.group(3)))
            if m.group(8):
                p.snr_dn.add(t, float(m.group(8)))
            p.pilot = {'snr': float(m.group(3)), 'detail': m.group(4), 'evm': int(m.group(5)), 'frames': int(m.group(6)),
                       'crc_bad': int(m.group(7)), 'dn': fnum(m.group(8)), 'dn_noise': fnum(m.group(9)), 't': t}
            self.n['pilot_lines'] += 1
            return
        m = self.PILOT_HUB0.match(msg)
        if m:
            self.peer(m.group(1)).snr_dn.add(t, float(m.group(3)))
            return
        m = self.PILOT_NODE.match(msg)
        if m:
            who = 'E' if 'hub' in m.group(1) else sname(m.group(1))
            if who == 'E' and self.holder and self.holder != self.station:
                who = self.holder
            p = self.peer(who)
            p.snr_up.add(t, float(m.group(2)))
            p.pilot = {'snr': float(m.group(2)), 'detail': m.group(3), 'evm': int(m.group(4)), 'frames': int(m.group(5)),
                       'crc_bad': int(m.group(6)), 't': t}
            self.n['pilot_lines'] += 1

    GAIN_RE = re.compile(r"gain: ([A-D]|E \(Hub\)) reply at (-?[\d.]+) dBFS with gain (\d+) -> level0 (-?[\d.]+), next gain (\d+)")

    def _gain(self, t, msg):
        m = self.GAIN_RE.match(msg)
        if m:
            p = self.peer(m.group(1))
            p.level.add(t, float(m.group(2)))
            p.gain.add(t, int(m.group(5)))
            self.n['gain_updates'] += 1
            return
        if msg.startswith("gain self-test") or msg.startswith("gain control"):
            self.event(t, 'Gain', 'info', msg[:250], key='gst:' + msg[:20], every=5.0)

    def _bracket(self, t, msg):
        """lines logged with a window prefix but without MSG (e.g. '[Gain] Automatic receive gain is ON ...')"""
        if msg.startswith("[Gain]"):
            self.event(t, 'Gain', 'good' if ' is ON' in msg else 'info', msg[:300], key='gainb', every=5.0)

    def _no(self, t, msg):
        if msg.startswith("NO FRAMES") or msg.startswith("NO DATA"):
            self.n['no_data'] += 1
            self.event(t, 'Radio', 'bad', msg[:250], key='nodata', every=30.0)

    def _flowgraph_stalled(self, t, msg):
        self.n['stalls'] += 1
        self.event(t, 'Radio', 'bad', msg[:250])

    def _watchdog(self, t, msg):
        self.n['watchdog'] += 1
        self.event(t, 'Error', 'bad', msg[:250])

    def _role_request(self, t, msg):
        self.event(t, 'Failover', 'info', msg[:250])

    HANDLERS = {}

    # ---------------------------------------------------------------------------------------- station.log etc.
    def _station(self, t, msg):
        low = msg.lower()
        if msg.startswith("starting flowgraph"):
            self.fg['starts'] += 1
            self.fg['last_start'] = t
            m = re.search(r"--tx-freq (\d+) --rx-freq (\d+)", msg)
            if m:
                g = lambda hz: ("%.4f" % (int(hz) / 1e9)).rstrip("0").rstrip(".")     # 3.4, 2.4245
                self.fg['freqs'] = "TX %s GHz / RX %s GHz" % (g(m.group(1)), g(m.group(2)))
            if self.fg['starts'] > 1:
                self.mark(t, 'restart', "flowgraph restart")
            return
        m = re.search(r"contains: (.*)$", msg)
        if m and 'flowgraph copy' in msg:
            self.fg['contains'] = m.group(1).strip()
            return
        m = re.search(r"sdr_link\.py build (\w+)", msg)
        if m:
            self._build(m.group(1))
            return
        m = re.match(r"cpu: (.*?)( \(of one core.*)?$", msg)
        if m:
            self._cpu(t, msg)
            return
        if 'does not answer ping' in low or 'not reachable' in low:
            self.fg['ping_bad'] += 1
            self.event(t, 'Radio', 'bad', "launcher: " + msg[:250], key='ping', every=30.0)
        elif msg.startswith("WARNING") or msg.startswith("ERROR") or ' says: ' in msg:
            sev = 'bad' if msg.startswith("ERROR") or 'traceback' in low or 'unable' in low else 'warn'
            if sev == 'bad':
                self.fg['errors'] += 1
            self.event(t, 'Launcher', sev, msg[:300], key='st:' + msg[:30], every=20.0)
        elif 'restart' in low and 'flowgraph' in low:
            self.event(t, 'Launcher', 'warn', msg[:250], key='strestart', every=5.0)

    def _flowgraph(self, t, msg):
        s = msg.strip()
        if s and set(s) <= set("OU"):
            self.fg['O'] += s.count('O')
            self.fg['U'] += s.count('U')
            return
        if 'pilot estimator (60 s)' in s:
            self.pilot_on = True
            self.pilot_est.append((t, s))
            return
        low = s.lower()
        if 'unable to' in low or 'traceback' in low or 'error' in low[:40]:
            self.fg['errors'] += 1
            self.event(t, 'Flowgraph', 'bad', s[:250], key='fg:' + s[:25], every=10.0)

    def _cpu(self, t, msg):
        m = re.search(r"flowgraph (\d+)%", msg)
        if m:
            self.cpu_fg.add(t, int(m.group(1)))
        m = re.search(r"app (\d+)%", msg)
        if m:
            self.cpu_app.add(t, int(m.group(1)))

    # ---------------------------------------------------------------------------------------- live feeds
    def feed_level(self, t, vals):
        """mean RX power values (linear, 5 ms apart, the newest at about time t): they continue the previous ones
        unless that would put them more than 0.5 s off the clock"""
        n = len(vals)
        if not n:
            return
        start = t - (n - 1) * 0.005
        if self.level_live:
            nxt = self.level_live[-1][0] + 0.005
            if abs(nxt - start) < 0.5:
                start = nxt
        for k, v in enumerate(vals):
            db = 10.0 * math.log10(v) if v > 1e-13 else -130.0
            self.level_live.append((start + k * 0.005, db))

    def feed_pilot(self, t, data):
        """records of the v36 pilot estimator (sdr_link PILOT_REC)"""
        for k in range(len(data) // PILOT_REC.size):
            f = PILOT_REC.unpack_from(data, k * PILOT_REC.size)
            if f[0] != b"PE":
                continue
            flags, head = f[2], f[11]
            self.pilot_on = True
            self.pilot_frames += 1
            if flags & 8:
                who = None if self.is_hub_view() else (self.holder or 'E')   # a filler: only the hub sends them
            else:
                magic = (head[0] << 8) | head[1]
                if magic == 0xBBAA:                                     # (v38, 26 Nov) uplink: source = low 4 bits of byte 11
                    who = NODE_IDS.get(head[11] & 0x0F)
                elif magic == 0xAABB:                                   # the old format: source in byte 12
                    who = NODE_IDS.get(head[12])
                elif magic in (0xEEAA, 0xAAEE):
                    who = self.holder or 'E'
                else:
                    who = None
            if who is None or who == self.station:
                continue
            p = self.peer(who)
            # f: magic, version, flags, count, time, pilot SNR, SINR, noise-only SNR, SIR, EVM %, amplitude, head, taps
            best = f[6] if (flags & 1) and f[6] == f[6] else f[5]       # whole-frame SINR when the CRC passed
            if best == best:
                p.snr_frame.add(t, best)
            if f[9] == f[9]:
                p.evm_frame.add(t, f[9])
            self.pilot_link[who] = {'t': t, 'snr_p': f[5], 'sinr': f[6], 'snr_n': f[7], 'sir': f[8], 'evm': f[9],
                                    'crc': bool(flags & 1), 'qpsk': bool(flags & 2)}
            if flags & 4:
                h = [x / 200.0 for x in f[12:16]]
                self.pilot_taps = (t, who, h)


for _w, _f in (('START', Model._start), ('engine', Model._engine), ('ENGINE', Model._ENGINE), ('MSG', Model._msg),
               ('HEALTH', Model._health), ('POLL', Model._poll), ('slot', Model._slot), ('END', Model._end),
               ('rx', Model._rx), ('RX', Model._rx), ('reply', Model._reply), ('late', Model._late),
               ('dropped', Model._dropped), ('TX-NEW', Model._txnew), ('TX-END', Model._txend),
               ('TX-PROG', Model._txprog), ('TX-CANCEL', Model._txcancel), ('TX-TIMEOUT', Model._txtimeout),
               ('RX-NEW', Model._rxnew), ('RX-PROG', Model._rxprog), ('RX-DONE', Model._rxdone),
               ('RX-CANCEL', Model._rxcancel), ('RX-IDLE-DROP', Model._rxcancel), ('DELIVER', Model._deliver),
               ('adaptive', Model._adaptive), ('FAILOVER', Model._failover), ('AUTOHUB', Model._autohub),
               ('SNIFF', Model._sniff), ('PILOT', Model._pilot), ('NO', Model._no),
               ('FLOWGRAPH-STALLED:', Model._flowgraph_stalled), ('WATCHDOG:', Model._watchdog),
               ('ROLE-REQUEST', Model._role_request), ('gain:', Model._gain), ('gain', Model._gain),
               ('[Gain]', Model._bracket)):
    Model.HANDLERS[_w] = _f


# =============================================================================================== reading the logs
class Tail:
    """follows one growing text file (the app writes it while we read it)"""

    def __init__(self, path, tag):
        self.path, self.tag = path, tag
        self.pos = 0
        self.buf = b""

    def read(self, limit=2 << 20):
        try:
            size = os.path.getsize(self.path)
        except OSError:
            return []
        if size < self.pos:                       # a new file with the same name
            self.pos, self.buf = 0, b""
        if size == self.pos:
            return []
        try:
            with open(self.path, "rb") as f:
                f.seek(self.pos)
                data = f.read(min(limit, size - self.pos))
        except OSError:
            return []
        self.pos += len(data)
        data = self.buf + data
        cut = data.rfind(b"\n")
        if cut < 0:
            self.buf = data
            return []
        self.buf = data[cut + 1:]
        return data[:cut].decode("utf-8", errors="replace").split("\n")


FILES = (("protocol.log", 'p'), ("station.log", 's'), ("flowgraph.log", 'f'), ("cpu.log", 'c'))


def find_runs(root, station=None):
    """station run folders in `root` (a logs folder), oldest first"""
    out = []
    try:
        names = os.listdir(root)
    except OSError:
        return out
    for n in names:
        m = RUN_DIR.match(n)
        if not m or not os.path.isdir(os.path.join(root, n)):
            continue
        who = 'E' if m.group(1) == 'hub' else m.group(1)[-1]
        if station is not None and who != station:
            continue
        if m.group(2):                           # link tests (--test) have no protocol log worth showing
            continue
        out.append((m.group(3), n))
    out.sort()
    return [os.path.join(root, n) for _s, n in out]


class LiveSource:
    """the newest run folder under logs\\ (it switches to a newer run when one starts)"""

    def __init__(self, root, station=None, folder=None):
        self.root, self.station, self.pinned = root, station, folder
        self.folder = None
        self.tails = []
        self.checked = 0.0
        self.changed = False
        self.note = ""

    def describe(self):
        return ("following %s" % os.path.basename(self.folder)) if self.folder else ("waiting for a run in %s" % self.root)

    def poll(self, budget=20000):
        """new (tag, line) pairs (at most `budget` per call, so that catching up with a long log keeps the window
        responsive)"""
        now = time.time()
        if self.folder is None or (self.pinned is None and now - self.checked > 3.0):
            self.checked = now
            want = self.pinned
            if want is None:
                runs = find_runs(self.root, self.station)
                want = runs[-1] if runs else None
            if want is not None and want != self.folder:
                self.folder = want
                self.tails = [Tail(os.path.join(want, f), tag) for f, tag in FILES]
                self.changed = True
        out = []
        for tl in self.tails:
            for line in tl.read():
                out.append((tl.tag, line))
                if len(out) >= budget:
                    return out
        return out


def load_lines(path):
    """all (tag, line) of a run: a folder, a diag zip or a single protocol.log"""
    out = []
    if os.path.isdir(path):
        for f, tag in FILES:
            p = os.path.join(path, f)
            if os.path.isfile(p):
                with open(p, encoding="utf-8", errors="replace") as fh:
                    out += [(tag, l) for l in fh.read().splitlines()]
        return out
    if path.lower().endswith(".zip"):
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            for f, tag in FILES:
                cand = [n for n in names if n.replace("\\", "/").split("/")[-1] == f]
                if cand:
                    out += [(tag, l) for l in z.read(cand[0]).decode("utf-8", errors="replace").splitlines()]
        return out
    with open(path, encoding="utf-8", errors="replace") as fh:
        tag = 'p'
        base = os.path.basename(path)
        for f, tg in FILES:
            if base == f:
                tag = tg
        return [(tag, l) for l in fh.read().splitlines()]


def line_time(line):
    try:
        if line[2] == ':' and line[5] == ':':
            return int(line[0:2]) * 3600 + int(line[3:5]) * 60 + float(line[6:12].rstrip(" ") if line[8:9] == '.' else line[6:8])
    except (ValueError, IndexError):
        pass
    return None


class ReplaySource:
    """a finished run, played back at `speed` (0 = everything at once)"""

    def __init__(self, path, speed=8.0):
        self.path = path
        raw = load_lines(path)
        stamped = []
        day = {}
        last = {}
        for k, (tag, l) in enumerate(raw):
            s = line_time(l)
            if s is None:
                continue
            if tag in last and s < last[tag] - 43200:
                day[tag] = day.get(tag, 0) + 1
            last[tag] = s
            stamped.append((s + 86400 * day.get(tag, 0), k, tag, l))
        stamped.sort()
        self.items = stamped
        self.i = 0
        self.speed = speed
        self.paused = False
        self.cursor = stamped[0][0] if stamped else 0.0
        self.t_end = stamped[-1][0] if stamped else 0.0
        self.wall = time.time()
        self.changed = True
        self.folder = path

    def describe(self):
        return "replay of %s" % os.path.basename(os.path.normpath(self.path))

    def done(self):
        return self.i >= len(self.items)

    def poll(self, budget=200000):
        now = time.time()
        dt = now - self.wall
        self.wall = now
        if not self.paused:
            self.cursor = self.t_end + 1 if not self.speed else self.cursor + dt * self.speed
        out = []
        while self.i < len(self.items) and self.items[self.i][0] <= self.cursor and len(out) < budget:
            _s, _k, tag, l = self.items[self.i]
            out.append((tag, l))
            self.i += 1
        return out


# =============================================================================================== live ZMQ feeds
class Feeds:
    """read-only subscribers to the flowgraph's level output and (v36) pilot estimator"""

    def __init__(self, level_addr=LEVEL_ADDR, pilot_addr=PILOT_ADDR):
        self.ok = False
        self.note = ""
        self.level_addr, self.pilot_addr = level_addr, pilot_addr
        self.n_level = 0
        self.n_pilot = 0
        self.last_level = None
        self.last_pilot = None
        try:
            import zmq
        except Exception as e:
            self.note = "pyzmq not available (%s): live level/SNR panels use the 10-s HEALTH values" % type(e).__name__
            return
        self.zmq = zmq
        try:
            self.ctx = zmq.Context.instance()
            self.lvl = self.ctx.socket(zmq.SUB)
            self.lvl.setsockopt(zmq.RCVHWM, 2000)
            self.lvl.setsockopt(zmq.LINGER, 0)
            self.lvl.connect(level_addr)
            self.lvl.setsockopt(zmq.SUBSCRIBE, b"")
            self.pil = self.ctx.socket(zmq.SUB)
            self.pil.setsockopt(zmq.RCVHWM, 2000)
            self.pil.setsockopt(zmq.LINGER, 0)
            self.pil.connect(pilot_addr)
            self.pil.setsockopt(zmq.SUBSCRIBE, b"")
            self.ok = True
            self.note = "listening (read only) to %s and %s" % (level_addr, pilot_addr)
        except Exception as e:
            self.note = "could not listen to the flowgraph outputs: %s" % e

    def poll(self, model, budget=4000):
        if not self.ok:
            return
        zmq = self.zmq
        now = model.now() if model.t is not None else None
        vals = array.array('f')
        for _ in range(budget):
            try:
                msg = self.lvl.recv(zmq.NOBLOCK)
            except Exception:
                break
            self.n_level += 1
            self.last_level = time.time()
            vals.frombytes(msg[:len(msg) - len(msg) % 4])
        if now is not None and len(vals):
            model.feed_level(now, vals)
        for _ in range(budget):
            try:
                msg = self.pil.recv(zmq.NOBLOCK)
            except Exception:
                break
            self.n_pilot += 1
            self.last_pilot = time.time()
            if now is not None:
                model.feed_pilot(now, msg)

    def close(self):
        if self.ok:
            for s in (self.lvl, self.pil):
                try:
                    s.close(0)
                except Exception:
                    pass


# =============================================================================================== the window
try:
    from PyQt5 import QtCore, QtGui, QtWidgets
    from PyQt5.QtCore import Qt
    HAVE_QT = True
    QT_ERR = None
except Exception as _qt_e:                       # the model above works without Qt (tests, --check)
    HAVE_QT = False
    QT_ERR = _qt_e

# (v37) plain colours: one accent, status colours only where something is good / not good
PLAIN = {'bg': '#f6f6f4', 'panel': '#ffffff', 'panel2': '#f7f7f5', 'grid': '#dcdcd8', 'text': '#202124',
         'dim': '#6b6b67', 'title': '#111111', 'accent': '#2d5f8b', 'good': '#2e7d32', 'warn': '#a35f00',
         'bad': '#c62828', 'off': '#9e9e9e', 'purple': '#6a4c93', 'teal': '#2a7f7a'}
PLAIN_DARK = {'bg': '#1e1f21', 'panel': '#26282b', 'panel2': '#2b2d30', 'grid': '#3d4044', 'text': '#e4e4e1',
              'dim': '#9b9b97', 'title': '#f4f4f2', 'accent': '#82a9cf', 'good': '#7cb87f', 'warn': '#d9a14a',
              'bad': '#e57373', 'off': '#777777', 'purple': '#a58fc9', 'teal': '#6fb3ae'}
SERIES_LIGHT = {'E': '#455a64', 'A': '#2d6fa8', 'B': '#d9822b', 'C': '#3d8f45', 'D': '#8a63b0'}
SERIES_DARK = {'E': '#bbbbbb', 'A': '#6fa8dc', 'B': '#f0a35e', 'C': '#80c784', 'D': '#b39ddb'}


def nice_ticks(lo, hi, free_lo=True, free_hi=True, n=4):
    """about n+1 round tick values covering [lo, hi]; the free ends are widened to the next tick"""
    span = max(1e-9, hi - lo)
    raw = span / float(n)
    mag = 10 ** math.floor(math.log10(raw))
    step = mag
    for m_ in (1, 2, 2.5, 5, 10):
        step = m_ * mag
        if step >= raw:
            break
    a = math.floor(lo / step) * step if free_lo else lo
    b = math.ceil(hi / step) * step if free_hi else hi
    vals = []
    v = math.ceil(a / step - 1e-9) * step
    while v <= b + 1e-9:
        vals.append(round(v, 10))
        v += step
    return vals, a, b


def last_val(pts, t, max_age):
    p = pts.last()
    if p is None or t - p[0] > max_age:
        return None
    return p[1]


if HAVE_QT:
    def qc(hexcol, alpha=None):
        c = QtGui.QColor(hexcol)
        if alpha is not None:
            c.setAlpha(alpha)
        return c

    class Chart(QtWidgets.QWidget):
        """a time chart: lines / steps / dots of several series, event marks, the shared time span"""

        def __init__(self, win, ylabel="", ymin=None, ymax=None, fmt="%.0f", yticks=None, minspan=1.0,
                       empty="no data yet", fixed_span=None):
            super().__init__()
            self.win = win
            self.ylabel, self.ymin, self.ymax, self.fmt = ylabel, ymin, ymax, fmt
            self.yticks = yticks                      # callable -> [(value, label)]
            self.minspan = minspan
            self.empty = empty
            self.fixed_span = fixed_span
            self.series_fn = None                     # (t0, t1) -> [{'name','color','pts','kind'}]
            self.marks_fn = None                      # (t0, t1) -> [(t, color, label)]
            self.hlines = []                          # [(y, color key, label)]
            self.setMinimumHeight(120)

        def span(self):
            return self.fixed_span or self.win.span()

        def paintEvent(self, ev):
            p = QtGui.QPainter(self)
            try:
                self._paint(p)
            except Exception as e:
                p.setPen(qc(self.win.th['bad']))
                p.drawText(10, 20, "chart error: %s" % e)
                self.win.note_error(e)
            p.end()

        def _paint(self, p):
            th = self.win.th
            p.setRenderHint(QtGui.QPainter.Antialiasing)
            w, h = self.width(), self.height()
            p.fillRect(0, 0, w, h, qc(th['panel']))
            fm = p.fontMetrics()
            t1 = self.win.now()
            t0 = t1 - self.span()
            ticks = self.yticks() if self.yticks else None          # (before the series: they set the index)
            data = self.series_fn(t0, t1) if self.series_fn else []
            ys = [v for s in data for (_t, v) in s['pts'] if v is not None]
            if ticks:
                lo, hi = min(v for v, _l in ticks) - 0.5, max(v for v, _l in ticks) + 0.5
                tv = ticks
            else:
                lo = self.ymin if self.ymin is not None else (min(ys) if ys else 0.0)
                hi = self.ymax if self.ymax is not None else (max(ys) if ys else 1.0)
                for yv, _ck, _lab in self.hlines:
                    if ys and self.ymax is None and yv > hi and yv < hi + max(self.minspan, hi - lo):
                        hi = yv
                    if ys and self.ymin is None and yv < lo and yv > lo - max(self.minspan, hi - lo):
                        lo = yv
                if hi - lo < self.minspan:
                    mid = (hi + lo) / 2.0
                    lo, hi = mid - self.minspan / 2.0, mid + self.minspan / 2.0
                    if self.ymin is not None:
                        lo, hi = self.ymin, max(hi - lo + self.ymin, self.ymin + self.minspan)
                tv, lo, hi = nice_ticks(lo, hi, self.ymin is None, self.ymax is None)
                tv = [(v, None) for v in tv]
            if not ys and not ticks:
                tv = []
            labels = [(lab if lab is not None else (self.fmt % v)) for v, lab in tv]
            lw = max([fm.horizontalAdvance(x) if hasattr(fm, 'horizontalAdvance') else fm.width(x) for x in labels] + [20])
            left, right, top, bottom = lw + 12, 12, 30, 22
            pw, ph = max(10, w - left - right), max(10, h - top - bottom)

            def X(t):
                return left + (t - t0) / max(1e-9, (t1 - t0)) * pw

            def Y(v):
                return top + (1.0 - (v - lo) / max(1e-9, (hi - lo))) * ph

            # header strip: the unit on the left, the legend after it
            x = 6
            if self.ylabel:
                p.setPen(qc(th['dim']))
                lwid = fm.horizontalAdvance(self.ylabel) if hasattr(fm, 'horizontalAdvance') else fm.width(self.ylabel)
                p.drawText(QtCore.QRectF(x, 3, lwid + 4, 20), Qt.AlignLeft | Qt.AlignVCenter, self.ylabel)
                x += lwid + 18
            for s in data:
                if not s.get('name'):
                    continue
                tw = fm.horizontalAdvance(s['name']) if hasattr(fm, 'horizontalAdvance') else fm.width(s['name'])
                if x + tw + 18 > w - 4:
                    p.setPen(qc(th['dim']))
                    p.drawText(QtCore.QRectF(x, 3, 30, 20), Qt.AlignLeft | Qt.AlignVCenter, "...")
                    break
                if s.get('dash'):
                    p.setPen(QtGui.QPen(qc(s['color']), 2, Qt.DashLine))
                    p.drawLine(int(x), 13, int(x + 12), 13)
                else:
                    p.fillRect(QtCore.QRectF(x, 8, 11, 11), qc(s['color']))
                p.setPen(qc(th['text']))
                p.drawText(QtCore.QRectF(x + 15, 3, tw + 6, 20), Qt.AlignLeft | Qt.AlignVCenter, s['name'])
                x += tw + 30
            # grid and labels
            p.setPen(QtGui.QPen(qc(th['grid']), 1))
            p.drawRect(left, top, pw, ph)
            for (v, _lab), txt in zip(tv, labels):
                y = Y(v)
                p.setPen(QtGui.QPen(qc(th['grid']), 1, Qt.DotLine))
                p.drawLine(left, int(y), left + pw, int(y))
                p.setPen(qc(th['dim']))
                p.drawText(QtCore.QRectF(0, min(max(y - 8, top - 6), top + ph - 10), left - 6, 16),
                           Qt.AlignRight | Qt.AlignVCenter, txt)
            span = t1 - t0
            step = 10
            for st_ in (10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 14400):
                step = st_
                if span / st_ <= max(3, pw / 110):
                    break
            k = math.ceil(t0 / step) * step
            while k <= t1:
                x = X(k)
                p.setPen(QtGui.QPen(qc(th['grid']), 1, Qt.DotLine))
                p.drawLine(int(x), top, int(x), top + ph)
                p.setPen(qc(th['dim']))
                lab = hms(k) if step < 60 else hms(k)[:5]
                xl = min(max(x - 40, 0), w - 80)
                p.drawText(QtCore.QRectF(xl, top + ph + 2, 80, 18), Qt.AlignHCenter | Qt.AlignTop, lab)
                k += step
            p.setClipRect(left, top, pw, ph)
            fsm = QtGui.QFont(p.font())
            fsm.setPointSizeF(max(6.5, fsm.pointSizeF() * 0.78))
            for yv, ck, lab in (self.hlines if ys else []):
                if lo <= yv <= hi:
                    p.setPen(QtGui.QPen(qc(th[ck], 190), 1, Qt.DashLine))
                    p.drawLine(left, int(Y(yv)), left + pw, int(Y(yv)))
                    f0 = p.font()
                    p.setFont(fsm)
                    p.drawText(QtCore.QRectF(left + 4, Y(yv) - 13, 260, 12), Qt.AlignLeft | Qt.AlignBottom, lab)
                    p.setFont(f0)
            # marks
            if self.marks_fn:
                for (tm, ck, lab) in self.marks_fn(t0, t1):
                    x = X(tm)
                    p.setPen(QtGui.QPen(qc(th.get(ck, ck), 170), 1.5, Qt.DashLine))
                    p.drawLine(int(x), top, int(x), top + ph)
            # series
            for s in data:
                pts = [(X(t), Y(v), t) for (t, v) in s['pts'] if v is not None]
                if not pts:
                    continue
                col = qc(s['color'])
                kind = s.get('kind', 'line')
                if kind == 'dots':
                    p.setPen(Qt.NoPen)
                    p.setBrush(qc(s['color'], 200))
                    r = s.get('r', 2.6)
                    for (x, y, _t) in pts:
                        p.drawEllipse(QtCore.QPointF(x, y), r, r)
                    p.setBrush(Qt.NoBrush)
                    continue
                pen = QtGui.QPen(col, s.get('width', 2))
                if s.get('dash'):
                    pen.setStyle(Qt.DashLine)
                p.setPen(pen)
                gap = s.get('gap', 35.0)
                path = QtGui.QPainterPath()
                path.moveTo(pts[0][0], pts[0][1])
                if kind == 'step':
                    for (x, y, _t), (xn, _yn, _tn) in zip(pts, pts[1:] + [(left + pw, pts[-1][1], t1)]):
                        path.lineTo(x, y)
                        path.lineTo(xn, y)
                else:
                    prev_t = pts[0][2]
                    for (x, y, t) in pts[1:]:
                        if t - prev_t > gap:
                            path.moveTo(x, y)
                        else:
                            path.lineTo(x, y)
                        prev_t = t
                p.drawPath(path)
                if kind == 'line' and len(pts) < 60:
                    p.setBrush(col)
                    for (x, y, _t) in pts:
                        p.drawEllipse(QtCore.QPointF(x, y), 2.4, 2.4)
                    p.setBrush(Qt.NoBrush)
            p.setClipping(False)
            if not ys:
                p.setPen(qc(th['dim']))
                p.drawText(QtCore.QRectF(left + 10, top, pw - 20, ph), Qt.AlignCenter | Qt.TextWordWrap, self.empty)

    class Dashboard(QtWidgets.QMainWindow):
        """(v37) one plain page: the mode, the links, the transfers and what happened - nothing else.
        (v33-v36 had six tabs, eight tiles and a dozen charts; the logs and triage.py hold the details.)"""

        def __init__(self, source, model, feeds, args):
            super().__init__()
            self.source, self.model, self.feeds, self.args = source, model, feeds, args
            self.dark = bool(getattr(args, 'dark', False))
            self.th = PLAIN_DARK if self.dark else PLAIN
            self.node_colors = SERIES_DARK if self.dark else SERIES_LIGHT
            self.span_s = 900
            self.errors = 0
            self.last_error = None
            self.setWindowTitle("Ether — Network")
            self.resize(1400, 860)
            self._build()
            self.apply_theme()
            self.t_ingest = QtCore.QTimer(self)
            self.t_ingest.timeout.connect(self.ingest)
            self.t_ingest.start(200)
            self.t_refresh = QtCore.QTimer(self)
            self.t_refresh.timeout.connect(self.refresh)
            self.t_refresh.start(1000)

        # ------------------------------------------------------------ used by the charts
        def now(self):
            if isinstance(self.source, ReplaySource):
                if self.model.t is None:
                    return 0.0
                return self.model.t if self.source.done() or self.source.paused or not self.source.speed else \
                    max(self.model.t, min(self.source.cursor, self.source.t_end))
            return self.model.now()

        def span(self):
            if self.span_s:
                return self.span_s
            m = self.model
            return max(60.0, (self.now() - m.t0) if m.t0 is not None else 60.0)

        def note_error(self, e):
            self.errors += 1
            self.last_error = "%s: %s" % (type(e).__name__, e)

        # ------------------------------------------------------------ layout
        def _build(self):
            cw = QtWidgets.QWidget()
            self.setCentralWidget(cw)
            v = QtWidgets.QVBoxLayout(cw)
            v.setContentsMargins(18, 12, 18, 8)
            v.setSpacing(4)
            top = QtWidgets.QHBoxLayout()
            self.h_main = QtWidgets.QLabel("Waiting for a station log ...")
            self.h_main.setObjectName('main')
            self.h_main.setTextFormat(Qt.RichText)
            top.addWidget(self.h_main, 1)
            self.c_speed = None
            if isinstance(self.source, ReplaySource):
                lab = QtWidgets.QLabel("replay speed")
                lab.setObjectName('dim')
                top.addWidget(lab)
                self.c_speed = QtWidgets.QComboBox()
                self._speeds = [("pause", None), ("1x", 1.0), ("4x", 4.0), ("16x", 16.0), ("64x", 64.0),
                                ("whole run", 0.0)]
                for name, _sp in self._speeds:
                    self.c_speed.addItem(name)
                cur = [k for k, (_n, sp) in enumerate(self._speeds) if sp == self.source.speed]
                self.c_speed.setCurrentIndex(cur[0] if cur else 3)
                self.c_speed.activated.connect(self._speed_pick)
                top.addWidget(self.c_speed)
                top.addSpacing(16)
            self.h_clock = QtWidgets.QLabel("")
            self.h_clock.setObjectName('clock')
            self.h_clock.setTextFormat(Qt.RichText)
            top.addWidget(self.h_clock)
            v.addLayout(top)
            self.h_status = QtWidgets.QLabel("")
            self.h_status.setObjectName('status')
            self.h_status.setWordWrap(True)
            self.h_status.setTextFormat(Qt.RichText)
            v.addWidget(self.h_status)
            v.addSpacing(6)

            v.addWidget(self._title("Links"))
            self.t_nodes = self._table(["Node", "Status", "Polls answered", "Frames lost", "SNR up / down",
                                        "Level at hub", "Last heard"])
            self.t_nodes.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self.t_nodes.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            v.addWidget(self.t_nodes)
            head = QtWidgets.QHBoxLayout()
            head.addWidget(self._title("History"))
            head.addStretch(1)
            self.c_span = QtWidgets.QComboBox()
            self._spans = [("last 5 min", 300), ("last 15 min", 900), ("last hour", 3600), ("whole run", 0)]
            for name, _s in self._spans:
                self.c_span.addItem(name)
            self.c_span.setCurrentIndex(1)
            self.c_span.currentIndexChanged.connect(self._span_pick)
            head.addWidget(self.c_span)
            v.addLayout(head)
            charts = QtWidgets.QHBoxLayout()
            charts.setSpacing(18)
            self.ch_mode = Chart(self, "mode", yticks=self._mode_ticks, empty="no mode yet")
            self.ch_mode.series_fn = self._s_mode
            self.ch_ans = Chart(self, "polls answered, %", ymin=0, ymax=105, minspan=10,
                                empty="no HEALTH line yet (one every 10 s)")
            self.ch_ans.series_fn = self._s_answered
            charts.addWidget(self.ch_mode, 1)
            charts.addWidget(self.ch_ans, 1)
            v.addLayout(charts, 4)
            g = QtWidgets.QGridLayout()
            g.setHorizontalSpacing(18)
            g.setVerticalSpacing(4)
            g.addWidget(self._title("Transfers"), 0, 0)
            self.t_tr = self._table(["Started", "What", "From - to", "Size", "Done", "Status", "Speed"])
            g.addWidget(self.t_tr, 1, 0)
            g.addWidget(self._title("Events"), 0, 1)
            self.t_ev = self._table(["Time", "What happened"])
            self.t_ev.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.Interactive)
            g.addWidget(self.t_ev, 1, 1)
            g.setColumnStretch(0, 5)
            g.setColumnStretch(1, 7)
            v.addLayout(g, 5)
            v.addSpacing(4)
            self.foot = QtWidgets.QLabel("")
            self.foot.setObjectName('foot')
            self.foot.setWordWrap(True)
            v.addWidget(self.foot)

        def _title(self, text):
            lab = QtWidgets.QLabel(text)
            lab.setObjectName('ptitle')
            return lab

        def _table(self, cols):
            t = QtWidgets.QTableWidget(0, len(cols))
            t.setHorizontalHeaderLabels(cols)
            t.verticalHeader().setVisible(False)
            t.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
            t.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
            t.setFocusPolicy(Qt.NoFocus)
            t.setShowGrid(False)
            t.setWordWrap(False)
            t.setAlternatingRowColors(True)
            hh = t.horizontalHeader()
            hh.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            hh.setHighlightSections(False)
            hh.setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
            hh.setStretchLastSection(True)
            t.verticalHeader().setDefaultSectionSize(24)
            return t

        def apply_theme(self):
            self.setStyleSheet("""
                QMainWindow, QWidget { background: %(bg)s; color: %(text)s; }
                QLabel#main { font-size: 15pt; color: %(title)s; }
                QLabel#clock, QLabel#dim { color: %(dim)s; }
                QLabel#status { font-size: 10.5pt; color: %(text)s; }
                QLabel#ptitle { color: %(dim)s; font-weight: bold; padding-top: 8px; }
                QLabel#foot { color: %(dim)s; font-size: 8.5pt; }
                QTableWidget { background: %(panel)s; alternate-background-color: %(panel2)s;
                               border: 1px solid %(grid)s; }
                QHeaderView::section { background: %(panel)s; color: %(dim)s; border: 0;
                                       border-bottom: 1px solid %(grid)s; padding: 4px 6px; }
                QComboBox { background: %(panel)s; color: %(text)s; border: 1px solid %(grid)s; padding: 2px 8px; }
            """ % self.th)
            self.update()

        def _span_pick(self, i):
            self.span_s = self._spans[i][1]
            self.refresh(force=True)

        def _speed_pick(self, i):
            src = self.source
            sp = self._speeds[i][1]
            if sp is None:
                src.paused = True
            else:
                src.paused = False
                src.speed = sp
            src.wall = time.time()

        # ------------------------------------------------------------ data in
        def ingest(self):
            try:
                lines = self.source.poll()
                if getattr(self.source, 'changed', False):
                    # a new run folder: these lines are its first ones - start from an empty model
                    self.source.changed = False
                    if isinstance(self.source, LiveSource):
                        self.model.reset()
                wall = time.time() if isinstance(self.source, LiveSource) else None
                feed = self.model.feed_line
                for tag, l in lines:
                    feed(tag, l, wall)
                if self.feeds is not None:
                    self.feeds.poll(self.model)
            except Exception as e:
                self.note_error(e)

        # ------------------------------------------------------------ chart series
        def _mode_ticks(self):
            m = self.model
            modes = list(m.ladder) if m.ladder else []
            for _t, md in m.mode_hist.d:
                if md not in modes:
                    modes.append(md)
            if not modes:
                modes = [m.mode or (48000, 1)]
            modes.sort(key=mode_speed)
            self._mode_index = {md: k for k, md in enumerate(modes)}
            return [(k, "%dk %s" % (md[0] // 1000, "QPSK" if md[1] == 2 else "BPSK")) for k, md in enumerate(modes)]

        def _s_mode(self, t0, t1):
            m = self.model
            idx = getattr(self, '_mode_index', None) or {}
            pts = []
            prev = None
            for (t, md) in m.mode_hist.d:
                if t < t0:
                    prev = (t0, md)
                    continue
                pts.append((t, md))
            if prev:
                pts.insert(0, prev)
            out = [(t, idx.get(md)) for (t, md) in pts]
            if out:
                out.append((t1, out[-1][1]))
            return [{'name': '', 'color': self.th['accent'], 'pts': out, 'kind': 'step', 'width': 2.5}]

        def _peers_shown(self):
            m = self.model
            if not m.is_hub_view():
                return [m.holder or 'E']
            # the nodes listed with --nodes, and every node that was online at some time (a v36 hub also lists the
            # nodes it only probes - they would read as '1 of 3 online')
            out = [n for n in m.expected if n != m.station]
            for n, p in m.peers.items():
                if n == m.station or n in out or n == 'E':
                    continue
                if p.ever_online or p.online:
                    out.append(n)
            for n in out:
                m.peer(n)
            return out

        def _s_answered(self, t0, t1):
            out = []
            hub = self.model.is_hub_view()
            for n in self._peers_shown():
                pts = self.model.peers[n].answered.since(t0) if n in self.model.peers else []
                if pts:
                    out.append({'name': ("Node %s" % n) if hub else "hub %s" % n,
                                'color': self.node_colors.get(n, self.th['accent']), 'pts': pts})
            return out

        # ------------------------------------------------------------ refresh
        def refresh(self, force=False):
            try:
                self._fill_header()
                self._fill_links()
                self._fill_transfers()
                self._fill_events()
                self._fill_foot()
                self.ch_mode.update()
                self.ch_ans.update()
            except Exception as e:
                self.note_error(e)
                self.foot.setText("dashboard error: %s" % e)

        def _who(self):
            m = self.model
            if not m.station:
                return None
            name = "Hub E" if m.station == 'E' else "Node %s" % m.station
            if m.role == 'acting hub':
                name += " (running the network)"
            elif m.role in ('member', 'listening'):
                name += " (Node %s runs the network)" % (m.holder or "?")
            return name

        def _fill_header(self):
            m = self.model
            th = self.th
            who = self._who()
            if who is None:
                self.h_main.setText("Waiting for a station log ...")
            else:
                parts = ["<b>%s</b>" % who]
                if m.mode:
                    k = mode_kbps(m.mode, payload_bytes(m.build), packing_on(m.build, m.opts))
                    parts.append("%s, %s kbit/s" % (mode_label(m.mode), ("%.0f" if k >= 20 else "%.1f") % k))
                adaptive = bool(m.opts.get('adaptive_rate')) or len(m.ladder) > 1
                if m.manual is not None:
                    parts.append("set by hand")
                elif adaptive:
                    parts.append("automatic")
                elif m.mode:
                    parts.append("fixed mode")
                if m.is_hub_view():
                    shown = [m.peers[n] for n in self._peers_shown() if n in m.peers]
                    on = sum(1 for p in shown if p.online)
                    col = th['good'] if shown and on == len(shown) else (th['warn'] if on else th['bad'])
                    parts.append("<span style='color:%s'>%d of %d node%s online</span>" % (
                        col, on, len(shown), "" if len(shown) == 1 else "s"))
                else:
                    hp = m.peers.get(m.holder or 'E')
                    ok = hp is not None and hp.online
                    parts.append("<span style='color:%s'>%s</span>" % (th['good'] if ok else th['bad'],
                                                                       "hub heard" if ok else "hub not heard"))
                self.h_main.setText(" &nbsp;&middot;&nbsp; ".join(parts))
            src = self.source
            clock = hms(self.now()) if m.t is not None else ""
            if isinstance(src, ReplaySource):
                state = "replay, paused" if src.paused else ("replay, end" if src.done() else "replay")
                self.h_clock.setText("%s &nbsp; %s" % (state, clock))
            elif not isinstance(src, LiveSource):
                self.h_clock.setText(clock)
            elif m.t is None:
                self.h_clock.setText("<span style='color:%s'>no log yet</span>" % th['warn'])
            else:
                quiet = time.time() - (m._wall or 0)
                if quiet < 15:
                    self.h_clock.setText("live &nbsp; %s" % clock)
                else:
                    self.h_clock.setText("<span style='color:%s'>log quiet for %s</span> &nbsp; %s" % (
                        th['warn'], dur(quiet), clock))
            self.h_status.setText(self._status_text())

        def _status_text(self):
            """one or two plain sentences: what the network is doing now, and what is wrong (if anything)"""
            m = self.model
            th = self.th
            t = self.now()
            if m.t is None:
                where = getattr(self.source, 'describe', lambda: "")()
                return "Nothing read yet%s. Start the station first; this window only reads its logs." % (
                    (" (" + where + ")") if where else "")
            out = []
            warn = []
            if m.is_hub_view():
                if m.state == 'switching':
                    to = getattr(m, '_switch_to', None)
                    out.append("Switching the network%s - the radios restart (about 5 s)." % (
                        (" to " + mode_label(to)) if to else ""))
                elif m.state == 'announced':
                    out.append("Asking the nodes to switch mode ...")
                elif m.trial:
                    out.append("Trying %s for %s: if a node cannot keep up, the network goes back by itself." % (
                        mode_label(m.trial[0]), dur(t - m.trial[1])))
                elif m.manual is not None:
                    if m.mode and m.manual != m.mode:
                        out.append("Mode chosen by hand: going to %s." % mode_label(m.manual))
                    else:
                        out.append("Mode chosen by hand on the hub: it stays at %s until 'Automatic' is chosen."
                                   % mode_label(m.manual))
                elif m.hold and t - m.hold[0] < 60:
                    out.append("Not stepping up: %s" % self._short_hold(m.hold[1]))
                else:
                    out.append("Steady." if m.mode else "")
                for n in self._peers_shown():
                    p = m.peers.get(n)
                    if p is not None and p.ever_online and not p.online:
                        warn.append("Node %s is offline (last heard %s)." % (n, self._ago(p.heard_txt)))
                recent = [c for c in m.clips if t - c[0] < 120]
                if len(recent) >= 2:                             # (v37) 2026-11-17 15:09: B at 0 dBFS, replies lost
                    strong = m.strong_nodes(t)
                    warn.append("The hub's receiver clips (up to %+.1f dBFS)%s: replies get lost. Move %s further "
                                "away or turn its antenna, or start the hub with --rx-gain 40." % (
                                    max(c[1] for c in recent),
                                    (" - Node %s arrives at about %d dBFS" % (strong[0][0], int(round(strong[0][1]))))
                                    if strong else "",
                                    ("Node %s" % strong[0][0]) if strong else "the closest node"))
            else:
                hp = m.peers.get(m.holder or 'E')
                if m.scan is not None and (m.scanning or t - m.scan[0] < 30):
                    warn.append("Looking for the hub at the other modes: %s" % m.scan[1][:200])
                elif hp is None or not hp.ever_online:
                    warn.append("The hub has not been heard yet.")
                elif not hp.online:
                    warn.append("The hub is not heard (last heard %s)." % self._ago(hp.heard_txt))
                else:
                    out.append("Connected to the hub%s." % ("" if hp.auth else " (not authenticated yet)"))
                if m.manual is not None:
                    out.append("The hub's mode was chosen by hand (%s)." % mode_label(m.manual))
                elif m.state == 'switching':
                    out.append("Switching mode - the radio restarts (about 5 s).")
            if m.fg.get('errors'):
                warn.append("The flowgraph reported %d error(s) - see flowgraph.log." % m.fg['errors'])
            txt = " ".join(x for x in out if x)
            if warn:
                txt += (" &nbsp; " if txt else "") + "<span style='color:%s'>%s</span>" % (th['warn'], " ".join(warn))
            return txt

        @staticmethod
        def _short_hold(text):
            # "Staying at 96 kS/s, not going up to 192 kS/s: <reasons>" -> "<reasons>"
            m_ = re.match(r"Staying at [^:]*?, not going up to ([^:]*?): (.*)$", text)
            if m_:
                return "%s waits - %s" % (m_.group(1), m_.group(2)[:220])
            return text[:240]

        @staticmethod
        def _ago(txt):
            if not txt or txt == 'never':
                return "never"
            m_ = re.match(r"([\d.]+)s ago", txt)
            if m_:
                return "%s ago" % dur(float(m_.group(1))) if float(m_.group(1)) >= 1 else "just now"
            return txt

        def _cell(self, t, r, c, text, col=None, bold=False, tip=None):
            it = t.item(r, c)
            if it is None:
                it = QtWidgets.QTableWidgetItem()
                t.setItem(r, c, it)
            it.setText(text)
            it.setForeground(qc(col or self.th['text']))
            f = it.font()
            f.setBold(bold)
            it.setFont(f)
            if tip is not None:
                it.setToolTip(tip)

        def _fill_links(self):
            m = self.model
            t = self.now()
            th = self.th
            tb = self.t_nodes
            hub = m.is_hub_view()
            names = self._peers_shown() if m.station else []
            tb.setRowCount(len(names))
            want = tb.horizontalHeader().height() + 24 * max(1, len(names)) + 4
            if tb.height() != want:
                tb.setFixedHeight(want)
            for r, n in enumerate(names):
                p = m.peers.get(n) or Peer(n)
                if p.online:
                    st, scol = "online", th['good']
                elif p.ever_online:
                    st, scol = "offline", th['bad']
                else:
                    st, scol = "not heard yet", th['dim']
                a = p.answered_now() if p.answered.last() and t - p.answered.last()[0] < 60 else None
                ul = last_val(p.ul_loss, t, 60)
                up = last_val(p.snr_up, t, 120)
                dn = last_val(p.snr_dn, t, 120)
                gn = last_val(p.gain, t, 600) if hub else None
                lvh = last_val(p.level, t, 600) if hub else None        # --auto-gain: its replies' level
                if lvh is None and hub:
                    lvh = last_val(p.level_est, t, 600)                 # (v37) estimated from HEALTH
                clipped = hub and any(t - c[0] < 300 for c in m.clips) and n in [x[0] for x in m.strong_nodes(t)]
                self._cell(tb, r, 0, ("Node %s" % n) if hub else ("Hub %s" % n), self.node_colors.get(n), True)
                self._cell(tb, r, 1, st, scol)
                self._cell(tb, r, 2, "-" if a is None else "%.0f %%" % a,
                           None if a is None else th['good' if a >= 90 else 'warn' if a >= 70 else 'bad'])
                self._cell(tb, r, 3, "-" if ul is None else "%.1f %%" % ul,
                           None if ul is None else th['good' if ul <= 3 else 'warn' if ul <= 10 else 'bad'])
                self._cell(tb, r, 4, "-" if up is None and dn is None else "%s / %s dB" % (
                    "-" if up is None else "%.0f" % up, "-" if dn is None else "%.0f" % dn),
                    None if up is None else th['good' if up >= 11 else 'warn' if up >= 7 else 'bad'])
                txt = "-" if lvh is None else "%d dBFS" % int(round(lvh))
                if clipped:
                    txt = "CLIPS" if lvh is None else txt + ", CLIPS"
                if gn is not None:
                    txt += " (gain %d dB)" % gn
                self._cell(tb, r, 5, txt, th['bad'] if clipped or (lvh is not None and lvh > -3) else
                           th['warn'] if lvh is not None and lvh > -8 else None,
                           tip="its replies at the hub (p90 of 5-ms levels). Fine: about -25 ... -8 dBFS. Near 0 dBFS the "
                               "hub's receiver clips and replies are lost: move the node away, turn its antenna, or "
                               "start the hub with --rx-gain 40.")
                self._cell(tb, r, 6, self._ago(p.heard_txt) if p.heard_txt else "-")

        KINDS_SHOWN = ('img', 'fil', 'aud')

        def _fill_transfers(self):
            m = self.model
            th = self.th
            now = self.now()
            allt = [x for x in list(m.tx.values()) + list(m.rx.values())
                    if x.get('kind') in self.KINDS_SHOWN or
                    (x.get('kind') in ('txt', 'urg') and x.get('status') not in ('ok', 'done', 'sending', 'receiving'))]
            active = [x for x in allt if x.get('status') in ('sending', 'receiving')]
            rest = [x for x in allt if x.get('status') not in ('sending', 'receiving')]
            active.sort(key=lambda x: x.get('t0', 0), reverse=True)
            rest.sort(key=lambda x: x.get('t1', x.get('t0', 0)), reverse=True)
            rows = (active + rest)[:40]
            tb = self.t_tr
            tb.setRowCount(len(rows))
            for r, x in enumerate(rows):
                ch = x.get('chunks') or 0
                kb = ch * payload_bytes(m.build) / 1000.0
                if x.get('dir') == 'in':
                    pct = 100.0 * (x.get('got') or 0) / max(1, ch)
                else:
                    pct = x.get('pct') or 0
                st = x.get('status', '')
                if st in ('ok', 'done'):
                    stt, col = ("sent" if x.get('dir') == 'out' else "received"), th['good']
                elif st in ('sending', 'receiving'):
                    stt, col = st, th['accent']
                else:
                    stt, col = st, th['bad']
                took = x.get('dur')
                if took is None and st in ('sending', 'receiving'):
                    took = now - x.get('t0', now)
                done_b = kb * 1000.0 * min(100.0, pct) / 100.0
                speed = "-" if not took or took < 1 or done_b <= 0 else "%.1f kbit/s" % (done_b * 8 / took / 1000.0)
                self._cell(tb, r, 0, hms(x.get('t0', 0)))
                self._cell(tb, r, 1, Model.KIND.get(x.get('kind'), x.get('kind') or "?"))
                self._cell(tb, r, 2, "%s → %s" % (x.get('src') or "?", x.get('dst') or "?"))
                self._cell(tb, r, 3, "%.1f kB" % kb if kb < 1000 else "%.2f MB" % (kb / 1000.0))
                self._cell(tb, r, 4, "%.0f %%" % min(100.0, pct))
                tip = None
                if x.get('extra') is not None:
                    tip = "%s frames sent, %d %% sent again, %s round(s)" % (x.get('frames'), x['extra'], x.get('rounds'))
                self._cell(tb, r, 5, stt, col, tip=tip)
                self._cell(tb, r, 6, speed)

        NOT_GROUPED = ('Transfer', 'Network', 'Rate', 'Security', 'Failover')
        SKIP_EVENTS = ("[Rate] Switching the network", "[Rate] Trying ", "[Rate] Staying at", "[Pilot]", "[Version]")

        def _shown_event(self, ev):
            _t, cat, sev, text = ev
            if cat in ('Hold', 'Chat', 'Auto hub') and sev in ('info', 'good'):
                return False
            if cat == 'Rate' and not text.startswith('[Rate]'):
                return False                         # the RATE-* lines repeat what the window lines say
            if cat in ('Gain', 'Pilot', 'Link', 'Version', 'System') and sev in ('info', 'good'):
                return False
            if text.startswith(self.SKIP_EVENTS) and sev in ('info', 'good'):
                return False
            if text.startswith(("USER ", "MSG USER")):
                return False                         # the window line about the same choice is listed
            return True

        def _fill_events(self):
            m = self.model
            th = self.th
            # the same event again within 15 min (numbers aside) is counted on its newest row, not listed again
            rows = []
            seen = {}
            for ev in reversed(m.events):
                if not self._shown_event(ev):
                    continue
                key = re.sub(r"[-+\d.:%]+", "#", ev[3])[:70]
                k = seen.get(key) if ev[1] not in self.NOT_GROUPED else None
                if k is not None and rows[k][1] - ev[0] < 900:
                    rows[k][2] += 1
                    rows[k][3] = ev[0]
                    continue
                seen[key] = len(rows)
                rows.append([ev, ev[0], 1, ev[0]])
                if len(rows) >= 300:
                    break
            tb = self.t_ev
            tb.setRowCount(len(rows))
            for r, ((t, cat, sev, text), _tn, cnt, first) in enumerate(rows):
                plain = re.sub(r"^\[[A-Za-z ]+\]\s*", "", text)
                if cnt > 1:
                    plain = "%s   (%d times since %s)" % (plain, cnt, hms(first)[:5])
                col = {'good': th['good'], 'warn': th['warn'], 'bad': th['bad']}.get(sev)
                self._cell(tb, r, 0, hms(t), th['dim'])
                self._cell(tb, r, 1, plain, col, tip=text if len(text) > 90 else None)

        def _fill_foot(self):
            m = self.model
            t = self.now()
            parts = []
            lv = m.level_stats.last()
            if lv is not None and t - lv[0] < 60:
                parts.append("RX level %.0f dBFS (peaks %.0f)" % (lv[1][0], lv[1][2]))
            radio = []
            if m.fg['starts']:
                radio.append("%d flowgraph start%s" % (m.fg['starts'], "" if m.fg['starts'] == 1 else "s"))
            if m.fg['O'] or m.fg['U']:
                radio.append("overruns %d, underruns %d" % (m.fg['O'], m.fg['U']))
            if radio:
                parts.append(", ".join(radio))
            cf = last_val(m.cpu_fg, t, 120)
            ca = last_val(m.cpu_app, t, 120) if m.cpu_app.d else last_val(m.app_cpu, t, 120)
            if cf is not None or ca is not None:
                parts.append("CPU %s" % ", ".join(x for x in (
                    "flowgraph %d %%" % cf if cf is not None else "", "app %d %%" % ca if ca is not None else "") if x))
            src = self.source.describe() if hasattr(self.source, 'describe') else ""
            if src:
                parts.append(src)
            parts.append("%d log lines" % m.lines)
            if m.bad_lines:
                parts.append("%d unreadable (last: %s)" % (m.bad_lines, (m.last_err or "")[:80]))
            if self.errors:
                parts.append("display errors %d (%s)" % (self.errors, (self.last_error or "")[:80]))
            parts.append("reads only - sends nothing")
            self.foot.setText("   ·   ".join(parts))

        def closeEvent(self, ev):
            try:
                if self.feeds is not None:
                    self.feeds.close()
            except Exception:
                pass
            ev.accept()


# =============================================================================================== self-test
def _selftest_lines():
    """a synthetic hub log with every kind of line of v33-v36 (formats copied from sdr_link.py)"""
    L = []
    t = [14 * 3600.0]

    def at(dt, lvl, msg):
        t[0] += dt
        s = t[0]
        L.append("%02d:%02d:%02d.%03d %-5s %s" % (s // 3600 % 24, s // 60 % 60, s % 60, (s % 1) * 1000, lvl, msg))
    at(0, 'INFO', "START build 48b903 | hub.py --auto-gain --watch-levels --failover --auto-hub --pilot --adaptive-rate "
       "--rates 48000b,96000b,192000b,192000q --log protocol.log | BPSK, 12000 baud, 48.0 ms/frame, 7.83 kbit/s payload | "
       "slack 0.00 react_max 0.15 lead 3 | args {'samp_rate': 48000.0, 'bps': 1, 'auto_gain': True, 'adaptive_rate': True, "
       "'rates': '48000b,96000b,192000b,192000q', 'failover': True, 'auto_hub': True, 'pilot': True}")
    at(0.01, 'INFO', "engine E (Hub) started (epoch 4242, protocol v6, build 48b903)")
    at(0.01, 'INFO', "RATE: adaptive, ladder 48 kS/s, 96 kS/s, 192 kS/s, 192 kS/s QPSK, starting at 48 kS/s")
    at(0.2, 'WARNING', "FAILOVER HINF issued (term 1): successors A, B")
    for k in range(30):
        for node, lat in (('A', 0.46), ('B', 0.52)):
            at(0.1, 'DEBUG', "POLL -> %s seq %d grant 10 lead 3 status-req 0, waiting 1.75 s" % (node, 100 + k))
            at(0.3, 'DEBUG', "rx MAC from %s idx 3/65534 %.3f s after poll" % (node, lat))
            at(0.0, 'DEBUG', "rx DATA from %s idx 0/1 %.3f s after poll" % (node, lat + 0.04))
            at(0.05, 'DEBUG', "END from %s seq %d after %.3f s (grant 10)" % (node, 100 + k, lat))
        if k == 1:
            at(0, 'INFO', "MSG [Network] Node A is online.")
            at(0, 'INFO', "MSG [Network] Node B is online.")
            at(0, 'INFO', "MSG [Security] Node A Authenticated.")
            at(0, 'INFO', "MSG [Gain] Node B: replies arrive at -24 dBFS with RX gain 50 dB; the hub now uses 62 dB for Node B.")
        if k == 3:
            at(0, 'INFO', "TX-NEW 1a2b3c4d img A->B via E (Hub): 120 chunks (image)")
            at(0, 'INFO', "RX-NEW 0a0b0c0d img from A (hop A) to B: 120 chunks")
            at(0, 'INFO', "TX-PROG 1a2b3c4d img A->B: 40%, round 1 sending, queue 70, missing -, sent 50 frames")
        if k == 10:
            at(0, 'INFO', "RX-DONE 0a0b0c0d img from A (hop A): 120 chunks in 9.5 s")
            at(0, 'INFO', "TX-END 1a2b3c4d img A->B: ok=B failed=-, 120 chunks, 131 frames sent (9% extra), 2 rounds, 11.2 s")
            at(0, 'INFO', "DELIVER text from A: 12 bytes")
        if k % 5 == 4:
            at(0, 'INFO', "HEALTH 48 kS/s adaptive | zmq rx 3000 B tx 5400 B dropped-sends 0 | level med -38.7 p90 -10.0 max "
               "-8.8 dBFS | A:ON polls=6 replies=6 missed=0 late=0 frames=18 lead=3 settle=0.0 slack+0.00 heard=0.0s ago "
               "gain=56 level=-16.1dBFS  B:ON polls=6 replies=5 missed=1 late=0 frames=15 lead=3 settle=0.0 slack+0.00 "
               "heard=1.1s ago gain=62 level=-12.0dBFS  C:off polls=2 replies=0 missed=2 late=0 frames=0 lead=3 settle=0.0 "
               "slack+0.00 heard=never gain=search | sessions tx=1 rx=1 downlink-queue=0 ctrl=0 queued - | uplink pending - | "
               "autohub auto hub: next check in 2 min | app cpu 7% engine work max 4 ms | pilot A 19.6/20.1 dB n=40 fer 0%, "
               "B 11.5/11.8 dB n=38 fer 3%")
            at(0, 'INFO', "RATE-STATS 48 kS/s (last 20 s): A ul 0.0% (17 fr) dl <=0.2% reply 100% snr up 19.6 (n 21, crc fail 0%) "
               "dn 19.0 | B ul 2.0% (25 fr) dl <=0.4% reply 83% snr up 11.5 (n 25, crc fail 3%) dn 11.8")
            at(0, 'INFO', "PILOT Node B at 48 kS/s: uplink SNR 11.6 dB (pilots 11.8, noise only 12.0, ISI 21.9 dB below), EVM "
               "26 %, 38 frames, 1 failed the CRC | downlink (its report) SINR 11.8 dB, noise only 12.0 dB")
    at(1, 'WARNING', "RATE-ANNOUNCE 48 kS/s -> 96 kS/s: every link clean: A 100% of polls answered, 0.0% of frames lost; "
       "B 100% of polls answered, 0.0% of frames lost")
    at(4, 'WARNING', "RATE-GO 96 kS/s: confirmed by A,B")
    at(1, 'WARNING', "RATE-SWITCH 48 kS/s -> 96 kS/s (every link clean): restarting the flowgraph")
    at(5, 'INFO', "RATE-SWITCH: flowgraph at 96 kS/s is up after 4.5 s")
    at(0.1, 'WARNING', "RATE-TRIAL 96 kS/s started (from 48 kS/s; nodes A,B): 15 s, needs >= 80% of polls answered and <= 20% "
       "of frames lost")
    at(15, 'WARNING', "RATE-TRIAL 96 kS/s passed after 15 s: A 13/13 polls answered, 0.0% of 28 frames lost")
    at(5, 'INFO', "RATE-HOLD Staying at 96 kS/s, not going up to 192 kS/s: predicted SNR Node B -> hub at 192 kS/s: 5.9 dB "
       "(needs >= 7 dB; 8.8 dB now at 96 kS/s).")
    at(30, 'WARNING', "AUTOHUB round 1: listening turns for A, B (members A, B, hub E at 96 kS/s)")
    at(25, 'WARNING', "AUTOHUB links (path gain in dB, higher = stronger; quality, estimates): A-B -66.0 (measured), "
       "E-A -60.0 (measured, 2), E-B -75.0 (measured)")
    at(0, 'WARNING', "AUTOHUB scores: hub A: weakest A-B -66.0 dB; hub E: weakest E-B -75.0 dB (+2 home)")
    at(0, 'WARNING', "AUTOHUB decision: the hub role moves from E to A (weakest link 9.0 dB stronger)")
    at(9, 'WARNING', "FAILOVER ROLE-SWITCH HubEngine -> MemberEngine as node at 48 kS/s (the hub role moved to A)")
    at(0.5, 'WARNING', "FAILOVER hub change: the network is run by A, term 2 (was E, term 1)")
    at(2, 'INFO', "MSG [Failover] Node A now runs the network.")
    at(1, 'INFO', "HEALTH 48 kS/s adaptive | zmq rx 1860 B tx 420 B dropped-sends 0 | level med -40.0 p90 -40.0 max -40.0 dBFS "
       "| hub heard 0.3s ago, auth=yes, polls-for-us=7 replies=7 late-polls=0 unanswered-probes=0 rx-frames=31 | sessions "
       "tx=0 rx=0 ctrl=0 queued - | app cpu 8% engine work max 1 ms | pilot A 21.0/23.3 dB n=81 fer 0%")
    at(0.2, 'ERROR', "something went wrong in a test line")
    return L


def selftest(screenshot=None):
    ok = True
    out = []

    def check(c, what):
        nonlocal ok
        ok = ok and bool(c)
        out.append("%s  %s" % ("PASS" if c else "FAIL", what))
    m = Model()
    for l in _selftest_lines():
        m.feed_line('p', l)
    for l in ("14:00:00.100 starting flowgraph: python -u tranceiver_station_hub.py --tx-freq 3400000000 --rx-freq 1800000000",
              "14:00:00.200 flowgraph copy tranceiver_station_hub.py contains: level output, gain control, pilot estimator",
              "14:00:30.000 cpu: flowgraph 45%, app 8% (of one core; 8 cores)"):
        m.feed_line('s', l)
    for l in ("14:00:05.000 OOU", "14:01:00.000 [run_station] pilot estimator (60 s): 400 frames (398 passed the CRC, 12 "
              "fillers): pilot SNR median 18.0 dB (min 12.0), whole-frame SINR 17.5 dB, noise-only SNR 24.0 dB, ISI 18.6 dB "
              "below the signal; channel |h[-2..2]| / |h0| = 0.04 0.11 1.00 0.10 0.03; 3.1 % of one CPU core"):
        m.feed_line('f', l)
    check(m.station == 'E' and m.app == 'hub' and m.version == 'v36', "station, app and version from START (%s %s %s)"
          % (m.station, m.app, m.version))
    check(m.opts.get('pilot') and m.fo['on'] and m.ah['on'], "options: pilot, failover, auto hub")
    check([md for _t, md in m.mode_hist.d] == [(48000, 1), (96000, 1), (48000, 1)],
          "modes 48k -> 96k (trial) -> 48k (the move goes through the lowest mode): %s"
          % ", ".join(mode_short(md) for _t, md in m.mode_hist.d))
    check(m.n['trials'] == 1 and m.n['trials_passed'] == 1, "one trial, passed")
    check(m.n['holds_snr'] == 1, "one step up held by the SNR")
    a, b = m.peers.get('A'), m.peers.get('B')
    check(a is not None and b is not None and a.ever_online and b.ever_online, "nodes A and B seen online")
    check(b.answered.last() and abs(b.answered.last()[1] - 83.3) < 1, "B answered 5 of 6 polls (%s)" % (b.answered.last(),))
    check(b.gain.last() and b.gain.last()[1] == 62, "B's RX gain 62 dB")
    check(b.ul_loss.last() and b.ul_loss.last()[1] == 2.0, "B's uplink loss 2.0 %")
    check(b.snr_up.last() and abs(b.snr_up.last()[1] - 11.6) < 0.01 and b.snr_dn.last()[1] == 11.8,
          "B's SNR up 11.6 / down 11.8 dB")
    check(m.n['polls'] == 60 and m.n['replies'] == 60 and m.n['rx_frames'] == 120, "60 polls, 60 replies, 120 frames")
    tr = m.tx.get('1a2b3c4d')
    check(tr and tr['status'] == 'ok' and tr['extra'] == 9 and tr['frames'] == 131, "image transfer done, 9 % re-sent")
    check(m.relayed.total == 120 * 47 and m.delivered.total == 12, "user bytes relayed and delivered (v36 log: 47 B)")
    check(payload_bytes('48b903') == 47 and payload_bytes('b2cca8') == 47 and payload_bytes(None) == 48 and
          all(payload_bytes(b) == 48 for b in FRAME48_BUILDS) and FRAME48_BUILDS,
          "payload per frame: 47 bytes up to v38 b2cca8, 48 since")
    check(m.ah['links'].get(('E', 'B')) == (-75.0, 'measured') and 'moves from E to A' in m.ah['decision'][1],
          "auto-hub links and decision")
    check(m.holder == 'A' and m.term == 2 and m.role == 'member', "after the move: A runs the network, E is a member")
    check(m.fo['successors'] == ['A', 'B'], "successors A, B")
    check(m.fg['starts'] == 1 and m.fg['O'] == 2 and m.fg['U'] == 1, "flowgraph start and O/U counted")
    check(m.cpu_fg.last()[1] == 45 and m.pilot_est, "CPU and the estimator's 60-s line")
    check(m.n['errors'] == 1 and m.bad_lines == 0, "one error event, no unreadable line (%s)" % m.last_err)
    # (v37) the mode chosen by hand on the hub, and a node looking for the hub
    mv = Model()
    for l in ("10:00:00.000 WARNING RATE-MANUAL the user chose 192 kS/s QPSK (now 96 kS/s)",
              "10:00:10.000 INFO  HEALTH 192 kS/s QPSK adaptive set-by-hand | zmq rx 10 B tx 10 B dropped-sends 0",
              "10:01:00.000 WARNING RATE-MANUAL no node heard at 192 kS/s QPSK for 26 s after the switch - back to 96 kS/s"):
        mv.feed_line('p', l)
    check(mv.manual == (96000, 1), "v37: set by hand, then back to 96 kS/s when no node followed (%s)" % (mv.manual,))
    mv.feed_line('p', "10:02:00.000 WARNING RATE-MANUAL automatic rate again (now 96 kS/s)")
    check(mv.manual is None, "v37: automatic again")
    mn = Model()
    for l in ("10:00:00.000 WARNING RATE-SCAN: hub not heard for 10 s at 192 kS/s - looking at 48 kS/s, 96 kS/s (4 s each)",
              "10:00:05.000 WARNING RATE-SWITCH 48 kS/s -> 96 kS/s (the hub switched the network (set by hand)): "
              "restarting the flowgraph"):
        mn.feed_line('p', l)
    check(mn.scan is not None and mn.manual == (96000, 1), "v37 node: looking for the hub; the hub's mode set by hand")
    mn.feed_line('p', "10:00:20.000 WARNING RATE-SCAN: found the hub at 96 kS/s after 20 s")
    check(mn.scan is None and any('Found the hub' in e[3] for e in mn.events), "v37 node: found the hub")
    # (v37) node B too strong at the hub (2026-11-17 15:09): level estimate and clipping, the B-only window named
    mc = Model()
    for l in ("15:00:00.000 INFO  START build 48b903 | hub.py --watch-levels --adaptive-rate | BPSK | slack 0 | args "
              "{'samp_rate': 192000.0, 'bps': 2, 'adaptive_rate': True}",
              "15:13:29.813 INFO  HEALTH 384 kS/s QPSK adaptive | zmq rx 42420 B tx 7980 B dropped-sends 0 | level med "
              "-45.0 p90 -0.1 max 0.8 dBFS | A:ON polls=2 replies=2 missed=0 late=0 frames=3 lead=9 settle=0.0 "
              "slack+0.00 heard=0.5s ago  B:ON polls=3 replies=2 missed=1 late=0 frames=562 lead=10 settle=0.0 "
              "slack+0.00 heard=1.0s ago",
              "15:13:39.935 INFO  HEALTH 384 kS/s QPSK adaptive | zmq rx 3180 B tx 4500 B dropped-sends 0 | level med "
              "-43.7 p90 -43.0 max 1.2 dBFS | A:ON polls=1 replies=1 missed=0 late=0 frames=2 lead=9 settle=0.0 "
              "slack+0.00 heard=0.3s ago  B:ON polls=1 replies=0 missed=1 late=0 frames=0 lead=10 settle=0.0 "
              "slack+0.00 heard=8.0s ago",
              "15:13:49.935 INFO  HEALTH 384 kS/s QPSK adaptive SWITCHING | zmq rx 0 B tx 0 B dropped-sends 0 | level "
              "med -43.7 p90 -43.0 max 1.9 dBFS | A:ON polls=0 replies=0 missed=0 late=0 frames=0 lead=9 settle=0.0 "
              "slack+0.00 heard=9.3s ago"):
        mc.feed_line('p', l)
    lb = mc.peers['B'].level_est.last() if 'B' in mc.peers else None
    check(lb is not None and abs(lb[1] + 0.1) < 0.01 and not mc.peers['A'].level_est.d,
          "v37: level at the hub estimated for B only (%s)" % (lb,))
    check(len(mc.clips) == 2 and [n for n, _v in mc.strong_nodes(mc.t)] == ['B'] and
          any(e[1] == 'Radio' and 'clips' in e[3] and 'Node B' in e[3] for e in mc.events),
          "v37: clipping noted twice (not during a switch), Node B named as the strong one: %s" % (list(mc.clips),))
    mw = Model()
    for l in ("23:59:58.500 INFO  MSG [Network] Node A is online.", "00:00:01.250 INFO  MSG [Network] Node A is offline."):
        mw.feed_line('p', l)
    check(mw.t0 == 86398.5 and mw.t == 86401.25, "midnight: 23:59:58.5 -> 00:00:01.25 is 2.75 s later")
    # the live feeds
    vals = array.array('f', [1e-4] * 200)
    m.feed_level(m.t, vals)
    check(len(m.level_live) == 200 and abs(m.level_live[-1][1] + 40.0) < 0.01, "level samples -> -40 dBFS")
    head = bytes([0xBB, 0xAA, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0xF2, 0, 0, 0, 0])      # (v38, 26 Nov) B -> hub
    rec = PILOT_REC.pack(b"PE", 1, 1 | 4, 7, 1.0, 11.0, 11.4, 12.0, 22.0, 26.0, 1.0, head, 8, 22, 20, 6)
    m.feed_pilot(m.t, rec * 2)
    head = bytes([0xAA, 0xBB, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2, 0, 0, 0])         # the old format, B -> hub
    rec = PILOT_REC.pack(b"PE", 1, 1 | 4, 7, 1.0, 11.0, 11.4, 12.0, 22.0, 26.0, 1.0, head, 8, 22, 20, 6)
    m.feed_pilot(m.t, rec)
    check(m.peers['B'].snr_frame.last() and abs(m.peers['B'].snr_frame.last()[1] - 11.4) < 1e-3 and
          len(m.peers['B'].snr_frame.d) == 3, "pilot records: 3 frames of B, SINR 11.4 dB")
    check(m.pilot_taps and abs(m.pilot_taps[2][1] - 0.11) < 1e-6, "pilot records: channel taps")
    # the window
    if HAVE_QT:
        try:
            _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])   # noqa: F841 (needed)

            class _Src:
                changed = False

                def poll(self):
                    return []

                def describe(self):
                    return "self-test"
            for dark in (False, True):
                win = Dashboard(_Src(), m, None, argparse.Namespace(dark=dark))
                win.resize(1400, 860)
                win.refresh(force=True)
                img = win.grab()
                if screenshot:
                    base, ext = os.path.splitext(screenshot)
                    img.save("%s%s%s" % (base, "_dark" if dark else "", ext or ".png"))
                check(win.errors == 0, "the window builds and draws (%s colours; %d errors%s)" % (
                    "dark" if dark else "light", win.errors, ": " + win.last_error if win.last_error else ""))
                if not dark:
                    rows = win.t_nodes.rowCount()
                    head = win.h_main.text()
                    check(rows >= 1 and win.t_nodes.item(0, 0) is not None, "links table: %d row(s)" % rows)
                    check('kS/s' in head and 'kbit/s' in head, "header names the mode: %s" % re.sub("<[^>]+>", "", head))
                    evs = [win.t_ev.item(r, 1).text() for r in range(win.t_ev.rowCount())]
                    check(any('is online' in e for e in evs) and not any(e.startswith('Staying at') for e in evs),
                          "events: nodes online shown, step-up holds left out (%d rows)" % len(evs))
                    check(win.t_tr.rowCount() >= 1, "transfers table: %d row(s)" % win.t_tr.rowCount())
                win.t_ingest.stop()
                win.t_refresh.stop()
                win.close()
        except Exception:
            check(False, "the window: %s" % traceback.format_exc(limit=3))
    else:
        check(False, "PyQt5 is needed for the window: %s" % QT_ERR)
    for l in out:
        say("   " + l)
    say("DASHBOARD SELF-TEST %s" % ("PASSED" if ok else "FAILED"))
    return 0 if ok else 1


# =============================================================================================== main
def main():
    ap = argparse.ArgumentParser(description="Live dashboard of the SDR star network (reads only).")
    ap.add_argument("--logs", default=os.path.join(HERE, "logs"), help="the logs folder to watch (default .\\logs)")
    ap.add_argument("--station", default=None, help="hub, A, B, C or D: follow only this station's runs")
    ap.add_argument("--folder", default=None, help="follow this run folder (logs\\<station>_<time>) instead of the newest")
    ap.add_argument("--replay", default=None, help="replay a finished run: its folder, its diag zip or a protocol.log")
    ap.add_argument("--speed", type=float, default=16.0, help="replay speed (0 = the whole run at once)")
    ap.add_argument("--no-zmq", action="store_true", help="do not listen to the flowgraph's level / pilot outputs")
    ap.add_argument("--level-addr", default=LEVEL_ADDR)
    ap.add_argument("--pilot-addr", default=PILOT_ADDR)
    ap.add_argument("--dark", action="store_true", help="dark colours (light is the default since v37)")
    ap.add_argument("--light", action="store_true", help=argparse.SUPPRESS)   # (v33-v36 option; light is the default)
    ap.add_argument("--selftest", action="store_true", help="check the dashboard without a window")
    ap.add_argument("--screenshot", default=None, help="with --replay (or --selftest): save the window as this .png "
                                                        "and exit; live: after --snap-after seconds")
    ap.add_argument("--snap-after", type=float, default=20.0, help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.selftest:
        return selftest(a.screenshot)
    if not HAVE_QT:
        say("dashboard: PyQt5 is not available (%s) - start it from the radioconda prompt" % QT_ERR)
        return 2
    st = None
    if a.station:
        st = 'E' if a.station.lower() in ('hub', 'e') else a.station.upper()[:1]
    model = Model()
    feeds = None
    if a.replay:
        if not os.path.exists(a.replay):
            say("dashboard: %s does not exist" % a.replay)
            return 2
        source = ReplaySource(a.replay, a.speed)
        say("dashboard: replaying %s (%d lines)" % (a.replay, len(source.items)))
    else:
        source = LiveSource(a.logs, st, a.folder)
        if not a.no_zmq:
            feeds = Feeds(a.level_addr, a.pilot_addr)
        say("dashboard: watching %s%s (reads only)" % (a.folder or a.logs, (" for station %s" % st) if st else ""))
        if feeds is not None:
            say("dashboard: " + feeds.note)
    try:                                         # sharp and readable on high-DPI laptop screens (125 %, 150 %)
        QtWidgets.QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
        QtWidgets.QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
        QtGui.QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    except Exception:
        pass
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
    win = Dashboard(source, model, feeds, a)
    try:                                         # fit the screen; small screens get the whole of it
        avail = app.primaryScreen().availableGeometry()
        if avail.width() < 1600 or avail.height() < 950:
            win.resize(int(avail.width() * 0.97), int(avail.height() * 0.93))
            maximize = not a.screenshot
        else:
            win.resize(min(1600, int(avail.width() * 0.9)), min(980, int(avail.height() * 0.9)))
            maximize = False
    except Exception:
        maximize = False
    def snap():
        win.refresh(force=True)
        win.grab().save(a.screenshot)
        say("dashboard: screenshot %s (%d log lines, %d unreadable, %d display errors%s)" % (
            a.screenshot, model.lines, model.bad_lines, win.errors,
            (": " + win.last_error) if win.last_error else ""))
    if a.screenshot:
        win.resize(1400, 860)
    if a.screenshot and isinstance(source, ReplaySource):
        source.speed = 0.0
        win.ingest()
        while not source.done():
            win.ingest()
        snap()
        return 0
    if maximize:
        win.showMaximized()
    else:
        win.show()
    if a.screenshot:
        QtCore.QTimer.singleShot(int(a.snap_after * 1000), lambda: (snap(), app.quit()))
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
