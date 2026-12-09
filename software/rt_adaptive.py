"""(v27) Real-time test of adaptive rate: the real hub.py / file_whatsappRING3.py code (chat_ui + RadioLink
threads, including the ZeroMQ disconnect / reconnect around every rate request) against radio_emulator.py,
whose flowgraphs restart at the requested rate the way run_station.py does it.  In-process fakes for pyzmq and
PyQt5.  The rate decisions are made faster than on the real network (shorter windows), so the test takes
minutes instead of a quarter of an hour.

    python rt_adaptive.py
"""
import argparse
import os
import random
import re
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rt_compat as C                 # (v34) stand-ins for PyQt5/pyzmq, or the real ones with RT_REAL=1

from rt_compat import process_events, QFileDialog
import sdr_link as L
import radio_emulator as RE
import hub as HUBAPP
import file_whatsappRING3 as NODEAPP
import chat_ui

# faster decisions than on the real network
L.RATE_UP_WIN_S, L.RATE_HOLD_S, L.RATE_EVAL_S, L.RATE_UP_MIN_FRAMES = 25.0, 10.0, 5.0, 20
BPS = int(os.environ.get('SDR_BPS', '1'))      # (v28) 2 = QPSK
# (v29) the ladder: SDR_MODES="48000b,96000b,96000q" mixes BPSK and QPSK; default 48/96/192 in the run's modulation
MODES = [L.parse_mode(x, BPS) for x in os.environ.get('SDR_MODES', '48000,96000,192000').split(',')]
TOP = L.mode_ladder(MODES)[-1]
MID = L.mode_ladder(MODES)[1]
RESTART_S = 2.5                      # how long a flowgraph restart takes in the emulator

phy = L.PhyParams(samp_rate=48000, bits_per_symbol=BPS)
ports = {'E': (5555, 5556, 5557), 'A': (6555, 6556, 6557), 'B': (7555, 7556, 7557)}
emu = RE.Emulator([(n, L.HUB_ID if n == 'E' else L.NODE_MAP[n], "tcp://127.0.0.1:%d" % p[0],
                    "tcp://127.0.0.1:%d" % p[1]) for n, p in ports.items()], loss=0.002, phy=phy, seed=7)
NOLEVEL = bool(os.environ.get('NOLEVEL'))       # (v30) flowgraphs without level output (the 2026-10-13 failure)
# (v33) SDR_QPSK_BAD=ul|dl|both: QPSK links lose 40 dB in that direction - every QPSK trial must fail, the network
# must come back to the fastest BPSK mode by itself, nobody offline, nothing lost
QPSK_BAD = os.environ.get('SDR_QPSK_BAD', '')
if QPSK_BAD:
    emu.ch.margins = {'A': 30.0, 'B': 30.0}
    dirs = ('ul', 'dl') if QPSK_BAD == 'both' else (QPSK_BAD,)
    emu.ch.qpsk_extra = {(n, d): 40.0 for n in 'AB' for d in dirs}
    TOP_BPSK = [m for m in L.mode_ladder(MODES) if m[1] == 1][-1]
for port in emu.ports:
    if not NOLEVEL:
        port.start_heartbeat(emu.ctx, emu.zmq, "tcp://127.0.0.1:%d" % ports[port.name][2])
emu.start()
RECV = {}


def args_for(n):
    p = L.add_link_args(argparse.ArgumentParser())
    tx, rx, lv = ports[n]
    return p.parse_args(['--tx', 'tcp://127.0.0.1:%d' % tx, '--rx', 'tcp://127.0.0.1:%d' % rx,
                         '--levels', 'tcp://127.0.0.1:%d' % lv, '--watch-levels', '--samp-rate', '48000', '--bps', str(BPS),
                         '--adaptive-rate', '--rates', ",".join(L.mode_arg(m) for m in MODES)])


_orig_dir = chat_ui.received_dir
chat_ui.received_dir = lambda: getattr(chat_ui, '_cur_recv', None) or _orig_dir()


def make(n):
    RECV[n] = tempfile.mkdtemp(prefix="recv_%s_" % n)
    w = HUBAPP.HubParticipant(args_for('E')) if n == 'E' else NODEAPP.PeripheralNode(n, args_for(n))
    w._recv = RECV[n]
    orig_save = w._save_worker

    def sv(src, body, broadcast, urgent, _w=w, _orig=orig_save):
        chat_ui._cur_recv = _w._recv
        _orig(src, body, broadcast, urgent)
    w._save_worker = sv
    port = [p for p in emu.ports if p.name == n][0]
    requests = []

    def announce(rate, _port=port, _req=requests):      # instead of the console line run_station.py reads
        _req.append((time.time(), rate))
        _port.switch(rate, RESTART_S)
    w.link.announce_rate = announce
    w._requests = requests
    return w


