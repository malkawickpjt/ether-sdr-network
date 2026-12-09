"""Real-time integration test of the hub's automatic gain: real hub.py / file_whatsappRING3.py GUI code,
RadioLink threads, FlowgraphControl over real XML-RPC, against radio_emulator.py with a manual-gain hub
(levels A -62 dB, B -40 dB), using in-process fakes for pyzmq and PyQt5."""
import base64
import os
import random
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rt_compat as C                 # (v34) stand-ins for PyQt5/pyzmq, or the real ones with RT_REAL=1

import argparse
from rt_compat import process_events, QFileDialog
import sdr_link as L
import radio_emulator as RE
import hub as HUBAPP
import file_whatsappRING3 as NODEAPP

SR = float(sys.argv[1]) if len(sys.argv) > 1 else 192000
IMG_BYTES = int(sys.argv[2]) if len(sys.argv) > 2 else 20000
BPS = int(os.environ.get('SDR_BPS', '1'))      # (v28) 2 = QPSK
phy = L.PhyParams(samp_rate=SR, bits_per_symbol=BPS)
ports = {'E': (5555, 5556), 'A': (6555, 6556), 'B': (7555, 7556)}
emu = RE.Emulator([(n, L.HUB_ID if n == 'E' else L.NODE_MAP[n], "tcp://127.0.0.1:%d" % tx, "tcp://127.0.0.1:%d" % rx)
                   for n, (tx, rx) in ports.items()], loss=0.03, phy=phy, seed=5,
                  levels={'A': -62.0, 'B': -40.0}, start_gain=50)
emu.start()


def args_for(n):
    p = L.add_link_args(argparse.ArgumentParser())
    tx, rx = ports[n]
    return p.parse_args(['--tx', 'tcp://127.0.0.1:%d' % tx, '--rx', 'tcp://127.0.0.1:%d' % rx, '--samp-rate', str(SR), '--bps', str(BPS)]
                        + (['--auto-gain'] if n == 'E' else []))


hubw = HUBAPP.HubParticipant(args_for('E'))
aw = NODEAPP.PeripheralNode('A', args_for('A'))
bw = NODEAPP.PeripheralNode('B', args_for('B'))
wins = {'E': hubw, 'A': aw, 'B': bw}


def pump(sec):
    end = time.time() + sec
    while time.time() < end:
        process_events(0.02)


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


fails = []


def check(c, msg):
    print(("PASS " if c else "FAIL ") + msg, flush=True)
    if not c:
        fails.append(msg)


t0 = time.time()
check(wait_for(lambda: has(aw, "Hub Connection Authenticated") and has(bw, "Hub Connection Authenticated"), 60),
      "A and B authenticated with hub (%.1fs)" % (time.time() - t0))
t0 = time.time()
say('A', 'B', 'hello B from A')
say('B', 'A', 'hello A from B')
say('A', 'E (Hub)', 'hello hub')
say('E', 'B', 'hello B from hub')
ok = wait_for(lambda: has(bw, r"\[A\]:</b> hello B from A") and has(aw, r"\[B\]:</b> hello A from B")
              and has(hubw, r"\[A\]:</b> hello hub") and has(bw, r"\[E \(Hub\)\]:</b> hello B from hub"), 90)
check(ok, "chat in all directions (%.1fs)" % (time.time() - t0))
check(wait_for(lambda: has(aw, "Delivered to B"), 30), "A sees double-tick for B")
say('E', 'Broadcast', 'all hands')
check(wait_for(lambda: has(aw, "all hands") and has(bw, "all hands"), 30), "hub broadcast")
# image A -> B through the hub, chat continues meanwhile
_r1 = random.Random(1)
path = os.path.join(HERE, "test_img.jpg")
img = C.test_image(path, IMG_BYTES, 1)                # (v34: a real JPEG with the real Qt, RT_REAL=1)
QFileDialog.next_path = path
aw.dest_combo.setCurrentText('B')
t0 = time.time()
aw.send_file()
pump(2)
say('B', 'E (Hub)', 'chatting during the transfer')


def got_img():
    for l in bw.chat_display.lines:
        m = re.search(r"base64,([A-Za-z0-9+/=]+)'", l)
        if m and C.image_matches(base64.b64decode(m.group(1)), img):
            return True
    return False


budget = 30 + IMG_BYTES / 47 * phy.t_frame * 4
check(wait_for(got_img, budget), "image A->B intact (%.1fs, airtime per hop %.1fs)" %
      (time.time() - t0, IMG_BYTES / 47 * phy.t_frame))
check(has(hubw, "chatting during the transfer"), "chat got through during the image transfer")
check(wait_for(lambda: C.visible(aw.rx_bar) is False, 5), "progress bar hidden at the end")
print("status A:", C.label(aw.status_label))
print("status E:", C.label(hubw.status_label))
print("emulator:", emu.stats())
print("\nA log:"); print("\n".join("   " + l[:150] for l in aw.chat_display.lines))
print("\nE log:"); print("\n".join("   " + l[:150] for l in hubw.chat_display.lines))
check(emu.stats().get('collision_real', 0) == 0, "no uplink collisions")
check(has(hubw, r"Automatic receive gain is ON"), "hub reports automatic gain ON")
pa, pb = hubw.engine.nodes[1], hubw.engine.nodes[2]
# (at high rates the traffic above is over within seconds: give the gain a few more replies to settle)
wait_for(lambda: pa.rx_gain is not None and pb.rx_gain is not None and abs(pa.rx_gain - 52) <= 3
         and abs(pb.rx_gain - 30) <= 3, 20)
print("A: level0 %s gain %s last %s | B: level0 %s gain %s last %s | XML-RPC calls %d, max latency %.0f ms" % (
    pa.level0, pa.rx_gain, pa.last_dbfs, pb.level0, pb.rx_gain, pb.last_dbfs, emu.gain.calls,
    hubw.link.ctl.max_latency * 1000))
check(pa.rx_gain is not None and abs(pa.rx_gain - 52) <= 3, "gain for A ~52 dB (%s)" % pa.rx_gain)
check(pb.rx_gain is not None and abs(pb.rx_gain - 30) <= 3, "gain for B ~30 dB (%s)" % pb.rx_gain)
check(emu.gain.calls > 10, "hub changed its gain through XML-RPC (%d calls)" % emu.gain.calls)
check(not any('Internal' in l for w in wins.values() for l in w.chat_display.lines), "no internal errors")
emu.ch.hub.lvl_stop = True                      # the hub flowgraph stalls: no level output, no frames
t0 = time.time()
check(wait_for(lambda: has(hubw, "stopped delivering samples"), 30),
      "hub notices a stalled flowgraph (%.0f s)" % (time.time() - t0))
print("\nRESULT:", "FAILED %s" % fails if fails else "ALL PASSED")
os._exit(1 if fails else 0)