hubw, aw, bw = make('E'), make('A'), make('B')
wins = {'E': hubw, 'A': aw, 'B': bw}
fails = []


def check(c, msg):
    print(("PASS " if c else "FAIL ") + msg, flush=True)
    if not c:
        fails.append(msg)


def wait_for(cond, timeout):
    end = time.time() + timeout
    while time.time() < end:
        process_events(0.05)
        if cond():
            return True
    return False


def has(w, pat):
    return any(re.search(pat, l) for l in w.chat_display.lines)


def say(src, dst, text):
    w = wins[src]
    w.dest_combo.setCurrentText(dst)
    w.text_input.setText(text)
    w.send_text()


def all_at(mode):
    return all(w.engine.cur_mode() == mode and w.engine.switching is None for w in wins.values()) and \
        all(p.fg_up and p.fg_rate == mode for p in emu.ports)


t0 = time.time()
check(wait_for(lambda: has(aw, "Hub Connection Authenticated") and has(bw, "Hub Connection Authenticated"), 60),
      "A and B authenticated (%.1fs)" % (time.time() - t0))
say('A', 'B', 'hello at 48k')
check(wait_for(lambda: has(bw, r"\[A\]:</b> hello at 48k"), 60), "chat at 48 kS/s")
sent = []
rng = random.Random(3)
k = 0
_r1 = random.Random(1)
path = os.path.join(tempfile.mkdtemp(), "photo.jpg")
img = C.test_image(path, 30000, 1)                    # (v34: a real JPEG with the real Qt, RT_REAL=1)
img_sent = False
t0 = time.time()
def qpsk_done():
    """(v33, SDR_QPSK_BAD) the hub tried QPSK, gave up, and everyone is back at the fastest BPSK mode"""
    return any('did not hold up' in l for l in hubw.chat_display.lines) and all_at(TOP_BPSK)


while time.time() - t0 < 400 and not (qpsk_done() if QPSK_BAD else all_at(TOP)):
    a = rng.choice('EAB')
    b = rng.choice([x for x in 'EAB' if x != a])
    txt = "msg %d" % k
    k += 1
    say(a, 'E (Hub)' if b == 'E' and a != 'E' else b, txt)
    sent.append((a, b, txt))
    if not img_sent and hubw.engine.cur_mode() == MID:
        QFileDialog.next_path = path                    # an image while the network runs at 96k, before 192k
        aw.dest_combo.setCurrentText('B')
        aw.send_file()
        img_sent = True
    wait_for(lambda: False, 4.0)
if QPSK_BAD:
    check(qpsk_done(), "QPSK (%s dead) tried, given up, every station back at %s after %.0f s"
          % (QPSK_BAD, L.mode_text(TOP_BPSK), time.time() - t0))
    for l in hubw.chat_display.lines:
        if '[Rate]' in l and ('Trying' in l or 'did not hold up' in l or 'confirmed' in l):
            print("  hub:", re.sub(r"<[^>]+>", "", l)[:200])
else:
    check(all_at(TOP), "every station at %s after %.0f s" % (L.mode_text(TOP), time.time() - t0))
for n, w in wins.items():
    print("  %s requests: %s" % (n, ", ".join("%.0fs:%s" % (t - t0, L.mode_text(r)) for t, r in w._requests)))


def delivered(a, b, txt):
    w = wins[b]
    return has(w, r"\[%s\]:</b> %s$" % (re.escape("E (Hub)" if a == 'E' else a), re.escape(txt)))


ok = wait_for(lambda: all(delivered(*x) for x in sent), 120)
miss = [x for x in sent if not delivered(*x)]
check(ok, "%d/%d chat messages delivered across the switches%s" % (len(sent) - len(miss), len(sent),
                                                                   (" missing %s" % miss[:5]) if miss else ""))


def got_img():
    import base64
    for l in bw.chat_display.lines:
        m = re.search(r"base64,([A-Za-z0-9+/=]+)'", l)
        if m and C.image_matches(base64.b64decode(m.group(1)), img):
            return True
    return False


check(img_sent and wait_for(got_img, 120), "image A->B sent at %s arrived intact" % L.mode_text(MID))
bad = [(n, l) for n, w in wins.items() for l in w.chat_display.lines
       if 'Internal' in l or 'not accepting data' in l or 'stopped delivering' in l or 'No data from the flowgraph' in l]
check(not bad, "no internal errors / flowgraph alarms in any window%s" % (" %s" % bad[:3] if bad else ""))
offline = [l for l in hubw.chat_display.lines if 'is offline' in l]
check(not offline, "nobody went offline (%d)" % len(offline))
print("emulator:", emu.stats())
print("\nRESULT:", "FAILED %s" % fails if fails else "ALL PASSED")
os._exit(1 if fails else 0)
